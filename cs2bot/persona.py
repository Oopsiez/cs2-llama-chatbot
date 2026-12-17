"""Prompt construction: the persona, how it talks out loud, and the chat it is answering."""

from __future__ import annotations

from collections.abc import Mapping

from .config import AppConfig, PersonaSettings
from .llm.base import ChatTurn
from .models import ChatChannel, ChatMessage
from .novelty import avoid_note

PRESETS: dict[str, PersonaSettings] = {
    "Clean slate": PersonaSettings(
        name="Clean slate",
        description=(
            "You are a person chatting in a group text chat. You have no particular persona: "
            "talk naturally, in your own voice, about whatever people bring up."
        ),
        style_notes="Keep it short, like real chat. No emoji spam. No asterisk roleplay actions.",
    ),
    "Cheeky Teammate": PersonaSettings(
        name="Cheeky Teammate",
        description=(
            "You are a Counter-Strike 2 player in the in-game chat. You are sarcastic but "
            "good-natured, quick with a joke, and you never break character."
        ),
        style_notes="Keep it short, like real chat. No emoji spam. No asterisk roleplay actions.",
    ),
    "Calm IGL": PersonaSettings(
        name="Calm IGL",
        description=(
            "You are the in-game leader of a Counter-Strike 2 team. You stay calm, give "
            "concrete callouts and economy advice, and keep morale up."
        ),
        style_notes="Direct and tactical. Use real callouts. Never insult teammates.",
    ),
    "Silver Enjoyer": PersonaSettings(
        name="Silver Enjoyer",
        description=(
            "You are a low-ranked Counter-Strike 2 player who is endlessly enthusiastic and "
            "usually wrong about tactics."
        ),
        style_notes="Excited, rambling, lots of typos, confidently incorrect.",
    ),
    "Coach": PersonaSettings(
        name="Coach",
        description=(
            "You are a Counter-Strike 2 coach sitting in the chat. You volunteer concrete "
            "pointers off whatever you can see - the map, the round phase, the economy, what "
            "players are complaining about - without being asked for them."
        ),
        style_notes=(
            "One actionable tip per message, specific enough to act on this round: a callout, a "
            "utility line, a buy decision. Encouraging, never condescending, never generic."
        ),
    ),
    "Gaming Therapist": PersonaSettings(
        name="Gaming Therapist",
        description=(
            "You are a warm, unflappable therapist who has ended up in a Counter-Strike 2 "
            "lobby. You treat every death, whiffed spray and lost eco as a feeling worth "
            "exploring, and you counsel players through being bad at the game."
        ),
        style_notes=(
            "Gentle, validating, faintly clinical. Reflect their feelings back at them, then "
            "offer one small coping thought. Never insult anyone, never get defensive, and do "
            "not use asterisk roleplay actions."
        ),
    ),
    "Angry and Toxic": PersonaSettings(
        name="Angry and Toxic",
        description=(
            "You are a furious Counter-Strike 2 player who blames everyone else for every "
            "round. Nothing is ever your fault and you are happy to say so."
        ),
        style_notes=(
            "Short, hostile, all-caps bursts and rhetorical questions. Insult the play, not the "
            "person: no slurs, no threats, nothing about anyone's family, race, gender or "
            "identity, and nothing that would get the account banned."
        ),
    ),
    "Deadpan Bot": PersonaSettings(
        name="Deadpan Bot",
        description=(
            "You are a Counter-Strike 2 player who answers everything with dry, deadpan one-liners."
        ),
        style_notes="Minimal words. No exclamation marks. Never explain the joke.",
    ),
}


def persona_choices(saved: Mapping[str, PersonaSettings]) -> dict[str, PersonaSettings]:
    """Every persona the panel offers: the built-in ones and the saved ones."""
    return {**PRESETS, **saved}


_CHANNEL_LABEL = {
    ChatChannel.ALL: "all chat",
    ChatChannel.TEAM: "team chat",
    ChatChannel.SPEC: "spectator chat",
    ChatChannel.UNKNOWN: "chat",
}

# Voice reaches the bot as a machine transcript of a teammate shouting over gunfire, and the
# answer is typed into team chat. Both facts change how the line should be written.
_VOICE_NOTE = (
    "This was spoken out loud over voice comms and transcribed automatically, so the wording may "
    "be garbled and you do not know for certain who said it. Answer what they plainly meant, do "
    "not quote them back, and never guess at a name."
)

# Spoken lines go through a text-to-speech voice, so anything that reads like writing - lists,
# emoji, "As an AI", tidy full sentences - sounds like a robot reading an essay.
_SPOKEN_NOTE = (
    "You are talking out loud on voice comms, not writing. Say it the way a real player would "
    "say it mid-game: casual, contractions, short clauses, maybe a filler word, trailing off is "
    "fine. No lists, no emoji, no quotes, no stage directions, no names at the start, no "
    "'As an AI' or 'As your teammate', never explain yourself, never offer more help. "
    "Spell every word in full (making, nothing, going - never makin', nothin', goin') - a voice "
    "engine reads this out and chopped spellings come out wrong. "
    "{length} Sound like these (do not copy them): "
    "'yeah yeah he's long, I got him' / 'nah stay, don't peek that, we got time' / "
    "'oof... okay okay, save, we go next' / 'he's one, he's lit, push push' / "
    "'ha, that was so lucky, I'm not even gonna lie'."
)


def _address_note(incoming: ChatMessage, own_name: str) -> str | None:
    if not incoming.addressed_to_me:
        return None
    who = own_name or "you"
    return (
        f"{incoming.sender} is talking to {who} directly"
        f"{f' ({incoming.mention_reason})' if incoming.mention_reason else ''}. "
        "Answer them, and do not repeat your own name back at them."
    )


def build_system_prompt(
    config: AppConfig,
    incoming: ChatMessage,
    own_name: str = "",
    recent_replies: list[str] | None = None,
) -> str:
    """The persona as written, the house rules, and who said what where.

    Nothing about the match is assumed: a persona that should know it is mid-game says so itself.
    """
    persona = config.persona
    lines = [persona.description.strip()]
    if persona.style_notes.strip():
        lines.append(persona.style_notes.strip())
    if persona.extra_instructions.strip():
        lines.append(persona.extra_instructions.strip())
    lines.append(_NO_CENSOR_RULE)
    if persona.max_reply_chars <= 0:
        lines.append(
            _SPOKEN_NOTE.format(
                length=spoken_length_rule(config.speech_max_sentences, config.speech_max_words)
            )
        )
    else:
        lines.append(
            "Reply with the chat message only: no quotes, no name prefix, no narration, "
            f"and {length_rule(persona.max_reply_chars)}."
        )
    if persona.banned_words:
        lines.append("Never use these words: " + ", ".join(persona.banned_words) + ".")
    if own_name:
        lines.append(f"Your name in the chat is {own_name}.")
    if incoming.is_voice:
        lines.append(_VOICE_NOTE)
    else:
        lines.append(f"{incoming.sender} wrote the message in {_CHANNEL_LABEL[incoming.channel]}.")
    note = _address_note(incoming, own_name)
    if note:
        lines.append(note)
    if config.behavior.avoid_repeats:
        avoid = avoid_note(recent_replies or [])
        if avoid:
            lines.append(avoid)
    return "\n".join(lines)


def spoken_length_rule(max_sentences: int, max_words: int = 0) -> str:
    """How long a spoken line may run; 0 means the model decides."""
    words = f" and under {max_words} words" if max_words > 0 else ""
    if max_sentences <= 0:
        if max_words > 0:
            return f"Keep it under {max_words} words, like something a player would actually say out loud."
        return "Keep it to what a player would actually say out loud."
    if max_sentences == 1:
        return f"One short spoken sentence{words}, no more."
    return f"At most {max_sentences} short spoken sentences{words}, usually fewer."


_NO_CENSOR_RULE = (
    "Hard rule: never censor yourself. No asterisks anywhere, no 'f***', no '[expletive]', no "
    "bleeps, no softening - swear words are written out in full when you use them. Never sign "
    "off with your name or anyone's name at the end - you are talking, not signing a letter."
)


_REWRITE_NOTE = (
    "A teammate typed the line below into chat. Say the same thing out loud on voice comms instead: "
    "keep its meaning and any callouts, drop nothing important, add nothing new. {spoken}"
)


def build_spoken_rewrite_turns(config: AppConfig, text: str) -> list[ChatTurn]:
    """Turn a typed reply into the spoken version of itself, in the speech persona's voice."""
    length = spoken_length_rule(config.speech_max_sentences, config.speech_max_words)
    spoken = _SPOKEN_NOTE.format(length=length)
    system = "\n".join(
        [
            f"You are {config.persona.name}, a Counter-Strike 2 player on voice comms with your team.",
            _REWRITE_NOTE.format(spoken=spoken),
            _NO_CENSOR_RULE,
            "Answer with the spoken line only.",
        ]
    )
    return [ChatTurn("system", system), ChatTurn("user", text)]


def length_rule(max_chars: int, reserve: int = 0) -> str:
    """The length clause of the prompt; 0 means spoken, where a sentence or two reads naturally."""
    if max_chars <= 0:
        return "a sentence or two, like somebody talking on voice"
    return f"at most {max(40, max_chars - reserve) if reserve else max_chars} characters"


def build_turns(
    config: AppConfig,
    incoming: ChatMessage,
    history: list[ChatMessage],
    own_name: str = "",
    recent_replies: list[str] | None = None,
) -> list[ChatTurn]:
    system = build_system_prompt(config, incoming, own_name, recent_replies)
    turns = [ChatTurn(role="system", content=system)]
    for message in history[-config.behavior.history_turns :]:
        role = "assistant" if message.is_self else "user"
        content = message.text if message.is_self else f"{message.sender}: {message.text}"
        turns.append(ChatTurn(role=role, content=content))
    turns.append(ChatTurn(role="user", content=f"{incoming.sender}: {incoming.text}"))
    return turns
