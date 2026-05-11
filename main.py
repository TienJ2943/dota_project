"""
main.py
───────
Entry point for the Dota 2 replay pipeline.

File pairing
────────────
Replays and combat logs are paired by filename stem:
    replays/12345.dem  +  combatlogs/12345.log  (both present)
    replays/12345.dem                            (dem only — log is optional)

If no matching .log file is found the match is still parsed from the .dem
alone — kills and damage events from the replay are still captured.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from pipeline import run_pipeline

load_dotenv()

REPLAY_DIR    = os.getenv("REPLAY_DIR")
COMBATLOG_DIR = os.getenv("COMBATLOG_DIR", REPLAY_DIR)   # default to same folder


def discover_pairs(replay_dir: str, combatlog_dir: str) -> list[tuple[str, str | None]]:
    """
    Find all .dem files in replay_dir and optionally pair each with a
    matching .log file in combatlog_dir.

    Returns
    -------
    List of (dem_path, log_path_or_None) tuples.
    """
    replay_path = Path(replay_dir)
    combat_path = Path(combatlog_dir)

    if not replay_path.exists():
        raise RuntimeError(f"REPLAY_DIR does not exist: {replay_dir}")

    pairs: list[tuple[str, str | None]] = []

    dem_files = sorted(replay_path.glob("*.dem"))
    if not dem_files:
        print(f"[WARN] No .dem files found in {replay_dir}")
        return pairs

    for dem_file in dem_files:
        log_file = combat_path / f"{dem_file.stem}.log"
        if log_file.exists():
            pairs.append((str(dem_file), str(log_file)))
            print(f"[PAIR]  {dem_file.name}  +  {log_file.name}")
        else:
            pairs.append((str(dem_file), None))
            print(f"[DEM]   {dem_file.name}  (no combat log — dem-only mode)")

    return pairs


def main() -> None:
    if not REPLAY_DIR:
        raise RuntimeError("REPLAY_DIR must be set in .env")

    print(f"Replay dir    : {REPLAY_DIR}")
    print(f"Combatlog dir : {COMBATLOG_DIR}")
    print()

    pairs = discover_pairs(REPLAY_DIR, COMBATLOG_DIR)
    print(f"\nDiscovered {len(pairs)} replay file(s)\n")

    if not pairs:
        return

    run_pipeline(pairs)


if __name__ == "__main__":
    main()
