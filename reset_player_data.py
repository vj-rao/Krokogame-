#!/usr/bin/env python3
"""One-time CROCO GAME player/statistics/history reset.

Run inside the Railway Krokogame service container:
    python /app/reset_player_data.py

This script preserves the dictionary, word questions, game rules and settings.
It only clears tables whose names clearly indicate player, game-session/history,
round, tournament, score, rating, leaderboard or statistics data. It prints
the tables and row counts it will clear before committing.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from pathlib import Path

DB_PATH = os.environ.get("DATABASE_PATH", "/data/krokogame.sqlite3")
KEEP_EXACT = {
    "words", "word_questions", "questions", "question_bank", "wordbank",
    "settings", "config", "configuration", "categories", "migrations",
}
DATA_PATTERN = re.compile(
    r"(player|user|game|session|round|tournament|score|rating|leaderboard|"
    r"stat|history|record|participant|host)",
    re.IGNORECASE,
)
SAFE_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

def main() -> int:
    path = Path(DB_PATH)
    if not path.is_file():
        print(f"ERROR: database not found: {path}", file=sys.stderr)
        return 2

    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        tables = [
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        targets = [
            name for name in tables
            if name.lower() not in KEEP_EXACT and DATA_PATTERN.search(name)
            and SAFE_TABLE.fullmatch(name)
        ]
        if not targets:
            print("No matching player/statistics/history tables found. Nothing changed.")
            print("Tables present:", ", ".join(tables))
            return 1

        print("Database:", path)
        print("Tables to clear:")
        counts = {}
        for name in targets:
            count = db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            counts[name] = count
            print(f"  {name}: {count} rows")

        db.execute("BEGIN IMMEDIATE")
        for name in targets:
            db.execute(f'DELETE FROM "{name}"')
        # Reset auto-increment counters only for the cleared tables.
        db.executemany(
            "DELETE FROM sqlite_sequence WHERE name=?",
            [(name,) for name in targets],
        )
        db.commit()
        print("RESET COMPLETE. Dictionary/questions/settings were not directly cleared.")
        print("Deleted rows:", sum(counts.values()))
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

if __name__ == "__main__":
    raise SystemExit(main())
