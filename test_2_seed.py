"""
test_2_seed.py
──────────────
Level 2: Verify the constants seed populated the hero, ability, and item tables.

Run AFTER seed_constants.py:
    python seed_constants.py
    python test_2_seed.py

Expected output:
    [OK] hero table has N rows  (expect ~124)
    [OK] Hero 'Anti-Mage' found (hero_id=1)
    [OK] ability table has N rows  (expect ~400+)
    [OK] Ability 'axe_berserkers_call' found
    [OK] item table has N rows  (expect ~200+)
    [OK] Item 'Blink Dagger' found
    ── All checks passed ──
"""

import sys
from dotenv import load_dotenv
from db import get_conn

load_dotenv()

failures = []

def ok(msg):   print(f"  [OK] {msg}")
def fail(msg): failures.append(msg); print(f"  [FAIL] {msg}")


def check_table(cur, table: str, min_rows: int, label: str):
    cur.execute(f"SELECT COUNT(*) AS n FROM {table};")
    n = cur.fetchone()["n"]
    if n >= min_rows:
        ok(f"{label} table has {n} rows")
    else:
        fail(f"{label} table has only {n} rows (expected >= {min_rows}) — run seed_constants.py")


def main():
    print("\n── Level 2: Seed / Constants ──\n")

    with get_conn() as conn:
        with conn.cursor() as cur:

            # ── Row counts ────────────────────────────────────────────────────
            check_table(cur, "hero",    120, "hero")
            check_table(cur, "ability", 300, "ability")
            check_table(cur, "item",    150, "item")

            # ── Spot-check specific well-known entries ─────────────────────
            cur.execute("SELECT hero_id FROM hero WHERE name = 'Anti-Mage';")
            row = cur.fetchone()
            if row and row["hero_id"] == 1:
                ok("Hero 'Anti-Mage' found (hero_id=1)")
            else:
                fail("Hero 'Anti-Mage' with hero_id=1 not found")

            cur.execute("SELECT ability_id FROM ability WHERE name = 'axe_berserkers_call';")
            row = cur.fetchone()
            if row:
                ok(f"Ability 'axe_berserkers_call' found (ability_id={row['ability_id']})")
            else:
                fail("Ability 'axe_berserkers_call' not found — seed may be incomplete")

            cur.execute("SELECT item_id FROM item WHERE name = 'Blink Dagger';")
            row = cur.fetchone()
            if row:
                ok(f"Item 'Blink Dagger' found (item_id={row['item_id']})")
            else:
                fail("Item 'Blink Dagger' not found — seed may be incomplete")

            # ── Ability cache warms correctly ──────────────────────────────
            from db import ability_name_to_id, invalidate_ability_cache
            invalidate_ability_cache()  # force fresh load
            result = ability_name_to_id(cur, "axe_berserkers_call")
            if result is not None:
                ok(f"ability_name_to_id() cache works → {result}")
            else:
                fail("ability_name_to_id('axe_berserkers_call') returned None")

    print()
    if failures:
        print(f"── {len(failures)} check(s) FAILED ──")
        sys.exit(1)
    else:
        print("── All checks passed ──\n")


if __name__ == "__main__":
    main()
