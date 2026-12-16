from cs2bot.config import AppConfig
from cs2bot.models import ChatChannel, ChatMessage, MessageSource
from cs2bot.persona import (
    PRESETS,
    build_spoken_rewrite_turns,
    build_system_prompt,
    build_turns,
    persona_choices,
    spoken_length_rule,
)


def message(**kwargs) -> ChatMessage:
    base = {"raw": "raw", "sender": "enemy", "text": "ez", "channel": ChatChannel.ALL}
    base.update(kwargs)
    return ChatMessage(**base)


def prompt(config: AppConfig, recent: list[str] | None = None) -> str:
    return build_system_prompt(config, message(), "noodle", recent)


def test_new_presets_are_selectable():
    for name in ("Coach", "Gaming Therapist", "Angry and Toxic"):
        assert PRESETS[name].name == name
        assert PRESETS[name].description and PRESETS[name].style_notes


def test_saved_personas_sit_beside_the_presets():
    mine = PRESETS["Coach"].model_copy(update={"description": "mine"})
    choices = persona_choices({"Coach": mine, "Mine": mine})
    assert choices["Coach"].description == "mine" and "Mine" in choices and "Clean slate" in choices


def test_the_prompt_is_the_personality_and_nothing_about_the_match():
    config = AppConfig()
    config.persona.description = "You are a pirate."
    config.persona.extra_instructions = "We are mid-match on Mirage."
    text = prompt(config)
    assert text.startswith("You are a pirate.")
    assert "We are mid-match on Mirage." in text
    assert "enemy wrote the message in all chat" in text
    for game_word in ("round", "dead", "economy", "strat"):
        assert game_word not in text.lower()


def test_a_voice_line_is_flagged_as_a_transcript():
    spoken = build_system_prompt(
        AppConfig(), message(source=MessageSource.VOICE, channel=ChatChannel.TEAM), "noodle"
    )
    assert "transcribed automatically" in spoken


def test_recent_replies_are_listed_only_when_avoiding_repeats():
    config = AppConfig()
    assert "rotate b now" in prompt(config, ["rotate b now"])
    config.behavior.avoid_repeats = False
    assert "rotate b now" not in prompt(config, ["rotate b now"])


def test_turns_carry_the_recent_replies_into_the_system_turn():
    turns = build_turns(AppConfig(), message(), [], "noodle", ["nice shot"])
    assert turns[0].role == "system" and "nice shot" in turns[0].content
    assert turns[-1].content == "enemy: ez"


def test_spoken_lines_get_the_talking_directive_instead_of_the_typed_one():
    config = AppConfig()
    config.persona.max_reply_chars = 0
    spoken = prompt(config)
    assert "talking out loud" in spoken and "chat message only" not in spoken
    assert "Sound like these" in spoken
    config.persona.max_reply_chars = 120
    typed = prompt(config)
    assert "chat message only" in typed and "talking out loud" not in typed


def test_spoken_length_rule_mentions_the_word_cap():
    assert "under 12 words" in spoken_length_rule(2, 12)
    assert "under 12 words" in spoken_length_rule(0, 12)
    assert "words" not in spoken_length_rule(2, 0)
    turns = build_spoken_rewrite_turns(AppConfig(speech_max_words=12), "rotate b, they are all a")
    assert turns[-1].content == "rotate b, they are all a"
    assert "voice comms" in turns[0].content and "under 12 words" in turns[0].content


def test_every_prompt_carries_the_no_censor_rule():
    config = AppConfig()
    typed = build_turns(config, message(channel=ChatChannel.TEAM), [], "", [])
    assert "never censor yourself" in typed[0].content
    assert "never censor yourself" in build_spoken_rewrite_turns(config, "x")[0].content
