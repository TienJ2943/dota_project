"""
test_4_integration.py
──────────────────────
Level 4: End-to-end integration test.

Writes a fully fake ParsedMatchBundle directly through write_bundle() into
a real PostgreSQL database, then reads it back and asserts correctness.

No OpenDota JAR or real .dem/.log files needed.
Requires a live DB with schema.sql applied (test_1) and seed done (test_2).

Run:
    python test_4_integration.py

The test uses a fixed match_id in the NEGATIVE range (-1) which won't
conflict with real Valve match IDs (always positive).  It is cleaned up
at the end so you can run this test repeatedly.
"""

import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

from db import get_conn, write_bundle
from models import (
    EventDamageRow,
    EventKillRow,
    MatchPlayerRow,
    MatchRow,
    ParsedMatchBundle,
)

load_dotenv()

# Use a negative match_id so it can never clash with a real Valve match_id
TEST_MATCH_ID = -1

failures = []

def ok(msg):   print(f"  [OK] {msg}")
def fail(msg): failures.append(msg); print(f"  [FAIL] {msg}")
def section(name): print(f"\n  ── {name} ──")


# ─────────────────────────────────────────────────────────────────────────────
# Fake bundle
# ─────────────────────────────────────────────────────────────────────────────

def make_test_bundle() -> ParsedMatchBundle:
    match = MatchRow(
        match_id       = TEST_MATCH_ID,
        start_time     = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
        duration_sec   = 2400,
        radiant_win    = True,
        patch_id       = None,   # avoid FK violation if patch table is empty
        region_id      = None,
        mode_id        = None,
        lobby_type_id  = None,
        radiant_team_id= None,
        dire_team_id   = None,
        dem_build      = "test-build",
        parser_version = "test-0.1",
    )

    players = [
        MatchPlayerRow(
            slot          = slot,
            player_id     = 76561197960265728 + slot,  # fake SteamID64s
            team_side     = "RADIANT" if slot < 5 else "DIRE",
            hero_id       = None,   # avoid FK violation if hero table is empty
            hero_npc_name = f"npc_dota_hero_test_{slot}",
            kills         = slot,
            deaths        = 1,
            assists       = 2,
        )
        for slot in range(10)
    ]

    kills = [
        EventKillRow(time_ms=10000 + i * 1000, seq=i, killer_slot=i % 5, victim_slot=5 + i % 5)
        for i in range(5)
    ]

    damages = [
        EventDamageRow(
            time_ms           = 5000 + i * 500,
            seq               = i,
            actor_slot        = i % 5,
            target_slot       = 5 + i % 5,
            amount            = 100 + i * 10,
            damage_type       = "PHYSICAL",
            source_ability_id = None,
            source_item_id    = None,
        )
        for i in range(10)
    ]

    return ParsedMatchBundle(
        match    = match,
        players  = players,
        kills    = kills,
        damages  = damages,
        metadata = {"dem_path": "test.dem", "combatlog_path": "test.log"},
    )


# ─────────────────────────────────────────────────────────────────────────────
# Cleanup helper
# ─────────────────────────────────────────────────────────────────────────────

def cleanup():
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Delete in FK-safe order (children before parent)
            cur.execute("DELETE FROM match_ingestion WHERE match_id = %s;", (TEST_MATCH_ID,))
            cur.execute("DELETE FROM event_damage    WHERE match_id = %s;", (TEST_MATCH_ID,))
            cur.execute("DELETE FROM event_kill      WHERE match_id = %s;", (TEST_MATCH_ID,))
            cur.execute("DELETE FROM match_player    WHERE match_id = %s;", (TEST_MATCH_ID,))
            cur.execute("DELETE FROM matches         WHERE match_id = %s;", (TEST_MATCH_ID,))
        conn.commit()


# ─────────────────────────────────────────────────────────────────────────────
# Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_write(bundle: ParsedMatchBundle):
    section("A. write_bundle()")
    try:
        write_bundle(bundle)
        ok("write_bundle() completed without exception")
    except Exception as e:
        fail(f"write_bundle() raised: {e}")
        raise   # stop further tests if write failed


def test_match_row():
    section("B. matches table")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM matches WHERE match_id = %s;", (TEST_MATCH_ID,))
            row = cur.fetchone()

    if row is None:
        fail("matches row not found")
        return

    ok("matches row found")

    if row["duration_sec"] == 2400:
        ok(f"duration_sec=2400 (correct)")
    else:
        fail(f"duration_sec={row['duration_sec']}, expected 2400")

    if row["radiant_win"] is True:
        ok("radiant_win=True (correct)")
    else:
        fail(f"radiant_win={row['radiant_win']}")

    if row["parser_version"] == "test-0.1":
        ok("parser_version correct")
    else:
        fail(f"parser_version={row['parser_version']!r}")


def test_players():
    section("C. match_player table")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM match_player WHERE match_id = %s ORDER BY slot;",
                (TEST_MATCH_ID,)
            )
            rows = cur.fetchall()

    if len(rows) == 10:
        ok("10 match_player rows found (correct)")
    else:
        fail(f"Expected 10 match_player rows, got {len(rows)}")
        return

    # Check player resolution: player_id should now be internal surrogates, not SteamID64s
    raw_steam_ids = {76561197960265728 + slot for slot in range(10)}
    actual_pids   = {r["player_id"] for r in rows if r["player_id"] is not None}

    # Internal surrogates are small integers (BIGSERIAL), SteamID64s are huge
    if all(pid < 10_000_000 for pid in actual_pids):
        ok(f"player_ids are internal surrogates (not raw SteamID64s) ✓")
    else:
        fail(f"Some player_ids look like raw SteamID64s: {actual_pids}")

    # Check team sides
    radiant = [r for r in rows if r["team_side"] == "RADIANT"]
    dire    = [r for r in rows if r["team_side"] == "DIRE"]
    if len(radiant) == 5 and len(dire) == 5:
        ok("5 RADIANT / 5 DIRE rows (correct)")
    else:
        fail(f"Team split wrong: {len(radiant)} RADIANT, {len(dire)} DIRE")

    # Check kills stored correctly
    if rows[3]["kills"] == 3:
        ok("Slot 3 kills=3 (correct)")
    else:
        fail(f"Slot 3 kills={rows[3]['kills']}, expected 3")


def test_player_table():
    section("D. player table (get_or_create_player)")
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Check that 10 new player rows were created
            fake_steam_ids = [str(76561197960265728 + slot) for slot in range(10)]
            cur.execute(
                "SELECT COUNT(*) AS n FROM player WHERE steam_id64 = ANY(%s);",
                (fake_steam_ids,)
            )
            n = cur.fetchone()["n"]

    if n == 10:
        ok(f"10 player rows created in player table (correct)")
    else:
        fail(f"Expected 10 player rows, found {n}")


def test_kills():
    section("E. event_kill table")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM event_kill WHERE match_id = %s ORDER BY seq;",
                (TEST_MATCH_ID,)
            )
            rows = cur.fetchall()

    if len(rows) == 5:
        ok("5 event_kill rows found (correct)")
    else:
        fail(f"Expected 5 kill rows, got {len(rows)}")
        return

    if rows[0]["killer_slot"] == 0 and rows[0]["victim_slot"] == 5:
        ok("Kill[0] slots correct (killer=0, victim=5)")
    else:
        fail(f"Kill[0] slots: killer={rows[0]['killer_slot']}, victim={rows[0]['victim_slot']}")

    if rows[0]["time_ms"] == 10000:
        ok("Kill[0] time_ms=10000 (correct)")
    else:
        fail(f"Kill[0] time_ms={rows[0]['time_ms']}, expected 10000")


def test_damages():
    section("F. event_damage table")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM event_damage WHERE match_id = %s ORDER BY seq;",
                (TEST_MATCH_ID,)
            )
            rows = cur.fetchall()

    if len(rows) == 10:
        ok("10 event_damage rows found (correct)")
    else:
        fail(f"Expected 10 damage rows, got {len(rows)}")
        return

    if rows[0]["amount"] == 100 and rows[0]["damage_type"] == "PHYSICAL":
        ok("Damage[0] amount=100, type=PHYSICAL (correct)")
    else:
        fail(f"Damage[0] amount={rows[0]['amount']}, type={rows[0]['damage_type']}")


def test_ingestion():
    section("G. match_ingestion provenance")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM match_ingestion WHERE match_id = %s;",
                (TEST_MATCH_ID,)
            )
            row = cur.fetchone()

    if row is None:
        fail("match_ingestion row not found")
        return

    ok("match_ingestion row found")
    if row["status"] == "OK":
        ok("status='OK' (correct)")
    else:
        fail(f"status={row['status']!r}")


def test_idempotency(bundle: ParsedMatchBundle):
    section("H. Idempotency (run write_bundle twice)")
    try:
        write_bundle(bundle)
        ok("Second write_bundle() call succeeded (upserts are idempotent)")
    except Exception as e:
        fail(f"Second write_bundle() raised: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Runner
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n── Level 4: Integration Test (requires live DB + schema) ──")

    # Clean up any leftover data from a previous run
    cleanup()

    bundle = make_test_bundle()

    try:
        test_write(bundle)
        test_match_row()
        test_players()
        test_player_table()
        test_kills()
        test_damages()
        test_ingestion()
        test_idempotency(bundle)
    finally:
        print("\n  [cleanup] Removing test data...")
        cleanup()
        ok("Test data removed")

    print()
    if failures:
        print(f"── {len(failures)} check(s) FAILED ──")
        sys.exit(1)
    else:
        print("── All checks passed ──\n")


if __name__ == "__main__":
    main()
