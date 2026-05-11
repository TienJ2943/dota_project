"""
load_experiment.py
──────────────────
Loads all experiment CSVs into the PostgreSQL experiment schema.

Usage
-----
    python load_experiment.py --combatlog-dir C:/path/to/csvs --tcp-dir C:/path/to/csvs

Or if both combatlog and tcp CSVs are in the same folder:
    python load_experiment.py --dir C:/path/to/csvs

File discovery
--------------
The script auto-discovers files by their suffix pattern:
    combatlog_*_abilities.csv
    combatlog_*_blocks.csv
    combatlog_*_combat.csv
    combatlog_*_economy.csv
    combatlog_*_events.csv
    tcp_client_log_*_latency_intervals.csv
    tcp_client_log_*_latency_timeline.csv
    tcp_client_log_*_server_actions.csv
    tcp_client_log_*_events.csv

Load order
----------
1. exp_session           (one row, created from metadata)
2. exp_latency_interval  (tcp latency_intervals.csv — needed for interval_id joins)
3. exp_latency_timeline  (tcp latency_timeline.csv)
4. exp_server_action     (tcp server_actions.csv)
5. exp_session_event     (tcp events.csv)
6. exp_combat_event      (combatlog_*_combat.csv — interval_id resolved by wallclock)
7. exp_economy_event     (combatlog_*_economy.csv — interval_id resolved by wallclock)
8. exp_ability_event     (combatlog_*_abilities.csv — no wallclock, interval_id=None)
9. exp_block_event       (combatlog_*_blocks.csv — interval_id by timestamp_sec offset)
10. exp_raw_event        (combatlog_*_events.csv — JSONB, loaded last, largest file)
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from altair import value
from dotenv import load_dotenv

from db import get_conn

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

BATCH_SIZE = 500   # rows per executemany call


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _str(v: str) -> str | None:
    s = v.strip()
    return s if s else None


def _int(v: str) -> int | None:
    s = v.strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _float(v: str) -> float | None:
    s = v.strip()
    if not s:
        return None
    try:
        return float(s)
    except (ValueError, TypeError):
        return None


def _bool(v: str) -> bool | None:
    s = v.strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no"):
        return False
    return None


def _ts(v: str) -> str | None:
    """Return ISO timestamp string or None. Handles both wallclock and game-time."""
    s = v.strip()
    if not s:
        return None
    # Already a proper datetime string
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return None


def _inet(v: str) -> str | None:
    s = v.strip()
    return s if s else None


def _parse_list(v: str, cast=int) -> list | None:
    """Parse '[20, 40, 60]' or "['A', 'B']" into a Python list."""
    s = v.strip()
    if not s:
        return None
    try:
        result = ast.literal_eval(s)
        if isinstance(result, list):
            return [cast(x) for x in result]
    except Exception:
        pass
    return None


def _read_csv(path: Path) -> tuple[list[str], list[dict]]:
    """Read CSV, return (headers, rows_as_dicts)."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        for row in reader:
            rows.append(row)
    return list(headers), rows


def _insert_batch(cur, sql: str, batch: list[dict]) -> None:
    if batch:
        cur.executemany(sql, batch)


def _game_ts_to_seconds(ts: str) -> float | None:
    """Convert '00:04:54.500' → total seconds (294.5)."""
    if not ts:
        return None
    m = re.match(r"(\d+):(\d+):(\d+)\.(\d+)", ts.strip())
    if not m:
        return None
    h, mn, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return h * 3600 + mn * 60 + s + ms / 1000.0

def remove_null_bytes(value):
            if value is None:
                return None

            if isinstance(value, str):
                return value.replace("\x00", "")

            if isinstance(value, dict):
                return {k: remove_null_bytes(v) for k, v in value.items()}

            if isinstance(value, list):
                return [remove_null_bytes(v) for v in value]

            return value

def infer_wallclock_offset(game_start_wallclock: datetime | None, intervals: list[dict]) -> timedelta | None:
    """
    Detect offset between combatlog wallclock and latency interval wallclock.
    Example:
      first combat event = 15:17:15.324
      first interval     = 15:12:20.844
      offset             = 00:04:54.480
    """
    if not game_start_wallclock or not intervals:
        return None

    first_interval_start = None

    for iv in intervals:
        if iv.get("start_time"):
            first_interval_start = iv["start_time"]
            break

    if not first_interval_start:
        return None

    if game_start_wallclock.tzinfo is None:
        game_start_wallclock = game_start_wallclock.replace(tzinfo=timezone.utc)

    if first_interval_start.tzinfo is None:
        first_interval_start = first_interval_start.replace(tzinfo=timezone.utc)

    offset = game_start_wallclock - first_interval_start
    logger.info("Detected wallclock offset: %s", offset)

    return offset

# ─────────────────────────────────────────────────────────────────────────────
# File discovery
# ─────────────────────────────────────────────────────────────────────────────

def discover_files(dirs: list[Path]) -> dict[str, Path | None]:
    """
    Scan directories and match files to their roles by suffix pattern.
    Returns a dict of role → Path (or None if not found).
    """
    patterns = {
        "combat":               re.compile(r"combatlog_.*_combat\.csv$"),
        "abilities":            re.compile(r"combatlog_.*_abilities\.csv$"),
        "economy":              re.compile(r"combatlog_.*_economy\.csv$"),
        "blocks":               re.compile(r"combatlog_.*_blocks\.csv$"),
        "combatlog_events":     re.compile(r"combatlog_.*_events\.csv$"),
        "latency_intervals":    re.compile(r"tcp_client_log_.*_latency_intervals\.csv$"),
        "latency_timeline":     re.compile(r"tcp_client_log_.*_latency_timeline\.csv$"),
        "server_actions":       re.compile(r"tcp_client_log_.*_server_actions\.csv$"),
        "tcp_events":           re.compile(r"tcp_client_log_.*_events\.csv$"),
    }

    found: dict[str, Path | None] = {k: None for k in patterns}

    for d in dirs:
        for f in sorted(d.glob("*.csv")):
            for role, pat in patterns.items():
                if pat.search(f.name) and found[role] is None:
                    found[role] = f
                    logger.info("  %-25s → %s", role, f.name)

    return found


# ─────────────────────────────────────────────────────────────────────────────
# Step 1 — exp_session
# ─────────────────────────────────────────────────────────────────────────────

def create_session(cur, files: dict[str, Path | None]) -> int:
    """Insert one exp_session row and return session_id."""
    # Extract date from filename e.g. combatlog_08042026_combat.csv → 2026-04-08
    session_date = date.today()
    combatlog_file = ""
    tcp_log_file = None

    if files.get("combat"):
        combatlog_file = files["combat"].name
        m = re.search(r"(\d{2})(\d{2})(\d{4})", files["combat"].name)
        if m:
            session_date = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    if files.get("tcp_events"):
        tcp_log_file = files["tcp_events"].name

    cur.execute(
        """
        INSERT INTO exp_session (session_date, combatlog_file, tcp_log_file)
        VALUES (%(d)s, %(c)s, %(t)s)
        RETURNING session_id;
        """,
        {"d": session_date, "c": combatlog_file, "t": tcp_log_file},
    )
    row = cur.fetchone()
    session_id = row["session_id"]
    logger.info("Created exp_session session_id=%s date=%s", session_id, session_date)
    return session_id


# ─────────────────────────────────────────────────────────────────────────────
# Step 2 — exp_latency_interval
# ─────────────────────────────────────────────────────────────────────────────

def load_latency_intervals(cur, session_id: int, path: Path) -> list[dict]:
    """
    Load latency intervals and return them as dicts (with interval_id)
    for use in the interval resolution step.
    """
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        batch.append({
            "session_id":   session_id,
            "team":         _str(r.get("team", "")),
            "latency_ms":   _int(r.get("latency_ms", "")),
            "start_time":   _ts(r.get("start_time", "")),
            "end_time":     _ts(r.get("end_time", "")),
            "duration_sec": _float(r.get("duration_sec", "")),
            "status":       _str(r.get("status", "")),
            "mode":         _str(r.get("mode", "")),
            "cycle":        _int(r.get("cycle", "")),
        })

    cur.executemany(
        """
        INSERT INTO exp_latency_interval
            (session_id, team, latency_ms, start_time, end_time,
             duration_sec, status, mode, cycle)
        VALUES
            (%(session_id)s, %(team)s, %(latency_ms)s, %(start_time)s, %(end_time)s,
             %(duration_sec)s, %(status)s, %(mode)s, %(cycle)s)
        """,
        batch,
    )
    logger.info("  exp_latency_interval: %d rows", len(batch))

    # Fetch back with IDs for interval resolution
    cur.execute(
        "SELECT * FROM exp_latency_interval WHERE session_id = %s ORDER BY start_time;",
        (session_id,),
    )
    return cur.fetchall()


def resolve_interval_id(
    wallclock: str | None,
    intervals: list[dict],
    wallclock_offset: timedelta | None = None,
) -> int | None:
    """
    Given a wallclock timestamp string, find which latency interval it falls in.
    Returns interval_id or None.
    """
    if not wallclock:
        return None
    try:
        ts = datetime.fromisoformat(wallclock.strip())
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except Exception:
        return None
    
    if wallclock_offset:
        ts = ts - wallclock_offset

    for iv in intervals:
        start = iv["start_time"]
        end   = iv["end_time"]
        if not start or not end:
            continue

        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)

        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)

        if start <= ts < end:
            return iv["interval_id"]
    
    return None


def resolve_interval_id_by_sec(
    timestamp_sec: float | None,
    game_start_wallclock: datetime | None,
    intervals: list[dict],
) -> int | None:
    """
    For block events that only have timestamp_sec (game clock seconds),
    estimate the wallclock time using the game start time and resolve.
    """
    if timestamp_sec is None or game_start_wallclock is None:
        return None
    from datetime import timedelta
    wc = game_start_wallclock + timedelta(seconds=timestamp_sec)
    wc_str = wc.isoformat()
    return resolve_interval_id(wc_str, intervals)


# ─────────────────────────────────────────────────────────────────────────────
# Step 3 — exp_latency_timeline
# ─────────────────────────────────────────────────────────────────────────────

def load_latency_timeline(cur, session_id: int, path: Path) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        batch.append({
            "session_id":    session_id,
            "ts":            _ts(r.get("timestamp", "")),
            "event_type":    _str(r.get("event_type", "")),
            "mode":          _str(r.get("mode", "")),
            "cycle":         _int(r.get("cycle", "")),
            "team":          _str(r.get("team", "")),
            "latency_ms":    _int(r.get("latency_ms", "")),
            "duration_sec":  _float(r.get("duration_sec", "")),
            "status":        _str(r.get("status", "")),
            "latency_values": _parse_list(r.get("latency_values", ""), int),
            "teams":         _parse_list(r.get("teams", ""), str),
            "message":       _str(r.get("message", "")),
        })

    cur.executemany(
        """
        INSERT INTO exp_latency_timeline
            (session_id, ts, event_type, mode, cycle, team, latency_ms,
             duration_sec, status, latency_values, teams, message)
        VALUES
            (%(session_id)s, %(ts)s, %(event_type)s, %(mode)s, %(cycle)s,
             %(team)s, %(latency_ms)s, %(duration_sec)s, %(status)s,
             %(latency_values)s, %(teams)s, %(message)s)
        """,
        batch,
    )
    logger.info("  exp_latency_timeline: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 4 — exp_server_action
# ─────────────────────────────────────────────────────────────────────────────

def load_server_actions(cur, session_id: int, path: Path) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        batch.append({
            "session_id":  session_id,
            "ts":          _ts(r.get("timestamp", "")),
            "event_type":  _str(r.get("event_type", "")),
            "server_ip":   _inet(r.get("server_ip", "")),
            "server_port": _int(r.get("server_port", "")),
            "team":        _str(r.get("team", "")),
            "command":     _str(r.get("command", "")),
            "latency_ms":  _int(r.get("latency_ms", "")),
            "response":    _str(r.get("response", "")),
            "message":     _str(r.get("message", "")),
        })

    cur.executemany(
        """
        INSERT INTO exp_server_action
            (session_id, ts, event_type, server_ip, server_port,
             team, command, latency_ms, response, message)
        VALUES
            (%(session_id)s, %(ts)s, %(event_type)s, %(server_ip)s, %(server_port)s,
             %(team)s, %(command)s, %(latency_ms)s, %(response)s, %(message)s)
        """,
        batch,
    )
    logger.info("  exp_server_action: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 5 — exp_session_event
# ─────────────────────────────────────────────────────────────────────────────

def load_session_events(cur, session_id: int, path: Path) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        batch.append({
            "session_id":   session_id,
            "ts":           _ts(r.get("timestamp", "")),
            "logger":       _str(r.get("logger", "")),
            "category":     _str(r.get("category", "")),
            "event_type":   _str(r.get("event_type", "")),
            "command_text": _str(r.get("command_text", "")),
            "mode":         _str(r.get("mode", "")),
            "cycle":        _int(r.get("cycle", "")),
            "team":         _str(r.get("team", "")),
            "server_ip":    _inet(r.get("server_ip", "")),
            "server_port":  _int(r.get("server_port", "")),
            "latency_ms":   _int(r.get("latency_ms", "")),
            "duration_sec": _float(r.get("duration_sec", "")),
            "status":       _str(r.get("status", "")),
            "response":     _str(r.get("response", "")),
            "message":      _str(r.get("message", "")),
        })

    for i in range(0, len(batch), BATCH_SIZE):
        cur.executemany(
            """
            INSERT INTO exp_session_event
                (session_id, ts, logger, category, event_type, command_text,
                 mode, cycle, team, server_ip, server_port, latency_ms,
                 duration_sec, status, response, message)
            VALUES
                (%(session_id)s, %(ts)s, %(logger)s, %(category)s, %(event_type)s,
                 %(command_text)s, %(mode)s, %(cycle)s, %(team)s, %(server_ip)s,
                 %(server_port)s, %(latency_ms)s, %(duration_sec)s, %(status)s,
                 %(response)s, %(message)s)
            """,
            batch[i:i + BATCH_SIZE],
        )
    logger.info("  exp_session_event: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 6 — exp_combat_event
# ─────────────────────────────────────────────────────────────────────────────

def load_combat(cur, session_id: int, path: Path, intervals: list[dict], wallclock_offset: timedelta | None) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        wc = _ts(r.get("event_wallclock", ""))
        batch.append({
            "session_id":       session_id,
            "interval_id":      resolve_interval_id(wc, intervals, wallclock_offset),
            "game_timestamp":   _str(r.get("timestamp", "")),
            "event_wallclock":  wc,
            "event_type":       _str(r.get("event", "")),
            "source":           _str(r.get("source", "")),
            "value":            _int(r.get("value", "")),
            "unit":             _str(r.get("unit", "")),
            "hp_before":        _int(r.get("hp_before", "")),
            "hp_after":         _int(r.get("hp_after", "")),
            "actor":            _str(r.get("actor", "")),
            "actor_team":       _str(r.get("actor_team", "")),
            "actor_latency_ms": _int(r.get("actor_latency_ms", "")),
            "actor_steamid":    _int(r.get("actor_steamid", "")),
            "actor_steam_name": _str(r.get("actor_steam_name", "")),
            "actor_ip":         _inet(r.get("actor_ip", "")),
            "actor_is_bot":     _bool(r.get("actor_is_bot", "")),
            "target":           _str(r.get("target", "")),
            "target_team":      _str(r.get("target_team", "")),
            "target_latency_ms":_int(r.get("target_latency_ms", "")),
            "target_steamid":   _int(r.get("target_steamid", "")),
            "target_steam_name":_str(r.get("target_steam_name", "")),
            "target_ip":        _inet(r.get("target_ip", "")),
            "target_is_bot":    _bool(r.get("target_is_bot", "")),
        })

    for i in range(0, len(batch), BATCH_SIZE):
        cur.executemany(
            """
            INSERT INTO exp_combat_event
                (session_id, interval_id, game_timestamp, event_wallclock,
                 event_type, source, value, unit, hp_before, hp_after,
                 actor, actor_team, actor_latency_ms, actor_steamid,
                 actor_steam_name, actor_ip, actor_is_bot,
                 target, target_team, target_latency_ms, target_steamid,
                 target_steam_name, target_ip, target_is_bot)
            VALUES
                (%(session_id)s, %(interval_id)s, %(game_timestamp)s, %(event_wallclock)s,
                 %(event_type)s, %(source)s, %(value)s, %(unit)s, %(hp_before)s, %(hp_after)s,
                 %(actor)s, %(actor_team)s, %(actor_latency_ms)s, %(actor_steamid)s,
                 %(actor_steam_name)s, %(actor_ip)s, %(actor_is_bot)s,
                 %(target)s, %(target_team)s, %(target_latency_ms)s, %(target_steamid)s,
                 %(target_steam_name)s, %(target_ip)s, %(target_is_bot)s)
            """,
            batch[i:i + BATCH_SIZE],
        )
    logger.info("  exp_combat_event: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 7 — exp_economy_event
# ─────────────────────────────────────────────────────────────────────────────

def load_economy(cur, session_id: int, path: Path, intervals: list[dict], wallclock_offset: timedelta | None) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        wc = _ts(r.get("event_wallclock", ""))
        batch.append({
            "session_id":       session_id,
            "interval_id":      resolve_interval_id(wc, intervals, wallclock_offset),
            "game_timestamp":   _str(r.get("timestamp", "")),
            "event_wallclock":  wc,
            "event_type":       _str(r.get("event", "")),
            "actor":            _str(r.get("actor", "")),
            "actor_team":       _str(r.get("actor_team", "")),
            "actor_latency_ms": _int(r.get("actor_latency_ms", "")),
            "actor_steamid":    _int(r.get("actor_steamid", "")),
            "actor_steam_name": _str(r.get("actor_steam_name", "")),
            "actor_ip":         _inet(r.get("actor_ip", "")),
            "actor_is_bot":     _bool(r.get("actor_is_bot", "")),
            "item":             _str(r.get("item", "")),
            "value":            _float(r.get("value", "")),
            "unit":             _str(r.get("unit", "")),
        })

    for i in range(0, len(batch), BATCH_SIZE):
        cur.executemany(
            """
            INSERT INTO exp_economy_event
                (session_id, interval_id, game_timestamp, event_wallclock,
                 event_type, actor, actor_team, actor_latency_ms, actor_steamid,
                 actor_steam_name, actor_ip, actor_is_bot, item, value, unit)
            VALUES
                (%(session_id)s, %(interval_id)s, %(game_timestamp)s, %(event_wallclock)s,
                 %(event_type)s, %(actor)s, %(actor_team)s, %(actor_latency_ms)s,
                 %(actor_steamid)s, %(actor_steam_name)s, %(actor_ip)s, %(actor_is_bot)s,
                 %(item)s, %(value)s, %(unit)s)
            """,
            batch[i:i + BATCH_SIZE],
        )
    logger.info("  exp_economy_event: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 8 — exp_ability_event
# ─────────────────────────────────────────────────────────────────────────────

def load_abilities(cur, session_id: int, path: Path) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        batch.append({
            "session_id":    session_id,
            "interval_id":   None,   # no wallclock in this file
            "game_timestamp":_str(r.get("timestamp", "")),
            "event_type":    _str(r.get("event", "")),
            "actor":         _str(r.get("actor", "")),
            "target":        _str(r.get("target", "")),
            "ability":       _str(r.get("ability", "")),
            "modifier":      _str(r.get("modifier", "")),
            "source":        _str(r.get("source", "")),
            "value":         _float(r.get("value", "")),
            "unit":          _str(r.get("unit", "")),
            "state":         _int(r.get("state", "")),
            "state_name":    _str(r.get("state_name", "")),
        })

    for i in range(0, len(batch), BATCH_SIZE):
        cur.executemany(
            """
            INSERT INTO exp_ability_event
                (session_id, interval_id, game_timestamp, event_type,
                 actor, target, ability, modifier, source,
                 value, unit, state, state_name)
            VALUES
                (%(session_id)s, %(interval_id)s, %(game_timestamp)s, %(event_type)s,
                 %(actor)s, %(target)s, %(ability)s, %(modifier)s, %(source)s,
                 %(value)s, %(unit)s, %(state)s, %(state_name)s)
            """,
            batch[i:i + BATCH_SIZE],
        )
    logger.info("  exp_ability_event: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 9 — exp_block_event
# ─────────────────────────────────────────────────────────────────────────────

def load_blocks(
    cur,
    session_id: int,
    path: Path,
    intervals: list[dict],
    game_start: datetime | None,
) -> None:
    _, rows = _read_csv(path)
    batch = []
    for r in rows:
        ts_sec = _float(r.get("timestamp_sec", ""))
        batch.append({
            "session_id":           session_id,
            "interval_id":          resolve_interval_id_by_sec(ts_sec, game_start, intervals),
            "block_type":           _str(r.get("block_type", "")),
            "source_block_id":      _int(r.get("block_id", "")),
            "declared_type":        _str(r.get("declared_type", "")),
            "timestamp_sec":        ts_sec,
            "attacker_name":        _str(r.get("attacker_name", "")),
            "target_name":          _str(r.get("target_name", "")),
            "source_name":          _str(r.get("source_name", "")),
            "value":                _float(r.get("value", "")),
            "health":               _int(r.get("health", "")),
            "ability_level":        _int(r.get("ability_level", "")),
            "gold_reason":          _str(r.get("gold_reason", "")),
            "xp_reason":            _str(r.get("xp_reason", "")),
            "modifier_type":        _str(r.get("modifier_type", "")),
            "modifier_duration":    _float(r.get("modifier_duration", "")),
            "modifier_elapsed":     _float(r.get("modifier_elapsed", "")),
            "stack_count":          _int(r.get("stack_count", "")),
            "slow_duration":        _float(r.get("slow_duration", "")),
            "attacker_team":        _str(r.get("attacker_team", "")),
            "target_team":          _str(r.get("target_team", "")),
            "is_attacker_hero":     _bool(r.get("is_attacker_hero", "")),
            "is_target_hero":       _bool(r.get("is_target_hero", "")),
            "is_attacker_illusion": _bool(r.get("is_attacker_illusion", "")),
            "is_target_illusion":   _bool(r.get("is_target_illusion", "")),
            "is_visible_radiant":   _bool(r.get("is_visible_radiant", "")),
            "is_visible_dire":      _bool(r.get("is_visible_dire", "")),
            "assist_players":       _str(r.get("assist_players", "")),
        })

    for i in range(0, len(batch), BATCH_SIZE):
        cur.executemany(
            """
            INSERT INTO exp_block_event
                (session_id, interval_id, block_type, source_block_id, declared_type,
                 timestamp_sec, attacker_name, target_name, source_name, value, health,
                 ability_level, gold_reason, xp_reason, modifier_type, modifier_duration,
                 modifier_elapsed, stack_count, slow_duration, attacker_team, target_team,
                 is_attacker_hero, is_target_hero, is_attacker_illusion, is_target_illusion,
                 is_visible_radiant, is_visible_dire, assist_players)
            VALUES
                (%(session_id)s, %(interval_id)s, %(block_type)s, %(source_block_id)s,
                 %(declared_type)s, %(timestamp_sec)s, %(attacker_name)s, %(target_name)s,
                 %(source_name)s, %(value)s, %(health)s, %(ability_level)s, %(gold_reason)s,
                 %(xp_reason)s, %(modifier_type)s, %(modifier_duration)s, %(modifier_elapsed)s,
                 %(stack_count)s, %(slow_duration)s, %(attacker_team)s, %(target_team)s,
                 %(is_attacker_hero)s, %(is_target_hero)s, %(is_attacker_illusion)s,
                 %(is_target_illusion)s, %(is_visible_radiant)s, %(is_visible_dire)s,
                 %(assist_players)s)
            """,
            batch[i:i + BATCH_SIZE],
        )
    logger.info("  exp_block_event: %d rows", len(batch))


# ─────────────────────────────────────────────────────────────────────────────
# Step 10 — exp_raw_event  (JSONB, loaded last — largest file)
# ─────────────────────────────────────────────────────────────────────────────

def load_raw_events(cur, session_id: int, path: Path) -> None:
    FIXED_COLS = {"timestamp", "logger", "category", "event_type"}
    _, rows = _read_csv(path)
    batch = []
    total = 0

    for r in rows:
        payload = {k: v for k, v in r.items() if k not in FIXED_COLS and v.strip()}
        clean_payload = remove_null_bytes(payload)

        batch.append({
            "session_id": session_id,
            "ts":         _ts(r.get("timestamp", "")),
            "logger":     _str(r.get("logger", "")),
            "category":   _str(r.get("category", "")),
            "event_type": _str(r.get("event_type", "")),
            "payload":    json.dumps(clean_payload),
        })

        

        if len(batch) >= BATCH_SIZE:
            cur.executemany(
                """
                INSERT INTO exp_raw_event (session_id, ts, logger, category, event_type, payload)
                VALUES (%(session_id)s, %(ts)s, %(logger)s, %(category)s, %(event_type)s,
                        %(payload)s::jsonb)
                """,
                batch,
            )
            total += len(batch)
            batch = []
            if total % 10000 == 0:
                logger.info("    exp_raw_event: %d rows so far...", total)

    if batch:
        cur.executemany(
            """
            INSERT INTO exp_raw_event (session_id, ts, logger, category, event_type, payload)
            VALUES (%(session_id)s, %(ts)s, %(logger)s, %(category)s, %(event_type)s,
                    %(payload)s::jsonb)
            """,
            batch,
        )
        total += len(batch)

    logger.info("  exp_raw_event: %d rows", total)


# ─────────────────────────────────────────────────────────────────────────────
# Infer game start time from first combat wallclock
# ─────────────────────────────────────────────────────────────────────────────

def infer_game_start(combat_path: Path | None) -> datetime | None:
    """Read first wallclock timestamp from combat CSV as the game start reference."""
    if not combat_path:
        return None
    with open(combat_path, newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.DictReader(f)
        for row in reader:
            wc = row.get("event_wallclock", "").strip()
            if wc:
                try:
                    dt = datetime.fromisoformat(wc)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    return dt
                except Exception:
                    continue
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load Dota 2 latency experiment CSVs into PostgreSQL"
    )
    parser.add_argument("--dir", help="Directory containing all CSV files")
    parser.add_argument("--combatlog-dir", help="Directory containing combatlog_* CSVs")
    parser.add_argument("--tcp-dir", help="Directory containing tcp_client_log_* CSVs")
    args = parser.parse_args()

    search_dirs: list[Path] = []
    if args.dir:
        search_dirs.append(Path(args.dir))
    if args.combatlog_dir:
        search_dirs.append(Path(args.combatlog_dir))
    if args.tcp_dir:
        search_dirs.append(Path(args.tcp_dir))

    if not search_dirs:
        parser.print_help()
        sys.exit(1)

    for d in search_dirs:
        if not d.exists():
            logger.error("Directory not found: %s", d)
            sys.exit(1)

    logger.info("Discovering CSV files...")
    files = discover_files(search_dirs)

    missing = [k for k, v in files.items() if v is None]
    if missing:
        logger.warning("Some files not found (will be skipped): %s", missing)

    game_start = infer_game_start(files.get("combat"))
    if game_start:
        logger.info("Inferred game start wallclock: %s", game_start)

    logger.info("Loading into database...")

    with get_conn() as conn:
        with conn.cursor() as cur:

            # 1. Session
            session_id = create_session(cur, files)

            # 2. Latency intervals (must be first — others depend on it)
            intervals: list[dict] = []
            if files.get("latency_intervals"):
                intervals = load_latency_intervals(cur, session_id, files["latency_intervals"])
            else:
                logger.warning("No latency_intervals file — interval_id will be NULL on all events")
                
            wallclock_offset = infer_wallclock_offset(game_start, intervals)  # still try to infer offset for best effort

            # 3. Latency timeline
            if files.get("latency_timeline"):
                load_latency_timeline(cur, session_id, files["latency_timeline"])

            # 4. Server actions
            if files.get("server_actions"):
                load_server_actions(cur, session_id, files["server_actions"])

            # 5. Session events
            if files.get("tcp_events"):
                load_session_events(cur, session_id, files["tcp_events"])

            # 6. Combat events
            if files.get("combat"):
                load_combat(cur, session_id, files["combat"], intervals, wallclock_offset)

            # 7. Economy events
            if files.get("economy"):
                load_economy(cur, session_id, files["economy"], intervals, wallclock_offset)

            # 8. Ability events
            if files.get("abilities"):
                load_abilities(cur, session_id, files["abilities"])

            # 9. Block events
            if files.get("blocks"):
                load_blocks(cur, session_id, files["blocks"], intervals, game_start)

            # 10. Raw events (largest — loaded last)
            if files.get("combatlog_events"):
                load_raw_events(cur, session_id, files["combatlog_events"])

        conn.commit()

    logger.info("Done. session_id=%s", session_id)
    logger.info(
        "\nTo verify:\n"
        "  SELECT table_name, (SELECT COUNT(*) FROM exp_session) FROM information_schema.tables\n"
        "  WHERE table_name LIKE 'exp_%%' AND table_schema = 'public';\n"
        "\nOr run: python verify_load.py --session-id %s",
        session_id,
    )


if __name__ == "__main__":
    main()
