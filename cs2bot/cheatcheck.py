"""Cheater check: look every other player in the match up on several stat sites and say what
each one found, one all-chat line per player.

Who is in the match comes from the game itself - `status_json` / `status` output in the console
log and Game State Integration's `allplayers` (spectating) - because those are the only places
CS2 hands out Steam IDs. The player running the bot is dropped by Steam ID and by name before
anything is looked up, so their own account is never sent anywhere.

Each source casts at most one vote per player. A source with no data on someone is not a vote
either way; the line says how many of the sources that had data flagged the player. Nothing a
stat site shows is proof: the wording is "per N/M sources", never a verdict of our own.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import CheatCheckSettings

STEAM_API = "https://api.steampowered.com"
LEETIFY_API = "https://api-public.cs-prod.leetify.com"
FACEIT_API = "https://open.faceit.com/data/v4"
CSREP_API = "https://csrep.gg/api"
CSREP_CHEAT_BANS = {"VAC", "GAME", "OVERWATCH", "AUTOFLAG", "CHEATING"}
CS2_APP_ID = 730
STEAM64_BASE = 76561197960265728
# Leetify's developer guidelines allow caching responses for at most 8 hours.
CACHE_SECONDS = 8 * 3600

_STEAM64 = re.compile(r"\b(7656119\d{10})\b")
_STEAM3 = re.compile(r"\[U:1:(\d+)\]")
_STEAM2 = re.compile(r"\bSTEAM_[0-5]:([01]):(\d+)\b")
_QUOTED_NAME = re.compile(r"'([^']+)'\s*$|\"([^\"]+)\"\s*$")
_ID_KEYS = ("steamid", "steamid64", "steam_id", "steam_id_64", "xuid", "accountid")


def to_steam64(text: str) -> str:
    """The SteamID64 in `text`, from any of the three ways CS2 prints one, or ""."""
    if found := _STEAM64.search(text):
        return found.group(1)
    if found := _STEAM3.search(text):
        return str(STEAM64_BASE + int(found.group(1)))
    if found := _STEAM2.search(text):
        return str(STEAM64_BASE + int(found.group(2)) * 2 + int(found.group(1)))
    return ""


def _id_from_value(key: str, value: Any) -> str:
    if key.casefold() not in _ID_KEYS or value in (None, "", 0, "0"):
        return ""
    if key.casefold() == "accountid" and str(value).isdigit():
        return str(STEAM64_BASE + int(value))
    return to_steam64(str(value)) or (str(value) if _STEAM64.fullmatch(str(value)) else "")


def players_in_json(data: Any) -> dict[str, str]:
    """Every `{steam id, name}` pair anywhere in a parsed `status_json` / GSI document."""
    found: dict[str, str] = {}
    if isinstance(data, dict):
        steam_id = next((sid for k, v in data.items() if (sid := _id_from_value(str(k), v))), "")
        name = data.get("name") or data.get("player_name") or data.get("nickname")
        if steam_id and isinstance(name, str) and name.strip():
            found[steam_id] = name.strip()
        for key, value in data.items():
            # GSI's `allplayers` is keyed by Steam ID rather than carrying one.
            if isinstance(value, dict) and _STEAM64.fullmatch(str(key)) and value.get("name"):
                found.setdefault(str(key), str(value["name"]).strip())
            found.update({k: v for k, v in players_in_json(value).items() if k not in found})
    elif isinstance(data, list):
        for item in data:
            found.update({k: v for k, v in players_in_json(item).items() if k not in found})
    return found


def player_in_status_line(line: str) -> tuple[str, str] | None:
    """`(steam id, name)` from one line of plain `status` output, when it carries an ID."""
    steam_id = to_steam64(line)
    if not steam_id:
        return None
    named = _QUOTED_NAME.search(line.strip())
    if not named:
        return None
    name = (named.group(1) or named.group(2) or "").strip()
    return (steam_id, name) if name else None


@dataclass
class Sighting:
    name: str
    seen_at: float


class MatchRoster:
    """The players CS2 has listed lately, keyed by SteamID64."""

    def __init__(self) -> None:
        self.players: dict[str, Sighting] = {}
        self.grew_at = float("-inf")  # monotonic time someone new was last added
        self._json: list[str] = []
        self._depth = 0

    def clear(self) -> None:
        self.players.clear()
        self.grew_at = float("-inf")
        self._json.clear()
        self._depth = 0

    def _see(self, found: dict[str, str], now: float | None = None) -> int:
        stamp = time.time() if now is None else now
        new = sum(1 for steam_id in found if steam_id not in self.players)
        if new:
            self.grew_at = time.monotonic()
        for steam_id, name in found.items():
            self.players[steam_id] = Sighting(name=name, seen_at=stamp)
        return new

    def observe_line(self, line: str, now: float | None = None) -> int:
        """Read one console line. Returns how many players it added."""
        stripped = line.strip()
        if self._depth or stripped.startswith("{"):
            self._json.append(stripped)
            self._depth += stripped.count("{") + stripped.count("[")
            self._depth -= stripped.count("}") + stripped.count("]")
            if self._depth > 0 and len(self._json) < 2000:
                return 0
            text, self._json, self._depth = "\n".join(self._json), [], 0
            try:
                return self._see(players_in_json(json.loads(text)), now)
            except ValueError:
                return 0
        found = player_in_status_line(stripped)
        return self._see(dict([found]), now) if found else 0

    def observe_gsi(self, payload: dict[str, Any], now: float | None = None) -> int:
        """Players Game State Integration names: everyone while spectating, else the one watched."""
        found = players_in_json({"allplayers": payload.get("allplayers") or {}})
        player = payload.get("player") or {}
        if player.get("steamid") and player.get("name"):
            found.setdefault(str(player["steamid"]), str(player["name"]))
        return self._see(found, now)

    def others(self, own_id: str, own_names: Iterable[str], max_age: float) -> dict[str, str]:
        """Everyone seen within `max_age` seconds, minus the player running the bot."""
        names = {n.casefold().strip() for n in own_names if n and n.strip()}
        cutoff = time.time() - max_age
        return {
            steam_id: seen.name
            for steam_id, seen in self.players.items()
            if steam_id != own_id and seen.name.casefold().strip() not in names and seen.seen_at >= cutoff
        }


@dataclass
class SourceResult:
    source: str
    has_data: bool
    flagged: bool = False
    reasons: list[str] = field(default_factory=list)
    note: str = ""  # why there is no data, for the panel


@dataclass
class PlayerReport:
    steam_id: str
    name: str
    results: list[SourceResult] = field(default_factory=list)
    checked_at: float = 0.0

    @property
    def checked(self) -> list[SourceResult]:
        return [r for r in self.results if r.has_data]

    @property
    def flagged_by(self) -> list[SourceResult]:
        return [r for r in self.results if r.flagged]

    def as_dict(self) -> dict[str, Any]:
        return {
            "steam_id": self.steam_id,
            "name": self.name,
            "flagged": len(self.flagged_by),
            "checked": len(self.checked),
            "results": [vars(r) for r in self.results],
        }


def verdict_line(report: PlayerReport, settings: CheatCheckSettings, limit: int) -> str:
    """The chat line for one player: name, verdict, the votes and what the flags were."""
    votes, checked = len(report.flagged_by), len(report.checked)
    name = report.name[:24]
    if not checked:
        line = f"{name}: no data on any source"
    elif votes >= max(1, settings.min_sources):
        line = f"{name}: cheating per {votes}/{checked} sources"
    elif votes:
        line = f"{name}: suspicious per {votes}/{checked} sources"
    else:
        return f"{name}: clean per 0/{checked} sources"[:limit]
    reasons = [reason for result in report.flagged_by for reason in result.reasons]
    while reasons:
        candidate = f"{line} ({', '.join(reasons)})"
        if len(candidate) <= limit:
            return candidate
        reasons.pop()
    return line[:limit]


def report_lines(reports: Iterable[PlayerReport], settings: CheatCheckSettings, limit: int) -> list[str]:
    """One line per player, the most flagged first; clean players left out if asked."""
    ordered = sorted(reports, key=lambda r: (-len(r.flagged_by), r.name.casefold()))
    return [
        verdict_line(report, settings, limit)
        for report in ordered
        if not settings.only_flagged or report.flagged_by
    ]


# ---- sources ----------------------------------------------------------------------------------


async def check_steam(
    client: httpx.AsyncClient, settings: CheatCheckSettings, steam_ids: list[str]
) -> dict[str, SourceResult]:
    """Valve's own records: VAC and game bans, account age, CS2 hours."""
    key = settings.steam_api_key.strip()
    if not key:
        return {sid: SourceResult("Steam", False, note="no Steam Web API key") for sid in steam_ids}
    joined = ",".join(steam_ids)
    bans_r, summaries_r = await asyncio.gather(
        client.get(f"{STEAM_API}/ISteamUser/GetPlayerBans/v1/", params={"key": key, "steamids": joined}),
        client.get(f"{STEAM_API}/ISteamUser/GetPlayerSummaries/v2/", params={"key": key, "steamids": joined}),
    )
    bans_r.raise_for_status()
    summaries_r.raise_for_status()
    bans = {str(p.get("SteamId")): p for p in bans_r.json().get("players", [])}
    summaries = {str(p.get("steamid")): p for p in summaries_r.json().get("response", {}).get("players", [])}
    hours = dict(
        zip(
            steam_ids,
            await asyncio.gather(*(_cs2_hours(client, key, sid) for sid in steam_ids)),
            strict=True,
        )
    )
    results: dict[str, SourceResult] = {}
    now = time.time()
    for sid in steam_ids:
        ban, summary = bans.get(sid), summaries.get(sid)
        if ban is None and summary is None:
            results[sid] = SourceResult("Steam", False, note="Steam has no such account")
            continue
        result = SourceResult("Steam", True)
        if ban and (ban.get("VACBanned") or int(ban.get("NumberOfVACBans") or 0)):
            result.reasons.append(f"VAC ban {int(ban.get('DaysSinceLastBan') or 0)}d ago")
        elif ban and int(ban.get("NumberOfGameBans") or 0):
            result.reasons.append(f"game ban {int(ban.get('DaysSinceLastBan') or 0)}d ago")
        created = (summary or {}).get("timecreated")
        age_days = int((now - float(created)) / 86400) if created else None
        played = hours[sid]
        if (
            age_days is not None
            and age_days < settings.new_account_days
            and played is not None
            and played < settings.new_account_hours
        ):
            result.reasons.append(f"new account {age_days}d {played}h")
        if (summary or {}).get("communityvisibilitystate") != 3:
            result.note = "private profile"
        result.flagged = bool(result.reasons)
        results[sid] = result
    return results


async def _cs2_hours(client: httpx.AsyncClient, key: str, steam_id: str) -> int | None:
    """Hours of CS2 on record, or None when the game list is private."""
    try:
        response = await client.get(
            f"{STEAM_API}/IPlayerService/GetOwnedGames/v1/",
            params={
                "key": key,
                "steamid": steam_id,
                "include_played_free_games": 1,
                "appids_filter[0]": CS2_APP_ID,
            },
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return None
    games = response.json().get("response", {}).get("games") or []
    for game in games:
        if int(game.get("appid") or 0) == CS2_APP_ID:
            return int(game.get("playtime_forever") or 0) // 60
    return None


async def check_leetify(
    client: httpx.AsyncClient, settings: CheatCheckSettings, steam_id: str
) -> SourceResult:
    """Leetify's numbers, shown the way Leetify names them, plus the bans it knows of."""
    headers = {"_leetify_key": settings.leetify_api_key.strip()} if settings.leetify_api_key.strip() else {}
    response = await client.get(f"{LEETIFY_API}/v3/profile", params={"steam64_id": steam_id}, headers=headers)
    if response.status_code == 404:
        return SourceResult("Leetify", False, note="not on Leetify")
    response.raise_for_status()
    data = response.json()
    if data.get("privacy_mode") == "private":
        return SourceResult("Leetify", False, note="private on Leetify")
    result = SourceResult("Leetify", True)
    for ban in data.get("bans") or []:
        result.reasons.append(f"{ban.get('platform') or 'platform'} ban on Leetify")
    rating, stats = data.get("rating") or {}, data.get("stats") or {}
    if int(data.get("total_matches") or 0) >= settings.leetify_min_matches:
        aim = rating.get("aim")
        if aim is not None and float(aim) >= settings.leetify_aim_at_least:
            result.reasons.append(f"Leetify Aim {round(float(aim))}")
        reaction = stats.get("reaction_time_ms")
        if reaction and float(reaction) <= settings.leetify_reaction_ms_at_most:
            result.reasons.append(f"Leetify Time to Damage {round(float(reaction))} ms")
        head = stats.get("accuracy_head")
        if head is not None and float(head) >= settings.leetify_headshot_at_least:
            result.reasons.append(f"Leetify Head Accuracy {round(float(head))}%")
    else:
        result.note = "too few Leetify matches to judge the stats"
    result.flagged = bool(result.reasons)
    return result


async def check_faceit(
    client: httpx.AsyncClient, settings: CheatCheckSettings, steam_id: str
) -> SourceResult:
    """FACEIT's anti-cheat bans on the account linked to this Steam ID."""
    key = settings.faceit_api_key.strip()
    if not key:
        return SourceResult("FACEIT", False, note="no FACEIT API key")
    headers = {"Authorization": f"Bearer {key}"}
    response = await client.get(
        f"{FACEIT_API}/players", params={"game": "cs2", "game_player_id": steam_id}, headers=headers
    )
    if response.status_code == 404:
        response = await client.get(
            f"{FACEIT_API}/players", params={"game": "csgo", "game_player_id": steam_id}, headers=headers
        )
    if response.status_code == 404:
        return SourceResult("FACEIT", False, note="no FACEIT account")
    response.raise_for_status()
    player_id = response.json().get("player_id")
    if not player_id:
        return SourceResult("FACEIT", False, note="no FACEIT account")
    bans = await client.get(f"{FACEIT_API}/players/{player_id}/bans", headers=headers)
    bans.raise_for_status()
    result = SourceResult("FACEIT", True)
    for ban in bans.json().get("items") or []:
        reason = str(ban.get("reason") or ban.get("type") or "")
        if "cheat" in reason.casefold():
            result.reasons.append("FACEIT cheating ban")
            break
    result.flagged = bool(result.reasons)
    return result


async def check_csrep(
    client: httpx.AsyncClient, settings: CheatCheckSettings, steam_ids: list[str]
) -> dict[str, SourceResult]:
    """CSRep's 0-100 Trust Score, its autoflag and the cheating bans it records, all ten at once."""
    key = settings.csrep_api_key.strip()
    if not key:
        return {sid: SourceResult("CSRep", False, note="no CSRep API key") for sid in steam_ids}
    response = await client.get(
        f"{CSREP_API}/players", params={"ids": ",".join(steam_ids)}, headers={"X-API-Key": key}
    )
    response.raise_for_status()
    body = response.json()
    if isinstance(body, dict) and body.get("status") == "ERROR":
        raise ValueError(str(body.get("message") or "CSRep error"))
    players = body.get("result") if isinstance(body, dict) else body
    found = {str(p.get("id")): p for p in players or [] if isinstance(p, dict)}
    results: dict[str, SourceResult] = {}
    for sid in steam_ids:
        player = found.get(sid)
        if player is None:
            results[sid] = SourceResult("CSRep", False, note="not on CSRep")
            continue
        result = SourceResult("CSRep", True)
        for ban in player.get("bans") or []:
            kind, source = str(ban.get("type") or "").upper(), str(ban.get("source") or "").upper()
            if ban.get("deleted_at") or kind not in CSREP_CHEAT_BANS:
                continue
            if source == "STEAM" and settings.use_steam:
                continue  # already Steam's vote
            result.reasons.append(f"{source.title() if source != 'CSREP' else 'CSRep'} {kind.lower()} ban")
        if player.get("autoflag"):
            result.reasons.append("CSRep autoflag")
        trust = (player.get("reputation") or {}).get("trust_score")
        if trust is not None and float(trust) <= settings.csrep_trust_at_most:
            result.reasons.append(f"CSRep Trust {round(float(trust))}")
        elif trust is None and not result.reasons:
            result.has_data = False
            result.note = "no CSRep Trust Score yet"
        result.reasons = list(dict.fromkeys(result.reasons))
        result.flagged = bool(result.reasons)
        results[sid] = result
    return results


def _failed(source: str, exc: Exception) -> SourceResult:
    detail = (
        f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
    )
    return SourceResult(source, False, note=f"lookup failed ({detail})")


class CheatChecker:
    """Holds the roster and the reports for the current match."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.roster = MatchRoster()
        self.reports: dict[str, PlayerReport] = {}
        self.match = ""
        self.auto_posted = False
        self.last_posted_at = float("-inf")
        self.status = "idle"
        self._transport = transport
        self._lock = asyncio.Lock()

    def new_match(self, match: str) -> None:
        if match == self.match:
            return
        self.match = match
        self.roster.clear()
        self.auto_posted = False

    def sources(self, settings: CheatCheckSettings) -> list[str]:
        wanted = [
            ("Steam", settings.use_steam),
            ("Leetify", settings.use_leetify),
            ("FACEIT", settings.use_faceit),
            ("CSRep", settings.use_csrep),
        ]
        return [name for name, on in wanted if on]

    def pending(self, players: dict[str, str]) -> list[str]:
        now = time.time()
        return [
            sid
            for sid in players
            if sid not in self.reports or now - self.reports[sid].checked_at > CACHE_SECONDS
        ]

    def current(self, players: dict[str, str]) -> list[PlayerReport]:
        return [self.reports[sid] for sid in players if sid in self.reports]

    async def scan(self, settings: CheatCheckSettings, players: dict[str, str]) -> list[PlayerReport]:
        """Look up everyone in `players` not already looked up, on every source that is on."""
        async with self._lock:
            todo = self.pending(players)
            if todo:
                self.status = f"checking {len(todo)} player(s)"
                async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
                    found = await self._lookup(client, settings, todo)
                now = time.time()
                for sid in todo:
                    self.reports[sid] = PlayerReport(sid, players[sid], found[sid], checked_at=now)
            for sid, name in players.items():
                if sid in self.reports:
                    self.reports[sid].name = name
            self.status = f"checked {len(players)} player(s)"
            return self.current(players)

    async def _lookup(
        self, client: httpx.AsyncClient, settings: CheatCheckSettings, steam_ids: list[str]
    ) -> dict[str, list[SourceResult]]:
        results: dict[str, list[SourceResult]] = {sid: [] for sid in steam_ids}
        if settings.use_steam:
            try:
                steam = await check_steam(client, settings, steam_ids)
            except (httpx.HTTPError, ValueError) as exc:
                steam = {sid: _failed("Steam", exc) for sid in steam_ids}
            for sid in steam_ids:
                results[sid].append(steam[sid])
        if settings.use_csrep:
            try:
                csrep = await check_csrep(client, settings, steam_ids)
            except (httpx.HTTPError, ValueError) as exc:
                csrep = {sid: _failed("CSRep", exc) for sid in steam_ids}
            for sid in steam_ids:
                results[sid].append(csrep[sid])
        for source, check, on in (
            ("Leetify", check_leetify, settings.use_leetify),
            ("FACEIT", check_faceit, settings.use_faceit),
        ):
            if not on:
                continue
            outcomes = await asyncio.gather(
                *(check(client, settings, sid) for sid in steam_ids), return_exceptions=True
            )
            for sid, outcome in zip(steam_ids, outcomes, strict=True):
                if isinstance(outcome, BaseException):
                    outcome = _failed(source, outcome if isinstance(outcome, Exception) else Exception())
                results[sid].append(outcome)
        return results
