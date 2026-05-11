"""
parser_combatlog.py
────────────────────
Parses the standard Dota 2 in-game combat log.

How to enable in-game
─────────────────────
    Settings → Options → Advanced Options → Enable Combat Log

Log file location
─────────────────
    Windows : %USERPROFILE%\\AppData\\Local\\Dota 2 Beta\\game\\dota\\combatlog_<match_id>.log
    Linux   : ~/.steam/steam/steamapps/common/dota 2 beta/game/dota/combatlog_<match_id>.log

Line formats we handle
──────────────────────
    [MM:SS.cc] <attacker> attacks <target> for <N> <type> damage (<hp_before>-><hp_after>)
    [MM:SS.cc] <caster> hits <target> with <ability> for <N> <type> damage
    [MM:SS.cc] <killer> kills <victim>
    [MM:SS.cc] <hero> uses <item>                   (skipped – extend if needed)
    [MM:SS.cc] <hero> casts <ability> on <target>   (skipped – extend if needed)

All other lines are silently skipped.

Ability resolution
──────────────────
Spell-hit lines contain an ability name like 'axe_berserkers_call'.
We resolve this to the integer ability_id stored in the `ability` table
(seeded by seed_constants.py) via db.ability_name_to_id().

Pass an open psycopg cursor as `cur` to enable this lookup.
Pass None to skip it (source_ability_id will be None) — useful in unit tests.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from models import EventDamageRow, EventKillRow

if TYPE_CHECKING:
    import psycopg

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Compiled patterns
# ─────────────────────────────────────────────────────────────────────────────

_TS = r"\[(\d+):(\d+)\.(\d+)\]"

# [00:01.32] npc_dota_hero_axe attacks npc_dota_hero_sniper for 142 physical damage (182->40)
_RE_ATTACK = re.compile(
    _TS + r"\s+(\S+)\s+attacks\s+(\S+)\s+for\s+(\d+)\s+(\w+)\s+damage",
    re.IGNORECASE,
)

# [00:04.10] npc_dota_hero_pudge hits npc_dota_hero_sniper with pudge_meat_hook for 300 magical damage
_RE_SPELL = re.compile(
    _TS + r"\s+(\S+)\s+hits\s+(\S+)\s+with\s+(\S+)\s+for\s+(\d+)\s+(\w+)\s+damage",
    re.IGNORECASE,
)

# [00:01.35] npc_dota_hero_axe kills npc_dota_hero_sniper
_RE_KILL = re.compile(
    _TS + r"\s+(\S+)\s+kills\s+(\S+)",
    re.IGNORECASE,
)


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def parse_combatlog(
    combatlog_path: str,
    name_to_slot: dict[str, int] | None = None,
    cur: "psycopg.Cursor | None" = None,
) -> tuple[list[EventKillRow], list[EventDamageRow]]:
    """
    Parse a Dota 2 combat log file.

    Parameters
    ----------
    combatlog_path : str
        Path to the .log file produced by Dota 2.
    name_to_slot : dict[str, int] | None
        NPC name (lower-case) → player slot (0–9).
        Built from MatchPlayerRow.hero_npc_name in the pipeline.
    cur : psycopg.Cursor | None
        Open DB cursor for ability name → ID resolution.
        Pass None to skip (ability IDs will all be None).

    Returns
    -------
    kills   : list[EventKillRow]
    damages : list[EventDamageRow]
    """
    path = Path(combatlog_path)
    if not path.exists():
        raise FileNotFoundError(f"Combat log not found: {combatlog_path}")

    slot_map: dict[str, int] = {k.lower(): v for k, v in (name_to_slot or {}).items()}

    # Import here to avoid a circular import at module level
    from db import ability_name_to_id as _db_lookup

    def _resolve_ability(name: str) -> int | None:
        if cur is None:
            return None
        return _db_lookup(cur, name)

    kills:   list[EventKillRow]   = []
    damages: list[EventDamageRow] = []
    kill_seq = dmg_seq = 0

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue

            # ── Attack damage ────────────────────────────────────────────────
            m = _RE_ATTACK.match(line)
            if m:
                mm, ss, cs, attacker, target, amount, dmg_type = m.groups()
                damages.append(EventDamageRow(
                    time_ms           = _to_ms(mm, ss, cs),
                    seq               = dmg_seq,
                    actor_slot        = slot_map.get(attacker.lower()),
                    target_slot       = slot_map.get(target.lower()),
                    amount            = int(amount),
                    damage_type       = dmg_type.upper(),
                    source_ability_id = None,
                    source_item_id    = None,
                ))
                dmg_seq += 1
                continue

            # ── Spell / ability damage ───────────────────────────────────────
            m = _RE_SPELL.match(line)
            if m:
                mm, ss, cs, caster, target, ability, amount, dmg_type = m.groups()
                damages.append(EventDamageRow(
                    time_ms           = _to_ms(mm, ss, cs),
                    seq               = dmg_seq,
                    actor_slot        = slot_map.get(caster.lower()),
                    target_slot       = slot_map.get(target.lower()),
                    amount            = int(amount),
                    damage_type       = dmg_type.upper(),
                    source_ability_id = _resolve_ability(ability),   # ← DB lookup
                    source_item_id    = None,
                ))
                dmg_seq += 1
                continue

            # ── Kill ─────────────────────────────────────────────────────────
            m = _RE_KILL.match(line)
            if m:
                mm, ss, cs, killer, victim = m.groups()
                kills.append(EventKillRow(
                    time_ms     = _to_ms(mm, ss, cs),
                    seq         = kill_seq,
                    killer_slot = slot_map.get(killer.lower()),
                    victim_slot = slot_map.get(victim.lower()),
                ))
                kill_seq += 1
                continue

    logger.info(
        "clog kills=%-5s  damages=%-6s  file=%s",
        len(kills), len(damages), path.name,
    )
    return kills, damages


# ─────────────────────────────────────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────────────────────────────────────

def _to_ms(mm: str, ss: str, cs: str) -> int:
    """[MM:SS.cc] → milliseconds."""
    return (int(mm) * 6000 + int(ss) * 100 + int(cs)) * 10
