"""
test_1_db_connection.py
────────────────────────
Level 1: Verify Python can connect to PostgreSQL and that all expected
tables exist.

Run:
    python test_1_db_connection.py

Expected output (all green):
    [OK] Connected to PostgreSQL  (version: PostgreSQL 15.x ...)
    [OK] Table 'matches' exists
    [OK] Table 'match_player' exists
    ... (one line per table)
    [OK] Enum 'team_side' exists
    ── All checks passed ──
"""

import sys
from dotenv import load_dotenv
from db import get_conn

load_dotenv()

EXPECTED_TABLES = [
    "matches",
    "match_player",
    "match_team_summary",
    "match_draft_action",
    "match_player_item_snapshot",
    "event_kill",
    "event_damage",
    "event_heal",
    "event_ability_cast",
    "event_item_tx",
    "event_rune",
    "event_ward",
    "event_objective",
    "event_chat",
    "hero",
    "ability",
    "item",
    "player",
    "patch",
    "region",
    "mode",
    "lobby_type",
    "team",
    "ingestion_run",
    "raw_file",
    "match_ingestion",
    "match_replay_metadata",
    "match_event_raw",
    "match_gsi_snapshot",
]

EXPECTED_ENUMS = ["team_side"]

failures = []

def ok(msg):  print(f"  [OK] {msg}")
def fail(msg): failures.append(msg); print(f"  [FAIL] {msg}")


def main():
    print("\n── Level 1: DB Connection & Schema ──\n")

    # ── Connection ────────────────────────────────────────────────────────────
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version();")
                version = cur.fetchone()["version"]
            ok(f"Connected to PostgreSQL  ({version[:40]}...)")
    except Exception as e:
        fail(f"Cannot connect: {e}")
        print("\n── FAILED (cannot proceed without a DB connection) ──")
        sys.exit(1)

    # ── Tables ────────────────────────────────────────────────────────────────
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT tablename FROM pg_tables WHERE schemaname = 'public';
            """)
            existing_tables = {r["tablename"] for r in cur.fetchall()}

            for table in EXPECTED_TABLES:
                if table in existing_tables:
                    ok(f"Table '{table}' exists")
                else:
                    fail(f"Table '{table}' MISSING — did you run schema.sql?")

            # ── Enums ─────────────────────────────────────────────────────────
            cur.execute("""
                SELECT t.typname FROM pg_type t
                JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = 'public' AND t.typtype = 'e';
            """)
            existing_enums = {r["typname"] for r in cur.fetchall()}

            for enum in EXPECTED_ENUMS:
                if enum in existing_enums:
                    ok(f"Enum '{enum}' exists")
                else:
                    fail(f"Enum '{enum}' MISSING — did you run schema.sql?")

    # ── Result ────────────────────────────────────────────────────────────────
    print()
    if failures:
        print(f"── {len(failures)} check(s) FAILED ──")
        sys.exit(1)
    else:
        print("── All checks passed ──\n")


if __name__ == "__main__":
    main()
