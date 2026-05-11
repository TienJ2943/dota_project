"""
db.py
─────
Database layer for the Dota 2 pipeline.

Key additions vs the original:
  • get_or_create_player()   – resolves a SteamID64 → internal player_id,
                               inserting a new player row if needed.
  • resolve_player_ids()     – batch-resolves all players in a bundle before
                               the main upserts, so match_player FKs are valid.
  • ability_name_to_id()     – looks up ability.ability_id by name (DB-backed,
                               with a process-lifetime in-memory cache).
  • upsert_match_ingestion() – writes provenance to match_ingestion table.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set")


# ─────────────────────────────────────────────────────────────────────────────
# Connection
# ─────────────────────────────────────────────────────────────────────────────

@contextmanager
def get_conn():
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        yield conn


# ─────────────────────────────────────────────────────────────────────────────
# Player resolution
# ─────────────────────────────────────────────────────────────────────────────

def get_or_create_player(cur, steam_id64: int | None) -> int | None:
    """
    Resolve a SteamID64 to an internal player.player_id surrogate.

    - Returns None immediately for bots / anonymous players (steam_id64 is None).
    - Inserts a minimal player row on first sight of a new SteamID64.
    - Safe to call concurrently: INSERT ... ON CONFLICT DO NOTHING + SELECT.

    The raw SteamID64 is stored as TEXT in player.steam_id64 because PostgreSQL
    BIGINT tops out at ~9.2e18 and SteamID64s can reach ~7.6e17 — fits, but
    TEXT avoids any future overflow surprises.
    """
    if steam_id64 is None:
        return None

    steam_str = str(steam_id64)

    # Attempt insert (fast path for new players)
    cur.execute(
        """
        INSERT INTO player (steam_id64)
        VALUES (%(s)s)
        ON CONFLICT (steam_id64) DO NOTHING
        RETURNING player_id;
        """,
        {"s": steam_str},
    )
    row = cur.fetchone()
    if row:
        logger.debug("New player created: steam_id64=%s → player_id=%s", steam_str, row["player_id"])
        return row["player_id"]

    # Already exists — look up
    cur.execute(
        "SELECT player_id FROM player WHERE steam_id64 = %(s)s;",
        {"s": steam_str},
    )
    row = cur.fetchone()
    return row["player_id"] if row else None


def resolve_player_ids(cur, players: list) -> None:
    """
    Mutate each MatchPlayerRow in-place:
    replace the raw SteamID64 in player_id with the internal player_id surrogate.

    Must be called INSIDE a transaction, AFTER upsert_match() and BEFORE
    upsert_match_players() so that player rows exist before match_player FKs fire.
    """
    for p in players:
        p.player_id = get_or_create_player(cur, p.player_id)


# ─────────────────────────────────────────────────────────────────────────────
# Ability name → ID  (DB-backed, process-lifetime cache)
# ─────────────────────────────────────────────────────────────────────────────

_ability_name_cache: dict[str, int | None] = {}   # ability_name.lower() → ability_id
_ability_cache_loaded: bool = False


def _ensure_ability_cache(cur) -> None:
    global _ability_cache_loaded
    if _ability_cache_loaded:
        return
    cur.execute("SELECT ability_id, name FROM ability;")
    for row in cur.fetchall():
        _ability_name_cache[row["name"].lower()] = row["ability_id"]
    _ability_cache_loaded = True
    logger.debug("Ability name cache loaded: %d entries", len(_ability_name_cache))


def ability_name_to_id(cur, name: str | None) -> int | None:
    """
    Resolve an ability name like 'axe_berserkers_call' → ability_id integer.
    Returns None if not found (graceful — won't break the damage insert).
    Requires the ability table to be seeded via seed_constants.py first.
    """
    if not name:
        return None
    _ensure_ability_cache(cur)
    return _ability_name_cache.get(name.lower())


def invalidate_ability_cache() -> None:
    """Call this after re-seeding the ability table within the same process."""
    global _ability_cache_loaded
    _ability_name_cache.clear()
    _ability_cache_loaded = False


# ─────────────────────────────────────────────────────────────────────────────
# Match upsert
# ─────────────────────────────────────────────────────────────────────────────

def upsert_match(cur, match_row) -> None:
    cur.execute(
        """
        INSERT INTO matches (
            match_id, start_time, duration_sec, radiant_win,
            patch_id, region_id, mode_id, lobby_type_id,
            radiant_team_id, dire_team_id, dem_build, parser_version
        )
        VALUES (
            %(match_id)s, %(start_time)s, %(duration_sec)s, %(radiant_win)s,
            %(patch_id)s, %(region_id)s, %(mode_id)s, %(lobby_type_id)s,
            %(radiant_team_id)s, %(dire_team_id)s, %(dem_build)s, %(parser_version)s
        )
        ON CONFLICT (match_id) DO UPDATE SET
            start_time      = EXCLUDED.start_time,
            duration_sec    = EXCLUDED.duration_sec,
            radiant_win     = EXCLUDED.radiant_win,
            patch_id        = EXCLUDED.patch_id,
            region_id       = EXCLUDED.region_id,
            mode_id         = EXCLUDED.mode_id,
            lobby_type_id   = EXCLUDED.lobby_type_id,
            radiant_team_id = EXCLUDED.radiant_team_id,
            dire_team_id    = EXCLUDED.dire_team_id,
            dem_build       = EXCLUDED.dem_build,
            parser_version  = EXCLUDED.parser_version;
        """,
        {
            "match_id":        match_row.match_id,
            "start_time":      match_row.start_time,
            "duration_sec":    match_row.duration_sec,
            "radiant_win":     match_row.radiant_win,
            "patch_id":        match_row.patch_id,
            "region_id":       match_row.region_id,
            "mode_id":         match_row.mode_id,
            "lobby_type_id":   match_row.lobby_type_id,
            "radiant_team_id": match_row.radiant_team_id,
            "dire_team_id":    match_row.dire_team_id,
            "dem_build":       match_row.dem_build,
            "parser_version":  match_row.parser_version,
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# match_player upsert
# ─────────────────────────────────────────────────────────────────────────────

def upsert_match_players(cur, match_id: int, players: list) -> None:
    if not players:
        return
    cur.executemany(
        """
        INSERT INTO match_player (
            match_id, slot, player_id, team_side, hero_id, kills, deaths, assists
        )
        VALUES (
            %(match_id)s, %(slot)s, %(player_id)s, %(team_side)s, %(hero_id)s,
            %(kills)s, %(deaths)s, %(assists)s
        )
        ON CONFLICT (match_id, slot) DO UPDATE SET
            player_id = EXCLUDED.player_id,
            team_side = EXCLUDED.team_side,
            hero_id   = EXCLUDED.hero_id,
            kills     = EXCLUDED.kills,
            deaths    = EXCLUDED.deaths,
            assists   = EXCLUDED.assists;
        """,
        [
            {
                "match_id":  match_id,
                "slot":      p.slot,
                "player_id": p.player_id,   # internal surrogate after resolve_player_ids()
                "team_side": p.team_side,
                "hero_id":   p.hero_id,
                "kills":     p.kills,
                "deaths":    p.deaths,
                "assists":   p.assists,
            }
            for p in players
        ],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Event inserts
# ─────────────────────────────────────────────────────────────────────────────

def insert_event_kills(cur, match_id: int, kills: list) -> None:
    if not kills:
        return
    cur.executemany(
        """
        INSERT INTO event_kill (match_id, time_ms, seq, killer_slot, victim_slot)
        VALUES (%(match_id)s, %(time_ms)s, %(seq)s, %(killer_slot)s, %(victim_slot)s)
        ON CONFLICT DO NOTHING;
        """,
        [
            {
                "match_id":    match_id,
                "time_ms":     k.time_ms,
                "seq":         k.seq,
                "killer_slot": k.killer_slot,
                "victim_slot": k.victim_slot,
            }
            for k in kills
        ],
    )


def insert_event_damages(cur, match_id: int, damages: list) -> None:
    if not damages:
        return
    cur.executemany(
        """
        INSERT INTO event_damage (
            match_id, time_ms, seq, actor_slot, target_slot, amount,
            damage_type, source_ability_id, source_item_id
        )
        VALUES (
            %(match_id)s, %(time_ms)s, %(seq)s, %(actor_slot)s, %(target_slot)s,
            %(amount)s, %(damage_type)s, %(source_ability_id)s, %(source_item_id)s
        )
        ON CONFLICT DO NOTHING;
        """,
        [
            {
                "match_id":          match_id,
                "time_ms":           d.time_ms,
                "seq":               d.seq,
                "actor_slot":        d.actor_slot,
                "target_slot":       d.target_slot,
                "amount":            d.amount,
                "damage_type":       d.damage_type,
                "source_ability_id": d.source_ability_id,
                "source_item_id":    d.source_item_id,
            }
            for d in damages
        ],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Provenance
# ─────────────────────────────────────────────────────────────────────────────

def upsert_match_ingestion(
    cur,
    match_id: int,
    run_id: int | None = None,
    dem_file_id: int | None = None,
    combatlog_file_id: int | None = None,
    status: str = "OK",
    error_message: str | None = None,
) -> None:
    cur.execute(
        """
        INSERT INTO match_ingestion (
            match_id, run_id, dem_file_id, combatlog_file_id, status, error_message
        )
        VALUES (
            %(match_id)s, %(run_id)s, %(dem_file_id)s, %(combatlog_file_id)s,
            %(status)s, %(error_message)s
        )
        ON CONFLICT (match_id) DO UPDATE SET
            run_id            = EXCLUDED.run_id,
            dem_file_id       = EXCLUDED.dem_file_id,
            combatlog_file_id = EXCLUDED.combatlog_file_id,
            status            = EXCLUDED.status,
            error_message     = EXCLUDED.error_message,
            ingested_at       = now();
        """,
        {
            "match_id":          match_id,
            "run_id":            run_id,
            "dem_file_id":       dem_file_id,
            "combatlog_file_id": combatlog_file_id,
            "status":            status,
            "error_message":     error_message,
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# Bundle writer
# ─────────────────────────────────────────────────────────────────────────────

def write_bundle(bundle, run_id: int | None = None) -> None:
    """
    Write a fully parsed ParsedMatchBundle to the DB in a single transaction.

    Order matters for FK constraints:
      1. upsert matches
      2. resolve SteamID64s → internal player_id surrogates  (mutates bundle.players)
      3. upsert match_player
      4. insert event_kill
      5. insert event_damage
      6. upsert match_ingestion  (provenance)
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            upsert_match(cur, bundle.match)
            resolve_player_ids(cur, bundle.players)          # ← step 2
            upsert_match_players(cur, bundle.match.match_id, bundle.players)
            insert_event_kills(cur, bundle.match.match_id, bundle.kills)
            insert_event_damages(cur, bundle.match.match_id, bundle.damages)

            meta = bundle.metadata or {}
            upsert_match_ingestion(
                cur,
                match_id          = bundle.match.match_id,
                run_id            = run_id,
                dem_file_id       = meta.get("dem_file_id"),
                combatlog_file_id = meta.get("combatlog_file_id"),
                status            = "OK",
            )

        conn.commit()
