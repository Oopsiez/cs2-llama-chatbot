import pytest

from cs2bot.config import AppConfig
from cs2bot.models import ChatChannel, ChatMessage, LifeState, MessageSource
from cs2bot.rules import should_reply


def message(**kwargs) -> ChatMessage:
    base = {
        "raw": "raw",
        "sender": "enemy",
        "text": "ez",
        "channel": ChatChannel.ALL,
        "sender_state": LifeState.ALIVE,
    }
    base.update(kwargs)
    return ChatMessage(**base)


@pytest.fixture
def config() -> AppConfig:
    return AppConfig()


def test_disabled_channel(config):
    config.behavior.reply_channels = [ChatChannel.TEAM]
    allowed, reason = should_reply(config, message())
    assert not allowed
    assert "all chat is disabled" in reason


def test_trigger_words(config):
    config.behavior.trigger_words = ["bot"]
    allowed, _ = should_reply(config, message(text="hey bot"))
    assert allowed
    allowed, _ = should_reply(config, message(text="hey"))
    assert not allowed


def test_ignore_list_and_self(config):
    config.behavior.ignore_players = ["ENEMY"]
    allowed, _ = should_reply(config, message())
    assert not allowed
    allowed, _ = should_reply(config, message(is_self=True))
    assert not allowed


def voice(**kwargs) -> ChatMessage:
    base = {
        "sender": "voice",
        "channel": ChatChannel.TEAM,
        "source": MessageSource.VOICE,
        "sender_state": LifeState.UNKNOWN,
    }
    base.update(kwargs)
    return message(**base)


def test_voice_is_heard_even_when_team_chat_is_switched_off(config):
    config.behavior.reply_channels = [ChatChannel.ALL]
    config.voice.trigger_words = []
    spoken = voice(text="are they pushing b")
    allowed, _ = should_reply(config, spoken)
    assert allowed


def test_voice_has_a_trigger_list_of_its_own(config):
    config.behavior.trigger_words = ["hey"]
    config.voice.answer = "triggers"
    config.voice.trigger_words = ["bot"]
    assert not should_reply(config, voice(text="hey they are pushing"))[0]
    assert should_reply(config, voice(text="bot they are pushing"))[0]


def test_a_blank_voice_trigger_lets_everything_through(config):
    config.voice.trigger_words = ["  "]
    allowed, _ = should_reply(config, voice(text="rotate now"))
    assert allowed


def test_is_question():
    from cs2bot.rules import is_question

    assert is_question("where are they?")
    assert is_question("bot what do we do here")
    assert is_question("anyone got a smoke")
    assert not is_question("they're all B")
    assert not is_question("")


def test_voice_answer_modes(config):
    from cs2bot.rules import voice_filter_reason

    config.voice.trigger_words = ["bot"]
    config.voice.answer = "everything"
    assert voice_filter_reason(config, "rushing A") == ""
    config.voice.answer = "questions"
    assert voice_filter_reason(config, "rushing A") == "not a question"
    assert voice_filter_reason(config, "where are they?") == ""
    config.voice.answer = "triggers"
    assert voice_filter_reason(config, "rushing A") == "no trigger word matched"
    assert voice_filter_reason(config, "bot rushing A") == ""


def test_radio_commands_get_no_answer(config):
    config.voice.answer = "everything"
    allowed, reason = should_reply(config, voice(text="Enemy spotted."))
    assert not allowed and reason == "radio command, not chat"
