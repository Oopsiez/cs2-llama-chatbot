"""Clean-up that turns raw model output into one line fit for chat or the voice engine.

Strips leaked template tokens, stage directions, name prefixes and self-censoring, then trims
to the chat limit. How the bot writes is the persona's job, not this module's.
"""

from __future__ import annotations

import re

from .llm.base import strip_special_tokens

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


_CENSOR_MARKS = re.compile(r"\[(?:expletive|censored|bleep|redacted)\]|\(?bleep\)?", re.IGNORECASE)
_MASKED_WORD = re.compile(r"(?<![\w*])([A-Za-z])[*#@$%]{2,}([A-Za-z]*)")
_UNMASK = {
    "f": "fuck",
    "s": "shit",
    "b": "bitch",
    "a": "ass",
    "d": "damn",
    "c": "cunt",
    "p": "pussy",
    "n": "nigga",
    "h": "hell",
    "w": "whore",
}


def uncensor(text: str) -> str:
    """Drop every asterisk and censor mark a model slipped in: `f***ing` -> `fucking`, `*sighs*`
    -> `sighs`, `[expletive]` -> gone. The bot never bleeps itself."""

    def unmask(match: re.Match[str]) -> str:
        first, tail = match.group(1), match.group(2)
        word = _UNMASK.get(first.lower())
        if word is None:
            return first + tail
        if first.isupper():
            word = word.capitalize()
        if tail and word.lower().endswith(tail.lower()):
            return word
        return word + tail

    text = _MASKED_WORD.sub(unmask, text)
    text = _CENSOR_MARKS.sub("", text)
    text = text.replace("*", "")
    return re.sub(r"\s+", " ", text).strip()


_DROPPED_G = re.compile(r"\b([A-Za-z]{2,}?)in['\u2019]?(?=\W|$)")
_NOT_DROPPED_G = {
    "again",
    "begin",
    "within",
    "cabin",
    "basin",
    "robin",
    "satin",
    "latin",
    "resin",
    "cousin",
    "margin",
    "origin",
    "virgin",
    "ruin",
    "coin",
    "join",
    "rain",
    "brain",
    "train",
    "main",
    "chain",
    "plain",
    "gain",
    "pain",
    "spain",
    "stain",
    "vain",
    "grain",
    "drain",
    "twin",
    "skin",
    "thin",
    "spin",
    "grin",
    "chin",
    "shin",
    "pin",
    "win",
    "bin",
    "fin",
    "gin",
    "sin",
    "tin",
    "dolphin",
    "muffin",
    "penguin",
    "protein",
    "captain",
    "certain",
    "mountain",
    "curtain",
    "bargain",
    "fountain",
    "villain",
    "explain",
    "contain",
    "remain",
    "obtain",
    "maintain",
    "entertain",
    "complain",
    "sustain",
    "terrain",
    "domain",
    "login",
    "admin",
    "assassin",
    "bulletin",
    "vitamin",
    "javelin",
    "aspirin",
    "penicillin",
    "goblin",
    "kremlin",
    "berlin",
    "dublin",
    "austin",
    "kevin",
    "martin",
    "justin",
    "colin",
    "benjamin",
    "gavin",
    "calvin",
    "melvin",
    "marvin",
    "franklin",
    "destin",
    "mirin",
    "ravin",
}


def for_speech(text: str) -> str:
    """`text` the way a voice engine should read it: dropped g's spelled back ("makin'" ->
    "making", "nothin" -> "nothing") so it is not read as "mac-in"; everything else untouched."""

    def respell(match: re.Match[str]) -> str:
        word = match.group(0)
        bare = word.rstrip("'\u2019")
        if bare.lower() in _NOT_DROPPED_G or bare.lower().endswith("ing"):
            return word
        return bare + "g"

    return _DROPPED_G.sub(respell, text)


_FRAGMENT_WORDS = 3


def sentences_of(text: str) -> list[str]:
    """`text` split into sentences; a stub such as "Nice!" or "Okay." rides with what follows it."""
    out: list[str] = []
    for piece in _SENTENCE_END.split(text.strip()):
        if out and len(out[-1].split()) < _FRAGMENT_WORDS:
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return out


def first_sentences(text: str, limit: int) -> str:
    """The first `limit` sentences of `text` (0 = all of it), so a spoken line stays a line."""
    if limit <= 0:
        return text
    return " ".join(sentences_of(text)[:limit]).strip()


def first_words(text: str, limit: int) -> str:
    """The first `limit` words of `text` (0 = all of it), ending at the last sentence end that fits
    when there is one, so a cut line still sounds finished."""
    words = text.split()
    if limit <= 0 or len(words) <= limit:
        return text
    kept = " ".join(words[:limit])
    ends = [m.end() for m in re.finditer(r"[.!?]+(?=\s|$)", kept)]
    if ends and ends[-1] >= len(kept) // 2:
        return kept[: ends[-1]].strip()
    return kept.rstrip(",;:-") + "..."


def strip_own_name(text: str, name: str) -> str:
    """`text` without the bot's own name as a prefix ("Name: ...") or a sign-off ("... - Name",
    "... Name", "...Name!"); models love to sign what they say."""
    if not name.strip():
        return text
    own = re.escape(name.strip())
    text = re.sub(rf"^\W{{0,2}}{own}\W{{0,2}}\s*[:\-\u2013\u2014]\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(
        rf"[\s,\-\u2013\u2014~]*\W{{0,2}}{own}\W{{0,3}}\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text.strip()


def humanize(
    text: str,
    max_chars: int,
    name: str = "",
) -> str:
    """Clean the reply up and trim it to the chat limit (`max_chars` 0 = none)."""
    result = re.sub(r"\s+", " ", strip_special_tokens(text)).strip().strip('"')

    # Models love to prefix replies with the speaker's name or stage directions.
    result = re.sub(r"^\s*\*[^*]{0,60}\*\s*", "", result)
    result = uncensor(result)
    result = re.sub(r"^[A-Za-z0-9_\-\[\]]{1,24}\s*:\s+", "", result)
    result = strip_own_name(result, name)
    if max_chars > 0 and len(result) > max_chars:
        result = result[:max_chars].rsplit(" ", 1)[0]
    return result.strip()
