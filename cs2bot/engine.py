"""The bot itself: tail the log, decide, generate, deliver."""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from . import RELEASE, __version__, commands, playbook
from .cheatcheck import CheatChecker, report_lines
from .config import AppConfig, chat_log_path, fallback_log_path, load_config, save_config
from .echo import EchoGuard
from .events import EventBus
from .gamestate import GameStateStore
from .humanize import first_sentences, first_words, for_speech, humanize, sampling_for
from .identity import addressed_to, detect_name_from_line
from .liveness import DeathBoard
from .llm import LLMBackend, LLMError, OllamaBackend, SamplingParams, build_backend
from .llm.base import strip_special_tokens
from .llm.catalog import known_on_server
from .logtail import LogTailer
from .models import BotReply, ChatChannel, ChatMessage, LifeState, MessageSource, Team
from .novelty import is_repetitive
from .output import ChatSender, build_sender
from .parser import parse_chat_line
from .persona import (
    build_initiative_turns,
    build_spoken_rewrite_turns,
    build_strategy_turns,
    build_turns,
    find_persona,
    persona_choices,
    persona_from_order,
)
from .roster import Roster
from .rules import is_question, should_reply
from .snitch import announcement, is_request, where
from .voice import VoiceListener, model_is_cached, whisper_missing
from .voice.audio import SAMPLE_RATE, loopback_missing
from .voice.segment import Segmenter
from .voice.speak import Speaker

POLL_INTERVAL = 0.25
VOICE_RETRY_SECONDS = 30.0  # a listener that died (sound card gone, Whisper crash) is retried this often
# Reading the message and deciding what to say, before any typing time.
THINK_SECONDS = 0.8
# How long after the bot speaks a bare "you" still counts as a reply to it.
REPLY_WINDOW_SECONDS = 25.0
# Raw console lines kept for the panel's log view, so "it sees nothing" can be told apart from
# "it sees the lines and does not recognise them as chat".
RAW_LINE_MEMORY = 200
# A name seen this soon after asking the game for it came from the answer, not from play.
PROBE_ANSWER_SECONDS = 5.0
# What the self-test makes CS2 print, and how long it waits for that to reach the console log.
SELF_TEST_TOKEN = "cs2bot_keypress_ok"
SELF_TEST_SECONDS = 4.0
# How many calls back the bot remembers, so "strat?" twice in a row does not get the same answer.
STRATEGY_MEMORY = 4
# Who a transcript is attributed to. Voices cannot be told apart in the speaker mix, so the bot
# is honest about that instead of guessing a teammate's name.
VOICE_SPEAKER = "voice"


def _wrap(text: str, limit: int) -> list[str]:
    """A plain answer cut into chat-sized lines on word boundaries."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if len(candidate) > limit and current:
            lines.append(current)
            current = word[:limit]
        else:
            current = candidate[:limit]
    if current:
        lines.append(current)
    return lines


class Engine:
    def __init__(self, config: AppConfig | None = None, seed: int | None = None) -> None:
        self.config = config or load_config()
        self.bus = EventBus()
        self.game_state = GameStateStore()
        self.deaths = DeathBoard()
        self.roster = Roster()
        self.echo = EchoGuard()
        self.history: list[ChatMessage] = []
        # Monotonic clocks start at boot, so a plain 0.0 would read as "just replied" on a
        # freshly started machine and hold the first reply back for a whole cooldown.
        self.last_reply_at = float("-inf")
        self.last_spoke_at = 0.0
        self.last_announce_at = time.monotonic()
        self._last_seen_state = LifeState.UNKNOWN
        self.detected_name: str = ""
        self._detected_from: str = "console log"
        self.last_name_probe: str = ""
        self._probed_at = float("-inf")
        self.recent_replies: list[str] = []
        self.recent_strats: list[str] = []
        # Every chat line a strat went out as, so they can be taken back out of what the model
        # sees once strats are switched off - otherwise it copies its own calls and keeps going.
        self._strat_lines: set[str] = set()
        self._quiet_until = float("-inf")
        self._round_started_at = float("-inf")
        self._last_initiative_at = float("-inf")
        self._initiative_round: tuple[str, int] | None = None
        self._initiative_match: str = ""
        self._was_dead = False
        self._last_activity_at = time.monotonic()
        self._round_marker: tuple[str, int] = ("", 0)
        self._called_for: tuple[str, int] | None = None
        self.recent_lines: deque[dict[str, Any]] = deque(maxlen=RAW_LINE_MEMORY)
        self.cheats = CheatChecker()
        self._cheat_probe_at = float("-inf")
        self._cheat_task: asyncio.Task[None] | None = None
        # Replies are made one at a time, off the log loop: whatever queues up behind a slow one
        # is thinned out instead of being answered a minute late, one line after another.
        self._inbox: asyncio.Queue[tuple[ChatMessage, float]] = asyncio.Queue()
        self._reply_worker: asyncio.Task[None] | None = None
        self._replying = False
        self.lines_seen = 0
        self.last_generation_repeated = False
        self.last_error: str = ""
        self.llm_status: str = "not checked"
        self._backend: LLMBackend | None = None
        self._speech_backend: LLMBackend | None = None
        self._sender: ChatSender | None = None
        self._tailer: LogTailer | None = None
        self.log_source = ""  # "cs2" once console.log is being read, "fallback" for the bot's own log
        self._voice: VoiceListener | None = None
        self._own_voice_logged = 0
        self._voice_error_logged = ""
        self._voice_retry_at = 0.0
        self._speaker: Speaker | None = None
        self.last_voice_reply_at = float("-inf")
        self._task: asyncio.Task[None] | None = None
        self._warm_task: asyncio.Task[None] | None = None
        self._pull_task: asyncio.Task[None] | None = None
        self.pull_status = ""
        # Every roll the bot makes - reply probability, typos - comes from here, so passing a
        # seed makes a run reproducible.
        self._random = random.Random(seed)

    # ---- identity ---------------------------------------------------------------

    @property
    def own_name(self) -> str:
        """The user's in-game name: panel setting first, then GSI, then the console log."""
        configured = self.config.game.own_name.strip()
        if configured:
            return configured
        if not self.config.game.auto_detect_name:
            return ""
        return self.game_state.player.name or self.detected_name

    @property
    def name_source(self) -> str:
        if self.config.game.own_name.strip():
            return "set in panel"
        if not self.config.game.auto_detect_name:
            return "auto-detect off"
        if self.game_state.player.name:
            return "game state integration"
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
        """Make CS2 print its `name` cvar, which the log reader then picks the name out of.

        This is what keeps the bot right when the user switches account or renames: the game is
        the only thing that always knows, and GSI is often not installed.
        """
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
        been resolved, which is the usual case in team chat before GSI connects.
        """
        if message.is_self or not self.echo.is_echo(message.text):
            return message
        if not self.own_name and self.config.game.auto_detect_name:
            self._learn_name(message.sender, "your own reply in chat")
        return message.model_copy(update={"is_self": True, "addressed_to_me": False, "mention_reason": ""})

    def annotate(self, message: ChatMessage) -> ChatMessage:
        """Mark whether the sender is the user, and whether they are talking to the user."""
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
    def speech_backend(self) -> LLMBackend:
        """The model behind spoken lines: a second Ollama tag if one is set, else the chat model."""
        llm = self.config.llm
        if (
            llm.backend != "ollama"
            or not llm.speech_ollama_model
            or llm.speech_ollama_model == llm.ollama_model
        ):
            return self.backend
        if self._speech_backend is None:
            self._speech_backend = build_backend(
                llm, ollama_model=llm.speech_ollama_model, seed=self._random.randrange(2**32)
            )
        return self._speech_backend

    @property
    def speech_config(self) -> AppConfig:
        """The settings spoken lines are generated with: the speech persona swapped in if it is separate."""
        config = self.config
        persona = config.persona if config.speech_same_persona else config.speech_persona
        persona = persona.model_copy(update={"max_reply_chars": config.speech_max_reply_chars})
        return config.model_copy(update={"persona": persona})

    @property
    def speech_differs(self) -> bool:
        return not self.config.speech_same_persona or self.speech_backend is not self.backend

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
            if self._speech_backend is not None:
                await self._speech_backend.aclose()
            self._backend = None
            self._speech_backend = None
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
            or config.teammates != old.teammates
        ):
            self.forget_own_replies()
        if old.strategy.enabled and not config.strategy.enabled:
            self.forget_strats()
        if config.voice != old.voice:
            # A new device, model or gate means a new listener - and this is also how a failed
            # one is cleared, since saving the Voice tab is the user saying "try again".
            if self._voice is not None:
                self._voice.stop()
            self._voice = None
        if persist:
            save_config(config)
        self.bus.publish("config", config.model_dump(mode="json"))

    def forget_strats(self) -> None:
        """Take the strats already called out of the history and the repeat memory."""
        self.history = [message for message in self.history if not self._is_strat_line(message)]
        self.recent_replies = [text for text in self.recent_replies if text.strip() not in self._strat_lines]

    def _is_strat_line(self, message: ChatMessage) -> bool:
        return message.is_self and message.text.strip() in self._strat_lines

    def _model_history(self) -> list[ChatMessage]:
        """The history the model is shown: without the bot's own strat calls while strats are off."""
        if self.config.strategy.enabled:
            return self.history
        return [message for message in self.history if not self._is_strat_line(message)]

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
        """Load the model now, in the background, so it is not the first reply that pays for it.

        Loading several gigabytes onto the card while CS2 is drawing frames is what froze
        people's machines - doing it while they are still in the menu is just a slow start.
        """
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
            if self.speech_backend is not self.backend and self.config.llm.speech_enabled:
                self.llm_status += f"; speech: {await self.speech_backend.warm()}"
        except LLMError as exc:
            self.llm_status = f"error: {exc}"
        except Exception as exc:  # a bad model file must not take the loop down
            self.llm_status = f"error: {type(exc).__name__}: {exc}"
        self.bus.publish("status", self.status())

    # ---- lifecycle --------------------------------------------------------------

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="cs2bot-loop")
        if self._reply_worker is None or self._reply_worker.done():
            self._reply_worker = asyncio.create_task(self._work_replies(), name="cs2bot-replies")
        self.warm_llm()

    async def stop(self) -> None:
        for task in (self._task, self._warm_task, self._cheat_task, self._reply_worker):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._task = self._warm_task = self._cheat_task = self._reply_worker = None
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
                self.cheats.roster.observe_line(line)
                continue
            await self._dispatch(message)
        if source != "cs2" or self.busy_replying:
            # Unprompted lines wait while a reply is being made: the model does one thing at a time.
            return
        await self._maybe_ask_for_name()
        await self.maybe_call_strategy()
        await self.maybe_announce()
        await self.maybe_initiate()
        await self.maybe_check_cheaters()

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
        """`(typed, spoken)` once each model's own switches are applied: the model must be on and
        must be set to answer where this message came from (typed chat or voice comms)."""
        typed, spoken = self._wanted_modes(message)
        chat_on, speech_on = self._models_answering(message.is_voice)
        return typed and chat_on, spoken and speech_on

    def _models_answering(self, voice: bool) -> tuple[bool, bool]:
        """`(chat model, speech model)` - which of the two react to a voice (or typed) message."""
        llm = self.config.llm
        chat = llm.chat_enabled and (llm.chat_answers_voice if voice else llm.chat_answers_text)
        speech = llm.speech_enabled and (llm.speech_answers_voice if voice else llm.speech_answers_text)
        return chat, speech

    def _wanted_modes(self, message: ChatMessage) -> tuple[bool, bool]:
        """`(typed, spoken)` for a reply, per the Voice tab's reply-with setting.

        All-chat replies are always typed: the other team cannot hear team voice.
        """
        if not self._team_only(message):
            return True, False
        mode = self.config.voice.reply_with
        if mode == "voice":
            return False, True
        if mode == "all":
            return True, True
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
        budget = words * 2 + 16 if words > 0 else 96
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
            raw = await self.speech_backend.generate(
                build_spoken_rewrite_turns(config, text), self._speech_params(self._sampling_params())
            )
        except LLMError as exc:
            self.log_note(f"could not reword for speech: {exc}")
            return text
        spoken = humanize(
            raw,
            literacy=config.behavior.literacy,
            max_chars=0,
            seed=self._random.randrange(2**32),
            name=self.own_name,
            spoken=True,
        )
        return spoken or text

    async def speak(self, text: str) -> tuple[bool, str]:
        text = first_sentences(text, self.config.speech_max_sentences) or text
        text = first_words(text, self.config.speech_max_words) or text
        text = for_speech(strip_special_tokens(text))
        spoken, detail = await self.speaker.say(text)
        self.log_note(f"said: {text}" if spoken else f"could not say: {detail}")
        self.bus.publish("spoken" if spoken else "error", {"text": text, "detail": detail})
        return spoken, detail

    async def deliver(self, text: str, message: ChatMessage, spoken_text: str = "") -> tuple[bool, str]:
        """Send a reply the way the settings say: typed, spoken, or both.

        `spoken_text` is what the voice says when it was written separately (speech persona or
        speech model); blank means it says the typed line.
        """
        typed, spoken = self._reply_modes(message)
        delivered, detail = (False, "")
        if typed:
            delivered, detail = await self.sender.send(text, team_only=self._team_only(message))
            self.log_note(f"typed: {text}" if delivered else f"could not type: {detail}")
        if spoken:
            said, said_detail = await self.speak(spoken_text or text)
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

    async def _dispatch(self, message: ChatMessage, heard_at: float = 0.0) -> None:
        """Hand a message to the reply worker, or answer it here when the worker is not running."""
        if self._reply_worker is None or self._reply_worker.done():
            await self._answer(message, heard_at, superseded=False)
            return
        self._inbox.put_nowait((message, heard_at))

    async def _work_replies(self) -> None:
        while True:
            message, heard_at = await self._inbox.get()
            self._replying = True
            try:
                await self._answer(message, heard_at, superseded=not self._inbox.empty())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one bad reply must not stop the rest
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.bus.publish("error", {"message": self.last_error})
            finally:
                self._replying = False

    async def _answer(self, message: ChatMessage, heard_at: float, superseded: bool) -> None:
        started = time.perf_counter()
        reply = await self.handle_message(message, superseded=superseded)
        if reply is not None and heard_at:
            self.log_note(
                f"answered {time.time() - heard_at:.0f} s after they spoke "
                f"(replying {time.perf_counter() - started:.0f} s)"
            )

    @property
    def busy_replying(self) -> bool:
        """A reply is being made, or chat is waiting for one."""
        return self._replying or not self._inbox.empty()

    @property
    def listens_to_voice(self) -> bool:
        """Voice comms are heard when *Listen to voice comms* is on and at least one model is set
        to answer them."""
        return self.config.voice.enabled and self.answers_voice

    @property
    def answers_text(self) -> bool:
        """Some model is switched on and set to answer typed chat."""
        return any(self._models_answering(voice=False))

    @property
    def answers_voice(self) -> bool:
        """Some model is switched on and set to answer voice comms."""
        return any(self._models_answering(voice=True))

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

    async def handle_voice(self, text: str, source: str = "") -> BotReply | None:
        """Treat a transcript as if it had been typed in team chat.

        Everything downstream - persona, strats, orders, novelty - is the same machinery the
        typed path uses; only the routing is fixed, because voice comms are team-only and an
        answer in all chat would be talking to the wrong five people.
        """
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
            sender_team=self.game_state.player.team,
            timestamp=heard_at or time.time(),
        )

    def voice_status(self) -> dict[str, Any]:
        """What the Voice tab shows: whether it can listen here, and what it last heard."""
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

    async def handle_message(self, message: ChatMessage, superseded: bool = False) -> BotReply | None:
        """Record a chat line and answer it if the settings say to.

        `superseded`: newer chat arrived while this one waited, so it is only answered when it
        was meant for the bot.
        """
        self._last_activity_at = time.monotonic()
        message = self.annotate(self.flag_own_echo(self.track_state(message)))
        self.history.append(message)
        del self.history[:-50]
        self.bus.publish("chat", message.model_dump(mode="json"))

        if not self.config.enabled:
            return None
        if not (self.answers_voice if message.is_voice else self.answers_text):
            where = "voice comms" if message.is_voice else "typed chat"
            reason = f"no model is set to answer {where} (Models on the Persona tab)"
            self.bus.publish("skipped", {"message": message.model_dump(mode="json"), "reason": reason})
            return None

        taken, called = await self._handle_command(message)
        if taken:
            return called
        if self.quiet:
            self.bus.publish(
                "skipped",
                {"message": message.model_dump(mode="json"), "reason": "told to be quiet"},
            )
            return None

        local_state = self.game_state.local_state(self.config.dead_alive.assume_alive_without_gsi)
        allowed, reason = should_reply(self.config, message, local_state, self.game_state.player)
        if not allowed:
            self.bus.publish("skipped", {"message": message.model_dump(mode="json"), "reason": reason})
            return None

        # Being spoken to directly - or asked where you are - gets an answer regardless of pacing.
        asked_where = (
            self.config.snitch.enabled
            and self.config.snitch.answer_when_asked
            and is_request(message.text, self.config.snitch.request_phrases)
        )
        urgent = (
            asked_where
            or (message.addressed_to_me and self.config.behavior.always_reply_when_addressed)
            or (message.is_voice and is_question(message.text))
        )

        age = time.time() - message.timestamp
        limit = self.config.behavior.max_reply_age
        too_old = limit > 0 and age > limit
        if (superseded and not urgent) or too_old:
            reason = f"{age:.0f} s old, too late to answer" if too_old else "newer chat came in"
            self.bus.publish("skipped", {"message": message.model_dump(mode="json"), "reason": reason})
            return None

        now = time.monotonic()
        cooldown, last = self._cooldown_for(message)
        if not urgent and now - last < cooldown:
            self.bus.publish(
                "skipped",
                {"message": message.model_dump(mode="json"), "reason": "cooling down"},
            )
            return None
        if not urgent and self._random.random() > self.config.behavior.reply_probability:
            self.bus.publish(
                "skipped",
                {"message": message.model_dump(mode="json"), "reason": "reply probability roll failed"},
            )
            return None

        if self.llm_loading:
            self.bus.publish(
                "skipped",
                {"message": message.model_dump(mode="json"), "reason": "model still loading"},
            )
            return None

        if message.is_voice:
            self.last_voice_reply_at = now
        else:
            self.last_reply_at = now
        started = time.perf_counter()
        typed, spoken = self._reply_modes(message)
        spoken_text = ""
        try:
            text = await self.generate_reply(message, local_state, spoken=spoken and not typed)
            if typed and spoken:
                if self.speech_differs:
                    spoken_text = await self.generate_reply(message, local_state, spoken=True)
                else:
                    spoken_text = await self.rewrite_for_speech(text)
        except LLMError as exc:
            self.last_error = str(exc)
            self.bus.publish("error", {"message": str(exc)})
            return None

        if not text:
            reason = "kept repeating itself" if self.last_generation_repeated else "model returned nothing"
            self.bus.publish("skipped", {"message": message.model_dump(mode="json"), "reason": reason})
            return None

        self._remember_reply(text)
        # Remember it *before* it is sent: the log echo can arrive the instant CS2 prints it.
        self.echo.remember(text)
        await self._pause_before_sending(text, elapsed=time.perf_counter() - started)

        delivered, detail = await self.deliver(text, message, spoken_text)
        reply = BotReply(
            in_reply_to=message,
            text=text,
            delivered=delivered,
            reason=detail,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        self.last_spoke_at = time.time()
        own_message = message.model_copy(
            update={
                "sender": self.own_name or "me",
                "text": text,
                "is_self": True,
                "sender_state": local_state,
            }
        )
        self.history.append(own_message)
        self.bus.publish("reply", reply.model_dump(mode="json"))
        return reply

    def _team_only(self, message: ChatMessage) -> bool:
        """Where an answer goes. Voice is always team chat, no matter how the bot is configured."""
        return message.is_voice or message.channel is ChatChannel.TEAM

    # ---- strategies and orders ----------------------------------------------------

    @property
    def quiet(self) -> bool:
        """Whether somebody told the bot to shut up and the timer has not run out."""
        return time.monotonic() < self._quiet_until

    @property
    def in_round_start(self) -> bool:
        """Whether a call is still worth making - freezetime, or just after it.

        Without GSI there is no round phase at all, in which case every moment counts as the
        start of a round rather than none of them.
        """
        player = self.game_state.player
        if player.is_stale or not player.round_phase:
            return True
        if player.round_phase == "freezetime":
            return True
        return time.monotonic() - self._round_started_at <= self.config.strategy.round_start_seconds

    def _track_round(self) -> None:
        marker = (self.game_state.player.round_phase, self.game_state.player.round_number)
        if marker == self._round_marker:
            return
        if marker[0] == "freezetime" or marker[1] != self._round_marker[1]:
            self._round_started_at = time.monotonic()
        self._round_marker = marker

    async def _handle_command(self, message: ChatMessage) -> tuple[bool, BotReply | None]:
        """Take an order out of chat. Returns whether the line was an order at all."""
        cheat = self.config.cheat_check
        if (
            cheat.enabled
            and cheat.obey_command
            and not message.is_voice
            and message.sender not in self.config.behavior.ignore_players
            and commands.asks_for_cheaters(message.text, cheat.command_words)
        ):
            # Off the tick loop: the answer to `status_json` has to be read while this waits.
            if self._cheat_task is None or self._cheat_task.done():
                self._cheat_task = asyncio.create_task(self._answer_cheat_command(), name="cs2bot-cheaters")
            self.bus.publish("command", {"kind": "cheaters", "by": message.sender})
            return True, None
        settings = self.config.strategy
        if message.is_self or not settings.enabled:
            return False, None
        if message.sender in self.config.behavior.ignore_players:
            return False, None
        if message.is_voice and not self.config.voice.obey_commands:
            return False, None
        command = commands.parse(message.text, settings)
        if command is None:
            return False, None
        # `listen_channel` picks a chat box to take orders from; a spoken order came from
        # neither, and everyone on voice is a teammate by definition.
        if not message.is_voice and not commands.listens_to(settings, message.channel):
            self.bus.publish(
                "skipped",
                {
                    "message": message.model_dump(mode="json"),
                    "reason": f"orders are only taken from {settings.listen_channel} chat",
                },
            )
            return True, None

        if command.kind == commands.QUIET:
            self._quiet_until = time.monotonic() + settings.quiet_seconds
            self.bus.publish(
                "command", {"kind": "quiet", "by": message.sender, "for": settings.quiet_seconds}
            )
            return True, None
        if command.kind == commands.TALK:
            self._quiet_until = float("-inf")
            self.bus.publish("command", {"kind": "talk", "by": message.sender})
            return True, None
        if command.kind == commands.PERSONA:
            return await self._change_persona(command, message)

        if settings.round_start_only and not self.in_round_start:
            self.bus.publish(
                "skipped",
                {
                    "message": message.model_dump(mode="json"),
                    "reason": "strats are only called at the start of a round",
                },
            )
            return True, None
        return True, await self.call_strategy(asked_by=message, site=command.site)

    async def _change_persona(
        self, command: commands.Command, message: ChatMessage
    ) -> tuple[bool, BotReply | None]:
        """Wear the personality a player asked for, or tell them which ones there are."""
        available = persona_choices(self.config.saved_personas)
        if not command.persona:
            return True, await self._say_command_answer(
                f"personas: {', '.join(available)} - say !persona <name>", message
            )
        wanted = find_persona(command.persona, self.config.saved_personas)
        if wanted is None:
            # "be careful" is a teammate talking, not a persona nobody has; only an explicit
            # `!persona x` or a "you are now ..." order is worth acting on.
            if not command.explicit:
                return False, None
            # Not a name on the list, so it is a description: the bot becomes exactly that.
            wanted = persona_from_order(command.instruction or command.persona, self.config.persona)
            saved = {**self.config.saved_personas, wanted.name: wanted}
            await self.apply_config(self.config.model_copy(update={"saved_personas": saved}))
        await self.apply_config(self.config.model_copy(update={"persona": wanted}))
        self.bus.publish("command", {"kind": "persona", "by": message.sender, "to": wanted.name})
        return True, await self._say_command_answer(f"ok, {wanted.name} it is", message)

    async def _say_command_answer(self, text: str, asked_by: ChatMessage) -> BotReply:
        """Answer an order in the bot's own words - no model, so it lands even when it is down."""
        lines = _wrap(text, self.config.game.chat_char_limit)
        team_only = asked_by.is_voice or commands.answer_in_team_chat(self.config.strategy, asked_by.channel)
        delivered, detail = True, ""
        for line in lines:
            self.echo.remember(line)
            delivered, detail = await self.sender.send(line, team_only=team_only)
            if not delivered:
                break
        self.last_spoke_at = time.time()
        if asked_by.is_voice:
            self.last_voice_reply_at = time.monotonic()
        else:
            self.last_reply_at = time.monotonic()
        return BotReply(in_reply_to=asked_by, text="\n".join(lines), delivered=delivered, reason=detail)

    async def maybe_call_strategy(self) -> None:
        """Call the round's strat unprompted, once, if that was asked for in the settings."""
        self._track_round()
        settings = self.config.strategy
        if not (self.config.enabled and settings.enabled and settings.call_every_round):
            return
        if self.quiet or self.game_state.player.is_warmup:
            return
        if self.game_state.player.round_phase != "freezetime":
            return
        if self._called_for == self._round_marker:
            return
        self._called_for = self._round_marker
        await self.call_strategy()

    async def call_strategy(self, asked_by: ChatMessage | None = None, site: str = "") -> BotReply | None:
        """Pick a real call for the map and side we are on, say it, and send it."""
        settings = self.config.strategy
        player = self.game_state.player
        side = player.team if player.team in (Team.T, Team.CT) else self._fallback_side()
        strategy = playbook.pick(player.map_name, side, site=site, avoid=self.recent_strats, rng=self._random)
        if strategy is None:
            return None

        started = time.perf_counter()
        names = self.roster.names(exclude=self.own_name) if settings.name_players else []
        lines = await self._strategy_lines(strategy, asked_by.sender if asked_by else "", names)
        self.recent_strats.append(strategy.name)
        del self.recent_strats[:-STRATEGY_MEMORY]
        text = "\n".join(lines)
        for line in lines:
            self._remember_reply(line)
            self.echo.remember(line)
            self._strat_lines.add(line.strip())

        if asked_by is not None and asked_by.is_voice:
            team_only = True
        else:
            asked_in = asked_by.channel if asked_by else ChatChannel.TEAM
            team_only = commands.answer_in_team_chat(settings, asked_in)
        # A whole strat does not fit in one chat line, so it goes out a step at a time.
        delivered, detail = True, ""
        for line in lines:
            # Switched off or told to be quiet half way through the call: the rest is not said.
            if not (self.config.enabled and self.config.strategy.enabled) or self.quiet:
                delivered, detail = False, "strats were switched off"
                break
            delivered, detail = await self.sender.send(line, team_only=team_only)
            if not delivered:
                break
        self.last_spoke_at = time.time()
        self.last_reply_at = time.monotonic()
        self.bus.publish(
            "strategy",
            {
                "text": text,
                "strategy": strategy.name,
                "map": playbook.map_label(player.map_name) or player.map_name,
                "side": strategy.side.value,
                "asked_by": asked_by.sender if asked_by else "",
                "delivered": delivered,
                "reason": detail,
            },
        )
        if asked_by is None:
            return None
        return BotReply(
            in_reply_to=asked_by,
            text=text,
            delivered=delivered,
            reason=detail,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def _fallback_side(self) -> Team:
        return Team.CT if self.config.strategy.fallback_side.upper() == "CT" else Team.T

    async def _strategy_lines(
        self, strategy: playbook.Strategy, asked_by: str, names: list[str]
    ) -> list[str]:
        """The call as it goes into chat - in the persona's voice, or plain if that fails.

        The playbook lines are the fallback rather than an error, because a strat nobody can read
        is worth more than no strat at all when the model is down.
        """
        settings = self.config.strategy
        plain = playbook.call_lines(strategy, settings.max_lines, names)
        if not settings.in_character:
            return plain
        try:
            raw = await self.backend.generate(
                build_strategy_turns(self.config, self.game_state.player, strategy, asked_by, names),
                self._sampling_params(),
            )
        except LLMError as exc:
            self.last_error = str(exc)
            return plain
        spoken = [
            humanize(
                line,
                literacy=self.config.behavior.literacy,
                max_chars=self.config.persona.max_reply_chars,
                seed=self._random.randrange(2**32),
                name=self.own_name,
            )
            for line in raw.splitlines()
            if line.strip()
        ]
        spoken = [line for line in spoken if line]
        if not spoken:
            return plain
        return spoken[: settings.max_lines] if settings.max_lines > 0 else spoken

    # ---- snitching ---------------------------------------------------------------

    async def maybe_announce(self) -> None:
        """Drop the player's own position into chat on a timer, or when they die.

        Unlike a reply this is not triggered by anybody typing, so it runs off the poll loop.
        """
        settings = self.config.snitch
        state = self.game_state.local_state(self.config.dead_alive.assume_alive_without_gsi)
        just_died = state is LifeState.DEAD and self._last_seen_state is LifeState.ALIVE
        self._last_seen_state = state
        if not (self.config.enabled and settings.enabled):
            return

        now = time.monotonic()
        due = settings.announce_interval > 0 and now - self.last_announce_at >= settings.announce_interval
        if not (due or (settings.announce_on_death and just_died)):
            return

        text = announcement(settings, self.game_state.player, self.config.callouts)
        if not text:
            return
        self.last_announce_at = now
        self._remember_reply(text)
        self.echo.remember(text)
        delivered, detail = await self.sender.send(text, team_only=settings.channel == "team")
        self.last_spoke_at = time.time()
        self.bus.publish("snitch", {"text": text, "delivered": delivered, "reason": detail})

    # ---- starting conversations ---------------------------------------------------

    def _initiative_occasion(self) -> str:
        """Which occasion, if any, is worth speaking up for right now."""
        settings = self.config.initiative
        now = time.monotonic()
        local_state = self.game_state.local_state(self.config.dead_alive.assume_alive_without_gsi)
        dead = local_state is LifeState.DEAD
        died = dead and not self._was_dead
        self._was_dead = dead
        marker = self._round_marker
        fresh_round = self.in_round_start and marker != self._initiative_round
        if fresh_round:
            self._initiative_round = marker
        if now - self._last_initiative_at < settings.min_gap_seconds:
            return ""
        if settings.on_death and died:
            return "death"
        if self.config.behavior.game_mode and fresh_round:
            situation = self.game_state.player.match_situation
            for occasion, word in (("match_start", "just started"), ("match_point", "match point")):
                key = f"{occasion}:{self.game_state.player.map_name}:{self._initiative_match_key()}"
                if word in situation and self._initiative_match != key:
                    self._initiative_match = key
                    return occasion
        if settings.on_round_start and fresh_round:
            return "round_start"
        if settings.when_quiet_seconds > 0 and now - self._last_activity_at >= settings.when_quiet_seconds:
            return "quiet"
        return ""

    def _initiative_match_key(self) -> str:
        player = self.game_state.player
        return f"{player.score_ct}-{player.score_t}"

    async def maybe_initiate(self) -> None:
        """Chime in unprompted, when the settings allow and the moment calls for it."""
        settings = self.config.initiative
        if not (self.config.enabled and settings.enabled) or self.quiet or self.llm_loading:
            return
        if self.game_state.player.is_warmup or self.game_state.player.map_phase == "gameover":
            return
        occasion = self._initiative_occasion()
        if not occasion:
            return
        self._last_initiative_at = time.monotonic()  # a passed-up chance still waits the gap
        if self._random.random() > settings.chance:
            return
        local_state = self.game_state.local_state(self.config.dead_alive.assume_alive_without_gsi)
        turns = build_initiative_turns(
            self.config,
            self.game_state.player,
            local_state,
            occasion,
            self._model_history(),
            self.own_name,
            self.recent_replies,
        )
        try:
            raw = await self.backend.generate(turns, self._sampling_params())
        except LLMError as exc:
            self.last_error = str(exc)
            self.bus.publish("error", {"message": str(exc)})
            return
        text = humanize(
            raw,
            literacy=self.config.behavior.literacy,
            max_chars=self.config.persona.max_reply_chars,
            seed=self._random.randrange(2**32),
            name=self.own_name,
        )
        if not text or (
            self.config.behavior.avoid_repeats
            and is_repetitive(text, self.recent_replies, self.config.behavior.repeat_similarity)
        ):
            return
        channel = ChatChannel.TEAM if settings.channel == "team" else ChatChannel.ALL
        own = ChatMessage(raw="", sender=self.own_name or "me", text=text, channel=channel, is_self=True)
        self._remember_reply(text)
        self.echo.remember(text)
        delivered, detail = await self.deliver(text, own)
        self.last_spoke_at = time.time()
        self._last_activity_at = time.monotonic()
        self.history.append(own)
        self.bus.publish(
            "initiative", {"text": text, "occasion": occasion, "delivered": delivered, "reason": detail}
        )

    def track_state(self, message: ChatMessage) -> ChatMessage:
        """Learn the sender's life state from `[DEAD]`, and remember it for the round."""
        self.roster.observe(message)
        if not self.config.dead_alive.track_players:
            return message
        self.deaths.note_phase(self.game_state.player.round_phase)
        return self.deaths.observe(message)

    def is_teammate(self, message: ChatMessage) -> bool:
        """Team chat and voice are team-only by construction; all-chat is a teammate only when
        that name has been seen in team chat this map."""
        if message.is_voice or message.channel is ChatChannel.TEAM:
            return True
        return bool(message.sender) and self.roster.knows(message.sender)

    async def generate_reply(self, message: ChatMessage, local_state: LifeState, spoken: bool = False) -> str:
        """Generate a reply, retrying while it echoes something the bot recently said.

        `spoken` writes it for the voice: the speech persona and speech model, when those are separate.
        """
        config = self.speech_config if spoken else self.config
        backend = self.speech_backend if spoken else self.backend
        behavior = config.behavior
        turns = build_turns(
            config,
            self.game_state.player,
            local_state,
            message,
            self._model_history()[:-1],
            self.own_name,
            self.recent_replies,
            is_teammate=self.is_teammate(message),
        )
        attempts = 1 + (behavior.repeat_retries if behavior.avoid_repeats else 0)
        self.last_generation_repeated = False
        text = ""
        for attempt in range(attempts):
            params = self._sampling_params()
            if spoken:
                params = self._speech_params(params)
            if attempt:
                # Nudge it out of the groove it just fell into.
                params = replace(params, temperature=min(1.6, params.temperature + 0.15 * attempt))
            raw = await backend.generate(turns, params)
            text = humanize(
                raw,
                literacy=behavior.literacy,
                max_chars=config.persona.max_reply_chars,
                seed=self._random.randrange(2**32),
                name=self.own_name,
                spoken=spoken,
            )
            if not behavior.avoid_repeats or not text:
                return text
            echoed = is_repetitive(text, self.recent_replies, behavior.repeat_similarity)
            if echoed is None:
                return text
            self.bus.publish(
                "repeat",
                {"text": text, "echoed": echoed, "attempt": attempt + 1, "attempts": attempts},
            )
        self.last_generation_repeated = True
        return ""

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
        if generation.auto_from_intelligence:
            auto = sampling_for(self.config.behavior.literacy, self.config.behavior.intelligence)
            return SamplingParams(
                temperature=float(auto["temperature"]),
                top_p=float(auto["top_p"]),
                top_k=int(auto["top_k"]),
                repeat_penalty=float(auto["repeat_penalty"]),
                max_tokens=int(auto["max_tokens"]),
            )
        return SamplingParams(
            temperature=generation.temperature,
            top_p=generation.top_p,
            top_k=generation.top_k,
            repeat_penalty=generation.repeat_penalty,
            max_tokens=generation.max_tokens,
        )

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

    # ---- cheater check -----------------------------------------------------------------------

    def cheat_players(self) -> dict[str, str]:
        """Everyone CS2 has listed in this match lately, never the player running the bot."""
        settings = self.config.cheat_check
        self.cheats.new_match(self.game_state.player.map_name)
        names = [self.own_name, self.config.game.own_name, *self.config.game.name_aliases]
        max_age = max(settings.probe_seconds * 2 + 30, 300.0)
        return self.cheats.roster.others(self.game_state.player.steam_id, names, max_age)

    async def probe_match_players(self) -> tuple[bool, str]:
        """Make CS2 print who is in the match; the log reader picks the Steam IDs out of it."""
        self._cheat_probe_at = time.monotonic()
        ran, detail = await self.sender.run_command("status_json")
        if ran:
            await self.sender.run_command("status")
        return ran, detail

    async def check_cheaters(self, wait: float = 2.0) -> dict[str, Any]:
        """Ask CS2 who is playing, then look every new name up on the sources that are on."""
        settings = self.config.cheat_check
        if not settings.enabled:
            return {**self.cheat_status(), "detail": "the cheater check is switched off"}
        ran, detail = await self.probe_match_players()
        if ran:
            await asyncio.sleep(wait)
        players = self.cheat_players()
        if players:
            await self.cheats.scan(settings, players)
        return {**self.cheat_status(), "detail": detail if not players else self.cheats.status}

    async def post_cheat_list(self) -> tuple[bool, str, list[str]]:
        """Type the verdicts into all chat, one line per player."""
        settings = self.config.cheat_check
        if not settings.enabled:
            return False, "the cheater check is switched off", []
        if time.monotonic() - self.cheats.last_posted_at < settings.post_cooldown_seconds:
            return False, "the list was posted a moment ago", []
        reports = self.cheats.current(self.cheat_players())
        if not reports:
            return False, "nobody in the match has been looked up yet", []
        lines = report_lines(reports, settings, self.config.game.chat_char_limit)
        if not lines:
            return False, "nobody was flagged", []
        self.cheats.last_posted_at = time.monotonic()
        delivered, detail = True, ""
        for line in lines:
            self.echo.remember(line)
            delivered, detail = await self.sender.send(line, team_only=False)
            if not delivered:
                break
        self.last_spoke_at = time.time()
        self.bus.publish("cheat_check", {"lines": lines, "delivered": delivered})
        return delivered, detail, lines

    async def _answer_cheat_command(self) -> None:
        await self.check_cheaters()
        await self.post_cheat_list()

    async def _scan_cheaters(self, players: dict[str, str]) -> None:
        await self.cheats.scan(self.config.cheat_check, players)

    async def maybe_check_cheaters(self) -> None:
        """Keep the match's players looked up, and post the list once if auto-post is on."""
        settings = self.config.cheat_check
        if not (self.config.enabled and settings.enabled):
            return
        if self._cheat_task is not None and not self._cheat_task.done():
            return
        player = self.game_state.player
        in_match = player.is_stale or player.map_phase in ("warmup", "live")
        now = time.monotonic()
        if settings.probe_seconds > 0 and in_match and now - self._cheat_probe_at >= settings.probe_seconds:
            await self.probe_match_players()
            return
        players = self.cheat_players()
        if self.cheats.pending(players):
            self._cheat_task = asyncio.create_task(self._scan_cheaters(players), name="cs2bot-cheat-scan")
            return
        # Everyone is looked up; post once nobody new has turned up for a whole probe, or as soon
        # as a full 5v5 (nine others) is in.
        settled = now - self.cheats.roster.grew_at >= max(settings.probe_seconds, 20.0) + 5
        if settings.auto_post and players and not self.cheats.auto_posted and (settled or len(players) >= 9):
            self.cheats.auto_posted = True
            await self.post_cheat_list()

    def cheat_status(self) -> dict[str, Any]:
        settings = self.config.cheat_check
        players = self.cheat_players()
        reports = self.cheats.current(players)
        return {
            "enabled": settings.enabled,
            "status": self.cheats.status,
            "sources": self.cheats.sources(settings),
            "own_steam_id": self.game_state.player.steam_id,
            "players": [
                {"steam_id": sid, "name": name, "report": self.cheats.reports[sid].as_dict()}
                if sid in self.cheats.reports
                else {"steam_id": sid, "name": name, "report": None}
                for sid, name in players.items()
            ],
            "lines": report_lines(reports, settings, self.config.game.chat_char_limit),
        }

    def status(self) -> dict[str, Any]:
        player = self.game_state.player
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
            "local_state": self.game_state.local_state(self.config.dead_alive.assume_alive_without_gsi).value,
            "dead_players": self.deaths.dead_players,
            "callout": where(player, self.config.callouts),
            "has_position": player.position is not None,
            "gsi_connected": not player.is_stale,
            "voice": self.voice_status(),
            "player": player.model_dump(mode="json"),
            "last_error": self.last_error,
        }
