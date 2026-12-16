"""Persisted configuration: game paths, LLM backend, persona, behaviour."""

from __future__ import annotations

import json
import os
import platform
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir
from pydantic import BaseModel, Field

from .models import ChatChannel

CONFIG_ENV_VAR = "CS2BOT_CONFIG"


class GameSettings(BaseModel):
    """Where CS2 lives and how we type into it."""

    console_log_path: str = ""
    poll_seconds: float = 0.5  # how often the console log is re-read for new lines
    cfg_dir: str = ""
    exec_cfg_name: str = "message.cfg"
    bind_key: str = "p"
    own_name: str = ""  # blank -> detect from the console log
    name_aliases: list[str] = Field(default_factory=list)
    auto_detect_name: bool = True
    # How often to ask CS2 what the `name` cvar is, so a new account or a rename is picked up.
    # 0 turns the question off.
    name_probe_seconds: float = 120.0
    chat_char_limit: int = 221
    chat_send_delay: float = 0.6
    require_focus: bool = True
    output_backend: str = "auto"  # auto | windows | dry_run


class LLMSettings(BaseModel):
    """Which Llama 3 runtime to talk to."""

    backend: str = "ollama"  # llama_cpp | ollama | mock; local Ollama until the Server tab says otherwise
    model_path: str = ""  # GGUF file for llama_cpp
    # Point this at another machine to run the model remotely, e.g. http://gpu-box:11434
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "hf.co/Andycurrent/Llama-3-8B-Lexi-Uncensored:Q4_K_M"
    ollama_api_key: str = ""  # sent as `Authorization: Bearer ...` for proxied servers
    ollama_verify_tls: bool = True  # off for a self-signed certificate on your own proxy
    n_ctx: int = 4096
    # -1 puts every layer on the GPU, 0 keeps the model on the CPU. `gpu_auto` overrides this:
    # the whole model goes on the card only when it fits beside CS2, otherwise none of it does.
    n_gpu_layers: int = -1
    gpu_auto: bool = True
    n_threads: int = 0  # 0 -> half the cores, so the game keeps the other half
    request_timeout: float = 30.0
    cpu_only: bool = False  # keep the model off the graphics card entirely (saves VRAM for CS2)
    warm_on_start: bool = True  # load the model while you are in the menu, not on the first reply


class GenerationSettings(BaseModel):
    """Raw sampling knobs. Ignored where `auto_from_intelligence` overrides them."""

    temperature: float = 0.8
    top_p: float = 0.95
    top_k: int = 40
    repeat_penalty: float = 1.15
    max_tokens: int = 80


class PersonaSettings(BaseModel):
    """Who the bot is."""

    name: str = "Cheeky Teammate"
    description: str = (
        "You are a Counter-Strike 2 player hanging out in the in-game chat. "
        "You are sarcastic but good-natured, and you never break character."
    )
    style_notes: str = "Keep it short, like real chat. No emoji spam. No asterisk roleplay actions."
    # Typed in the panel mid-match and appended to the prompt verbatim; saved with the persona.
    extra_instructions: str = ""
    banned_words: list[str] = Field(default_factory=list)
    max_reply_chars: int = 160
    # Off for a persona that should not know it is in a game: no map, round or dead/alive talk.


class BehaviorSettings(BaseModel):
    """When and how often the bot talks."""

    avoid_repeats: bool = True
    repeat_memory: int = 8  # how many of the bot's own lines to remember
    repeat_similarity: float = 0.75  # 0..1, above this a reply counts as a repeat
    repeat_retries: int = 2
    reply_probability: float = 1.0
    cooldown_seconds: float = 3.0
    reply_channels: list[ChatChannel] = Field(default_factory=lambda: [ChatChannel.ALL, ChatChannel.TEAM])
    history_turns: int = 6
    trigger_words: list[str] = Field(default_factory=list)  # empty -> reply to everything
    ignore_players: list[str] = Field(default_factory=list)
    only_reply_when_addressed: bool = False
    always_reply_when_addressed: bool = True  # bypass triggers, cooldown and the probability roll
    reply_delay: float = 1.0  # seconds to wait before answering
    max_reply_age: float = 20.0  # chat older than this when its turn comes is not answered; 0 = no limit
    humanized_typing: bool = False  # ignore reply_delay, take as long as typing it would
    typing_simulation: bool = True
    typing_delay_per_char: float = 0.02


class VoiceSettings(BaseModel):
    """Hearing the team talk, and answering them in text.

    The bot listens to what the speakers are playing, so it hears the same voice comms you do
    without touching the game or your microphone. Replies always go to team chat: voice comms
    are team-only, and answering the enemy team something they never said would be nonsense.

    `trigger_words` is the guard against a chatty lobby - with it set, only utterances mentioning
    one of the words get an answer, which is how you stop it replying to every callout.
    """

    enabled: bool = True
    device: str = ""  # blank -> the default speakers
    # What it listens to: "cs2" - only the game's own audio (Windows 10 2004+; falls back to the
    # speakers when it cannot), or "pc" - everything the speakers play.
    capture: str = "cs2"
    capture_process: str = "cs2.exe"  # which program's audio to hear when capture is "cs2"
    model: str = "small.en"  # a Whisper model name, downloaded once on first use
    # What it answers: "everything" it hears, "questions" only, or "triggers" - speech that
    # contains one of `trigger_words`. Questions always get an answer in the first two modes.
    answer: str = "everything"
    trigger_words: list[str] = Field(default_factory=lambda: ["bot"])
    cooldown_seconds: float = 8.0  # voice arrives far faster than typing does
    min_words: int = 2  # ignore one-word transcripts, which are usually noise
    # A transcript older than this when it is finally ready is dropped instead of answered to a
    # conversation that has moved on. 0 answers everything no matter how late.
    stale_seconds: float = 20.0
    # How loud speech has to be before it is transcribed at all. Raise it if gunfire is being
    # sent to the model, lower it if a quiet teammate is being missed.
    noise_floor: float = 0.006
    # Talking back over voice. The bot speaks with the Windows speech engine into a virtual
    # microphone (VB-Audio Cable: it plays into "CABLE Input", CS2's microphone is set to
    # "CABLE Output") while holding the push-to-talk key, so nothing touches the game.
    # How team replies go out: "text" (typed in team chat), "voice" (spoken), or "all" (both).
    # All-chat replies are always typed - the other team cannot hear team voice.
    reply_with: str = "text"
    speak_device: str = ""  # the output device to play into - pick the CABLE Input
    speak_monitor: bool = True  # also play it on the default speakers so the player hears it
    monitor_device: str = ""  # where "let me hear it too" plays; blank = the default speakers
    resample_48k: bool = False  # off: the engine's own rate; on: 48 kHz, which some drivers mute
    talk_key: str = "k"  # CS2's push-to-talk key
    speak_engine: str = "kokoro"  # kokoro | piper | windows | supertonic | kitten | chatterbox (clones)
    speak_voice: str = ""  # a voice id for the engine; blank -> its default
    speak_rate: int = 1  # -10 (slow) .. 10 (fast)


PROJECT_URL = "https://github.com/Oopsiez/cs2-llama-chatbot"


class WebSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8420


class AppConfig(BaseModel):
    enabled: bool = False
    game: GameSettings = Field(default_factory=GameSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    generation: GenerationSettings = Field(default_factory=GenerationSettings)
    persona: PersonaSettings = Field(default_factory=PersonaSettings)
    speech_same_persona: bool = True  # spoken lines use `persona`; off -> `speech_persona`
    speech_max_reply_chars: int = 0  # spoken lines are not typed into chat, so no cap by default
    speech_max_sentences: int = 2  # spoken lines are cut after this many sentences; 0 -> no limit
    speech_max_words: int = 0  # spoken lines are cut after this many words; 0 -> no limit
    speech_rewrite: bool = True  # a typed reply is reworded into speech before it is said out loud
    speech_persona: PersonaSettings = Field(default_factory=PersonaSettings)
    behavior: BehaviorSettings = Field(default_factory=BehaviorSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    saved_personas: dict[str, PersonaSettings] = Field(default_factory=dict)


def config_path() -> Path:
    override = os.environ.get(CONFIG_ENV_VAR)
    if override:
        return Path(override)
    return Path(user_config_dir("cs2bot", appauthor=False)) / "config.json"


def fallback_log_path() -> Path:
    """The bot's own log, tailed while CS2's console.log is not there yet."""
    return config_path().parent / "cs2bot-console.log"


CON_LOGFILE_NAME = "cs2bot_chat.log"


def chat_log_path(configured: str) -> Path | None:
    """The chat log CS2 is writing: `console.log` from `-condebug`, or `cs2bot_chat.log` beside it
    from `+con_logfile cs2bot_chat.log` (for PCs where `-condebug` crashes the game). The newest
    one wins when both exist; None when neither does."""
    if not configured:
        return None
    path = Path(configured)
    found = [p for p in (path, path.with_name(CON_LOGFILE_NAME)) if p.is_file()]
    if not found:
        return None
    return max(found, key=lambda p: p.stat().st_mtime)


def default_cs2_dir() -> Path | None:
    """Best-effort guess at `.../Counter-Strike Global Offensive/game/csgo`."""
    candidates: list[Path] = []
    if platform.system() == "Windows":
        for drive in ("C:", "D:", "E:"):
            candidates += [
                Path(f"{drive}/Program Files (x86)/Steam/steamapps/common"),
                Path(f"{drive}/SteamLibrary/steamapps/common"),
                Path(f"{drive}/Steam/steamapps/common"),
            ]
    else:
        home = Path.home()
        candidates += [
            home / ".steam/steam/steamapps/common",
            home / ".local/share/Steam/steamapps/common",
        ]
    for base in candidates:
        csgo = base / "Counter-Strike Global Offensive" / "game" / "csgo"
        if csgo.is_dir():
            return csgo
    return None


def with_detected_paths(config: AppConfig) -> AppConfig:
    """Fill in console.log / cfg paths when we can find the install ourselves."""
    if config.game.console_log_path and config.game.cfg_dir:
        return config
    csgo = default_cs2_dir()
    if csgo is None:
        return config
    if not config.game.console_log_path:
        config.game.console_log_path = str(csgo / "console.log")
    if not config.game.cfg_dir:
        config.game.cfg_dir = str(csgo / "cfg")
    return config


def _dropped_keys(saved: Any, current: Any) -> bool:
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    return any(key not in current or _dropped_keys(value, current[key]) for key, value in saved.items())


def _back_up_dropped_settings(path: Path, raw: str, config: AppConfig) -> None:
    """Settings this version no longer has would be gone on the next save, so keep the file they
    came from next to it: going back to the old version can then pick them up again."""
    backup = path.with_suffix(".backup.json")
    try:
        if backup.exists() or not _dropped_keys(json.loads(raw), config.model_dump(mode="json")):
            return
        backup.write_text(raw, encoding="utf-8")
    except (OSError, ValueError):
        pass


LEGACY_GSI_CFG = "gamestate_integration_cs2bot.cfg"


def remove_legacy_gsi_cfg(config: AppConfig) -> bool:
    """1.x installed a Game State Integration file that keeps CS2 posting match data at the
    panel. 2.0 has no use for it, so take it back out of CS2's cfg folder."""
    if not config.game.cfg_dir:
        return False
    try:
        (Path(config.game.cfg_dir) / LEGACY_GSI_CFG).unlink()
    except OSError:
        return False
    return True


def load_config() -> AppConfig:
    path = config_path()
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8")
            config = AppConfig.model_validate_json(raw)
        except (ValueError, OSError):
            backup = path.with_suffix(".invalid.json")
            try:
                path.replace(backup)
            except OSError:
                pass
        else:
            _back_up_dropped_settings(path, raw, config)
            return config
    return with_detected_paths(AppConfig())


def save_config(config: AppConfig) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config.model_dump(mode="json"), indent=2), encoding="utf-8")
    tmp.replace(path)
