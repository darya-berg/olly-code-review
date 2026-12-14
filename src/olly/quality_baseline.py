"""Read-only quality measurements. Never export user IDs or message text."""
from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def distribution(values: list[float]) -> dict:
    valid = sorted(v for v in values if v is not None and math.isfinite(v) and v >= 0)
    return {
        "samples": len(valid),
        "invalid_samples": len(values) - len(valid),
        "p50_seconds": valid[math.ceil(len(valid) * .5) - 1] if valid else None,
        "p95_seconds": valid[math.ceil(len(valid) * .95) - 1] if valid else None,
    }


def quality_baseline(db_path: Path, *, days: int = 7, now: datetime | None = None) -> dict:
    if days < 1:
        raise ValueError("days must be positive")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    end = current.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    start = (current.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Match the explicit message event ID, never the nearest message/user.
        reply = conn.execute("""
            SELECT (julianday(MIN(r.created_at))-julianday(m.created_at))*86400 seconds
            FROM events m JOIN events r ON r.event_type='first_reply_sent'
              AND json_extract(r.payload_json,'$.message_event_id')=m.id
              AND r.user_id=m.user_id
            WHERE m.event_type='message_received' AND m.created_at BETWEEN ? AND ?
              AND r.created_at<=? GROUP BY m.id
        """, (start, end, end)).fetchall()
        messages = conn.execute("""SELECT count(*) FROM events WHERE event_type='message_received'
            AND created_at BETWEEN ? AND ?""", (start, end)).fetchone()[0]
        first = conn.execute("""
            SELECT (julianday(MIN(e.created_at))-julianday(s.created_at))*86400 seconds
            FROM searches s JOIN events e ON e.search_id=s.id AND e.event_type='listing_sent'
            WHERE s.created_at BETWEEN ? AND ? AND e.created_at BETWEEN s.created_at AND ? GROUP BY s.id
        """, (start, end, end)).fetchall()
        searches = conn.execute("SELECT count(*) FROM searches WHERE created_at BETWEEN ? AND ?", (start, end)).fetchone()[0]
        sources = []
        for row in conn.execute("""SELECT source, count(*) listings,
                sum(source_posted_at IS NOT NULL AND source_posted_at!='') publication_time_known,
                sum(price IS NOT NULL) price_known, sum(rooms IS NOT NULL) rooms_known,
                sum(city IS NOT NULL AND city!='') city_known,
                sum(photo_url IS NOT NULL AND photo_url!='') with_photo
            FROM listings WHERE first_seen_at BETWEEN ? AND ? GROUP BY source""", (start, end)):
            lag = conn.execute("""SELECT (julianday(first_seen_at)-julianday(source_posted_at))*86400
                FROM listings WHERE source=? AND first_seen_at BETWEEN ? AND ?
                AND julianday(source_posted_at) IS NOT NULL""", (row['source'], start, end)).fetchall()
            sources.append(dict(row, publication_to_discovery=distribution([r[0] for r in lag])))
        delivery = conn.execute("""SELECT state,count(*) attempts FROM delivery_attempts
            WHERE updated_at BETWEEN ? AND ? GROUP BY state""", (start, end)).fetchall()
        lag = conn.execute("""SELECT (julianday(e.created_at)-julianday(l.first_seen_at))*86400
            FROM events e JOIN listings l ON l.id=e.listing_id
            WHERE e.event_type='listing_sent' AND e.created_at BETWEEN ? AND ?""", (start, end)).fetchall()
        return {
            "since_utc": start, "until_utc": end,
            "first_reply": dict(distribution([r[0] for r in reply]), messages=messages,
                                without_linked_reply=messages-len(reply)),
            "search_to_first_card": dict(distribution([r[0] for r in first]), searches=searches,
                                         without_card=searches-len(first)),
            "discovery_to_card": distribution([r[0] for r in lag]),
            "delivery_states_last_updated_in_period": {r['state']: r['attempts'] for r in delivery},
            "sources_discovered_in_period": sources,
            "limitations": [
                "Timestamps have one-second resolution; zero does not mean instant.",
                "Missing linked replies are unobserved outcomes, not proven failures.",
                "Search-to-card includes waiting for supply; it is not processing latency.",
                "Publication dates may be source refresh dates; discovery is not publication.",
                "Delivery states describe local records, not proof of Telegram receipt or reading.",
                "Match precision, cross-source duplicates, availability and actual costs require separate evidence.",
            ],
        }
