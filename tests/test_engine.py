import time

import pytest

from cs2bot.config import AppConfig, PersonaSettings
from cs2bot.engine import Engine
from cs2bot.models import ChatChannel, ChatMessage, LifeState
from cs2bot.output.dry_run import DryRunSender
from cs2bot.voice.listener import Utterance


def build_engine(**overrides) -> Engine:
    config = AppConfig(enabled=True)
    config.llm.backend = "mock"
    config.game.output_backend = "dry_run"
    config.behavior.cooldown_seconds = 0
    config.behavior.reply_delay = 0
    for path, value in overrides.items():
        section, field = path.split(".")
        setattr(getattr(config, section), field, value)
    engine = Engine(config, seed=7)
    engine._sender = DryRunSender()
    return engine


def chat(**kwargs) -> ChatMessage:
    base = {
        "raw": "raw",
        "sender": "enemy",
        "text": "ez",
        "channel": ChatChannel.ALL,
        "sender_state": LifeState.ALIVE,
    }
    base.update(kwargs)
    return ChatMessage(**base)


@pytest.mark.asyncio
async def test_replies_and_delivers():
    engine = build_engine()
    reply = await engine.handle_message(chat())
    assert reply is not None and reply.delivered
    assert engine._sender.sent


@pytest.mark.asyncio
async def test_dead_sender_still_gets_an_answer():
    engine = build_engine()
    reply = await engine.handle_message(chat(sender_state=LifeState.DEAD))
    assert reply is not None and reply.delivered


@pytest.mark.asyncio
async def test_dead_sender_is_skipped_when_visibility_is_enforced():
    engine = build_engine(
        **{
            "dead_alive.enforce_visibility": True,
            "dead_alive.dead_chat_is_global": False,
            "dead_alive.reply_to_dead_when_alive": False,
        }
    )
    assert await engine.handle_message(chat(sender_state=LifeState.DEAD)) is None
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_dead_players_stay_dead_until_the_round_resets():
    engine = build_engine()
    await engine.handle_message(chat(sender_state=LifeState.DEAD))
    plain = engine.track_state(chat(sender_state=LifeState.UNKNOWN, text="still salty"))
    assert plain.sender_state is LifeState.DEAD

    engine.game_state.player.round_phase = "freezetime"
    fresh = engine.track_state(chat(sender_state=LifeState.UNKNOWN, text="new round"))
    assert fresh.sender_state is LifeState.UNKNOWN


@pytest.mark.asyncio
async def test_disabled_engine_only_records_chat():
    engine = build_engine()
    engine.config.enabled = False
    assert await engine.handle_message(chat()) is None
    assert engine.history[-1].text == "ez"


@pytest.mark.asyncio
async def test_cooldown_blocks_second_reply():
    engine = build_engine()
    engine.config.behavior.cooldown_seconds = 60
    assert await engine.handle_message(chat()) is not None
    assert await engine.handle_message(chat(text="again")) is None


@pytest.mark.asyncio
async def test_the_first_reply_is_not_held_back_on_a_freshly_booted_machine():
    # The cooldown is measured against a monotonic clock that starts at boot, so a machine
    # that came up seconds ago must not look like the bot has just spoken.
    engine = build_engine()
    engine.config.behavior.cooldown_seconds = 60
    assert engine.last_reply_at < time.monotonic() - 86400
    assert await engine.handle_message(chat()) is not None


@pytest.mark.asyncio
async def test_team_message_is_sent_with_say_team():
    engine = build_engine()
    await engine.handle_message(chat(channel=ChatChannel.TEAM))
    assert engine._sender.sent[0][1] is True


@pytest.mark.asyncio
async def test_being_addressed_beats_cooldown_and_triggers():
    engine = build_engine(**{"game.own_name": "noodle"})
    engine.config.behavior.cooldown_seconds = 60
    engine.config.behavior.trigger_words = ["bot"]
    assert await engine.handle_message(chat(text="hey")) is None
    reply = await engine.handle_message(chat(text="noodle: you awake"))
    assert reply is not None
    assert engine.history[-2].addressed_to_me


@pytest.mark.asyncio
async def test_only_reply_when_addressed():
    engine = build_engine(**{"game.own_name": "noodle"})
    engine.config.behavior.only_reply_when_addressed = True
    assert await engine.handle_message(chat(text="who queued this")) is None
    assert await engine.handle_message(chat(text="noodle stop")) is not None


def test_own_name_falls_back_from_panel_to_gsi_to_log():
    engine = build_engine()
    assert engine.own_name == "" and engine.name_source == "unknown"

    engine._note_identity('"name" = "skelly" ( def. "unnamed" )')
    assert engine.own_name == "skelly" and engine.name_source == "console log"

    engine.game_state.update({"provider": {"steamid": "1"}, "player": {"steamid": "1", "name": "gsiname"}})
    assert engine.own_name == "gsiname" and engine.name_source == "game state integration"

    engine.config.game.own_name = "manual"
    assert engine.own_name == "manual" and engine.name_source == "set in panel"


@pytest.mark.asyncio
async def test_asking_the_game_runs_the_name_command():
    engine = build_engine()
    await engine.ask_game_for_name()
    assert engine._sender.commands == ["name"]
    engine._note_identity('"name" = "skelly" ( def. "unnamed" )')
    assert engine.own_name == "skelly" and engine.name_source == "asked the game"


@pytest.mark.asyncio
async def test_the_name_question_repeats_on_its_own_timer():
    engine = build_engine(**{"game.name_probe_seconds": 120.0})
    await engine._maybe_ask_for_name()
    await engine._maybe_ask_for_name()
    assert engine._sender.commands == ["name"]

    engine._probed_at -= 121
    await engine._maybe_ask_for_name()
    assert engine._sender.commands == ["name", "name"]


@pytest.mark.asyncio
async def test_the_game_is_not_asked_when_the_name_is_set_by_hand():
    engine = build_engine(**{"game.own_name": "noodle"})
    await engine._maybe_ask_for_name()
    engine.config.game.own_name = ""
    engine.config.game.name_probe_seconds = 0
    await engine._maybe_ask_for_name()
    assert engine._sender.commands == []


@pytest.mark.asyncio
async def test_a_rename_replaces_the_detected_name():
    engine = build_engine()
    engine._note_identity('"name" = "skelly"')
    engine._note_identity("skelly changed name to noodle")
    assert engine.own_name == "noodle"


def test_auto_detect_can_be_turned_off():
    engine = build_engine(**{"game.auto_detect_name": False})
    engine._note_identity('"name" = "skelly"')
    assert engine.own_name == ""


@pytest.mark.asyncio
async def test_bare_you_counts_only_after_the_bot_speaks():
    engine = build_engine(**{"game.own_name": "noodle"})
    assert engine.annotate(chat(text="you suck")).addressed_to_me is False
    await engine.handle_message(chat(text="noodle hey"))
    assert engine.annotate(chat(text="you suck")).addressed_to_me is True


class StubBackend:
    """Says the same thing forever unless told otherwise."""

    name = "stub"

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls = 0

    async def generate(self, turns, params) -> str:
        self.calls += 1
        return self.replies[min(self.calls - 1, len(self.replies) - 1)]

    async def health(self) -> str:
        return "stub"

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_repeated_reply_is_regenerated():
    engine = build_engine()
    engine._backend = StubBackend(["rotate b now", "rotate b now!", "save for next round"])
    first = await engine.handle_message(chat())
    second = await engine.handle_message(chat(text="and now"))
    assert first is not None and second is not None
    assert first.text == "rotate b now"
    assert second.text == "save for next round"


@pytest.mark.asyncio
async def test_bot_stays_quiet_when_every_retry_repeats():
    engine = build_engine()
    engine._backend = StubBackend(["rotate b now"])
    assert await engine.handle_message(chat()) is not None
    assert await engine.handle_message(chat(text="and now")) is None
    assert engine.recent_replies == ["rotate b now"]


@pytest.mark.asyncio
async def test_repeats_are_allowed_when_the_check_is_off():
    engine = build_engine(**{"behavior.avoid_repeats": False})
    engine._backend = StubBackend(["rotate b now"])
    await engine.handle_message(chat())
    second = await engine.handle_message(chat(text="and now"))
    assert second is not None and second.text == "rotate b now"


@pytest.mark.asyncio
async def test_recent_replies_are_capped_by_memory():
    engine = build_engine(**{"behavior.repeat_memory": 2, "behavior.avoid_repeats": False})
    engine._backend = StubBackend(["one", "two", "three"])
    for text in ("a", "b", "c"):
        await engine.handle_message(chat(text=text))
    assert engine.recent_replies == ["two", "three"]


def test_reply_delay_follows_the_slider_or_typing_speed():
    engine = build_engine(**{"behavior.reply_delay": 4.0})
    assert engine.reply_delay_for("anything") == 4.0

    engine.config.behavior.humanized_typing = True
    short = engine.reply_delay_for("gg")
    long = engine.reply_delay_for("g" * 100)
    assert short < long
    assert short > 0  # it still reads the message first


@pytest.mark.asyncio
async def test_reply_is_capped_by_persona_limit():
    engine = build_engine()
    engine.config.persona.max_reply_chars = 20
    reply = await engine.handle_message(chat())
    assert reply is not None
    assert len(reply.text) <= 20


def build_voice_engine(**overrides) -> Engine:
    engine = build_engine(**overrides)
    engine.config.voice.enabled = True
    engine.config.voice.trigger_words = []
    engine.config.voice.cooldown_seconds = 0
    return engine


@pytest.mark.asyncio
async def test_a_transcript_is_answered_in_team_chat():
    engine = build_voice_engine()
    notes: list[str] = []
    engine.log_note = notes.append  # type: ignore[method-assign]
    reply = await engine.handle_voice("they are pushing b, we need help", "hearing cs2.exe only")
    assert notes[0] == "heard [cs2.exe only]: they are pushing b, we need help"
    assert reply is not None and reply.delivered
    assert engine._sender.sent[-1][1] is True  # team_only


@pytest.mark.asyncio
async def test_voice_answers_team_chat_even_when_the_bot_only_talks_in_all_chat():
    engine = build_voice_engine(**{"behavior.reply_channels": [ChatChannel.ALL]})
    reply = await engine.handle_voice("they are pushing b, we need help")
    assert reply is not None
    assert engine._sender.sent[-1][1] is True


@pytest.mark.asyncio
async def test_a_grunt_is_not_worth_answering():
    engine = build_voice_engine(**{"voice.min_words": 3})
    assert await engine.handle_voice("uh what") is None
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_voice_only_answers_when_its_own_trigger_word_is_said():
    engine = build_voice_engine()
    engine.config.voice.answer = "triggers"
    engine.config.voice.trigger_words = ["bot"]
    engine.config.behavior.trigger_words = ["hey"]
    assert await engine.handle_voice("hey are they pushing b") is None
    assert await engine.handle_voice("bot are they pushing b") is not None


@pytest.mark.asyncio
async def test_voice_is_paced_on_a_clock_of_its_own():
    engine = build_voice_engine()
    engine.config.voice.cooldown_seconds = 60
    engine.config.behavior.cooldown_seconds = 60
    assert await engine.handle_voice("they are pushing b right now") is not None
    assert await engine.handle_voice("they are going a instead") is None
    # Answering the voice does not spend the typed chat's cooldown, or a talkative lobby
    # would keep the bot out of chat entirely.
    assert await engine.handle_message(chat()) is not None
    assert await engine.handle_voice("they are going a instead") is None


class FakeListener:
    """A listener that hands over one transcript and never touches a sound card."""

    def __init__(self, text: str) -> None:
        self.waiting = [Utterance(text=text, seconds=1.0)]
        self.started = False
        self.own_voice_ignored = 0
        self.error = ""
        self.restarts = 0

    def start(self) -> None:
        self.started = True

    def restart(self) -> None:
        self.restarts += 1
        self.error = ""
        self.waiting = [Utterance(text="rotate b now please", seconds=1.0)]

    def stop(self) -> None:
        self.started = False

    def drain(self) -> list[Utterance]:
        out, self.waiting = self.waiting, []
        return out


@pytest.mark.asyncio
async def test_the_bot_listens_even_when_it_cannot_find_console_log():
    """Speech comes off the speakers, so a missing console.log must not silence it."""
    engine = build_voice_engine(**{"game.console_log_path": ""})
    engine._voice = FakeListener("they are pushing b, we need help")
    await engine._tick()
    assert engine._voice.started
    assert engine._sender.sent[-1][1] is True


@pytest.mark.asyncio
async def test_a_spoken_transcript_never_puts_a_name_on_a_strat_job():
    engine = build_voice_engine()
    await engine.handle_voice("they are pushing b, we need help")
    assert engine.roster.names() == []


@pytest.mark.asyncio
async def test_a_spoken_order_is_answered_in_team_chat_even_when_strats_go_to_all_chat():
    engine = build_voice_engine()
    engine.config.strategy.enabled = True
    engine.config.strategy.reply_channel = "all"
    engine.config.strategy.round_start_only = False
    engine.game_state.player.map_name = "de_mirage"
    reply = await engine.handle_voice("what is the plan here")
    assert reply is not None
    assert engine._sender.sent
    assert all(team_only for _, team_only in engine._sender.sent)


@pytest.mark.asyncio
async def test_spoken_orders_can_be_ignored():
    engine = build_voice_engine(**{"voice.obey_commands": False})
    engine.config.strategy.enabled = True
    engine.config.strategy.round_start_only = False
    engine.game_state.player.map_name = "de_mirage"
    engine.config.voice.answer = "triggers"
    engine.config.voice.trigger_words = ["bot"]
    assert await engine.handle_voice("what is the plan here") is None


@pytest.mark.asyncio
async def test_nothing_listens_until_voice_is_turned_on():
    engine = build_engine()
    engine.config.voice.enabled = False
    await engine.pump_voice()
    assert engine._voice is None
    assert engine.voice_status()["enabled"] is False


@pytest.mark.asyncio
async def test_changing_the_voice_settings_builds_a_fresh_listener():
    engine = build_voice_engine()
    listener = engine.voice
    updated = engine.config.model_copy(deep=True)
    updated.voice.device = "some other speakers"
    await engine.apply_config(updated, persist=False)
    assert engine._voice is None
    assert engine.voice is not listener


@pytest.mark.asyncio
async def test_a_player_can_pick_the_personality_from_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    reply = await engine.handle_message(chat(sender="Gavin", text="!persona toxic"))
    assert engine.config.persona.name == "Angry and Toxic"
    assert reply is not None and reply.delivered
    assert "Angry and Toxic" in engine._sender.sent[-1][0]


@pytest.mark.asyncio
async def test_a_saved_persona_can_be_asked_for_by_name(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    engine.config.saved_personas = {
        "Danish Caster": PersonaSettings(name="Danish Caster", description="You cast the game.")
    }
    await engine.handle_message(chat(sender="Gavin", text="!persona danish"))
    assert engine.config.persona.name == "Danish Caster"


@pytest.mark.asyncio
async def test_asking_for_the_personalities_lists_them_without_changing_anything(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    before = engine.config.persona.name
    await engine.handle_message(chat(sender="Gavin", text="!persona"))
    said = " ".join(line for line, _ in engine._sender.sent)
    assert "Coach" in said and "Angry and Toxic" in said
    assert all(len(line) <= engine.config.game.chat_char_limit for line, _ in engine._sender.sent)
    assert engine.config.persona.name == before


@pytest.mark.asyncio
async def test_a_persona_nobody_has_is_answered_only_when_it_was_an_order(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    await engine.handle_message(chat(sender="Gavin", text="!persona astronaut"))
    # Not a preset, so the bot becomes exactly what was asked for.
    assert "ok, astronaut it is" in " ".join(line for line, _ in engine._sender.sent)
    assert engine.config.persona.description.startswith("You are astronaut.")
    # "be careful" is a teammate talking, so it gets an ordinary reply instead of a complaint.
    engine._sender.sent.clear()
    reply = await engine.handle_message(chat(sender="Gavin", text="be careful"))
    assert reply is not None
    assert "no persona" not in engine._sender.sent[-1][0]


@pytest.mark.asyncio
async def test_persona_orders_are_only_taken_from_the_chosen_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine(**{"strategy.listen_channel": "team"})
    before = engine.config.persona.name
    await engine.handle_message(chat(sender="enemy", text="!persona toxic"))
    assert engine.config.persona.name == before
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_persona_orders_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine(**{"strategy.obey_persona_commands": False})
    before = engine.config.persona.name
    await engine.handle_message(chat(sender="Gavin", text="!persona toxic"))
    assert engine.config.persona.name == before


@pytest.mark.asyncio
async def test_a_spoken_persona_order_is_answered_in_team_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_voice_engine()
    engine.config.strategy.reply_channel = "all"
    await engine.handle_voice("bot switch to the coach persona")
    assert engine.config.persona.name == "Coach"
    assert engine._sender.sent[-1][1] is True


def test_the_mock_backend_is_not_warmed_and_a_reply_is_not_held_back():
    import asyncio

    from cs2bot.config import AppConfig
    from cs2bot.engine import Engine

    config = AppConfig()
    config.llm.backend = "mock"
    engine = Engine(config)

    async def run():
        await engine.start()
        assert not engine.llm_loading
        assert engine.status()["llm_loading"] is False
        await engine.stop()

    asyncio.run(run())


@pytest.mark.asyncio
async def test_a_player_can_rewrite_the_personality_in_their_own_words(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    engine.config.strategy.enabled = True
    reply = await engine.handle_message(chat(sender="Gavin", text="you are now a friendly operator"))
    assert reply is not None
    assert "friendly operator" in engine.config.persona.description


@pytest.mark.asyncio
async def test_reply_with_picks_text_voice_or_both(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    said: list[str] = []

    async def fake_say(text):
        said.append(text)
        return True, "spoken"

    monkeypatch.setattr(engine.speaker, "say", fake_say)
    engine.config.behavior.cooldown_seconds = 0

    engine.config.voice.reply_with = "voice"
    assert await engine.handle_message(chat(sender="Gavin", text="what do we do now?")) is not None
    assert said == [] and len(engine._sender.sent) == 1  # all chat is always typed

    engine.last_reply_at = 0
    await engine.handle_message(chat(sender="Gavin", text="rotate?", channel=ChatChannel.TEAM))
    assert len(said) == 1 and len(engine._sender.sent) == 1

    engine.config.voice.reply_with = "all"
    engine.last_reply_at = 0
    await engine.handle_message(chat(sender="Gavin", text="where now?", channel=ChatChannel.TEAM))
    assert len(said) == 2 and len(engine._sender.sent) == 2


@pytest.mark.asyncio
async def test_the_bot_starts_a_conversation_when_it_goes_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    engine.config.initiative.enabled = True
    engine.config.initiative.chance = 1.0
    engine.config.initiative.when_quiet_seconds = 1.0
    engine.config.initiative.on_round_start = False
    engine.config.initiative.on_death = False
    engine._last_activity_at -= 5
    await engine.maybe_initiate()
    assert len(engine._sender.sent) == 1 and engine._sender.sent[-1][1] is True
    assert engine.history[-1].is_self
    # The gap stops it from doing it again straight away.
    engine._last_activity_at -= 5
    await engine.maybe_initiate()
    assert len(engine._sender.sent) == 1


@pytest.mark.asyncio
async def test_the_bot_stays_silent_on_its_own_unless_told_to(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    engine.config.initiative.when_quiet_seconds = 1.0
    engine._last_activity_at -= 5
    await engine.maybe_initiate()
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_each_model_picks_what_it_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("CS2BOT_CONFIG", str(tmp_path / "config.json"))
    engine = build_engine()
    engine.config.behavior.cooldown_seconds = 0
    llm = engine.config.llm
    llm.chat_answers_text = False
    llm.speech_enabled = False
    assert engine.listens_to_voice and not engine.answers_text
    assert await engine.handle_message(chat(sender="Gavin", text="what do we do now?")) is None
    assert engine._sender.sent == []
    llm.chat_answers_text = True
    llm.chat_answers_voice = False
    assert not engine.listens_to_voice and engine.answers_text
    assert await engine.handle_message(chat(sender="Gavin", text="what do we do now?")) is not None
    llm.chat_enabled = False
    llm.speech_enabled = True
    llm.speech_answers_text = False
    assert engine.answers_voice and not engine.answers_text


@pytest.mark.asyncio
async def test_a_dead_listener_is_reported_once_and_retried_later(monkeypatch):
    from cs2bot import engine as engine_module

    engine = build_voice_engine(**{"game.console_log_path": ""})
    listener = FakeListener("they are pushing b, we need help")
    listener.waiting = []
    listener.error = "RuntimeError: no loopback device"
    engine._voice = listener
    await engine._tick()
    await engine._tick()
    assert listener.restarts == 0
    assert engine._voice_error_logged == listener.error
    later = time.time() + engine_module.VOICE_RETRY_SECONDS + 1
    monkeypatch.setattr(engine_module.time, "time", lambda: later)
    await engine._tick()
    assert listener.restarts == 1 and listener.error == ""
    assert engine._voice_error_logged == ""


class StubSpeaker:
    def __init__(self) -> None:
        self.said: list[str] = []

    async def say(self, text: str) -> tuple[bool, str]:
        self.said.append(text)
        return True, "stub"


@pytest.mark.asyncio
async def test_typed_reply_is_reworded_and_capped_before_it_is_spoken():
    engine = build_engine(**{"voice.reply_with": "all"})
    engine.config.speech_max_words = 6
    engine._backend = StubBackend(
        ["rotate to b site, they are all pushing a long", "yo rotate b! all of them went a long, trust me"]
    )
    engine._speaker = StubSpeaker()
    reply = await engine.handle_message(chat(channel=ChatChannel.TEAM, sender="mate"))
    assert reply is not None and reply.text == "rotate to b site, they are all pushing a long"
    assert engine._speaker.said == ["yo rotate b!"]
    assert engine._backend.calls == 2


@pytest.mark.asyncio
async def test_spoken_token_budget_fits_the_word_cap():
    engine = build_engine()
    engine.config.generation.auto_from_intelligence = False
    engine.config.generation.max_tokens = 20
    assert engine._speech_params(engine._sampling_params()).max_tokens == 96
    engine.config.speech_max_words = 10
    assert engine._speech_params(engine._sampling_params()).max_tokens == 36


@pytest.mark.asyncio
async def test_a_personality_change_forgets_what_the_old_one_said():
    engine = build_engine()
    engine.history.append(chat(sender="Gavin", text="hi"))
    engine.history.append(chat(sender="SteamySlayer", text="yo", is_self=True))
    engine.recent_replies.append("yo")
    updated = engine.config.model_copy(deep=True)
    updated.persona.description = "You are a calm, polite coach."
    await engine.apply_config(updated, persist=False)
    assert [m.sender for m in engine.history] == ["Gavin"]
    assert engine.recent_replies == []


@pytest.mark.asyncio
async def test_chat_that_piles_up_behind_a_slow_reply_is_thinned_not_answered_late():
    import asyncio

    engine = build_engine(**{"behavior.reply_probability": 1.0})
    gate = asyncio.Event()
    answered: list[str] = []

    async def generate(turns, params):
        answered.append(turns[-1].content)
        await gate.wait()
        return "on it"

    engine.backend.generate = generate
    engine._reply_worker = asyncio.create_task(engine._work_replies())
    try:
        await engine._dispatch(chat(text="first"))
        await asyncio.sleep(0.01)
        assert engine.busy_replying
        for text in ("second", "third", "fourth"):
            await engine._dispatch(chat(text=text))
        await engine._dispatch(chat(text="ancient", timestamp=time.time() - 60))
        gate.set()
        while engine.busy_replying:
            await asyncio.sleep(0.01)
    finally:
        engine._reply_worker.cancel()
    assert len(answered) == 1 and "first" in answered[0]
    assert [m.text for m in engine.history if not m.is_self][-5:] == [
        "first",
        "second",
        "third",
        "fourth",
        "ancient",
    ]


@pytest.mark.asyncio
async def test_the_newest_waiting_line_is_still_answered():
    import asyncio

    engine = build_engine(**{"behavior.reply_probability": 1.0})
    gate = asyncio.Event()
    answered: list[str] = []

    async def generate(turns, params):
        answered.append(turns[-1].content)
        await gate.wait()
        return ["rotate to b now", "nice one, saving my rifle"][len(answered) - 1]

    engine.backend.generate = generate
    engine._reply_worker = asyncio.create_task(engine._work_replies())
    try:
        await engine._dispatch(chat(text="first"))
        await asyncio.sleep(0.01)
        await engine._dispatch(chat(text="second"))
        await engine._dispatch(chat(text="latest"))
        gate.set()
        while engine.busy_replying:
            await asyncio.sleep(0.01)
    finally:
        engine._reply_worker.cancel()
    assert len(answered) == 2 and "latest" in answered[1]
