"""
verify_load.py
──────────────
Checks row counts and interval_id resolution for a loaded session.

Usage:
    python verify_load.py --session-id 1
"""

import argparse
import sys
from dotenv import load_dotenv
from db import get_conn

load_dotenv()

TABLES = [
    ("exp_latency_interval", "interval"),
    ("exp_latency_timeline", "timeline"),
    ("exp_server_action",    "server actions"),
    ("exp_session_event",    "session events"),
    ("exp_combat_event",     "combat events"),
    ("exp_economy_event",    "economy events"),
    ("exp_ability_event",    "ability events"),
    ("exp_block_event",      "block events"),
    ("exp_raw_event",        "raw events"),
]

failures = []

def ok(msg):   print(f"  [OK]   {msg}")
def warn(msg): print(f"  [WARN] {msg}")
def fail(msg): failures.append(msg); print(f"  [FAIL] {msg}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-id", type=int, required=True)
    args = parser.parse_args()
    sid = args.session_id

    print(f"\n── Verify load for session_id={sid} ──\n")

    with get_conn() as conn:
        with conn.cursor() as cur:

            # Session exists?
            cur.execute("SELECT * FROM exp_session WHERE session_id = %s;", (sid,))
            row = cur.fetchone()
            if not row:
                fail(f"session_id={sid} not found in exp_session")
                sys.exit(1)
            ok(f"Session found: date={row['session_date']}  file={row['combatlog_file']}")

            # Row counts per table
            print()
            for table, label in TABLES:
                cur.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE session_id = %s;", (sid,))
                n = cur.fetchone()["n"]
                if n > 0:
                    ok(f"{label:20s} {n:>7,} rows")
                else:
                    warn(f"{label:20s}       0 rows  (file may have been missing)")

            # interval_id resolution quality for combat events
            print()
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(interval_id) AS with_interval,
                    COUNT(*) - COUNT(interval_id) AS without_interval
                FROM exp_combat_event
                WHERE session_id = %s;
                """,
                (sid,),
            )
            r = cur.fetchone()
            total = r["total"]
            if total > 0:
                pct = r["with_interval"] / total * 100
                if pct >= 90:
                    ok(f"Combat interval_id resolved: {r['with_interval']:,}/{total:,} ({pct:.1f}%)")
                elif pct >= 50:
                    warn(f"Combat interval_id resolved: {r['with_interval']:,}/{total:,} ({pct:.1f}%) — partial")
                else:
                    fail(f"Combat interval_id resolved: {r['with_interval']:,}/{total:,} ({pct:.1f}%) — too low")

            # Same for economy
            cur.execute(
                """
                SELECT COUNT(*) AS total, COUNT(interval_id) AS with_interval
                FROM exp_economy_event WHERE session_id = %s;
                """,
                (sid,),
            )
            r = cur.fetchone()
            if r["total"] > 0:
                pct = r["with_interval"] / r["total"] * 100
                ok(f"Economy interval_id resolved: {r['with_interval']:,}/{r['total']:,} ({pct:.1f}%)")

            # Damage per latency level preview
            print()
            print("  ── Damage by latency level (preview) ──")
            cur.execute(
                """
                SELECT
                    li.latency_ms,
                    ce.actor_team AS team_under_latency,
                    COUNT(*)        AS hit_count,
                    ROUND(AVG(ce.value), 1) AS avg_damage,
                    SUM(ce.value)   AS total_damage
                FROM exp_combat_event ce
                JOIN exp_latency_interval li ON li.interval_id = ce.interval_id
                WHERE ce.session_id = %s
                  AND ce.event_type = 'hit'
                  AND ce.unit = 'damage'
                GROUP BY li.latency_ms, ce.actor_team
                ORDER BY li.latency_ms, ce.actor_team;
                """,
                (sid,),
            )
            rows = cur.fetchall()
            if rows:
                print(f"  {'latency_ms':>10} {'team':>8} {'hits':>8} {'avg_dmg':>9} {'total_dmg':>11}")
                print("  " + "-" * 52)
                for r in rows:
                    print(f"  {r['latency_ms']:>10} {str(r['team_under_latency']):>8} "
                          f"{r['hit_count']:>8,} {float(r['avg_damage']):>9.1f} "
                          f"{r['total_damage']:>11,}")
            else:
                warn("No damage-by-latency data (interval_id resolution may have failed)")

            # Kill count per latency
            print()
            print("  ── Kills by latency level ──")
            cur.execute(
                """
                SELECT li.latency_ms, COUNT(*) AS kills
                FROM exp_combat_event ce
                JOIN exp_latency_interval li ON li.interval_id = ce.interval_id
                WHERE ce.session_id = %s AND ce.event_type = 'kill'
                GROUP BY li.latency_ms ORDER BY li.latency_ms;
                """,
                (sid,),
            )
            rows = cur.fetchall()
            if rows:
                for r in rows:
                    print(f"  {r['latency_ms']:>4}ms → {r['kills']} kills")
            else:
                warn("No kill data resolved to intervals")

    print()
    if failures:
        print(f"── {len(failures)} check(s) FAILED ──")
        sys.exit(1)
    else:
        print("── Verification complete ──\n")


if __name__ == "__main__":
    main()
