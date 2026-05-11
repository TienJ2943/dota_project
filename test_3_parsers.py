"""
test_3_parsers.py
──────────────────
Level 3: Unit-test both parsers using in-memory / temp-file fixtures.
NO database connection or OpenDota JAR required.

Tests:
  A. parser_combatlog  – parses sample log lines correctly
  B. parser_dem        – _build_match and _build_players produce correct types
  C. Timestamp math    – [MM:SS.cc] → ms conversion is correct
  D. Steam ID          – 32-bit account_id → SteamID64 conversion

Run:
    python test_3_parsers.py
"""

import sys
import tempfile
import os
from pathlib import Path

failures = []

def ok(msg):   print(f"  [OK] {msg}")
def fail(msg): failures.append(msg); print(f"  [FAIL] {msg}")
def section(name): print(f"\n  ── {name} ──")


# ─────────────────────────────────────────────────────────────────────────────
# A. Combat log parser
# ─────────────────────────────────────────────────────────────────────────────

SAMPLE_LOG = """\
[00:01.32] npc_dota_hero_axe attacks npc_dota_hero_sniper for 142 physical damage (182->40)
[00:01.35] npc_dota_hero_axe kills npc_dota_hero_sniper
[00:04.10] npc_dota_hero_pudge hits npc_dota_hero_sniper with pudge_meat_hook for 300 magical damage
[00:05.00] Some unrecognised line that should be skipped entirely
[00:06.20] npc_dota_hero_crystal_maiden attacks npc_dota_hero_axe for 55 magical damage (200->145)
[00:07.00] npc_dota_hero_crystal_maiden kills npc_dota_hero_axe
"""

NAME_TO_SLOT = {
    "npc_dota_hero_axe":             0,
    "npc_dota_hero_sniper":          5,
    "npc_dota_hero_pudge":           1,
    "npc_dota_hero_crystal_maiden":  2,
}


def test_combatlog():
    section("A. parser_combatlog")
    from parser_combatlog import parse_combatlog, _to_ms

    # Write sample log to a temp file
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".log", delete=False, encoding="utf-8"
    ) as f:
        f.write(SAMPLE_LOG)
        tmp_path = f.name

    try:
        kills, damages = parse_combatlog(tmp_path, name_to_slot=NAME_TO_SLOT, cur=None)
    finally:
        os.unlink(tmp_path)

    # ── Kill count ────────────────────────────────────────────────────────────
    if len(kills) == 2:
        ok(f"Parsed 2 kills (correct)")
    else:
        fail(f"Expected 2 kills, got {len(kills)}")

    # ── Kill 0 slots ──────────────────────────────────────────────────────────
    if kills:
        k = kills[0]
        if k.killer_slot == 0 and k.victim_slot == 5:
            ok(f"Kill[0] killer_slot=0, victim_slot=5 (correct)")
        else:
            fail(f"Kill[0] slots wrong: killer={k.killer_slot}, victim={k.victim_slot}")

        # Timestamp: [00:01.35] = 95 centiseconds = 950 ms
        expected_ms = (0 * 6000 + 1 * 100 + 35) * 10   # = 1350 ms
        if k.time_ms == expected_ms:
            ok(f"Kill[0] time_ms={k.time_ms} (correct)")
        else:
            fail(f"Kill[0] time_ms={k.time_ms}, expected {expected_ms}")

    # ── Damage count ─────────────────────────────────────────────────────────
    if len(damages) == 3:
        ok(f"Parsed 3 damage events (correct)")
    else:
        fail(f"Expected 3 damage events, got {len(damages)}")

    # ── Attack damage ─────────────────────────────────────────────────────────
    if damages:
        d = damages[0]
        if d.amount == 142 and d.damage_type == "PHYSICAL":
            ok(f"Damage[0] amount=142, type=PHYSICAL (correct)")
        else:
            fail(f"Damage[0] wrong: amount={d.amount}, type={d.damage_type}")

    # ── Spell damage with ability name ────────────────────────────────────────
    if len(damages) >= 2:
        d = damages[1]
        if d.amount == 300 and d.damage_type == "MAGICAL":
            ok(f"Damage[1] amount=300, type=MAGICAL (spell, correct)")
        else:
            fail(f"Damage[1] wrong: amount={d.amount}, type={d.damage_type}")
        # source_ability_id should be None because cur=None
        if d.source_ability_id is None:
            ok("Damage[1] source_ability_id=None when cur=None (correct)")
        else:
            fail(f"Damage[1] source_ability_id should be None, got {d.source_ability_id}")

    # ── Seq ordering ─────────────────────────────────────────────────────────
    seqs = [d.seq for d in damages]
    if seqs == sorted(seqs) and len(set(seqs)) == len(seqs):
        ok(f"Damage seqs are unique and ordered: {seqs}")
    else:
        fail(f"Damage seqs are not unique/ordered: {seqs}")


# ─────────────────────────────────────────────────────────────────────────────
# B. DEM parser helpers
# ─────────────────────────────────────────────────────────────────────────────

FAKE_EPILOGUE = {
    "match_id":    99999,
    "start_time":  1700000000,
    "duration":    2400,
    "radiant_win": True,
    "patch":       1,
    "region":      1,
    "game_mode":   1,
    "lobby_type":  0,
    "players": [
        {"hero_id": i + 1, "hero_npc_name": f"npc_dota_hero_{i}", "account_id": 100 + i}
        for i in range(10)
    ],
}

FAKE_SNAPSHOTS = {
    slot: {"kills": slot, "deaths": 1, "assists": 2, "hero_id": slot + 1}
    for slot in range(10)
}


def test_dem_helpers():
    section("B. parser_dem helpers")
    from parser_dem import _build_match, _build_players, _steam64, _ticks_to_ms

    match = _build_match("fake/path/99999.dem", FAKE_EPILOGUE)

    if match.match_id == 99999:
        ok(f"match.match_id={match.match_id} (correct)")
    else:
        fail(f"match.match_id={match.match_id}, expected 99999")

    if match.duration_sec == 2400:
        ok(f"match.duration_sec=2400 (correct)")
    else:
        fail(f"match.duration_sec={match.duration_sec}")

    if match.radiant_win is True:
        ok("match.radiant_win=True (correct)")
    else:
        fail(f"match.radiant_win={match.radiant_win}")

    players = _build_players(FAKE_EPILOGUE, FAKE_SNAPSHOTS)

    if len(players) == 10:
        ok("10 players built (correct)")
    else:
        fail(f"Expected 10 players, got {len(players)}")

    radiant = [p for p in players if p.team_side == "RADIANT"]
    dire    = [p for p in players if p.team_side == "DIRE"]
    if len(radiant) == 5 and len(dire) == 5:
        ok("5 RADIANT / 5 DIRE (correct)")
    else:
        fail(f"Team split wrong: {len(radiant)} RADIANT, {len(dire)} DIRE")

    # Check kills come from snapshots
    if players[3].kills == 3:
        ok(f"Player slot 3 kills=3 (from snapshot, correct)")
    else:
        fail(f"Player slot 3 kills={players[3].kills}, expected 3")

    # hero_npc_name populated
    if players[0].hero_npc_name == "npc_dota_hero_0":
        ok(f"hero_npc_name populated correctly")
    else:
        fail(f"hero_npc_name={players[0].hero_npc_name!r}")


# ─────────────────────────────────────────────────────────────────────────────
# C. Timestamp math
# ─────────────────────────────────────────────────────────────────────────────

def test_timestamps():
    section("C. Timestamp conversion")
    from parser_combatlog import _to_ms
    from parser_dem import _ticks_to_ms

    # [00:01.32] = 0*6000 + 1*100 + 32 = 132 cs = 1320 ms
    result = _to_ms("0", "1", "32")
    if result == 1320:
        ok(f"_to_ms('0','1','32') = {result} ms (correct)")
    else:
        fail(f"_to_ms('0','1','32') = {result}, expected 1320")

    # [10:30.00] = 10*6000 + 30*100 + 0 = 63000 cs = 630000 ms
    result = _to_ms("10", "30", "00")
    if result == 630000:
        ok(f"_to_ms('10','30','00') = {result} ms (correct)")
    else:
        fail(f"_to_ms('10','30','00') = {result}, expected 630000")

    # tick 900 at 30 ticks/sec = 30 sec = 30000 ms
    result = _ticks_to_ms(900)
    if result == 30000:
        ok(f"_ticks_to_ms(900) = {result} ms (correct)")
    else:
        fail(f"_ticks_to_ms(900) = {result}, expected 30000")


# ─────────────────────────────────────────────────────────────────────────────
# D. Steam ID conversion
# ─────────────────────────────────────────────────────────────────────────────

def test_steam_id():
    section("D. Steam ID conversion")
    from parser_dem import _steam64

    # Well-known test case: account_id=1 → SteamID64=76561197960265729
    result = _steam64(1)
    expected = 76561197960265729
    if result == expected:
        ok(f"_steam64(1) = {result} (correct)")
    else:
        fail(f"_steam64(1) = {result}, expected {expected}")

    # None input → None output
    result = _steam64(None)
    if result is None:
        ok("_steam64(None) = None (correct)")
    else:
        fail(f"_steam64(None) = {result}, expected None")


# ─────────────────────────────────────────────────────────────────────────────
# Runner
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n── Level 3: Parser Unit Tests (no DB / JAR needed) ──")
    test_combatlog()
    test_dem_helpers()
    test_timestamps()
    test_steam_id()

    print()
    if failures:
        print(f"── {len(failures)} check(s) FAILED ──")
        sys.exit(1)
    else:
        print("── All checks passed ──\n")


if __name__ == "__main__":
    main()
