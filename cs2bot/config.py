"""Persisted configuration: game paths, LLM backend, persona, behaviour."""

from __future__ import annotations

import json
import os
import platform
from pathlib import Path

from platformdirs import user_config_dir
from pydantic import BaseModel, Field

from .callouts import CalloutBook
from .models import ChatChannel

CONFIG_ENV_VAR = "CS2BOT_CONFIG"


class GameSettings(BaseModel):
    """Where CS2 lives and how we type into it."""

    console_log_path: str = ""
    poll_seconds: float = 0.5  # how often the console log is re-read for new lines
    cfg_dir: str = ""
    exec_cfg_name: str = "message.cfg"
    bind_key: str = "p"
    own_name: str = ""  # blank -> detect from GSI and the console log
    name_aliases: list[str] = Field(default_factory=list)
    auto_detect_name: bool = True
    # How often to ask CS2 what the `name` cvar is, so a new account or a rename is picked up
    # without GSI. 0 turns the question off.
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
    speech_ollama_model: str = ""  # Ollama tag used for spoken lines; blank -> the chat model
    chat_enabled: bool = True  # off -> no typed replies are generated
    chat_answers_text: bool = True  # the chat model answers typed team chat
    chat_answers_voice: bool = True  # the chat model answers what it hears over voice comms
    speech_enabled: bool = True  # off -> no spoken replies are generated
    speech_answers_text: bool = True  # the speech model answers typed team chat out loud
    speech_answers_voice: bool = True  # the speech model answers voice comms out loud
    warm_on_start: bool = True  # load the model while you are in the menu, not on the first reply


class GenerationSettings(BaseModel):
    """Raw sampling knobs. Ignored where `auto_from_intelligence` overrides them."""

    temperature: float = 0.8
    top_p: float = 0.95
    top_k: int = 40
    repeat_penalty: float = 1.15
    max_tokens: int = 80
    auto_from_intelligence: bool = True


class PersonaSettings(BaseModel):
    """Who the bot is."""

    name: str = "Cheeky Teammate"
    description: str = (
        "You are a Counter-Strike 2 player hanging out in the in-game chat. "
        "You are sarcastic but good-natured, and you never break character."
    )
    style_notes: str = "Keep it short, like real chat. No emoji spam. No asterisk roleplay actions."
    dead_notes: str = "You just died, so you are salty and backseat-gaming from the grave."
    # Typed in the panel mid-match and appended to the prompt verbatim; saved with the persona.
    extra_instructions: str = ""
    banned_words: list[str] = Field(default_factory=list)
    max_reply_chars: int = 160
    # Off for a persona that should not know it is in a game: no map, round or dead/alive talk.
    game_aware: bool = True


class TeammateSettings(BaseModel):
    """How the bot treats people on its own team, whatever the persona is like to everyone else."""

    # same: no special treatment; nice: friendly to teammates even as a toxic persona;
    # custom: use `custom` verbatim.
    stance: str = "same"
    custom: str = ""


class BehaviorSettings(BaseModel):
    """When and how often the bot talks."""

    intelligence: int = 60  # 0..100, game IQ: how good the tactical thinking is
    literacy: int = 60  # 0..100, how well it writes: spelling, punctuation, sentence length
    unprompted_advice: bool = False  # volunteer pointers instead of only answering
    game_mode: bool = True  # tell the model the score: match just started, close, match point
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


class DeadAliveSettings(BaseModel):
    """What the bot does with the `[DEAD]` marker CS2 puts on a corpse's chat.

    By default the marker is only *context*: the bot answers everyone, but it knows whether the
    sender is dead or alive (and whether it is dead itself) and writes accordingly. The
    visibility rules below exist for servers that split dead and living chat; they are off
    unless you turn them on.
    """

    adapt_replies: bool = True  # tell the model who is dead so it answers differently
    track_players: bool = True  # remember who is dead for the rest of the round
    enforce_visibility: bool = False  # skip messages the bot "should not" have seen
    reply_to_dead_when_alive: bool = True
    reply_to_alive_when_dead: bool = True
    reply_when_dead: bool = True
    treat_warmup_as_global: bool = True
    dead_chat_is_global: bool = True  # most servers show dead chat to everyone
    use_dead_persona: bool = True
    assume_alive_without_gsi: bool = True


class SnitchSettings(BaseModel):
    """Whether the bot gives away the player's own position, and when.

    Only the local player is described, because that is all Game State Integration reports while
    you are playing - there is no enemy information here and none is wanted.
    """

    enabled: bool = False
    channel: str = "all"  # all | team
    answer_when_asked: bool = True
    request_phrases: list[str] = Field(
        default_factory=lambda: [
            "where are you",
            "where u at",
            "where you at",
            "where r u",
            "wru",
            "where are u",
        ]
    )
    announce_on_death: bool = False
    announce_interval: float = 0.0  # seconds between unprompted position drops; 0 turns it off
    reveal_position: bool = True
    reveal_health: bool = True
    reveal_weapon: bool = False
    reveal_bomb: bool = True


class StrategySettings(BaseModel):
    """Calling actual strats, and taking orders about them from chat.

    The map and side come from Game State Integration; the calls themselves come from
    `playbook.py`, so the model only ever rephrases a real strategy instead of inventing one.
    `listen_channel` is deliberately separate from `behavior.reply_channels`: plenty of people
    want the bot chatting in all chat but only taking orders from their own team.
    """

    enabled: bool = True
    listen_channel: str = "both"  # all | team | both - where commands are obeyed
    reply_channel: str = "team"  # team | all | same (whichever channel asked)
    answer_when_asked: bool = True
    request_phrases: list[str] = Field(
        default_factory=lambda: [
            "strat",
            "strats",
            "whats the plan",
            "what's the plan",
            "call it",
            "what do we do",
        ]
    )
    # Announce a call on its own at the start of every round, without being asked.
    call_every_round: bool = False
    # Only answer near the start of a round, when a call is still worth something.
    round_start_only: bool = False
    round_start_seconds: float = 25.0  # how long after freezetime a round still counts as starting
    in_character: bool = True  # let the model say it in the persona's voice
    # A strat is one chat line per player plus a header, so six lines says the whole call.
    max_lines: int = 6  # 0 means no limit
    name_players: bool = True  # put teammates' names on the jobs, learned from team chat
    # Side to call for when GSI has not told us which one we are on.
    fallback_side: str = "T"
    obey_commands: bool = True  # !quiet / !talk / !strat a
    quiet_seconds: float = 120.0  # how long `!quiet` shuts the bot up for
    # Let players control the bot's personality from chat: `!persona toxic`, `!persona list`,
    # or an order in their own words - "you are now a friendly operator" becomes the persona.
    obey_persona_commands: bool = True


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
    obey_commands: bool = True  # spoken !quiet / strat calls count as commands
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


class InitiativeSettings(BaseModel):
    """Starting conversations instead of only answering them.

    A real teammate chimes in on their own: a comment at the start of a round, a word after
    dying, something to fill a quiet stretch. Each occasion is a chance, not a certainty, and
    the gap between unprompted lines is enforced so it never turns into a monologue.
    """

    enabled: bool = False
    channel: str = "team"  # "team" or "all"
    min_gap_seconds: float = 90.0  # at least this long between unprompted lines
    chance: float = 0.6  # 0..1, how often an occasion is actually taken
    on_round_start: bool = True
    on_death: bool = True
    when_quiet_seconds: float = 120.0  # speak when nobody has said anything for this long; 0 = never


class CheatCheckSettings(BaseModel):
    """Looking every other player up on stat sites and saying in all chat what they found.

    Off until switched on. Each source is one vote per player; `min_sources` votes make the line
    say "cheating", fewer say "suspicious". The thresholds are what a source has to show before
    it counts as a vote at all.
    """

    enabled: bool = False
    auto_post: bool = False  # post the list on its own once everyone in the match is looked up
    obey_command: bool = True  # `!cheaters` in chat posts the list
    command_words: list[str] = Field(default_factory=lambda: ["cheaters", "cheater", "hackers", "cheatcheck"])
    use_steam: bool = True
    use_leetify: bool = True
    use_faceit: bool = True
    use_csrep: bool = True
    steam_api_key: str = ""
    leetify_api_key: str = ""  # optional; without it Leetify rate-limits harder
    faceit_api_key: str = ""
    csrep_api_key: str = ""
    min_sources: int = 2
    only_flagged: bool = False  # leave clean players out of the list
    probe_seconds: float = 60.0  # how often to ask CS2 who is in the match; 0 -> only on demand
    post_cooldown_seconds: float = 30.0  # one list per this long, however many people ask
    new_account_days: int = 365
    new_account_hours: int = 100
    leetify_min_matches: int = 10
    leetify_aim_at_least: float = 95.0
    leetify_reaction_ms_at_most: float = 400.0
    leetify_headshot_at_least: float = 35.0
    csrep_trust_at_most: float = 30.0


class GSISettings(BaseModel):
    """CS2 posts to the panel's own port, so there is nothing to configure but the token."""

    auth_token: str = ""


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
    teammates: TeammateSettings = Field(default_factory=TeammateSettings)
    dead_alive: DeadAliveSettings = Field(default_factory=DeadAliveSettings)
    snitch: SnitchSettings = Field(default_factory=SnitchSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    initiative: InitiativeSettings = Field(default_factory=InitiativeSettings)
    cheat_check: CheatCheckSettings = Field(default_factory=CheatCheckSettings)
    callouts: CalloutBook = Field(default_factory=CalloutBook)
    gsi: GSISettings = Field(default_factory=GSISettings)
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


def load_config() -> AppConfig:
    path = config_path()
    if path.is_file():
        try:
            return AppConfig.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            backup = path.with_suffix(".invalid.json")
            try:
                path.replace(backup)
            except OSError:
                pass
    return with_detected_paths(AppConfig())


def save_config(config: AppConfig) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config.model_dump(mode="json"), indent=2), encoding="utf-8")
    tmp.replace(path)
