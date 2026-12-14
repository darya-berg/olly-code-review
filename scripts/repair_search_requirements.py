"""Preview/apply a narrowly scoped, idempotent repair; never sends messages."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path

from olly.config import load_settings
from olly.query_requirements import UNFURNISHED, extract_requirements, furniture_request


def repair_search_requirements(db_path: Path, *, since: str, apply: bool = False) -> list[dict]:
    mode = "rw" if apply else "ro"
    changes = []
    with sqlite3.connect(f"file:{db_path.resolve()}?mode={mode}", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        if apply:
            conn.execute("BEGIN IMMEDIATE")
        searches = conn.execute("SELECT * FROM searches WHERE is_active=1 AND created_at>=?", (since,)).fetchall()
        for search in searches:
            old = json.loads(search["important_preferences"] or "[]")
            preferences = list(dict.fromkeys(old + list(extract_requirements(search["raw_query"]))))
            pending = conn.execute("""SELECT * FROM pending_searches WHERE user_id=? AND mode='collecting'
                AND missing_field='city' AND updated_at>=?""", (search["user_id"], search["created_at"])).fetchone()
            # Only a standalone furniture clarification, not an unfinished new city search.
            pending_edit = bool(pending and re.fullmatch(
                r"\s*(?:без мебели|с мебелью)[.!]?\s*", pending["raw_query"], re.I))
            if pending_edit:
                newer = conn.execute("""SELECT 1 FROM events WHERE search_id=? AND event_type='search_updated'
                    AND created_at>? LIMIT 1""", (search["id"], pending["updated_at"])).fetchone()
                pending_edit = not newer
            furniture = bool(search["furniture"])
            if pending_edit:
                requested = furniture_request(pending["raw_query"])
                preferences = [p for p in preferences if p not in {"мебель", UNFURNISHED}]
                preferences.append(requested)
                furniture = requested == "мебель"
            elif UNFURNISHED in preferences:
                preferences = [p for p in preferences if p != "мебель"]
                furniture = False
            if preferences == old and furniture == bool(search["furniture"]) and not pending_edit:
                continue
            change = {"search_id": search["id"], "added": [p for p in preferences if p not in old],
                      "removed": [p for p in old if p not in preferences], "pending_repaired": pending_edit}
            changes.append(change)
            if not apply:
                continue
            raw_query = search["raw_query"] + (" " + pending["raw_query"] if pending_edit else "")
            conn.execute("UPDATE searches SET important_preferences=?, furniture=?, raw_query=? WHERE id=?",
                         (json.dumps(preferences, ensure_ascii=False), furniture, raw_query, search["id"]))
            if pending_edit:
                conn.execute("DELETE FROM pending_searches WHERE user_id=? AND updated_at=?",
                             (search["user_id"], pending["updated_at"]))
            conn.execute("INSERT INTO events (event_type, user_id, search_id, payload_json) VALUES (?, ?, ?, ?)",
                         ("search_requirements_repaired", search["user_id"], search["id"], json.dumps(change, ensure_ascii=False)))
    return changes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", required=True, help="UTC creation boundary, e.g. 2026-11-17 00:00:00")
    parser.add_argument("--apply", action="store_true", help="Apply only after a verified production backup and preview.")
    args = parser.parse_args()
    changes = repair_search_requirements(load_settings().db_path, since=args.since, apply=args.apply)
    print(json.dumps({"applied": args.apply, "changes": changes}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
