import asyncio
import json
import time

import httpx
import pytest

from cs2bot.cheatcheck import (
    CheatChecker,
    MatchRoster,
    PlayerReport,
    SourceResult,
    report_lines,
    to_steam64,
    verdict_line,
)
from cs2bot.commands import asks_for_cheaters
from cs2bot.config import AppConfig, CheatCheckSettings
from cs2bot.engine import Engine
from cs2bot.models import ChatChannel, ChatMessage, LifeState
from cs2bot.output.dry_run import DryRunSender

ME, CLEAN, BANNED = "76561198000000001", "76561198000000002", "76561198000000003"


def test_steam_ids_in_every_format_cs2_prints():
    assert to_steam64("76561198000000002") == CLEAN
    assert to_steam64("[U:1:39734274]") == str(76561197960265728 + 39734274)
    assert to_steam64("STEAM_1:1:5") == str(76561197960265728 + 11)
    assert to_steam64("no id here") == ""


def test_roster_reads_status_json_spread_over_lines_and_plain_status():
    roster = MatchRoster()
    doc = json.dumps(
        {"server": {"clients": [{"steamid64": CLEAN, "name": "alice"}, {"steamid64": ME, "name": "me"}]}},
        indent=1,
    )
    for line in doc.splitlines():
        roster.observe_line(line)
    roster.observe_line(f"  3 00:21 15 0 active 786432 [U:1:{int(BANNED) - 76561197960265728}] 'bob'")
    assert {sid: s.name for sid, s in roster.players.items()} == {CLEAN: "alice", ME: "me", BANNED: "bob"}


def test_own_account_is_never_in_the_list():
    roster = MatchRoster()
    roster.observe_gsi(
        {"allplayers": {ME: {"name": "me"}, CLEAN: {"name": "alice"}, BANNED: {"name": "Me "}}}
    )
    assert roster.others(ME, ["me"], max_age=60) == {CLEAN: "alice"}


def _report(name, *results):
    return PlayerReport("1", name, list(results))


def test_verdict_counts_sources_and_names_the_flags():
    settings = CheatCheckSettings(min_sources=2)
    steam = SourceResult("Steam", True, True, ["VAC ban 10d ago"])
    leetify = SourceResult("Leetify", True, True, ["Leetify Aim 98"])
    faceit = SourceResult("FACEIT", True)
    assert verdict_line(_report("bob", steam, leetify, faceit), settings, 221) == (
        "bob: cheating per 2/3 sources (VAC ban 10d ago, Leetify Aim 98)"
    )
    assert verdict_line(_report("al", steam, faceit), settings, 221).startswith("al: suspicious per 1/2")
    assert verdict_line(_report("cl", faceit), settings, 221) == "cl: clean per 0/1 sources"
    assert (
        verdict_line(_report("nd", SourceResult("FACEIT", False)), settings, 221)
        == "nd: no data on any source"
    )
    assert len(verdict_line(_report("bob", steam, leetify), settings, 30)) <= 30


def test_one_line_per_player_most_flagged_first():
    settings = CheatCheckSettings()
    flagged = _report("zed", SourceResult("Steam", True, True, ["game ban 3d ago"]))
    clean = _report("amy", SourceResult("Steam", True))
    assert report_lines([clean, flagged], settings, 221) == [
        "zed: suspicious per 1/1 sources (game ban 3d ago)",
        "amy: clean per 0/1 sources",
    ]
    settings.only_flagged = True
    assert len(report_lines([clean, flagged], settings, 221)) == 1


def test_only_the_bang_form_is_the_command():
    words = ["cheaters"]
    assert asks_for_cheaters("!cheaters", words)
    assert asks_for_cheaters(".Cheaters?", words)
    assert not asks_for_cheaters("they are all cheaters", words)
    assert not asks_for_cheaters("cheaters", words)


def _fake_sites(request: httpx.Request) -> httpx.Response:
    url, params = str(request.url), request.url.params
    if "GetPlayerBans" in url:
        ids = params["steamids"].split(",")
        return httpx.Response(
            200,
            json={
                "players": [
                    {
                        "SteamId": sid,
                        "VACBanned": sid == BANNED,
                        "NumberOfVACBans": int(sid == BANNED),
                        "NumberOfGameBans": 0,
                        "DaysSinceLastBan": 40,
                    }
                    for sid in ids
                ]
            },
        )
    if "GetPlayerSummaries" in url:
        ids = params["steamids"].split(",")
        return httpx.Response(
            200,
            json={
                "response": {
                    "players": [
                        {
                            "steamid": sid,
                            "communityvisibilitystate": 3,
                            "timecreated": time.time() - 5 * 365 * 86400,
                        }
                        for sid in ids
                    ]
                }
            },
        )
    if "GetOwnedGames" in url:
        return httpx.Response(200, json={"response": {"games": [{"appid": 730, "playtime_forever": 60000}]}})
    if "leetify" in url:
        if params["steam64_id"] == CLEAN:
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "privacy_mode": "public",
                "total_matches": 50,
                "bans": [],
                "rating": {"aim": 99},
                "stats": {"reaction_time_ms": 600},
            },
        )
    if "csrep" in url:
        assert request.headers["X-API-Key"] == "c"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "result": [
                    {
                        "id": BANNED,
                        "reputation": {"trust_score": 12},
                        "autoflag": {"id": "a"},
                        "bans": [
                            {"source": "STEAM", "type": "VAC"},
                            {"source": "CSREP", "type": "OVERWATCH"},
                        ],
                    },
                    {"id": CLEAN, "reputation": {"trust_score": 91}, "bans": []},
                ],
            },
        )
    if url.endswith("/bans"):
        return httpx.Response(200, json={"items": [{"reason": "cheating"}]})
    if "faceit" in url:
        if params.get("game_player_id") == BANNED:
            return httpx.Response(200, json={"player_id": "fp1"})
        return httpx.Response(404)
    raise AssertionError(url)


@pytest.mark.asyncio
async def test_scan_asks_every_source_and_never_about_me():
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return _fake_sites(request)

    checker = CheatChecker(transport=httpx.MockTransport(handler))
    settings = CheatCheckSettings(enabled=True, steam_api_key="k", faceit_api_key="f", csrep_api_key="c")
    checker.roster.observe_gsi(
        {"allplayers": {ME: {"name": "me"}, CLEAN: {"name": "amy"}, BANNED: {"name": "bob"}}}
    )
    players = checker.roster.others(ME, ["me"], max_age=60)
    reports = await checker.scan(settings, players)
    assert not any(ME in url for url in asked)
    lines = report_lines(reports, settings, 221)
    assert lines[0] == (
        "bob: cheating per 4/4 sources (VAC ban 40d ago, CSRep overwatch ban, CSRep autoflag, "
        "CSRep Trust 12, Leetify Aim 99, FACEIT cheating ban)"
    )
    assert lines[1] == "amy: clean per 0/2 sources"
    asked.clear()
    await checker.scan(settings, players)
    assert asked == []  # cached


@pytest.mark.asyncio
async def test_a_failing_site_is_no_data_not_a_crash():
    checker = CheatChecker(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    settings = CheatCheckSettings(enabled=True, steam_api_key="k", faceit_api_key="f", csrep_api_key="c")
    [report] = await checker.scan(settings, {CLEAN: "amy"})
    assert report.checked == []
    assert all("HTTP 503" in r.note for r in report.results)


def _engine(enabled: bool) -> Engine:
    config = AppConfig(enabled=True)
    config.llm.backend = "mock"
    config.game.output_backend = "dry_run"
    config.cheat_check.enabled = enabled
    config.cheat_check.use_steam = config.cheat_check.use_faceit = config.cheat_check.use_csrep = False
    engine = Engine(config, seed=7)
    engine._sender = DryRunSender()
    engine.cheats = CheatChecker(transport=httpx.MockTransport(_fake_sites))
    engine.game_state.update({"provider": {"steamid": ME}, "player": {"steamid": ME, "name": "me"}})
    engine.cheats.roster.observe_gsi({"allplayers": {ME: {"name": "me"}, BANNED: {"name": "bob"}}})
    return engine


def _cheaters(**kwargs) -> ChatMessage:
    return ChatMessage(
        raw="raw",
        sender="me",
        text="!cheaters",
        channel=ChatChannel.TEAM,
        sender_state=LifeState.ALIVE,
        is_self=True,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_bang_cheaters_posts_one_all_chat_line_per_other_player():
    engine = _engine(enabled=True)
    await engine.handle_message(_cheaters())
    assert engine._cheat_task is not None
    await asyncio.wait_for(engine._cheat_task, 10)
    assert engine.sender.sent == [("bob: suspicious per 1/1 sources (Leetify Aim 99)", False)]


@pytest.mark.asyncio
async def test_switched_off_means_no_lookups_and_no_posts():
    engine = _engine(enabled=False)
    await engine.handle_message(_cheaters())
    await engine.maybe_check_cheaters()
    assert engine._cheat_task is None
    assert engine.sender.sent == []
    assert (await engine.post_cheat_list())[0] is False


@pytest.mark.asyncio
async def test_auto_post_once_everyone_is_looked_up():
    engine = _engine(enabled=True)
    engine.config.cheat_check.auto_post = True
    engine.config.cheat_check.probe_seconds = 0
    await engine.maybe_check_cheaters()
    await asyncio.wait_for(engine._cheat_task, 10)
    engine.cheats.roster.grew_at = time.monotonic() - 60
    await engine.maybe_check_cheaters()
    await engine.maybe_check_cheaters()
    assert len(engine.sender.sent) == 1
