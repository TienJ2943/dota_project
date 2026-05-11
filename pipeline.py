"""
pipeline.py
───────────
Concurrent parse → queue → DB write pipeline.

Flow per match pair
───────────────────
  1.  parse_dem()          → MatchRow, players, dem_kills, dem_damages
  2.  build name→slot map  from players' hero_npc_name fields
  3.  parse_combatlog()    → log_kills, log_damages  (OPTIONAL — skipped if no log file)
  4.  merge kills + damages (seq-offset to avoid PK collisions)
  5.  enqueue ParsedMatchBundle → DB writer thread
  6.  DB writer calls write_bundle() which also:
        • resolves SteamID64 → internal player_id  (get_or_create_player)
        • writes match_ingestion provenance row
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from queue import Queue
from threading import Thread
from typing import Iterable

from dotenv import load_dotenv

from db import get_conn, write_bundle
from models import ParsedMatchBundle
from parser_combatlog import parse_combatlog
from parser_dem import parse_dem

load_dotenv()

MAX_PARSE_WORKERS = int(os.getenv("MAX_PARSE_WORKERS", "4"))
MAX_DB_WORKERS    = int(os.getenv("MAX_DB_WORKERS",    "2"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
)
logger = logging.getLogger(__name__)

_SENTINEL = object()


# ─────────────────────────────────────────────────────────────────────────────
# Parse worker
# ─────────────────────────────────────────────────────────────────────────────

def parse_match_pair(dem_path: str, combatlog_path: str | None) -> ParsedMatchBundle:
    # 1 – parse replay → match metadata, players, and replay-derived events
    match, players, dem_kills, dem_damages = parse_dem(dem_path)

    log_kills:   list = []
    log_damages: list = []

    # 2 & 3 – parse combat log only if one was provided
    if combatlog_path:
        name_to_slot: dict[str, int] = {
            p.hero_npc_name.lower(): p.slot
            for p in players if p.hero_npc_name
        }
        with get_conn() as conn:
            with conn.cursor() as cur:
                log_kills, log_damages = parse_combatlog(
                    combatlog_path,
                    name_to_slot=name_to_slot,
                    cur=cur,
                )
    else:
        logger.info("No combat log for %s — using dem events only", dem_path)

    # 4 – merge, re-sequencing log events to avoid (match_id, time_ms, seq) PK clashes
    kill_offset = len(dem_kills)
    for k in log_kills:
        k.seq += kill_offset

    dmg_offset = len(dem_damages)
    for d in log_damages:
        d.seq += dmg_offset

    return ParsedMatchBundle(
        match    = match,
        players  = players,
        kills    = dem_kills  + log_kills,
        damages  = dem_damages + log_damages,
        metadata = {
            "dem_path":       dem_path,
            "combatlog_path": combatlog_path,
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# DB writer thread
# ─────────────────────────────────────────────────────────────────────────────

def _db_worker(q: Queue) -> None:
    while True:
        item = q.get()
        try:
            if item is _SENTINEL:
                return

            bundle: ParsedMatchBundle = item
            write_bundle(bundle)
            logger.info(
                "wrote  match_id=%-12s  players=%s  kills=%s  damages=%s",
                bundle.match.match_id,
                len(bundle.players),
                len(bundle.kills),
                len(bundle.damages),
            )
        except Exception:
            logger.exception(
                "DB write failed  match_id=%s",
                getattr(getattr(item, "match", None), "match_id", "?"),
            )
        finally:
            q.task_done()


# ─────────────────────────────────────────────────────────────────────────────
# Pipeline entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_pipeline(match_pairs: Iterable[tuple[str, str | None]]) -> None:
    """
    Parameters
    ----------
    match_pairs : iterable of (dem_path, combatlog_path_or_None) tuples
    """
    result_queue: Queue = Queue(maxsize=100)

    # Start DB writer threads
    db_threads: list[Thread] = []
    for i in range(MAX_DB_WORKERS):
        t = Thread(target=_db_worker, args=(result_queue,), name=f"db-{i+1}", daemon=True)
        t.start()
        db_threads.append(t)

    # Parse files in parallel
    with ThreadPoolExecutor(max_workers=MAX_PARSE_WORKERS, thread_name_prefix="parser") as pool:
        futures = {
            pool.submit(parse_match_pair, dem, log): (dem, log)
            for dem, log in match_pairs
        }
        for future in as_completed(futures):
            dem, log = futures[future]
            try:
                bundle = future.result()
                logger.info(
                    "parsed  match_id=%-12s  dem=%s",
                    bundle.match.match_id, dem,
                )
                result_queue.put(bundle)
            except Exception:
                logger.exception("parse failed  dem=%s  log=%s", dem, log)

    # Wait for all writes, then shut down cleanly
    result_queue.join()
    for _ in db_threads:
        result_queue.put(_SENTINEL)
    for t in db_threads:
        t.join()
