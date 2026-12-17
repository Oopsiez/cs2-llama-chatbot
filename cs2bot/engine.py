"""The bot: read CS2 chat (and voice comms), answer in the persona's voice, typed or spoken."""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import RELEASE, __version__
from .config import AppConfig, chat_log_path, config_path, fallback_log_path, load_config, save_config
from .echo import EchoGuard, echo_key
from .events import EventBus
from .gpu import loaded_models
from .humanize import first_sentences, first_words, for_speech, humanize, sentences_of
from .identity import addressed_to, detect_name_from_line
from .llm import LLMBackend, LLMError, OllamaBackend, SamplingParams, build_backend
from .llm.base import strip_special_tokens
from .llm.catalog import known_on_server
from .logtail import LogTailer
from .models import BotReply, ChatChannel, ChatMessage, MessageSource
from .novelty import is_repetitive
from .output import ChatSender, build_sender
from .parser import parse_chat_line
from .persona import build_spoken_rewrite_turns, build_turns
from .rules import is_question, should_reply
from .timing import PROBE_MARK, ReplyTiming
from .voice import VoiceListener, model_is_cached, whisper_missing
from .voice.audio import SAMPLE_RATE, loopback_missing
from .voice.segment import Segmenter
from .voice.speak import Speaker

POLL_INTERVAL = 0.25
VOICE_RETRY_SECONDS = 30.0  # a listener that died (sound card gone, Whisper crash) is retried this often
# Reading the message and deciding what to say, before any typing time.
THINK_SECONDS = 0.8
# A reply this close to a recent one (0-1) counts as saying it again.
REPEAT_SIMILARITY = 0.75
# How long after the bot speaks a bare "you" still counts as a reply to it.
REPLY_WINDOW_SECONDS = 25.0
# Raw console lines kept for the panel's log view, so "it sees nothing" can be told apart from
# "it sees the lines and does not recognise them as chat".
RAW_LINE_MEMORY = 200
TIMING_MEMORY = 30
# A name seen this soon after asking the game for it came from the answer, not from play.
PROBE_ANSWER_SECONDS = 5.0
# What the self-test makes CS2 print, and how long it waits for that to reach the console log.
SELF_TEST_TOKEN = "cs2bot_keypress_ok"
SELF_TEST_SECONDS = 4.0
# Who a transcript is attributed to. Voices cannot be told apart in the speaker mix, so the bot
# is honest about that instead of guessing a teammate's name.
VOICE_SPEAKER = "voice"


def timing_log_path() -> Path:
    """Where every reply's timing is written, next to config.json and cs2bot.log."""
    return config_path().parent / "reply_timing.log"


class Engine:
    def __init__(self, config: AppConfig | None = None, seed: int | None = None) -> None:
        self.config = config or load_config()
        self.bus = EventBus()
        self.echo = EchoGuard()
        self.history: list[ChatMessage] = []
        # Monotonic clocks start at boot, so a plain 0.0 would read as "just replied" on a
        # freshly started machine and hold the first reply back for a whole cooldown.
        self.last_reply_at = float("-inf")
        self.last_voice_reply_at = float("-inf")
        self.last_spoke_at = 0.0
        self.detected_name: str = ""
        self._detected_from: str = "console log"
        self.last_name_probe: str = ""
        self._probed_at = float("-inf")
        self.recent_replies: list[str] = []
        self.recent_lines: deque[dict[str, Any]] = deque(maxlen=RAW_LINE_MEMORY)
        # Replies are made one at a time, off the log loop: whatever queues up behind a slow one
        # is thinned out instead of being answered a minute late, one line after another.
        self._inbox: asyncio.Queue[tuple[ChatMessage, float, float]] = asyncio.Queue()
        self.timings: deque[ReplyTiming] = deque(maxlen=TIMING_MEMORY)
        self._timing: ReplyTiming | None = None
        self._skip_reason = ""
        self._timing_log_started = False
        self.last_generation_repeated = False
        self._timing_tasks: set[asyncio.Task[None]] = set()
        self._reply_worker: asyncio.Task[None] | None = None
        self._replying = False
        self.lines_seen = 0
        self.last_error: str = ""
        self.llm_status: str = "not checked"
        self._backend: LLMBackend | None = None
        self._sender: ChatSender | None = None
        self._tailer: LogTailer | None = None
        self.log_source = ""  # "cs2" once console.log is being read, "fallback" for the bot's own log
        self._voice: VoiceListener | None = None
        self._own_voice_logged = 0
        self._voice_error_logged = ""
        self._voice_retry_at = 0.0
        self._speaker: Speaker | None = None
        self._task: asyncio.Task[None] | None = None
        self._warm_task: asyncio.Task[None] | None = None
        self._pull_task: asyncio.Task[None] | None = None
        self.pull_status = ""
        # Every roll the bot makes comes from here, so passing a seed makes a run reproducible.
        self._random = random.Random(seed)

    # ---- identity ---------------------------------------------------------------

    @property
    def own_name(self) -> str:
        """The user's in-game name: panel setting first, then what the console log showed."""
        configured = self.config.game.own_name.strip()
        if configured:
            return configured
        if not self.config.game.auto_detect_name:
            return ""
        return self.detected_name

    @property
    def name_source(self) -> str:
        if self.config.game.own_name.strip():
            return "set in panel"
        if not self.config.game.auto_detect_name:
            return "auto-detect off"
        if self.detected_name:
            return self._detected_from
        return "unknown"

    def _note_identity(self, line: str) -> None:
        """Watch non-chat console lines for the user's name."""
        if not self.config.game.auto_detect_name:
            return
        found = detect_name_from_line(line, self.own_name)
        if not found or found == self.detected_name:
            return
        asked = time.monotonic() - self._probed_at < PROBE_ANSWER_SECONDS
        self._learn_name(found, "asked the game" if asked else "console log")

    async def ask_game_for_name(self) -> tuple[bool, str]:
        """Make CS2 print its `name` cvar, which the log reader then picks the name out of."""
        self._probed_at = time.monotonic()
        ran, detail = await self.sender.run_command("name")
        self.last_name_probe = detail
        return ran, detail

    async def self_test(self) -> dict[str, Any]:
        """Press the bound key on a harmless `echo` and see whether CS2 ran it.

        This separates the three ways delivery fails: the keypress never leaves Windows, the key
        is not bound to `exec message.cfg`, or the console log is not being read.
        """
        pressed, detail = await self.sender.run_command(f"echo {SELF_TEST_TOKEN}")
        confirmed = await self._wait_for_line(SELF_TEST_TOKEN) if pressed else False
        return {
            "pressed": pressed,
            "detail": detail,
            "confirmed": confirmed,
            "log_attached": self.log_attached,
            "sender": self.sender.describe(),
            "bind_key": self.config.game.bind_key,
            "advice": self._self_test_advice(pressed, confirmed),
            **self.sender.diagnose(),
        }

    def _self_test_advice(self, pressed: bool, confirmed: bool) -> str:
        if not pressed:
            return "the keypress did not leave Windows - see the reason above"
        if confirmed:
            return "CS2 ran the command, so replies can be delivered"
        if not self.log_attached:
            return "the key was pressed but the console log is not being read, so this is unproven"
        return (
            f"CS2 did not run it - in the game console, check "
            f'bind "{self.config.game.bind_key}" "exec {self.config.game.exec_cfg_name}"'
        )

    async def _wait_for_line(self, needle: str) -> bool:
        deadline = time.monotonic() + SELF_TEST_SECONDS
        while time.monotonic() < deadline:
            if any(needle in entry["line"] for entry in self.recent_lines):
                return True
            await asyncio.sleep(POLL_INTERVAL)
        return False

    async def _maybe_ask_for_name(self) -> None:
        every = self.config.game.name_probe_seconds
        if every <= 0 or not self.config.game.auto_detect_name:
            return
        if self.config.game.own_name.strip():
            return
        if time.monotonic() - self._probed_at < every:
            return
        await self.ask_game_for_name()

    def _learn_name(self, name: str, source: str) -> None:
        if not name or name == self.detected_name:
            return
        self.detected_name = name
        self._detected_from = source
        self.bus.publish("identity", {"name": self.own_name, "source": self.name_source})

    def flag_own_echo(self, message: ChatMessage) -> ChatMessage:
        """Mark a line the bot itself just sent, which CS2 echoes back into the console log.

        Without this the bot answers itself - and then answers *that* - whenever its name has not
        been resolved.
        """
        if message.is_self:
            # Already known as ours from the name on it; it may still be the reply being timed.
            self._note_seen_in_chat(message.text)
            return message
        if not self.echo.is_echo(message.text):
            return message
        self._note_seen_in_chat(message.text)
        if not self.own_name and self.config.game.auto_detect_name:
            self._learn_name(message.sender, "your own reply in chat")
        return message.model_copy(update={"is_self": True, "addressed_to_me": False, "mention_reason": ""})

    def _note_seen_in_chat(self, text: str) -> None:
        """The reply came back out of console.log: that is when players can read it."""
        key = echo_key(text)
        for timing in [self._timing, *reversed(self.timings)]:
            if timing is not None and timing.typed_text and echo_key(timing.typed_text) == key:
                if timing.mark_seen() and timing is not self._timing:
                    self.bus.publish("timing", timing.to_dict())
                return

    def annotate(self, message: ChatMessage) -> ChatMessage:
        """Mark whether the sender is talking to the user."""
        if message.is_self:
            return message
        mention = addressed_to(
            message.text,
            self.own_name,
            self.config.game.name_aliases,
            replying_to_bot=(time.time() - self.last_spoke_at) < REPLY_WINDOW_SECONDS,
        )
        return message.model_copy(
            update={"addressed_to_me": mention.addressed, "mention_reason": mention.reason}
        )

    # ---- wiring -----------------------------------------------------------------

    @property
    def backend(self) -> LLMBackend:
        if self._backend is None:
            self._backend = build_backend(self.config.llm, seed=self._random.randrange(2**32))
        return self._backend

    @property
    def speech_config(self) -> AppConfig:
        """The settings spoken lines are written with: the speech persona swapped in if it is separate."""
        config = self.config
        persona = config.persona if config.speech_same_persona else config.speech_persona
        persona = persona.model_copy(update={"max_reply_chars": config.speech_max_reply_chars})
        return config.model_copy(update={"persona": persona})

    @property
    def speech_differs(self) -> bool:
        return not self.config.speech_same_persona

    @property
    def sender(self) -> ChatSender:
        if self._sender is None:
            self._sender = build_sender(self.config)
        return self._sender

    async def apply_config(self, config: AppConfig, persist: bool = True) -> None:
        """Swap in new settings, rebuilding anything whose inputs changed."""
        old = self.config
        self.config = config
        if config.llm != old.llm:
            if self._backend is not None:
                await self._backend.aclose()
            self._backend = None
            self.llm_status = "not checked"
            self.warm_llm()
        if config.game != old.game or config.behavior != old.behavior:
            self._sender = None
        if config.game.console_log_path != old.game.console_log_path:
            if self._tailer is not None:
                self._tailer.close()
            self._tailer = None
        if (
            config.persona != old.persona
            or config.speech_persona != old.speech_persona
            or config.speech_same_persona != old.speech_same_persona
        ):
            self.forget_own_replies()
        if config.voice != old.voice:
            # A new device, model or gate means a new listener - and this is also how a failed
            # one is cleared, since saving the Voice tab is the user saying "try again".
            if self._voice is not None:
                self._voice.stop()
            self._voice = None
        if persist:
            save_config(config)
        self.bus.publish("config", config.model_dump(mode="json"))

    def forget_own_replies(self) -> None:
        """Drop what the bot said so far: its earlier lines go to the model as its own turns, so
        after a personality change it would keep imitating the old voice from them."""
        had = sum(1 for message in self.history if message.is_self)
        self.history = [message for message in self.history if not message.is_self]
        self.recent_replies.clear()
        if had:
            note = f"personality changed - forgot {had} earlier replies so the new one takes over"
            self.log_note(note)
            self.bus.publish("note", {"message": note})

    async def check_llm(self) -> str:
        try:
            self.llm_status = await self.backend.health()
        except LLMError as exc:
            self.llm_status = f"error: {exc}"
            switched = await self._adopt_server_model()
            if switched:
                try:
                    self.llm_status = f"switched to {switched} (the one the server has) - " + (
                        await self.backend.health()
                    )
                except LLMError as again:
                    self.llm_status = f"error: {again}"
        self.bus.publish("status", self.status())
        return self.llm_status

    async def _adopt_server_model(self) -> str:
        """When the configured tag is not on the Ollama server but one of the catalog's is,
        take that one - a stale name from an older build should not stop the first reply."""
        backend = self.backend
        if not isinstance(backend, OllamaBackend):
            return ""
        available = await backend.models()
        tag = known_on_server(self.config.llm.ollama_model, available)
        if not tag or tag == self.config.llm.ollama_model:
            return ""
        config = self.config.model_copy(deep=True)
        config.llm.ollama_model = tag
        await self.apply_config(config)
        return tag

    @property
    def llm_loading(self) -> bool:
        return self._warm_task is not None and not self._warm_task.done()

    def warm_llm(self) -> None:
        """Load the model now, in the background, so it is not the first reply that pays for it."""
        if self.config.llm.backend == "mock" or not self.config.llm.warm_on_start:
            return
        if self._warm_task is not None and not self._warm_task.done():
            self._warm_task.cancel()
        self._warm_task = asyncio.create_task(self._warm(), name="cs2bot-warm-llm")

    async def _warm(self) -> None:
        self.llm_status = "loading the model…"
        self.bus.publish("status", self.status())
        try:
            self.llm_status = await self.backend.warm()
        except LLMError as exc:
            self.llm_status = f"error: {exc}"
        except Exception as exc:  # a bad model file must not take the loop down
            self.llm_status = f"error: {type(exc).__name__}: {exc}"
        self.bus.publish("status", self.status())

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="cs2bot-loop")
        if self._reply_worker is None or self._reply_worker.done():
            self._reply_worker = asyncio.create_task(self._work_replies(), name="cs2bot-replies")
        self.warm_llm()

    async def stop(self) -> None:
        for task in (self._task, self._warm_task, self._reply_worker):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._task = self._warm_task = self._reply_worker = None
        self._inbox = asyncio.Queue()
        self._replying = False
        if self._tailer is not None:
            self._tailer.close()
            self._tailer = None
        if self._voice is not None:
            self._voice.stop()

    async def _run(self) -> None:
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # keep the loop alive across transient failures
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.bus.publish("error", {"message": self.last_error})
            await asyncio.sleep(max(0.05, self.config.game.poll_seconds))

    async def _tick(self) -> None:
        # Voice arrives on the speakers, not in the log, so it is pumped whether or not
        # console.log has been found.
        await self.pump_voice()
        found = chat_log_path(self.config.game.console_log_path)
        if found is not None:
            active, source = found, "cs2"
        else:
            active, source = fallback_log_path(), "fallback"
            active.parent.mkdir(parents=True, exist_ok=True)
            active.touch(exist_ok=True)
        if self._tailer is None or self._tailer.path != active:
            if self._tailer is not None:
                self._tailer.close()
            # A console.log that appears while we are on our own log is brand new: read all of it.
            self._tailer = LogTailer(active, from_start=self.log_source == "fallback" and source == "cs2")
        self.log_source = source
        for line in self._tailer.read_lines():
            message = parse_chat_line(line, self.own_name, self.config.game.name_aliases)
            self.lines_seen += 1
            self.recent_lines.append({"line": line, "chat": message is not None})
            if message is None:
                self._note_identity(line)
                continue
            await self._dispatch(message, heard_at=time.time())
        if source == "cs2" and not self.busy_replying:
            await self._maybe_ask_for_name()

    # ---- replying, one at a time --------------------------------------------------

    async def _dispatch(self, message: ChatMessage, heard_at: float = 0.0) -> None:
        """Hand a message to the reply worker, or answer it here when the worker is not running."""
        if self._reply_worker is None or self._reply_worker.done():
            await self._answer(message, heard_at, time.time(), superseded=False)
            return
        self._inbox.put_nowait((message, heard_at, time.time()))

    async def _work_replies(self) -> None:
        while True:
            message, heard_at, queued_at = await self._inbox.get()
            self._replying = True
            try:
                await self._answer(message, heard_at, queued_at, superseded=not self._inbox.empty())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one bad reply must not stop the rest
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.bus.publish("error", {"message": self.last_error})
            finally:
                self._replying = False

    async def _answer(
        self, message: ChatMessage, heard_at: float, queued_at: float, superseded: bool
    ) -> None:
        timing = ReplyTiming.begin(message, heard_at, queued_at)
        self._timing, self._skip_reason = timing, ""
        reply: BotReply | None = None
        try:
            reply = await self.handle_message(message, superseded=superseded)
        finally:
            self._timing = None
            if reply is not None:
                timing.finish(reply.text, "sent" if reply.delivered else f"not sent: {reply.reason}")
            else:
                timing.finish("", self._skip_reason or "no reply")
            if timing.attempted or timing.probe:
                # Kept straight away so the chat echo can still find it while the GPU check runs.
                self.timings.append(timing)
                if timing.model_calls and self.config.llm.backend == "ollama":
                    # Off the reply worker: the next message must not wait on Ollama's /api/ps.
                    task = asyncio.create_task(self._record_with_gpu_share(timing), name="cs2bot-timing")
                    self._timing_tasks.add(task)
                    task.add_done_callback(self._timing_tasks.discard)
                else:
                    self._record_timing(timing)

    async def _record_with_gpu_share(self, timing: ReplyTiming) -> None:
        timing.gpu_share = await self._gpu_share()
        self._record_timing(timing)

    async def _gpu_share(self) -> float | None:
        """How much of the chat model Ollama has on the card right now: below 1.0 it runs partly
        on the CPU, which is what makes a reply take ten seconds instead of one."""
        llm = self.config.llm
        if llm.backend != "ollama":
            return None
        try:
            models = await asyncio.wait_for(
                loaded_models(llm.ollama_url, llm.ollama_api_key, llm.ollama_verify_tls), 2.0
            )
        except asyncio.TimeoutError:
            return None
        for model in models:
            if model.name == llm.ollama_model and model.size_gb:
                return min(1.0, model.vram_gb / model.size_gb)
        return None

    def _record_timing(self, timing: ReplyTiming) -> None:
        self.bus.publish("timing", timing.to_dict())
        self.log_note(f"answered {timing.total:.1f} s after it was heard (slowest: {timing.slowest})")
        path = timing_log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as log:
                if not self._timing_log_started:
                    log.write(f"\n=== {self._timing_log_header()} ===\n")
                    self._timing_log_started = True
                log.write(timing.report() + "\n")
        except OSError:
            pass

    def _timing_log_header(self) -> str:
        llm = self.config.llm
        model = llm.ollama_model if llm.backend == "ollama" else llm.backend
        when = datetime.now().strftime("%Y-%m-%d %H:%M")
        version = RELEASE or __version__
        return (
            f"CS2 Chatbot {version} started {when}, model {model}, reply with {self.config.voice.reply_with}"
        )

    def _lap(self, stage: str) -> None:
        if self._timing is not None:
            self._timing.lap(stage)

    async def time_a_reply(self, text: str, voice: bool = False, timeout: float = 120.0) -> ReplyTiming:
        """Push a line through the real reply path - queue, model, delay, typing, speech - and
        wait for it to come out the other end."""
        heard_at = time.time()
        if voice:
            base = self.voice_message(text, "speed test", heard_at)
            if base is None:
                raise ValueError(f"needs at least {self.config.voice.min_words} words to count as speech")
        else:
            base = ChatMessage(raw="", sender="speed test", text=text, channel=ChatChannel.TEAM)
        message = base.model_copy(update={"raw": PROBE_MARK + text, "timestamp": heard_at})
        before = len(self.timings) and self.timings[-1]
        await self._dispatch(message, heard_at=heard_at)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            latest = self.timings[-1] if self.timings else None
            if latest is not None and latest is not before and latest.probe:
                break
            await asyncio.sleep(0.1)
        else:
            raise TimeoutError(f"no reply after {timeout:.0f} s")
        if latest.typed_at and self.log_source == "cs2":
            for _ in range(50):  # give CS2 a moment to print it
                if latest.seen_after is not None:
                    break
                await asyncio.sleep(0.1)
        return latest

    @property
    def busy_replying(self) -> bool:
        """A reply is being made, or chat is waiting for one."""
        return self._replying or not self._inbox.empty()

    # ---- voice comms ------------------------------------------------------------

    @property
    def speaker(self) -> Speaker:
        settings = self.config.voice
        if self._speaker is None:
            self._speaker = Speaker()
        self._speaker.device = settings.speak_device
        self._speaker.monitor = settings.speak_monitor
        self._speaker.monitor_device = settings.monitor_device
        self._speaker.resample = settings.resample_48k
        self._speaker.talk_key = settings.talk_key
        self._speaker.engine = settings.speak_engine
        self._speaker.voice = settings.speak_voice
        self._speaker.rate = settings.speak_rate
        return self._speaker

    def _reply_modes(self, message: ChatMessage) -> tuple[bool, bool]:
        """`(typed, spoken)` for a reply, per the Text replies / Speech replies switches.

        Speech only never types, not even in all chat. With both on, all-chat replies are only
        typed: the other team cannot hear team voice.
        """
        mode = self.config.voice.reply_with
        if mode == "voice":
            return False, True
        if mode == "all":
            return True, self._team_only(message)
        return True, False

    def log_note(self, text: str) -> None:
        """Append to the bot's own log while CS2's is not there, so the Log tab still shows what
        happened (never chat-shaped, so it is not answered)."""
        if self.log_source != "fallback":
            return
        try:
            with fallback_log_path().open("a", encoding="utf-8") as handle:
                handle.write(f"cs2bot {datetime.now().strftime('%H:%M:%S')} {text}\n")
        except OSError:
            pass

    def _speech_params(self, params: SamplingParams) -> SamplingParams:
        """Sampling for a spoken line: looser than typed chat (or it reads like prose), with a token
        budget that fits the spoken length rather than the typed one, so it is not cut mid-thought."""
        words = self.config.speech_max_words
        budget = words * 2 + 16 if words > 0 else 48
        return replace(
            params,
            temperature=max(params.temperature, 1.0),
            repeat_penalty=1.1,
            max_tokens=max(params.max_tokens, budget),
        )

    async def rewrite_for_speech(self, text: str) -> str:
        """The typed reply reworded as something said out loud; the typed text if the model fails."""
        if not self.config.speech_rewrite or not text:
            return text
        config = self.speech_config
        try:
            raw = await self.backend.generate(
                build_spoken_rewrite_turns(config, text),
                self._speech_params(replace(self._sampling_params(), enough=self._enough(config, True))),
            )
            self._note_model_call()
        except LLMError as exc:
            self.log_note(f"could not reword for speech: {exc}")
            return text
        spoken = humanize(
            raw,
            max_chars=0,
            name=self.own_name,
        )
        return spoken or text

    def _spoken_form(self, text: str) -> str:
        """What the voice actually says: cut to the spoken length limits."""
        text = first_sentences(text, self.config.speech_max_sentences) or text
        text = first_words(text, self.config.speech_max_words) or text
        return for_speech(strip_special_tokens(text))

    async def speak(self, text: str) -> tuple[bool, str]:
        text = self._spoken_form(text)
        spoken, detail = await self.speaker.say(text)
        self.log_note(f"said: {text}" if spoken else f"could not say: {detail}")
        self.bus.publish("spoken" if spoken else "error", {"text": text, "detail": detail})
        return spoken, detail

    async def deliver(self, text: str, message: ChatMessage, spoken_text: str = "") -> tuple[bool, str]:
        """Send a reply the way the settings say: typed, spoken, or both.

        `spoken_text` is what the voice says when it was written separately; blank means it says
        the typed line.
        """
        typed, spoken = self._reply_modes(message)
        delivered, detail = (False, "")
        if typed:
            delivered, detail = await self.sender.send(text, team_only=self._team_only(message))
            self._lap("typing")
            if delivered and self._timing is not None:
                self._timing.mark_typed(text)
            self.log_note(f"typed: {text}" if delivered else f"could not type: {detail}")
        if spoken:
            said, said_detail = await self.speak(spoken_text or text)
            self._lap("speaking")
            delivered = delivered or said
            detail = f"{detail}, {said_detail}".strip(", ") if typed else said_detail
        return delivered, detail

    @property
    def voice(self) -> VoiceListener:
        if self._voice is None:
            settings = self.config.voice
            self._voice = VoiceListener(
                device=settings.device,
                capture=settings.capture,
                process=settings.capture_process,
                model_name=settings.model,
                segmenter=Segmenter(SAMPLE_RATE, floor=settings.noise_floor),
                gate=self.speaker.was_talking,
            )
        return self._voice

    @property
    def listens_to_voice(self) -> bool:
        return self.config.voice.enabled

    async def pump_voice(self) -> None:
        """Start or stop listening as the settings say, and answer anything heard."""
        if not (self.config.enabled and self.listens_to_voice):
            if self._voice is not None:
                self._voice.stop()
            return
        self.voice.start()
        if self.voice.error:
            now = time.time()
            if self.voice.error != self._voice_error_logged:
                retry = f"retrying in {VOICE_RETRY_SECONDS:.0f} s"
                self.log_note(f"stopped listening: {self.voice.error} ({retry})")
                self._voice_error_logged = self.voice.error
                self._voice_retry_at = now + VOICE_RETRY_SECONDS
            elif now >= self._voice_retry_at:
                self._voice_retry_at = now + VOICE_RETRY_SECONDS
                self.voice.restart()
                if not self.voice.error:
                    self.log_note("listening again")
                    self._voice_error_logged = ""
        elif self._voice_error_logged:
            self.log_note("listening again")
            self._voice_error_logged = ""
        ignored = self.voice.own_voice_ignored
        if ignored != self._own_voice_logged:
            self.log_note(f"ignored my own voice ({ignored - self._own_voice_logged}x)")
            self._own_voice_logged = ignored
        for utterance in self.voice.drain():
            if self.speaker.heard_itself(utterance.text, utterance.heard_at, utterance.seconds):
                self.log_note(f"ignored my own voice: {utterance.text}")
                self.bus.publish("skipped", {"sender": "voice", "reason": "that was the bot's own voice"})
                continue
            age = time.time() - utterance.heard_at
            stale = self.config.voice.stale_seconds
            if stale > 0 and age > stale:
                self.log_note(f"skipped (heard {age:.0f} s ago, too late to answer): {utterance.text}")
                self.bus.publish("skipped", {"sender": "voice", "reason": f"transcribed {age:.0f} s late"})
                continue
            message = self.voice_message(utterance.text, utterance.source, utterance.heard_at)
            if message is not None:
                await self._dispatch(message, heard_at=utterance.heard_at)

    async def handle_voice(self, text: str, source: str = "") -> BotReply | None:
        """Treat a transcript as if it had been typed in team chat."""
        message = self.voice_message(text, source)
        return None if message is None else await self.handle_message(message)

    def voice_message(self, text: str, source: str = "", heard_at: float = 0.0) -> ChatMessage | None:
        """A transcript as a team-chat message; None when it is too short to answer."""
        text = " ".join(text.split())
        where = source.removeprefix("hearing ").strip()
        self.log_note(f"heard [{where}]: {text}" if where else f"heard: {text}")
        if len(text.split()) < self.config.voice.min_words:
            return None
        return ChatMessage(
            raw=text,
            sender=VOICE_SPEAKER,
            text=text,
            channel=ChatChannel.TEAM,
            source=MessageSource.VOICE,
            timestamp=heard_at or time.time(),
        )

    def voice_status(self) -> dict[str, Any]:
        """What the Speech tab shows: whether it can listen here, and what it last heard."""
        settings = self.config.voice
        missing = loopback_missing() or whisper_missing()
        status: dict[str, Any] = {
            "enabled": settings.enabled,
            "supported": not missing,
            "unsupported_reason": missing,
            "running": False,
            "bot_running": self._task is not None and not self._task.done(),
            "device": settings.device,
            "model": settings.model,
            "model_ready": model_is_cached(settings.model),
            "downloading": False,
            "heard": 0,
            "last_text": "",
            "last_heard_at": 0.0,
            "error": "",
        }
        if self._voice is not None:
            status.update(self._voice.status())
            status["enabled"] = settings.enabled
        status.update(self.speaker.status())
        return status

    def _cooldown_for(self, message: ChatMessage) -> tuple[float, float]:
        """`(seconds, last spoke at)` for whichever pacing clock this message answers to."""
        if message.is_voice:
            return self.config.voice.cooldown_seconds, self.last_voice_reply_at
        return self.config.behavior.cooldown_seconds, self.last_reply_at

    # ---- message handling -------------------------------------------------------

    def _skip(self, message: ChatMessage, reason: str) -> None:
        self._skip_reason = reason
        self.bus.publish("skipped", {"message": message.model_dump(mode="json"), "reason": reason})

    async def handle_message(self, message: ChatMessage, superseded: bool = False) -> BotReply | None:
        """Record a chat line and answer it if the settings say to.

        `superseded`: newer chat arrived while this one waited, so it is only answered when it
        was meant for the bot.
        """
        message = self.annotate(self.flag_own_echo(message))
        self.history.append(message)
        del self.history[:-50]
        self.bus.publish("chat", message.model_dump(mode="json"))

        if not self.config.enabled:
            self._skip_reason = "the bot is switched off"
            return None
        probe = message.raw.startswith(PROBE_MARK)
        allowed, reason = (True, "ok") if probe else should_reply(self.config, message)
        if not allowed:
            self._skip(message, reason)
            return None

        # Being spoken to directly gets an answer regardless of pacing.
        urgent = (
            probe
            or (message.addressed_to_me and self.config.behavior.always_reply_when_addressed)
            or (message.is_voice and is_question(message.text))
        )
        age = time.time() - message.timestamp
        limit = self.config.behavior.max_reply_age
        too_old = limit > 0 and age > limit
        if (superseded and not urgent) or (too_old and not probe):
            self._skip(message, f"{age:.0f} s old, too late to answer" if too_old else "newer chat came in")
            return None

        now = time.monotonic()
        cooldown, last = self._cooldown_for(message)
        if not urgent and now - last < cooldown:
            self._skip(message, "cooling down")
            return None
        if not urgent and self._random.random() > self.config.behavior.reply_probability:
            self._skip(message, "reply probability roll failed")
            return None
        if self.llm_loading:
            self._skip(message, "model still loading")
            return None

        if message.is_voice:
            self.last_voice_reply_at = now
        else:
            self.last_reply_at = now
        started = time.perf_counter()
        typed, spoken = self._reply_modes(message)
        spoken_text = ""
        if self._timing is not None:
            self._timing.attempted = True
            self._timing.restart_lap()
        try:
            text = await self.generate_reply(message, spoken=spoken and not typed)
            self._lap("model")
            if typed and spoken and text:
                if self.speech_differs:
                    spoken_text = await self.generate_reply(message, spoken=True)
                else:
                    spoken_text = await self.rewrite_for_speech(text)
                self._lap("speech wording")
        except LLMError as exc:
            self._lap("model")
            self._skip_reason = f"model failed: {exc}"
            self.last_error = str(exc)
            self.bus.publish("error", {"message": str(exc)})
            return None

        if not text:
            why = "kept repeating itself" if self.last_generation_repeated else "model returned nothing"
            self._skip(message, why)
            return None

        self._remember_reply(text)
        if typed:
            # Remember it *before* it is sent: the log echo can arrive the instant CS2 prints it.
            self.echo.remember(text)
        await self._pause_before_sending(text, elapsed=time.perf_counter() - started)
        self._lap("reply delay")

        delivered, detail = await self.deliver(text, message, spoken_text)
        reply = BotReply(
            in_reply_to=message,
            text=text,
            delivered=delivered,
            reason=detail,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        self.last_spoke_at = time.time()
        self.history.append(
            message.model_copy(update={"sender": self.own_name or "me", "text": text, "is_self": True})
        )
        self.bus.publish("reply", reply.model_dump(mode="json"))
        return reply

    def _team_only(self, message: ChatMessage) -> bool:
        """Where an answer goes. Voice is always team chat, no matter how the bot is configured."""
        return message.is_voice or message.channel is ChatChannel.TEAM

    async def generate_reply(self, message: ChatMessage, spoken: bool = False) -> str:
        """Generate a reply in one model call, plus a second only when it echoes a recent line.

        `spoken` writes it for the voice, in the speech personality when that is separate. Blank
        when the second try echoes as well: saying nothing beats saying it again.
        """
        config = self.speech_config if spoken else self.config
        turns = build_turns(config, message, self.history[:-1], self.own_name, self.recent_replies)
        params = replace(self._sampling_params(), enough=self._enough(config, spoken))
        if spoken:
            params = self._speech_params(params)
        self.last_generation_repeated = False
        attempts = 2 if config.behavior.avoid_repeats else 1
        for attempt in range(attempts):
            if attempt:
                # Nudge it out of the groove it just fell into.
                params = replace(params, temperature=min(1.6, params.temperature + 0.3))
            raw = await self.backend.generate(turns, params)
            self._note_model_call()
            text = humanize(raw, max_chars=config.persona.max_reply_chars, name=self.own_name)
            echoed = self._echoes(text, spoken) if attempts > 1 else None
            if echoed is None:
                return text
            self.bus.publish(
                "repeat",
                {"text": text, "echoed": echoed, "attempt": attempt + 1, "attempts": attempts},
            )
        self.last_generation_repeated = True
        return ""

    def _enough(self, config: AppConfig, spoken: bool) -> Callable[[str], bool] | None:
        """When the model has written all of the reply that will be used, so it can stop: the
        rest would only be cut off, and on a busy GPU every word costs a third of a second."""
        if spoken:
            sentences, words = self.config.speech_max_sentences, self.config.speech_max_words
            if sentences <= 0 and words <= 0:
                return None

            def spoken_enough(text: str) -> bool:
                text = humanize(text, max_chars=0, name=self.own_name)
                if sentences > 0 and len(sentences_of(text)) > sentences:
                    return True
                return words > 0 and len(text.split()) > words + 5

            return spoken_enough
        limit = config.persona.max_reply_chars
        if limit <= 0:
            return None
        # Measured as humanize will leave it: a stage direction or name prefix is stripped.
        return lambda text: len(humanize(text, max_chars=0, name=self.own_name)) > limit

    def _echoes(self, text: str, spoken: bool) -> str | None:
        """The recent reply `text` repeats; spoken lines are compared as cut for the voice."""
        if not spoken:
            return is_repetitive(text, self.recent_replies, REPEAT_SIMILARITY)
        said = {self._spoken_form(line): line for line in self.recent_replies}
        echoed = is_repetitive(self._spoken_form(text), said, REPEAT_SIMILARITY)
        return None if echoed is None else said[echoed]

    def _note_model_call(self) -> None:
        stats = getattr(self.backend, "last_stats", None)
        if self._timing is not None and stats:
            self._timing.model_calls.append(dict(stats))

    def reply_delay_for(self, text: str) -> float:
        """How long the bot should sit on a reply before it appears in chat."""
        behavior = self.config.behavior
        if behavior.humanized_typing:
            # Read the message, think, then type it out at the configured speed.
            return THINK_SECONDS + behavior.typing_delay_per_char * len(text)
        return max(0.0, behavior.reply_delay)

    async def _pause_before_sending(self, text: str, elapsed: float) -> None:
        remaining = self.reply_delay_for(text) - elapsed
        if remaining > 0:
            await asyncio.sleep(remaining)

    def _remember_reply(self, text: str) -> None:
        self.recent_replies.append(text)
        keep = max(0, self.config.behavior.repeat_memory)
        del self.recent_replies[: max(0, len(self.recent_replies) - keep)]

    def _sampling_params(self) -> SamplingParams:
        generation = self.config.generation
        return SamplingParams(
            temperature=generation.temperature,
            top_p=generation.top_p,
            top_k=generation.top_k,
            repeat_penalty=generation.repeat_penalty,
            max_tokens=generation.max_tokens,
        )

    # ---- models -----------------------------------------------------------------

    def pull_model(self, tag: str) -> str:
        """Start downloading `tag` on the Ollama server the config points at; progress lands in
        `pull_status` (and the status feed) so the panel can show it."""
        backend = self.backend
        if not isinstance(backend, OllamaBackend):
            self.pull_status = "error: models are only installed through Ollama"
            return self.pull_status
        if self._pull_task is not None and not self._pull_task.done():
            return self.pull_status
        self.pull_status = f"{tag}: starting…"
        self._pull_task = asyncio.create_task(self._pull(backend, tag), name="cs2bot-pull")
        return self.pull_status

    async def _pull(self, backend: OllamaBackend, tag: str) -> None:
        try:
            async for progress in backend.pull(tag):
                self.pull_status = f"{tag}: {progress}"
                self.bus.publish("status", self.status())
            self.pull_status = f"{tag}: installed"
        except LLMError as exc:
            self.pull_status = f"error: {exc}"
        self.bus.publish("status", self.status())

    # ---- introspection ----------------------------------------------------------

    @property
    def log_attached(self) -> bool:
        return self._tailer is not None and self._tailer.is_open

    @property
    def listener(self) -> VoiceListener | None:
        return self._voice

    @property
    def log_reading(self) -> str:
        return str(self._tailer.path) if self._tailer is not None else ""

    def log_reason(self) -> str:
        """Why console.log is not being read, in the words the pill shows."""
        path = self.config.game.console_log_path
        if not path:
            return "no console.log path set - CS2 install not found, set it on the Advanced tab"
        if chat_log_path(path) is None:
            return (
                "CS2 has not written console.log yet - add -condebug to its launch options "
                "(or +con_logfile cs2bot_chat.log if -condebug crashes the game)"
            )
        if not self.log_attached:
            return "press Start bot"
        return ""

    def log_file_state(self) -> dict[str, Any]:
        """Whether the console log is there and growing - the first thing to check when the
        panel stays empty."""
        path = chat_log_path(self.config.game.console_log_path)
        if path is None:
            return {"log_exists": False, "log_size": 0, "log_modified": ""}
        try:
            stat = path.stat()
        except OSError:
            return {"log_exists": False, "log_size": 0, "log_modified": ""}
        modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        return {
            "log_exists": True,
            "log_size": stat.st_size,
            "log_modified": modified.isoformat(timespec="seconds"),
        }

    def status(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "release": RELEASE,
            "enabled": self.config.enabled,
            "running": self._task is not None and not self._task.done(),
            "llm_backend": self.config.llm.backend,
            "llm_status": self.llm_status,
            "pull_status": self.pull_status,
            "llm_loading": self.llm_loading,
            "sender": self.sender.describe(),
            "log_path": self.config.game.console_log_path,
            "log_attached": self.log_attached,
            "log_source": self.log_source,
            "log_reason": self.log_reason(),
            "log_reading": self.log_reading,
            "lines_seen": self.lines_seen,
            **self.log_file_state(),
            "own_name": self.own_name,
            "name_source": self.name_source,
            "name_probe": self.last_name_probe,
            "voice": self.voice_status(),
            "last_error": self.last_error,
        }
