import pytest

from cs2bot import playbook
from cs2bot.config import AppConfig
from cs2bot.engine import Engine
from cs2bot.models import ChatChannel, ChatMessage, LifeState, Team
from cs2bot.output.dry_run import DryRunSender


def build_engine(map_name: str = "de_mirage", team: Team = Team.T, **overrides) -> Engine:
    config = AppConfig(enabled=True)
    config.llm.backend = "mock"
    config.game.output_backend = "dry_run"
    config.behavior.cooldown_seconds = 0
    config.behavior.reply_delay = 0
    config.strategy.in_character = False
    for path, value in overrides.items():
        section, field = path.split(".")
        setattr(getattr(config, section), field, value)
    engine = Engine(config, seed=11)
    engine._sender = DryRunSender()
    engine.game_state.player = engine.game_state.player.model_copy(
        update={"map_name": map_name, "team": team, "round_phase": "freezetime"}
    )
    return engine


def chat(text: str, channel: ChatChannel = ChatChannel.TEAM) -> ChatMessage:
    return ChatMessage(
        raw="raw", sender="Gavin", text=text, channel=channel, sender_state=LifeState.ALIVE
    )


def playbook_lines(map_name: str, side: Team, names: list[str] | None = None) -> set[str]:
    return {
        line
        for s in playbook.strategies_for(map_name, side)
        for line in playbook.call_lines(s, names=names or [])
    }


@pytest.mark.asyncio
async def test_answers_a_strat_request_with_a_real_call():
    engine = build_engine()
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None and reply.delivered
    # Gavin asked in team chat, so he is a known teammate and gets the first job by name.
    assert set(reply.text.split("\n")) <= playbook_lines("de_mirage", Team.T, ["Gavin"])


@pytest.mark.asyncio
async def test_the_whole_strat_is_said_over_several_chat_lines():
    engine = build_engine()
    reply = await engine.handle_message(chat("!strat a"))
    assert reply is not None

    lines = [text for text, _ in engine._sender.sent]
    assert len(lines) > 1
    assert reply.text == "\n".join(lines)
    assert all(len(line) <= engine.config.game.chat_char_limit for line in lines)


@pytest.mark.asyncio
async def test_the_line_limit_is_respected():
    engine = build_engine(**{"strategy.max_lines": 2})
    await engine.handle_message(chat("strat?"))
    assert len(engine._sender.sent) == 2


@pytest.mark.asyncio
async def test_a_failed_line_stops_the_rest_of_the_strat():
    engine = build_engine()

    async def refuse(text: str, team_only: bool = False):
        engine._sender.sent.append((text, team_only))
        return False, "CS2 is not the focused window"

    engine._sender.send = refuse  # type: ignore[method-assign]
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None and not reply.delivered
    assert len(engine._sender.sent) == 1


@pytest.mark.asyncio
async def test_the_call_matches_the_side_we_are_on():
    engine = build_engine(team=Team.CT)
    reply = await engine.handle_message(chat("!strat"))
    assert reply is not None
    assert set(reply.text.split("\n")) <= playbook_lines("de_mirage", Team.CT, ["Gavin"])


@pytest.mark.asyncio
async def test_the_jobs_go_to_the_teammates_who_have_talked_in_team_chat():
    engine = build_engine()
    await engine.handle_message(chat("nice one"))  # Gavin
    await engine.handle_message(
        ChatMessage(raw="raw", sender="kenny", text="gg", channel=ChatChannel.TEAM)
    )
    # An enemy in all chat is not a teammate and must never be given a job.
    await engine.handle_message(
        ChatMessage(raw="raw", sender="Rat", text="ez", channel=ChatChannel.ALL)
    )
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None

    jobs = reply.text.split("\n")[1:]
    # Newest voice first, so whoever asked for the strat is the one given the first job.
    assert jobs[0].startswith("Gavin ") and jobs[1].startswith("kenny ")
    assert jobs[2].startswith("P3 ")
    assert "Rat" not in reply.text


@pytest.mark.asyncio
async def test_names_can_be_turned_off():
    engine = build_engine(**{"strategy.name_players": False})
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None
    assert reply.text.split("\n")[1].startswith("P1 ")


@pytest.mark.asyncio
async def test_the_asked_for_site_is_honoured():
    engine = build_engine(map_name="de_inferno")
    reply = await engine.handle_message(chat("!strat b"))
    assert reply is not None and "B" in reply.text.upper()


@pytest.mark.asyncio
async def test_unknown_map_still_gets_a_generic_call():
    engine = build_engine(map_name="")
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None and reply.delivered


@pytest.mark.asyncio
async def test_orders_from_the_wrong_channel_are_ignored():
    engine = build_engine(**{"strategy.listen_channel": "team"})
    assert await engine.handle_message(chat("strat?", ChatChannel.ALL)) is None
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_the_call_goes_to_team_chat_even_when_all_chat_asked():
    engine = build_engine(**{"strategy.listen_channel": "both"})
    await engine.handle_message(chat("strat?", ChatChannel.ALL))
    assert engine._sender.sent and all(team_only for _, team_only in engine._sender.sent)


@pytest.mark.asyncio
async def test_round_start_only_refuses_mid_round():
    engine = build_engine(**{"strategy.round_start_only": True})
    engine.game_state.player = engine.game_state.player.model_copy(
        update={"round_phase": "live", "updated_at": 1e18}
    )
    engine._round_started_at = float("-inf")
    assert await engine.handle_message(chat("strat?")) is None
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_quiet_shuts_the_bot_up_and_talk_brings_it_back():
    engine = build_engine()
    assert await engine.handle_message(chat("!quiet")) is None
    assert engine.quiet
    assert await engine.handle_message(chat("nice shot")) is None
    assert not engine._sender.sent

    await engine.handle_message(chat("!talk"))
    assert not engine.quiet
    reply = await engine.handle_message(chat("nice shot"))
    assert reply is not None and reply.delivered


@pytest.mark.asyncio
async def test_strategy_mode_off_leaves_a_strat_request_to_the_model():
    engine = build_engine(**{"strategy.enabled": False})
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None
    assert not set(reply.text.split("\n")) <= playbook_lines("de_mirage", Team.T)


@pytest.mark.asyncio
async def test_switching_strats_off_stops_them_and_hides_the_old_calls_from_the_model():
    engine = build_engine()
    await engine.handle_message(chat("strat?"))
    called = [text for text, _ in engine._sender.sent]
    for line in called:  # CS2 echoes each line back into the log
        await engine.handle_message(chat(line).model_copy(update={"sender": "me"}))
    assert any(m.text in called and m.is_self for m in engine.history)

    off = engine.config.model_copy(deep=True)
    off.strategy.enabled = False
    await engine.apply_config(off, persist=False)
    assert not any(m.text in called for m in engine.history)
    assert not set(called) & set(engine.recent_replies)

    engine._sender.sent.clear()
    await engine.maybe_call_strategy()
    assert await engine.handle_message(chat("!strat a")) is not None
    assert not set(text for text, _ in engine._sender.sent) & playbook_lines("de_mirage", Team.T, ["Gavin"])


@pytest.mark.asyncio
async def test_a_call_half_said_when_strats_go_off_stops_there():
    engine = build_engine()
    sent: list[str] = []

    async def send(text: str, team_only: bool = True) -> tuple[bool, str]:
        sent.append(text)
        engine.config.strategy.enabled = False
        return True, ""

    engine._sender.send = send
    reply = await engine.handle_message(chat("!strat a"))
    assert reply is not None and not reply.delivered
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_calling_every_round_fires_once_per_round():
    engine = build_engine(**{"strategy.call_every_round": True})
    engine.game_state.player = engine.game_state.player.model_copy(update={"round_number": 4})
    await engine.maybe_call_strategy()
    said = len(engine._sender.sent)
    assert said
    await engine.maybe_call_strategy()
    assert len(engine._sender.sent) == said

    engine.game_state.player = engine.game_state.player.model_copy(update={"round_number": 5})
    await engine.maybe_call_strategy()
    assert len(engine._sender.sent) > said


@pytest.mark.asyncio
async def test_no_unprompted_call_outside_freezetime():
    engine = build_engine(**{"strategy.call_every_round": True})
    engine.game_state.player = engine.game_state.player.model_copy(update={"round_phase": "live"})
    await engine.maybe_call_strategy()
    assert not engine._sender.sent


@pytest.mark.asyncio
async def test_the_same_call_is_not_made_twice_in_a_row():
    engine = build_engine()
    first = await engine.handle_message(chat("strat?"))
    second = await engine.handle_message(chat("strat?"))
    assert first is not None and second is not None
    assert first.text != second.text


@pytest.mark.asyncio
async def test_in_character_calls_go_through_the_model():
    engine = build_engine(**{"strategy.in_character": True})
    reply = await engine.handle_message(chat("strat?"))
    assert reply is not None and reply.delivered
    assert not set(reply.text.split("\n")) <= playbook_lines("de_mirage", Team.T)
