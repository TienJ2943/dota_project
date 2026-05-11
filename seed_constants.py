"""
seed_constants.py
─────────────────
Seeds the hero, ability, and item reference tables from the OpenDota
constants repository (https://github.com/odota/dotaconstants).

Run this ONCE before your first ingestion, and again after major Dota patches:

    python seed_constants.py

It is fully idempotent — safe to re-run at any time (uses INSERT ... ON CONFLICT).

Data sources (raw GitHub CDN — no auth required):
    heroes     → dotaconstants/build/heroes.json
    abilities  → dotaconstants/build/abilities.json
    items      → dotaconstants/build/items.json
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

from dotenv import load_dotenv

from db import get_conn

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

_BASE = "https://raw.githubusercontent.com/odota/dotaconstants/master/build"
_URLS = {
    "heroes":    f"{_BASE}/heroes.json",
    "abilities": f"{_BASE}/abilities.json",
    "items":     f"{_BASE}/items.json",
}


# ─────────────────────────────────────────────────────────────────────────────
# Fetch helpers
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_json(url: str) -> Any:
    logger.info("Fetching %s", url)
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read().decode())


# ─────────────────────────────────────────────────────────────────────────────
# Seeders
# ─────────────────────────────────────────────────────────────────────────────

def seed_heroes(cur, data: dict) -> int:
    """
    heroes.json structure:
    {
      "npc_dota_hero_antimage": {
        "id": 1,
        "localized_name": "Anti-Mage",
        "primary_attr": "agi",
        ...
      },
      ...
    }
    """
    rows = []
    for npc_name, h in data.items():
        hero_id = h.get("id")
        if not hero_id:
            continue
        rows.append({
            "hero_id":      hero_id,
            "name":         h.get("localized_name") or npc_name,
            "primary_attr": h.get("primary_attr"),
            "npc_name":     npc_name,
        })

    cur.executemany(
        """
        INSERT INTO hero (hero_id, name, primary_attr)
        VALUES (%(hero_id)s, %(name)s, %(primary_attr)s)
        ON CONFLICT (hero_id) DO UPDATE SET
            name         = EXCLUDED.name,
            primary_attr = EXCLUDED.primary_attr;
        """,
        rows,
    )
    logger.info("  hero: upserted %d rows", len(rows))
    return len(rows)


def seed_abilities(cur, data: dict) -> int:
    """
    abilities.json from OpenDota has two possible structures:

    Structure A (has top-level "id"):
      { "axe_berserkers_call": { "id": 5009, "dname": "Berserker's Call", ... } }

    Structure B (no "id" at top level — the key IS the name, no numeric id):
      { "axe_berserkers_call": { "dname": "Berserker's Call", "behavior": [...], ... } }

    For Structure B we use a SERIAL-style auto-assigned id by letting the DB
    handle it, and store only the name for lookup purposes.  This is fine
    because ability_name_to_id() looks up by name, not by id.

    We detect which structure we have by checking the first entry.
    """
    rows_with_id = []
    rows_name_only = []

    for ability_name, ab in data.items():
        if not isinstance(ab, dict):
            continue
        ability_id = ab.get("id") or ab.get("ability_id")
        if ability_id:
            rows_with_id.append({
                "ability_id": int(ability_id),
                "name":       ability_name,
            })
        else:
            rows_name_only.append({"name": ability_name})

    count = 0

    if rows_with_id:
        cur.executemany(
            """
            INSERT INTO ability (ability_id, name)
            VALUES (%(ability_id)s, %(name)s)
            ON CONFLICT (ability_id) DO UPDATE SET
                name = EXCLUDED.name;
            """,
            rows_with_id,
        )
        count += len(rows_with_id)

    if rows_name_only:
        # ability table uses INTEGER PRIMARY KEY (not SERIAL) in the schema,
        # so we need to assign IDs ourselves.  Use a sequence starting at 50000
        # to avoid clashing with any real Valve IDs that might be added later.
        cur.execute("SELECT COALESCE(MAX(ability_id), 49999) FROM ability;")
        next_id = cur.fetchone()["coalesce"] + 1

        rows_for_insert = []
        for row in rows_name_only:
            # Skip if already exists by name
            cur.execute("SELECT 1 FROM ability WHERE name = %s;", (row["name"],))
            if cur.fetchone():
                continue
            rows_for_insert.append({
                "ability_id": next_id,
                "name":       row["name"],
            })
            next_id += 1

        if rows_for_insert:
            cur.executemany(
                """
                INSERT INTO ability (ability_id, name)
                VALUES (%(ability_id)s, %(name)s)
                ON CONFLICT DO NOTHING;
                """,
                rows_for_insert,
            )
            count += len(rows_for_insert)

    logger.info("  ability: upserted %d rows", count)
    return count


def seed_items(cur, data: dict) -> int:
    """
    items.json structure:
    {
      "item_blink": {
        "id": 1,
        "dname": "Blink Dagger",
        "qual": "component",
        ...
      },
      ...
    }
    """
    rows = []
    for item_name, it in data.items():
        item_id = it.get("id")
        if not item_id:
            continue
        qual = (it.get("qual") or "").lower()
        rows.append({
            "item_id":       item_id,
            "name":          it.get("dname") or item_name,
            "is_consumable": qual in ("consumable", "food"),
        })

    cur.executemany(
        """
        INSERT INTO item (item_id, name, is_consumable)
        VALUES (%(item_id)s, %(name)s, %(is_consumable)s)
        ON CONFLICT (item_id) DO UPDATE SET
            name         = EXCLUDED.name,
            is_consumable = EXCLUDED.is_consumable;
        """,
        rows,
    )
    logger.info("  item: upserted %d rows", len(rows))
    return len(rows)


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_seed() -> None:
    raw = {name: _fetch_json(url) for name, url in _URLS.items()}

    with get_conn() as conn:
        with conn.cursor() as cur:
            logger.info("Seeding heroes …")
            seed_heroes(cur, raw["heroes"])

            logger.info("Seeding abilities …")
            seed_abilities(cur, raw["abilities"])

            logger.info("Seeding items …")
            seed_items(cur, raw["items"])

        conn.commit()

    logger.info("Seed complete.")


if __name__ == "__main__":
    run_seed()
