"""Decide whether the bot should answer a given chat message."""

from __future__ import annotations

from .config import AppConfig
from .models import ChatMessage
from .radio import is_radio

_QUESTION_OPENERS = (
    "what",
    "where",
    "when",
    "why",
    "who",
    "how",
    "which",
    "is ",
    "are ",
    "do ",
    "does ",
    "did ",
    "can ",
    "could ",
    "should ",
    "will ",
    "would ",
    "any ",
    "anyone",
    "anybody",
    "got ",
)


def is_question(text: str) -> bool:
    """Whether the line asks something - punctuation first, then how it opens."""
    lowered = " ".join(text.casefold().split())
    if not lowered:
        return False
    if lowered.endswith("?"):
        return True
    for marker in ("bot,", "bot ", "hey bot", "yo bot", "ok bot"):
        if lowered.startswith(marker):
            lowered = lowered[len(marker) :].strip()
    return lowered.startswith(_QUESTION_OPENERS)


def voice_filter_reason(config: AppConfig, text: str) -> str:
    """Why a voice line is not answered under the Voice tab's answer mode, or empty."""
    mode = config.voice.answer
    if mode == "questions":
        return "" if is_question(text) else "not a question"
    if mode == "triggers":
        triggers = [t for t in config.voice.trigger_words if t.strip()]
        lowered = text.casefold()
        if triggers and not any(trigger.casefold() in lowered for trigger in triggers):
            return "no trigger word matched"
    return ""


def should_reply(
    config: AppConfig,
    message: ChatMessage,
) -> tuple[bool, str]:
    """`(allowed, reason)` - `reason` explains a refusal, or the trigger when allowed."""
    if message.is_self:
        return False, "own message"

    # Typed chat is only radio when the log tags it so (the parser drops those); a transcript
    # that is word for word a radio line is the game's voice, not a teammate's.
    if message.is_voice and is_radio(message.text):
        return False, "radio command, not chat"

    lowered_sender = message.sender.casefold()
    if any(lowered_sender == ignored.casefold() for ignored in config.behavior.ignore_players):
        return False, f"{message.sender} is on the ignore list"

    # `reply_channels` is about which chat box the bot reads. Voice did not come from one, and
    # it is answered in team chat whatever that setting says.
    if not message.is_voice and message.channel not in config.behavior.reply_channels:
        return False, f"{message.channel.value} chat is disabled"

    # Being spoken to directly outranks the trigger-word filter.
    if message.addressed_to_me and config.behavior.always_reply_when_addressed:
        return True, message.mention_reason or "addressed to you"

    if config.behavior.only_reply_when_addressed and not message.addressed_to_me:
        return False, "nobody is talking to you"

    if message.is_voice:
        refused = voice_filter_reason(config, message.text)
        if refused:
            return False, refused
    else:
        triggers = [t for t in config.behavior.trigger_words if t.strip()]
        if triggers:
            lowered = message.text.casefold()
            if not any(trigger.casefold() in lowered for trigger in triggers):
                return False, "no trigger word matched"

    return True, "ok"
