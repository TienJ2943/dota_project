"""
parser_dem.py
─────────────
Parses a Dota 2 replay (.dem) by POSTing it to the odota/parser Docker
container, which returns newline-delimited JSON (NDJSON).

Setup
-----
1. Install Docker Desktop (https://www.docker.com/products/docker-desktop/)
2. Pull and start the parser container ONCE:

       docker pull odota/parser
       docker run -d -p 5600:5600 --name odota-parser odota/parser

   To start it again after a reboot:
       docker start odota-parser

3. Add to your .env (default is already correct):
       PARSER_URL=http://localhost:5600

How it works
------------
- POST the raw .dem bytes to http://localhost:5600
- The server streams back one JSON object per line
- We process the same event types as before:
    epilogue                  → match metadata + final player stats
    interval                  → per-tick snapshots (last = final state)
    DOTA_COMBATLOG_DEATH      → kill events
    DOTA_COMBATLOG_DAMAGE     → damage events
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
import urllib.error
from datetime import datetime, timezone

from dotenv import load_dotenv

from models import EventDamageRow, EventKillRow, MatchPlayerRow, MatchRow

load_dotenv()
logger = logging.getLogger(__name__)

PARSER_URL     = os.getenv("PARSER_URL", "http://localhost:5600")
PARSER_VERSION = "odota-docker-1.0"
_TICKS_PER_SEC = 30


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def parse_dem(
    dem_path: str,
) -> tuple[MatchRow, list[MatchPlayerRow], list[EventKillRow], list[EventDamageRow]]:
    """
    POST *dem_path* to the odota/parser Docker container and return
    structured match data.

    Returns
    -------
    match    : MatchRow
    players  : list[MatchPlayerRow]  (slots 0–9)
    kills    : list[EventKillRow]
    damages  : list[EventDamageRow]
    """
    lines = _post_dem(dem_path)
    return _process_lines(dem_path, lines)


# ─────────────────────────────────────────────────────────────────────────────
# HTTP POST
# ─────────────────────────────────────────────────────────────────────────────

def _post_dem(dem_path: str) -> list[str]:
    """
    Read the .dem file and POST it to the parser server.
    Returns the response body split into lines.
    """
    if not os.path.exists(dem_path):
        raise FileNotFoundError(f".dem file not found: {dem_path}")

    with open(dem_path, "rb") as f:
        dem_bytes = f.read()

    logger.debug("POSTing %s (%d bytes) to %s", dem_path, len(dem_bytes), PARSER_URL)

    req = urllib.request.Request(
        PARSER_URL,
        data=dem_bytes,
        method="POST",
        headers={"Content-Type": "application/octet-stream"},
    )

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Could not reach odota/parser at {PARSER_URL}. "
            "Is the Docker container running?\n"
            "  docker run -d -p 5600:5600 --name odota-parser odota/parser\n"
            f"Original error: {e}"
        )

    return body.splitlines()


# ─────────────────────────────────────────────────────────────────────────────
# NDJSON processor  (identical logic to the subprocess version)
# ─────────────────────────────────────────────────────────────────────────────

def _process_lines(
    dem_path: str,
    lines: list[str],
) -> tuple[MatchRow, list[MatchPlayerRow], list[EventKillRow], list[EventDamageRow]]:

    epilogue: dict = {}
    player_snapshots: dict[int, dict] = {}
    kills:   list[EventKillRow]   = []
    damages: list[EventDamageRow] = []
    kill_seq = dmg_seq = 0

    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj: dict = json.loads(raw)
        except json.JSONDecodeError:
            logger.debug("Non-JSON line skipped: %.80s", raw)
            continue

        t = obj.get("type", "")

        if t == "epilogue":
            epilogue = obj

        elif t == "interval":
            slot = obj.get("slot")
            if slot is not None:
                player_snapshots[slot] = obj

        elif t == "DOTA_COMBATLOG_DEATH":
            kills.append(EventKillRow(
                time_ms     = _ticks_to_ms(obj.get("tick", 0)),
                seq         = kill_seq,
                killer_slot = _name_to_slot(obj.get("attackername"), epilogue),
                victim_slot = _name_to_slot(obj.get("targetname"),   epilogue),
            ))
            kill_seq += 1

        elif t == "DOTA_COMBATLOG_DAMAGE":
            damages.append(EventDamageRow(
                time_ms           = _ticks_to_ms(obj.get("tick", 0)),
                seq               = dmg_seq,
                actor_slot        = _name_to_slot(obj.get("attackername"), epilogue),
                target_slot       = _name_to_slot(obj.get("targetname"),   epilogue),
                amount            = int(obj.get("value", 0)),
                damage_type       = _damage_type(obj),
                source_ability_id = obj.get("inflictor_id"),
                source_item_id    = None,
            ))
            dmg_seq += 1

    match   = _build_match(dem_path, epilogue)
    players = _build_players(epilogue, player_snapshots)

    logger.info(
        "dem  match_id=%-12s  players=%s  kills=%s  damages=%s  file=%s",
        match.match_id, len(players), len(kills), len(damages), dem_path,
    )
    return match, players, kills, damages


# ─────────────────────────────────────────────────────────────────────────────
# Builders
# ─────────────────────────────────────────────────────────────────────────────

def _build_match(dem_path: str, epilogue: dict) -> MatchRow:
    match_id  = epilogue.get("match_id") or abs(hash(dem_path)) % 10_000_000_000
    raw_start = epilogue.get("start_time")
    start_time = (
        datetime.fromtimestamp(int(raw_start), tz=timezone.utc) if raw_start else None
    )
    return MatchRow(
        match_id        = int(match_id),
        start_time      = start_time,
        duration_sec    = epilogue.get("duration"),
        radiant_win     = epilogue.get("radiant_win"),
        patch_id        = epilogue.get("patch"),
        region_id       = epilogue.get("region"),
        mode_id         = epilogue.get("game_mode"),
        lobby_type_id   = epilogue.get("lobby_type"),
        radiant_team_id = epilogue.get("radiant_team_id"),
        dire_team_id    = epilogue.get("dire_team_id"),
        dem_build       = epilogue.get("build"),
        parser_version  = PARSER_VERSION,
    )


def _build_players(epilogue: dict, snapshots: dict[int, dict]) -> list[MatchPlayerRow]:
    players_meta: list[dict] = epilogue.get("players") or []
    rows: list[MatchPlayerRow] = []

    for slot in range(10):
        meta = players_meta[slot] if slot < len(players_meta) else {}
        snap = snapshots.get(slot, {})
        rows.append(MatchPlayerRow(
            slot          = slot,
            player_id     = _steam64(meta.get("account_id")),
            team_side     = "RADIANT" if slot < 5 else "DIRE",
            hero_id       = meta.get("hero_id") or snap.get("hero_id"),
            hero_npc_name = meta.get("hero_npc_name") or meta.get("npc_name"),
            kills         = snap.get("kills",   meta.get("kills",   0)),
            deaths        = snap.get("deaths",  meta.get("deaths",  0)),
            assists       = snap.get("assists", meta.get("assists",  0)),
        ))

    return rows


# ─────────────────────────────────────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────────────────────────────────────

def _ticks_to_ms(tick: int) -> int:
    return int(tick / _TICKS_PER_SEC * 1000)


def _steam64(account_id: int | None) -> int | None:
    if account_id is None:
        return None
    return account_id + 76_561_197_960_265_728


def _name_to_slot(npc_name: str | None, epilogue: dict) -> int | None:
    if not npc_name:
        return None
    for idx, p in enumerate(epilogue.get("players") or []):
        if p.get("hero_npc_name") == npc_name or p.get("npc_name") == npc_name:
            return idx
    return None


def _damage_type(obj: dict) -> str:
    if obj.get("attackerillusion") or obj.get("targetillusion"):
        return "ILLUSION"
    inflictor: str = obj.get("inflictor", "") or ""
    if "item_" in inflictor:
        return "ITEM"
    return "PHYSICAL"
