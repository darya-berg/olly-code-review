from __future__ import annotations

import sqlite3
import json
from datetime import timedelta, timezone
from pathlib import Path
from sqlite3 import Row
from typing import Any
from zoneinfo import ZoneInfo

from olly.location_normalization import row_location
from olly.models import LikedApartment, Listing, ParsedQuery, PendingSearch, SearchFilter, UserProfile
from olly.search_flow import deserialize_float_list, deserialize_list, serialize_float_list, serialize_list
from olly.subscriptions import (
    SUBSCRIPTION_LAUNCH_AT,
    format_db_datetime,
    is_user_before_subscription_launch,
    paid_extension_base,
    parse_db_datetime,
    trial_end_for,
    utcnow,
)


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def init(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    telegram_user_id INTEGER PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    username TEXT,
                    first_name TEXT,
                    language TEXT NOT NULL DEFAULT 'ru',
                    notifications_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS searches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    raw_query TEXT NOT NULL,
                    city TEXT,
                    city_options TEXT NOT NULL DEFAULT '[]',
                    district TEXT,
                    district_options TEXT NOT NULL DEFAULT '[]',
                    neighborhood TEXT,
                    neighborhood_options TEXT NOT NULL DEFAULT '[]',
                    location_city_id TEXT,
                    location_district_id TEXT,
                    location_neighborhood_id TEXT,
                    preferred_city_options TEXT NOT NULL DEFAULT '[]',
                    preferred_district_options TEXT NOT NULL DEFAULT '[]',
                    preferred_neighborhood_options TEXT NOT NULL DEFAULT '[]',
                    preferred_location_city_ids TEXT NOT NULL DEFAULT '[]',
                    preferred_location_district_ids TEXT NOT NULL DEFAULT '[]',
                    preferred_location_neighborhood_ids TEXT NOT NULL DEFAULT '[]',
                    min_price INTEGER,
                    max_price INTEGER,
                    rooms REAL,
                    rooms_options TEXT NOT NULL DEFAULT '[]',
                    rooms_min REAL,
                    rooms_max REAL,
                    area_min_sqm REAL,
                    housing_type TEXT NOT NULL DEFAULT 'apartment',
                    lease_type TEXT NOT NULL DEFAULT 'long_term',
                    no_broker INTEGER NOT NULL DEFAULT 0,
                    pets_allowed INTEGER NOT NULL DEFAULT 0,
                    balcony INTEGER NOT NULL DEFAULT 0,
                    furniture INTEGER NOT NULL DEFAULT 0,
                    elevator INTEGER NOT NULL DEFAULT 0,
                    parking INTEGER NOT NULL DEFAULT 0,
                    mamad INTEGER NOT NULL DEFAULT 0,
                    entry_date TEXT,
                    important_preferences TEXT NOT NULL DEFAULT '[]',
                    nice_to_have_preferences TEXT NOT NULL DEFAULT '[]',
                    free_text_preferences TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    backfill_needed INTEGER NOT NULL DEFAULT 1,
                    backfill_completed_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS ad_attribution (
                    user_id INTEGER PRIMARY KEY REFERENCES users (telegram_user_id),
                    ad_tag TEXT NOT NULL,
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    first_search_id INTEGER REFERENCES searches (id)
                );

                CREATE TABLE IF NOT EXISTS listings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    photo_url TEXT,
                    photo_count INTEGER NOT NULL DEFAULT 0,
                    photo_urls TEXT NOT NULL DEFAULT '[]',
                    title TEXT NOT NULL,
                    location TEXT,
                    city TEXT,
                    district TEXT,
                    neighborhood TEXT,
                    location_city_id TEXT,
                    location_district_id TEXT,
                    location_neighborhood_id TEXT,
                    street TEXT,
                    price INTEGER,
                    rooms REAL,
                    bedrooms REAL,
                    is_broker INTEGER NOT NULL DEFAULT 0,
                    area_sqm REAL,
                    floor INTEGER,
                    total_floors INTEGER,
                    entry_date TEXT,
                    source_posted_at TEXT,
                    features TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    first_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(source, external_id)
                );

                CREATE TABLE IF NOT EXISTS sent_notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    search_id INTEGER NOT NULL,
                    listing_id INTEGER NOT NULL,
                    sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    scheduled_delivery INTEGER,
                    UNIQUE(search_id, listing_id),
                    FOREIGN KEY (search_id) REFERENCES searches (id),
                    FOREIGN KEY (listing_id) REFERENCES listings (id)
                );

                CREATE TABLE IF NOT EXISTS liked_apartments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    listing_id INTEGER NOT NULL,
                    liked_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, listing_id),
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id),
                    FOREIGN KEY (listing_id) REFERENCES listings (id)
                );

                CREATE TABLE IF NOT EXISTS shown_listings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    listing_id INTEGER NOT NULL,
                    shown_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, listing_id),
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id),
                    FOREIGN KEY (listing_id) REFERENCES listings (id)
                );

                CREATE TABLE IF NOT EXISTS rejected_listings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    listing_id INTEGER NOT NULL,
                    rejected_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, listing_id),
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id),
                    FOREIGN KEY (listing_id) REFERENCES listings (id)
                );

                CREATE TABLE IF NOT EXISTS pending_searches (
                    user_id INTEGER PRIMARY KEY,
                    raw_query TEXT NOT NULL,
                    city TEXT,
                    city_options TEXT NOT NULL DEFAULT '[]',
                    district TEXT,
                    district_options TEXT NOT NULL DEFAULT '[]',
                    neighborhood TEXT,
                    neighborhood_options TEXT NOT NULL DEFAULT '[]',
                    location_city_id TEXT,
                    location_district_id TEXT,
                    location_neighborhood_id TEXT,
                    preferred_city_options TEXT NOT NULL DEFAULT '[]',
                    preferred_district_options TEXT NOT NULL DEFAULT '[]',
                    preferred_neighborhood_options TEXT NOT NULL DEFAULT '[]',
                    preferred_location_city_ids TEXT NOT NULL DEFAULT '[]',
                    preferred_location_district_ids TEXT NOT NULL DEFAULT '[]',
                    preferred_location_neighborhood_ids TEXT NOT NULL DEFAULT '[]',
                    min_price INTEGER,
                    max_price INTEGER,
                    rooms REAL,
                    rooms_options TEXT NOT NULL DEFAULT '[]',
                    rooms_min REAL,
                    rooms_max REAL,
                    area_min_sqm REAL,
                    housing_type TEXT NOT NULL DEFAULT 'apartment',
                    lease_type TEXT NOT NULL DEFAULT 'long_term',
                    no_broker INTEGER NOT NULL DEFAULT 0,
                    pets_allowed INTEGER NOT NULL DEFAULT 0,
                    balcony INTEGER NOT NULL DEFAULT 0,
                    furniture INTEGER NOT NULL DEFAULT 0,
                    elevator INTEGER NOT NULL DEFAULT 0,
                    parking INTEGER NOT NULL DEFAULT 0,
                    mamad INTEGER NOT NULL DEFAULT 0,
                    entry_date TEXT,
                    important_preferences TEXT NOT NULL DEFAULT '[]',
                    nice_to_have_preferences TEXT NOT NULL DEFAULT '[]',
                    free_text_preferences TEXT,
                    missing_field TEXT,
                    mode TEXT NOT NULL DEFAULT 'collecting',
                    editing_search_id INTEGER,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS pending_support_requests (
                    user_id INTEGER PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS support_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    username TEXT,
                    first_name TEXT,
                    direction TEXT NOT NULL,
                    message_text TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS support_threads (
                    support_chat_id INTEGER NOT NULL,
                    support_message_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_chat_id INTEGER NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (support_chat_id, support_message_id),
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS telegram_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    amount INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    invoice_payload TEXT NOT NULL,
                    telegram_payment_charge_id TEXT NOT NULL UNIQUE,
                    provider_payment_charge_id TEXT,
                    raw_payment_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS notification_attempts (
                    user_id INTEGER NOT NULL,
                    notification_key TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    error_type TEXT,
                    retry_at TEXT,
                    telegram_message_id INTEGER,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, notification_key)
                );

                CREATE TABLE IF NOT EXISTS user_access (
                    user_id INTEGER PRIMARY KEY,
                    trial_started_at TEXT,
                    trial_ends_at TEXT,
                    paid_until TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id)
                );

                CREATE TABLE IF NOT EXISTS delivery_attempts (
                    user_id INTEGER NOT NULL,
                    listing_id INTEGER NOT NULL,
                    search_id INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending'
                        CHECK(state IN ('pending','sending','sent','retryable','uncertain','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    retry_at TEXT,
                    telegram_message_id INTEGER,
                    error_type TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(user_id, listing_id)
                );
                CREATE INDEX IF NOT EXISTS idx_delivery_state_updated ON delivery_attempts(state, updated_at);

                CREATE TABLE IF NOT EXISTS location_collection (
                    city_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    checked_at TEXT,
                    next_run_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    fetched INTEGER NOT NULL DEFAULT 0,
                    new_listings INTEGER NOT NULL DEFAULT 0,
                    error_type TEXT,
                    PRIMARY KEY(city_id, source)
                );
                CREATE INDEX IF NOT EXISTS idx_location_collection_due ON location_collection(next_run_at);

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    user_id INTEGER,
                    chat_id INTEGER,
                    event_type TEXT NOT NULL,
                    search_id INTEGER,
                    listing_id INTEGER,
                    telegram_message_id INTEGER,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY (user_id) REFERENCES users (telegram_user_id),
                    FOREIGN KEY (search_id) REFERENCES searches (id),
                    FOREIGN KEY (listing_id) REFERENCES listings (id)
                );

                CREATE INDEX IF NOT EXISTS idx_events_user_type_created
                ON events(user_id, event_type, created_at);
                CREATE INDEX IF NOT EXISTS idx_events_type_created
                ON events(event_type, created_at);
                CREATE INDEX IF NOT EXISTS idx_events_user_id
                ON events(user_id, id);
                CREATE INDEX IF NOT EXISTS idx_events_search_type_id
                ON events(search_id, event_type, id);
                CREATE INDEX IF NOT EXISTS idx_events_created
                ON events(created_at);

                CREATE INDEX IF NOT EXISTS idx_listings_recent_posted_seen
                ON listings(COALESCE(source_posted_at, first_seen_at));
                CREATE INDEX IF NOT EXISTS idx_listings_valid_recent_posted_seen
                ON listings(COALESCE(datetime(source_posted_at), datetime(first_seen_at)), id);

                CREATE INDEX IF NOT EXISTS idx_listings_first_seen
                ON listings(first_seen_at);

                CREATE INDEX IF NOT EXISTS idx_searches_active_user
                ON searches(is_active, user_id);

                CREATE INDEX IF NOT EXISTS idx_user_access_trial_ends
                ON user_access(trial_ends_at);
                """
            )
            self._ensure_user_column(conn, "language", "TEXT NOT NULL DEFAULT 'ru'")
            self._ensure_user_column(conn, "notifications_enabled", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_user_column(conn, "telegram_blocked_at", "TEXT")
            self._ensure_search_column(conn, "district", "TEXT")
            self._ensure_search_column(conn, "city_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "district_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "neighborhood", "TEXT")
            self._ensure_search_column(conn, "neighborhood_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "location_city_id", "TEXT")
            self._ensure_search_column(conn, "location_district_id", "TEXT")
            self._ensure_search_column(conn, "location_neighborhood_id", "TEXT")
            self._ensure_search_column(conn, "preferred_city_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "preferred_district_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "preferred_neighborhood_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "preferred_location_city_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "preferred_location_district_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "preferred_location_neighborhood_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "min_price", "INTEGER")
            self._ensure_search_column(conn, "rooms_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "rooms_min", "REAL")
            self._ensure_search_column(conn, "rooms_max", "REAL")
            self._ensure_search_column(conn, "area_min_sqm", "REAL")
            self._ensure_search_column(conn, "housing_type", "TEXT NOT NULL DEFAULT 'apartment'")
            self._ensure_search_column(conn, "lease_type", "TEXT NOT NULL DEFAULT 'long_term'")
            self._ensure_search_column(conn, "no_broker", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "pets_allowed", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "balcony", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "furniture", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "elevator", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "parking", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "mamad", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_search_column(conn, "entry_date", "TEXT")
            self._ensure_search_column(conn, "important_preferences", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "nice_to_have_preferences", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_search_column(conn, "free_text_preferences", "TEXT")
            self._ensure_search_column(conn, "backfill_needed", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_search_column(conn, "backfill_completed_at", "TEXT")
            self._ensure_listing_column(conn, "photo_url", "TEXT")
            self._ensure_listing_column(conn, "photo_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_listing_column(conn, "photo_urls", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_listing_column(conn, "neighborhood", "TEXT")
            self._ensure_listing_column(conn, "location_city_id", "TEXT")
            self._ensure_listing_column(conn, "location_district_id", "TEXT")
            self._ensure_listing_column(conn, "location_neighborhood_id", "TEXT")
            self._ensure_listing_column(conn, "street", "TEXT")
            self._ensure_listing_column(conn, "area_sqm", "REAL")
            self._ensure_listing_column(conn, "floor", "INTEGER")
            self._ensure_listing_column(conn, "total_floors", "INTEGER")
            self._ensure_listing_column(conn, "entry_date", "TEXT")
            self._ensure_listing_column(conn, "source_posted_at", "TEXT")
            self._ensure_listing_column(conn, "bedrooms", "REAL")
            self._ensure_listing_column(conn, "features", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_listing_column(conn, "is_broker", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "pets_allowed", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "city_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "district_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "neighborhood", "TEXT")
            self._ensure_pending_search_column(conn, "neighborhood_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "location_city_id", "TEXT")
            self._ensure_pending_search_column(conn, "location_district_id", "TEXT")
            self._ensure_pending_search_column(conn, "location_neighborhood_id", "TEXT")
            self._ensure_pending_search_column(conn, "preferred_city_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "preferred_district_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "preferred_neighborhood_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "preferred_location_city_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "preferred_location_district_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "preferred_location_neighborhood_ids", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "min_price", "INTEGER")
            self._ensure_pending_search_column(conn, "rooms_options", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "rooms_min", "REAL")
            self._ensure_pending_search_column(conn, "rooms_max", "REAL")
            self._ensure_pending_search_column(conn, "area_min_sqm", "REAL")
            self._ensure_pending_search_column(conn, "housing_type", "TEXT NOT NULL DEFAULT 'apartment'")
            self._ensure_pending_search_column(conn, "lease_type", "TEXT NOT NULL DEFAULT 'long_term'")
            self._ensure_pending_search_column(conn, "balcony", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "furniture", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "elevator", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "parking", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "mamad", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_pending_search_column(conn, "entry_date", "TEXT")
            self._ensure_pending_search_column(conn, "important_preferences", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "nice_to_have_preferences", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_pending_search_column(conn, "free_text_preferences", "TEXT")
            self._ensure_pending_search_column(conn, "mode", "TEXT NOT NULL DEFAULT 'collecting'")
            self._ensure_pending_search_column(conn, "editing_search_id", "INTEGER")
            conn.execute("BEGIN IMMEDIATE")
            self._ensure_listing_column(conn, "last_live_seen_at", "TEXT")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(sent_notifications)")}
            if "scheduled_delivery" not in columns:
                conn.execute("ALTER TABLE sent_notifications ADD COLUMN scheduled_delivery INTEGER")
            self._backfill_short_term_lease_type(conn)
            self._backfill_rejected_listings(conn)

    def get_user_row(self, telegram_user_id: int) -> Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT telegram_user_id, chat_id, username, first_name, language, notifications_enabled, telegram_blocked_at, created_at
                FROM users
                WHERE telegram_user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()

    def get_user_access(self, telegram_user_id: int) -> Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT user_id, trial_started_at, trial_ends_at, paid_until, created_at, updated_at
                FROM user_access
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()

    def user_has_delivery_access(self, telegram_user_id: int, *, now=None, launch_at: str = SUBSCRIPTION_LAUNCH_AT) -> bool:
        user_row = self.get_user_row(telegram_user_id)
        if user_row is not None and user_row["telegram_blocked_at"]:
            return False
        if is_user_before_subscription_launch(user_row, launch_at=launch_at):
            return True
        access = self.get_user_access(telegram_user_id)
        if access is None:
            return True
        current = now or utcnow()
        return bool(
            (access["paid_until"] and access["paid_until"] > format_db_datetime(current))
            or (access["trial_ends_at"] and access["trial_ends_at"] > format_db_datetime(current))
        )

    def maybe_start_trial_after_listing_sent(
        self,
        telegram_user_id: int,
        *,
        now=None,
        launch_at: str = SUBSCRIPTION_LAUNCH_AT,
    ) -> Row | None:
        current = now or utcnow()
        user_row = self.get_user_row(telegram_user_id)
        if is_user_before_subscription_launch(user_row, launch_at=launch_at):
            return None
        started_at = format_db_datetime(current)
        trial_ends_at = format_db_datetime(trial_end_for(current))
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT user_id, trial_started_at, trial_ends_at, paid_until, created_at, updated_at
                FROM user_access
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()
            if existing is not None:
                return None
            conn.execute(
                """
                INSERT INTO user_access (user_id, trial_started_at, trial_ends_at, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (telegram_user_id, started_at, trial_ends_at),
            )
            return conn.execute(
                """
                SELECT user_id, trial_started_at, trial_ends_at, paid_until, created_at, updated_at
                FROM user_access
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()

    def extend_paid_access(self, telegram_user_id: int, *, days: int, now=None) -> Row:
        current = now or utcnow()
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT user_id, trial_started_at, trial_ends_at, paid_until, created_at, updated_at
                FROM user_access
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()
            paid_until = format_db_datetime(paid_extension_base(existing, now=current) + timedelta(days=days))
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO user_access (user_id, paid_until, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    """,
                    (telegram_user_id, paid_until),
                )
            else:
                conn.execute(
                    """
                    UPDATE user_access
                    SET paid_until = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE user_id = ?
                    """,
                    (paid_until, telegram_user_id),
                )
            return conn.execute(
                """
                SELECT user_id, trial_started_at, trial_ends_at, paid_until, created_at, updated_at
                FROM user_access
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()

    def extend_paid_access_once(self, telegram_user_id: int, *, payment_id: int,
                                plan_id: str, days: int, now=None) -> Row | None:
        """Commit the access grant and its replay marker in one transaction."""
        current = parse_db_datetime(format_db_datetime(now or utcnow()))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            payment = conn.execute("SELECT user_id FROM telegram_payments WHERE id = ?", (payment_id,)).fetchone()
            if payment is None or payment["user_id"] != telegram_user_id:
                raise ValueError("Payment does not belong to this user")
            previous = conn.execute(
                "SELECT 1 FROM events WHERE event_type = 'paid_access_extended' "
                "AND user_id = ? AND json_extract(payload_json, '$.payment_id') = ? LIMIT 1",
                (telegram_user_id, payment_id),
            ).fetchone()
            if previous is not None:
                return None
            existing = conn.execute("SELECT * FROM user_access WHERE user_id = ?", (telegram_user_id,)).fetchone()
            paid_until = format_db_datetime(paid_extension_base(existing, now=current) + timedelta(days=days))
            conn.execute(
                "INSERT INTO user_access (user_id, paid_until, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id) DO UPDATE SET paid_until = excluded.paid_until, updated_at = CURRENT_TIMESTAMP",
                (telegram_user_id, paid_until),
            )
            conn.execute(
                "INSERT INTO events (user_id, event_type, payload_json) VALUES (?, 'paid_access_extended', ?)",
                (telegram_user_id, json.dumps({"payment_id": payment_id, "plan_id": plan_id,
                                             "days": days, "paid_until": paid_until}, sort_keys=True)),
            )
            return conn.execute("SELECT * FROM user_access WHERE user_id = ?", (telegram_user_id,)).fetchone()

    def list_subscription_nudges_due(self, *, now=None, limit: int = 100, searches_created_since: str | None = None) -> list[dict]:
        from olly.renewal import plan_renewal, RENEWAL_EVENT_TYPES
        if limit <= 0:
            return []
        current = now or utcnow()
        with self._connect() as conn:
            candidates = conn.execute("""
                SELECT ua.*, u.chat_id, MAX(s.id) AS search_id
                FROM user_access ua JOIN users u ON u.telegram_user_id=ua.user_id
                JOIN searches s ON s.user_id=ua.user_id AND s.is_active=1
                WHERE u.notifications_enabled=1 AND u.telegram_blocked_at IS NULL
                  AND u.created_at >= ? AND (? IS NULL OR s.created_at >= ?)
                GROUP BY ua.user_id ORDER BY COALESCE(ua.paid_until, ua.trial_ends_at)
            """, (SUBSCRIPTION_LAUNCH_AT, searches_created_since, searches_created_since)).fetchall()
            result = []
            placeholders = ','.join('?' for _ in RENEWAL_EVENT_TYPES)
            for candidate in candidates:
                events = conn.execute(f"SELECT * FROM events WHERE user_id=? AND event_type IN ({placeholders})",
                                      (candidate['user_id'], *RENEWAL_EVENT_TYPES)).fetchall()
                attempts = conn.execute(f"""SELECT * FROM notification_attempts WHERE user_id=? AND
                    (notification_key IN ({placeholders}) OR notification_key LIKE 'subscription:%'
                     OR notification_key LIKE 'renewal_new_matches:%')""",
                    (candidate['user_id'], *RENEWAL_EVENT_TYPES)).fetchall()
                plan = plan_renewal(candidate, events, attempts, now=current)
                if plan:
                    result.append({**dict(candidate), **plan})
                    if len(result) >= limit: break
            return result

    def list_activation_search_nudges_due(self, *, now=None, limit: int = 100, started_since: str | None = None) -> list[Row]:
        current = format_db_datetime(now or utcnow())
        with self._connect() as conn:
            return conn.execute(
                """
                WITH latest_start AS (
                    SELECT user_id, chat_id, MAX(created_at) AS started_at
                    FROM events
                    WHERE event_type = 'start_command_received'
                      AND user_id IS NOT NULL
                      AND chat_id IS NOT NULL
                    GROUP BY user_id
                )
                SELECT
                    ls.user_id,
                    ls.chat_id,
                    ls.started_at
                FROM latest_start ls
                JOIN users u ON u.telegram_user_id = ls.user_id
                LEFT JOIN searches s ON s.user_id = ls.user_id
                LEFT JOIN pending_searches ps ON ps.user_id = ls.user_id
                LEFT JOIN user_access ua ON ua.user_id = ls.user_id
                LEFT JOIN events nudge
                    ON nudge.user_id = ls.user_id
                   AND nudge.event_type = 'activation_search_reminder_sent'
                   AND nudge.created_at >= ls.started_at
                LEFT JOIN events support
                    ON support.user_id = ls.user_id
                   AND support.event_type = 'support_message_received'
                   AND support.created_at >= ls.started_at
                WHERE u.notifications_enabled = 1 AND u.telegram_blocked_at IS NULL
                  AND (? IS NULL OR ls.started_at >= ?)
                  AND datetime(ls.started_at, '+1 hour') <= ?
                  AND s.id IS NULL
                  AND ps.user_id IS NULL
                  AND ua.user_id IS NULL
                  AND nudge.id IS NULL
                  AND support.id IS NULL
                ORDER BY ls.started_at ASC
                LIMIT ?
                """,
                (started_since, started_since, current, int(limit)),
            ).fetchall()

    def list_activation_search_followups_due(self, *, now=None, limit: int = 100, started_since: str | None = None) -> list[Row]:
        current = format_db_datetime(now or utcnow())
        day_start = parse_db_datetime(current).replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Asia/Jerusalem')).replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = format_db_datetime(day_start)
        with self._connect() as conn:
            return conn.execute(
                """
                WITH latest_start AS (
                    SELECT user_id, chat_id, MAX(created_at) AS started_at
                    FROM events
                    WHERE event_type = 'start_command_received'
                      AND user_id IS NOT NULL
                      AND chat_id IS NOT NULL
                    GROUP BY user_id
                )
                SELECT
                    ls.user_id,
                    ls.chat_id,
                    ls.started_at,
                    first_nudge.created_at AS first_nudge_at
                FROM latest_start ls
                JOIN users u ON u.telegram_user_id = ls.user_id
                LEFT JOIN searches s ON s.user_id = ls.user_id
                LEFT JOIN pending_searches ps ON ps.user_id = ls.user_id
                LEFT JOIN user_access ua ON ua.user_id = ls.user_id
                JOIN events first_nudge
                    ON first_nudge.user_id = ls.user_id
                   AND first_nudge.event_type = 'activation_search_reminder_sent'
                   AND first_nudge.created_at >= ls.started_at
                LEFT JOIN events second_nudge
                    ON second_nudge.user_id = ls.user_id
                   AND second_nudge.event_type = 'activation_search_followup_sent'
                   AND second_nudge.created_at >= ls.started_at
                LEFT JOIN events support
                    ON support.user_id = ls.user_id
                   AND support.event_type = 'support_message_received'
                   AND support.created_at >= ls.started_at
                WHERE u.notifications_enabled = 1 AND u.telegram_blocked_at IS NULL
                  AND (? IS NULL OR ls.started_at >= ?)
                  AND datetime(ls.started_at, '+20 hours') <= ?
                  AND first_nudge.created_at < ?
                  AND s.id IS NULL
                  AND ps.user_id IS NULL
                  AND ua.user_id IS NULL
                  AND second_nudge.id IS NULL
                  AND support.id IS NULL
                ORDER BY ls.started_at ASC
                LIMIT ?
                """,
                (started_since, started_since, current, day_start, int(limit)),
            ).fetchall()

    def record_telegram_payment(
        self,
        *,
        user_id: int,
        chat_id: int,
        amount: int,
        currency: str,
        invoice_payload: str,
        telegram_payment_charge_id: str,
        provider_payment_charge_id: str | None,
        raw_payment: dict[str, Any] | None = None,
    ) -> int:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO telegram_payments (
                    user_id, chat_id, amount, currency, invoice_payload,
                    telegram_payment_charge_id, provider_payment_charge_id, raw_payment_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    chat_id,
                    amount,
                    currency,
                    invoice_payload,
                    telegram_payment_charge_id,
                    provider_payment_charge_id,
                    json.dumps(raw_payment or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
            row = conn.execute(
                """
                SELECT id
                FROM telegram_payments
                WHERE telegram_payment_charge_id = ?
                """,
                (telegram_payment_charge_id,),
            ).fetchone()
            return int(row["id"])

    def list_recent_telegram_payments(self, limit: int = 10) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    id, user_id, chat_id, amount, currency, invoice_payload,
                    telegram_payment_charge_id, provider_payment_charge_id, created_at
                FROM telegram_payments
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            )
            return cursor.fetchall()

    def list_admin_user_summaries(self, limit: int = 20) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    u.telegram_user_id,
                    u.chat_id,
                    u.username,
                    u.first_name,
                    u.notifications_enabled,
                    u.created_at,
                    COUNT(DISTINCT s.id) AS searches_count,
                    COUNT(DISTINCT CASE WHEN s.is_active = 1 THEN s.id END) AS active_searches_count,
                    COUNT(DISTINCT sn.id) AS sent_count,
                    COUNT(DISTINCT r.id) AS rejected_count,
                    MAX(e.created_at) AS last_event_at
                FROM users u
                LEFT JOIN searches s ON s.user_id = u.telegram_user_id
                LEFT JOIN sent_notifications sn ON sn.search_id = s.id
                LEFT JOIN events r
                    ON r.user_id = u.telegram_user_id
                   AND r.event_type = 'listing_rejected_by_user'
                LEFT JOIN events e ON e.user_id = u.telegram_user_id
                GROUP BY u.telegram_user_id
                ORDER BY COALESCE(MAX(e.created_at), u.created_at) DESC, u.created_at DESC
                LIMIT ?
                """,
                (int(limit),),
            )
            return cursor.fetchall()

    def list_user_journey_events(self, telegram_user_id: int, limit: int = 20) -> list[Row]:
        journey_event_types = (
            "user_message_received",
            "parse_result",
            "search_created",
            "search_updated",
            "search_paused",
            "search_resumed",
            "listing_sent",
            "button_clicked",
            "listing_rejected_by_user",
            "support_message_received",
        )
        placeholders = ",".join("?" for _ in journey_event_types)
        with self._connect() as conn:
            cursor = conn.execute(
                f"""
                SELECT
                    e.id,
                    e.created_at,
                    e.event_type,
                    e.search_id,
                    e.listing_id,
                    e.telegram_message_id,
                    e.payload_json,
                    l.source AS listing_source,
                    l.external_id AS listing_external_id,
                    l.url AS listing_url,
                    l.title AS listing_title,
                    l.price AS listing_price,
                    l.rooms AS listing_rooms,
                    l.bedrooms AS listing_bedrooms
                FROM events e
                LEFT JOIN listings l ON l.id = e.listing_id
                WHERE e.user_id = ?
                  AND e.event_type IN ({placeholders})
                ORDER BY e.created_at DESC, e.id DESC
                LIMIT ?
                """,
                (telegram_user_id, *journey_event_types, int(limit)),
            )
            return cursor.fetchall()

    def log_event(
        self,
        event_type: str,
        *,
        user_id: int | None = None,
        chat_id: int | None = None,
        search_id: int | None = None,
        listing_id: int | None = None,
        telegram_message_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO events (
                    user_id, chat_id, event_type, search_id, listing_id,
                    telegram_message_id, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    chat_id,
                    event_type,
                    search_id,
                    listing_id,
                    telegram_message_id,
                    json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                ),
            )
            return int(cursor.lastrowid)

    def find_latest_sent_search_id_for_user_listing(self, user_id: int, listing_id: int) -> int | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT sn.search_id
                FROM sent_notifications sn
                JOIN searches s ON s.id = sn.search_id
                WHERE s.user_id = ? AND sn.listing_id = ?
                ORDER BY sn.sent_at DESC, sn.id DESC
                LIMIT 1
                """,
                (user_id, listing_id),
            ).fetchone()
            return int(row["search_id"]) if row is not None else None

    def recent_rejection_count_for_search(self, user_id: int, search_id: int, *, window_seconds: int = 60) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM events
                WHERE user_id = ?
                  AND search_id = ?
                  AND event_type = 'listing_rejected_by_user'
                  AND created_at >= datetime('now', ?)
                """,
                (user_id, search_id, f"-{int(window_seconds)} seconds"),
            ).fetchone()
            return int(row["count"] or 0)

    def has_recent_reject_burst_prompt(self, user_id: int, search_id: int, *, cooldown_minutes: int = 360) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM events
                WHERE user_id = ?
                  AND search_id = ?
                  AND event_type = 'reject_burst_prompt_sent'
                  AND created_at >= datetime('now', ?)
                ORDER BY id DESC
                LIMIT 1
                """,
                (user_id, search_id, f"-{int(cooldown_minutes)} minutes"),
            ).fetchone()
            return row is not None

    def upsert_user(
        self,
        telegram_user_id: int,
        chat_id: int,
        username: str | None,
        first_name: str | None,
        language: str = "ru",
    ) -> None:
        self.upsert_user_profile(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            username=username,
            first_name=first_name,
            language=language,
        )

    def upsert_user_profile(
        self,
        telegram_user_id: int,
        chat_id: int,
        username: str | None,
        first_name: str | None,
        language: str = "ru",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (telegram_user_id, chat_id, username, first_name, language)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    chat_id=excluded.chat_id,
                    username=excluded.username,
                    first_name=excluded.first_name,
                    language=excluded.language
                """,
                (telegram_user_id, chat_id, username, first_name, language),
            )

    def record_ad_start(self, user_id: int, ad_tag: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ad_attribution (user_id, ad_tag)
                SELECT ?, ?
                WHERE NOT EXISTS (SELECT 1 FROM searches WHERE user_id = ?)
                ON CONFLICT (user_id) DO NOTHING
                """,
                (user_id, ad_tag, user_id),
            )

    def start_support_request(self, telegram_user_id: int, chat_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_support_requests (user_id, chat_id)
                VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    chat_id=excluded.chat_id,
                    created_at=CURRENT_TIMESTAMP
                """,
                (telegram_user_id, chat_id),
            )

    def has_pending_support_request(self, telegram_user_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM pending_support_requests
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()
            return row is not None

    def clear_support_request(self, telegram_user_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM pending_support_requests
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            )

    def create_support_message(
        self,
        telegram_user_id: int,
        chat_id: int,
        username: str | None,
        first_name: str | None,
        direction: str,
        message_text: str,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO support_messages (
                    user_id, chat_id, username, first_name, direction, message_text
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (telegram_user_id, chat_id, username, first_name, direction, message_text),
            )
            return int(cursor.lastrowid)

    def save_support_thread(
        self,
        support_chat_id: int,
        support_message_id: int,
        telegram_user_id: int,
        user_chat_id: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO support_threads (
                    support_chat_id, support_message_id, user_id, user_chat_id
                )
                VALUES (?, ?, ?, ?)
                """,
                (support_chat_id, support_message_id, telegram_user_id, user_chat_id),
            )

    def get_support_thread(self, support_chat_id: int, support_message_id: int) -> Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT support_chat_id, support_message_id, user_id, user_chat_id
                FROM support_threads
                WHERE support_chat_id = ? AND support_message_id = ?
                """,
                (support_chat_id, support_message_id),
            ).fetchone()

    def create_search(self, telegram_user_id: int, parsed_query: ParsedQuery) -> int:
        return self.create_search_filter(telegram_user_id, parsed_query)

    def create_search_filter(self, telegram_user_id: int, parsed_query: ParsedQuery) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
	                INSERT INTO searches (
	                    user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms,
                    rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker,
                    pets_allowed, balcony, furniture, elevator, parking, mamad,
                    entry_date, important_preferences, nice_to_have_preferences, free_text_preferences,
                    backfill_needed, backfill_completed_at
                )
	                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL)
                """,
                (
                    telegram_user_id,
                    parsed_query.raw_query,
                    parsed_query.city,
                    serialize_list(parsed_query.city_options),
                    parsed_query.district,
                    serialize_list(parsed_query.district_options),
                    parsed_query.neighborhood,
                    serialize_list(parsed_query.neighborhood_options),
	                    parsed_query.location_city_id,
	                    parsed_query.location_district_id,
	                    parsed_query.location_neighborhood_id,
	                    serialize_list(parsed_query.preferred_city_options),
	                    serialize_list(parsed_query.preferred_district_options),
	                    serialize_list(parsed_query.preferred_neighborhood_options),
	                    serialize_list(parsed_query.preferred_location_city_ids),
	                    serialize_list(parsed_query.preferred_location_district_ids),
	                    serialize_list(parsed_query.preferred_location_neighborhood_ids),
	                    parsed_query.min_price,
                    parsed_query.max_price,
                    parsed_query.rooms,
                    serialize_float_list(parsed_query.rooms_options),
                    parsed_query.rooms_min,
                    parsed_query.rooms_max,
                    parsed_query.area_min_sqm,
                    parsed_query.housing_type,
                    parsed_query.lease_type,
                    int(parsed_query.no_broker),
                    int(parsed_query.pets_allowed),
                    int(parsed_query.balcony),
                    int(parsed_query.furniture),
                    int(parsed_query.elevator),
                    int(parsed_query.parking),
                    int(parsed_query.mamad),
                    parsed_query.entry_date,
                    serialize_list(parsed_query.important_preferences),
                    serialize_list(parsed_query.nice_to_have_preferences),
                    parsed_query.free_text_preferences,
                ),
            )
            search_id = int(cursor.lastrowid)
            conn.execute(
                """
                UPDATE ad_attribution SET first_search_id = ?
                WHERE user_id = ? AND first_search_id IS NULL
                """,
                (search_id, telegram_user_id),
            )
            return search_id

    def update_search_filter(self, search_id: int, parsed_query: ParsedQuery) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE searches
                SET
                    raw_query = ?,
                    city = ?,
                    city_options = ?,
                    district = ?,
                    district_options = ?,
                    neighborhood = ?,
	                    neighborhood_options = ?,
	                    location_city_id = ?,
	                    location_district_id = ?,
	                    location_neighborhood_id = ?,
	                    preferred_city_options = ?,
	                    preferred_district_options = ?,
	                    preferred_neighborhood_options = ?,
	                    preferred_location_city_ids = ?,
	                    preferred_location_district_ids = ?,
	                    preferred_location_neighborhood_ids = ?,
	                    min_price = ?,
                    max_price = ?,
                    rooms = ?,
                    rooms_options = ?,
                    rooms_min = ?,
                    rooms_max = ?,
                    area_min_sqm = ?,
                    housing_type = ?,
                    lease_type = ?,
                    no_broker = ?,
                    pets_allowed = ?,
                    balcony = ?,
                    furniture = ?,
                    elevator = ?,
                    parking = ?,
                    mamad = ?,
                    entry_date = ?,
                    important_preferences = ?,
                    nice_to_have_preferences = ?,
                    free_text_preferences = ?,
                    backfill_needed = 1,
                    backfill_completed_at = NULL
                WHERE id = ?
                """,
                (
                    parsed_query.raw_query,
                    parsed_query.city,
                    serialize_list(parsed_query.city_options),
                    parsed_query.district,
                    serialize_list(parsed_query.district_options),
                    parsed_query.neighborhood,
                    serialize_list(parsed_query.neighborhood_options),
	                    parsed_query.location_city_id,
	                    parsed_query.location_district_id,
	                    parsed_query.location_neighborhood_id,
	                    serialize_list(parsed_query.preferred_city_options),
	                    serialize_list(parsed_query.preferred_district_options),
	                    serialize_list(parsed_query.preferred_neighborhood_options),
	                    serialize_list(parsed_query.preferred_location_city_ids),
	                    serialize_list(parsed_query.preferred_location_district_ids),
	                    serialize_list(parsed_query.preferred_location_neighborhood_ids),
	                    parsed_query.min_price,
                    parsed_query.max_price,
                    parsed_query.rooms,
                    serialize_float_list(parsed_query.rooms_options),
                    parsed_query.rooms_min,
                    parsed_query.rooms_max,
                    parsed_query.area_min_sqm,
                    parsed_query.housing_type,
                    parsed_query.lease_type,
                    int(parsed_query.no_broker),
                    int(parsed_query.pets_allowed),
                    int(parsed_query.balcony),
                    int(parsed_query.furniture),
                    int(parsed_query.elevator),
                    int(parsed_query.parking),
                    int(parsed_query.mamad),
                    parsed_query.entry_date,
                    serialize_list(parsed_query.important_preferences),
                    serialize_list(parsed_query.nice_to_have_preferences),
                    parsed_query.free_text_preferences,
                    search_id,
                ),
            )

    def set_search_active(self, search_id: int, is_active: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE searches
                SET is_active = ?
                WHERE id = ?
                """,
                (int(is_active), search_id),
            )

    def mark_search_backfill_completed(self, search_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE searches
                SET backfill_needed = 0,
                    backfill_completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (search_id,),
            )

    def save_pending_search(
        self,
        telegram_user_id: int,
        parsed_query: ParsedQuery,
        missing_field: str | None,
        mode: str = "collecting",
        editing_search_id: int | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
	                INSERT INTO pending_searches (
	                    user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms,
                    rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker,
                    pets_allowed, balcony, furniture, elevator, parking, mamad, entry_date,
                    important_preferences, nice_to_have_preferences, free_text_preferences,
                    missing_field, mode, editing_search_id, updated_at
                )
	                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET
                    raw_query=excluded.raw_query,
                    city=excluded.city,
                    city_options=excluded.city_options,
                    district=excluded.district,
                    district_options=excluded.district_options,
                    neighborhood=excluded.neighborhood,
	                    neighborhood_options=excluded.neighborhood_options,
	                    location_city_id=excluded.location_city_id,
	                    location_district_id=excluded.location_district_id,
	                    location_neighborhood_id=excluded.location_neighborhood_id,
	                    preferred_city_options=excluded.preferred_city_options,
	                    preferred_district_options=excluded.preferred_district_options,
	                    preferred_neighborhood_options=excluded.preferred_neighborhood_options,
	                    preferred_location_city_ids=excluded.preferred_location_city_ids,
	                    preferred_location_district_ids=excluded.preferred_location_district_ids,
	                    preferred_location_neighborhood_ids=excluded.preferred_location_neighborhood_ids,
	                    min_price=excluded.min_price,
                    max_price=excluded.max_price,
                    rooms=excluded.rooms,
                    rooms_options=excluded.rooms_options,
                    rooms_min=excluded.rooms_min,
                    rooms_max=excluded.rooms_max,
                    area_min_sqm=excluded.area_min_sqm,
                    housing_type=excluded.housing_type,
                    lease_type=excluded.lease_type,
                    no_broker=excluded.no_broker,
                    pets_allowed=excluded.pets_allowed,
                    balcony=excluded.balcony,
                    furniture=excluded.furniture,
                    elevator=excluded.elevator,
                    parking=excluded.parking,
                    mamad=excluded.mamad,
                    entry_date=excluded.entry_date,
                    important_preferences=excluded.important_preferences,
                    nice_to_have_preferences=excluded.nice_to_have_preferences,
                    free_text_preferences=excluded.free_text_preferences,
                    missing_field=excluded.missing_field,
                    mode=excluded.mode,
                    editing_search_id=excluded.editing_search_id,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (
                    telegram_user_id,
                    parsed_query.raw_query,
                    parsed_query.city,
                    serialize_list(parsed_query.city_options),
                    parsed_query.district,
                    serialize_list(parsed_query.district_options),
                    parsed_query.neighborhood,
                    serialize_list(parsed_query.neighborhood_options),
	                    parsed_query.location_city_id,
	                    parsed_query.location_district_id,
	                    parsed_query.location_neighborhood_id,
	                    serialize_list(parsed_query.preferred_city_options),
	                    serialize_list(parsed_query.preferred_district_options),
	                    serialize_list(parsed_query.preferred_neighborhood_options),
	                    serialize_list(parsed_query.preferred_location_city_ids),
	                    serialize_list(parsed_query.preferred_location_district_ids),
	                    serialize_list(parsed_query.preferred_location_neighborhood_ids),
	                    parsed_query.min_price,
                    parsed_query.max_price,
                    parsed_query.rooms,
                    serialize_float_list(parsed_query.rooms_options),
                    parsed_query.rooms_min,
                    parsed_query.rooms_max,
                    parsed_query.area_min_sqm,
                    parsed_query.housing_type,
                    parsed_query.lease_type,
                    int(parsed_query.no_broker),
                    int(parsed_query.pets_allowed),
                    int(parsed_query.balcony),
                    int(parsed_query.furniture),
                    int(parsed_query.elevator),
                    int(parsed_query.parking),
                    int(parsed_query.mamad),
                    parsed_query.entry_date,
                    serialize_list(parsed_query.important_preferences),
                    serialize_list(parsed_query.nice_to_have_preferences),
                    parsed_query.free_text_preferences,
                    missing_field,
                    mode,
                    editing_search_id,
                ),
            )

    def get_pending_search(self, telegram_user_id: int) -> PendingSearch | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
	                    user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms, no_broker,
                    rooms_options, rooms_min, rooms_max, area_min_sqm,
                    housing_type, lease_type, pets_allowed, balcony, furniture, elevator, parking, mamad, entry_date,
                    important_preferences, nice_to_have_preferences, free_text_preferences,
                    missing_field, mode, editing_search_id
                FROM pending_searches
                WHERE user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()
            if row is None:
                return None
            return PendingSearch(
                user_id=row["user_id"],
                raw_query=row["raw_query"],
                city=row["city"],
                city_options=deserialize_list(row["city_options"]),
                district=row["district"],
                district_options=deserialize_list(row["district_options"]),
                neighborhood=row["neighborhood"],
                neighborhood_options=deserialize_list(row["neighborhood_options"]),
	                location_city_id=row["location_city_id"],
	                location_district_id=row["location_district_id"],
	                location_neighborhood_id=row["location_neighborhood_id"],
	                preferred_city_options=deserialize_list(row["preferred_city_options"]),
	                preferred_district_options=deserialize_list(row["preferred_district_options"]),
	                preferred_neighborhood_options=deserialize_list(row["preferred_neighborhood_options"]),
	                preferred_location_city_ids=deserialize_list(row["preferred_location_city_ids"]),
	                preferred_location_district_ids=deserialize_list(row["preferred_location_district_ids"]),
	                preferred_location_neighborhood_ids=deserialize_list(row["preferred_location_neighborhood_ids"]),
	                min_price=row["min_price"],
                max_price=row["max_price"],
                rooms=row["rooms"],
                no_broker=bool(row["no_broker"]),
                rooms_options=deserialize_float_list(row["rooms_options"]),
                rooms_min=row["rooms_min"],
                rooms_max=row["rooms_max"],
                area_min_sqm=row["area_min_sqm"],
                housing_type=row["housing_type"],
                lease_type=_lease_type_from_row(row),
                pets_allowed=bool(row["pets_allowed"]),
                balcony=bool(row["balcony"]),
                furniture=bool(row["furniture"]),
                elevator=bool(row["elevator"]),
                parking=bool(row["parking"]),
                mamad=bool(row["mamad"]),
                entry_date=row["entry_date"],
                important_preferences=deserialize_list(row["important_preferences"]),
                nice_to_have_preferences=deserialize_list(row["nice_to_have_preferences"]),
                free_text_preferences=row["free_text_preferences"],
                missing_field=row["missing_field"],
                mode=row["mode"] or "collecting",
                editing_search_id=row["editing_search_id"],
            )

    def clear_pending_search(self, telegram_user_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM pending_searches WHERE user_id = ?",
                (telegram_user_id,),
            )

    def list_user_searches(self, telegram_user_id: int) -> list[Row]:
        return self.list_search_filters(telegram_user_id)

    def list_search_filters(self, telegram_user_id: int) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
	                SELECT
	                    id, user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms, rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker, is_active, created_at
                FROM searches
                WHERE user_id = ? AND is_active = 1
                ORDER BY created_at DESC
                """,
                (telegram_user_id,),
            )
            return cursor.fetchall()

    def list_pending_backfill_searches(self, limit: int = 20) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    searches.id,
                    searches.user_id,
                    users.chat_id,
                    searches.backfill_needed,
                    searches.backfill_completed_at
                FROM searches
                JOIN users ON users.telegram_user_id = searches.user_id
                WHERE searches.is_active = 1
                  AND searches.backfill_needed = 1
                  AND searches.backfill_completed_at IS NULL
                  AND users.notifications_enabled = 1 AND users.telegram_blocked_at IS NULL
                ORDER BY searches.id ASC
                LIMIT ?
                """,
                (limit,),
            )
            return cursor.fetchall()

    def get_latest_search_filter(self, telegram_user_id: int) -> SearchFilter | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
	                    id, user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms,
                    rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker,
                    pets_allowed, balcony, furniture, elevator, parking, mamad, entry_date,
                    important_preferences, nice_to_have_preferences, free_text_preferences,
                    is_active
                FROM searches
                WHERE user_id = ? AND is_active = 1
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (telegram_user_id,),
            ).fetchone()
            if row is None:
                return None
            return SearchFilter(
                id=row["id"],
                user_id=row["user_id"],
                raw_query=row["raw_query"],
                city=row["city"],
                city_options=deserialize_list(row["city_options"]),
                district=row["district"],
                district_options=deserialize_list(row["district_options"]),
                neighborhood=row["neighborhood"],
                neighborhood_options=deserialize_list(row["neighborhood_options"]),
	                location_city_id=row["location_city_id"],
	                location_district_id=row["location_district_id"],
	                location_neighborhood_id=row["location_neighborhood_id"],
	                preferred_city_options=deserialize_list(row["preferred_city_options"]),
	                preferred_district_options=deserialize_list(row["preferred_district_options"]),
	                preferred_neighborhood_options=deserialize_list(row["preferred_neighborhood_options"]),
	                preferred_location_city_ids=deserialize_list(row["preferred_location_city_ids"]),
	                preferred_location_district_ids=deserialize_list(row["preferred_location_district_ids"]),
	                preferred_location_neighborhood_ids=deserialize_list(row["preferred_location_neighborhood_ids"]),
	                min_price=row["min_price"],
                max_price=row["max_price"],
                rooms=row["rooms"],
                rooms_options=deserialize_float_list(row["rooms_options"]),
                rooms_min=row["rooms_min"],
                rooms_max=row["rooms_max"],
                area_min_sqm=row["area_min_sqm"],
                housing_type=row["housing_type"],
                lease_type=_lease_type_from_row(row),
                no_broker=bool(row["no_broker"]),
                is_active=bool(row["is_active"]),
                pets_allowed=bool(row["pets_allowed"]),
                balcony=bool(row["balcony"]),
                furniture=bool(row["furniture"]),
                elevator=bool(row["elevator"]),
                parking=bool(row["parking"]),
                mamad=bool(row["mamad"]),
                entry_date=row["entry_date"],
                important_preferences=deserialize_list(row["important_preferences"]),
                nice_to_have_preferences=deserialize_list(row["nice_to_have_preferences"]),
                free_text_preferences=row["free_text_preferences"],
            )

    def get_current_search_filter(self, telegram_user_id: int) -> SearchFilter | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
	                    id, user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms,
                    rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker,
                    pets_allowed, balcony, furniture, elevator, parking, mamad, entry_date,
                    important_preferences, nice_to_have_preferences, free_text_preferences,
                    is_active
                FROM searches
                WHERE user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (telegram_user_id,),
            ).fetchone()
            if row is None:
                return None
            return SearchFilter(
                id=row["id"],
                user_id=row["user_id"],
                raw_query=row["raw_query"],
                city=row["city"],
                city_options=deserialize_list(row["city_options"]),
                district=row["district"],
                district_options=deserialize_list(row["district_options"]),
                neighborhood=row["neighborhood"],
                neighborhood_options=deserialize_list(row["neighborhood_options"]),
	                location_city_id=row["location_city_id"],
	                location_district_id=row["location_district_id"],
	                location_neighborhood_id=row["location_neighborhood_id"],
	                preferred_city_options=deserialize_list(row["preferred_city_options"]),
	                preferred_district_options=deserialize_list(row["preferred_district_options"]),
	                preferred_neighborhood_options=deserialize_list(row["preferred_neighborhood_options"]),
	                preferred_location_city_ids=deserialize_list(row["preferred_location_city_ids"]),
	                preferred_location_district_ids=deserialize_list(row["preferred_location_district_ids"]),
	                preferred_location_neighborhood_ids=deserialize_list(row["preferred_location_neighborhood_ids"]),
	                min_price=row["min_price"],
                max_price=row["max_price"],
                rooms=row["rooms"],
                rooms_options=deserialize_float_list(row["rooms_options"]),
                rooms_min=row["rooms_min"],
                rooms_max=row["rooms_max"],
                area_min_sqm=row["area_min_sqm"],
                housing_type=row["housing_type"],
                lease_type=_lease_type_from_row(row),
                no_broker=bool(row["no_broker"]),
                is_active=bool(row["is_active"]),
                pets_allowed=bool(row["pets_allowed"]),
                balcony=bool(row["balcony"]),
                furniture=bool(row["furniture"]),
                elevator=bool(row["elevator"]),
                parking=bool(row["parking"]),
                mamad=bool(row["mamad"]),
                entry_date=row["entry_date"],
                important_preferences=deserialize_list(row["important_preferences"]),
                nice_to_have_preferences=deserialize_list(row["nice_to_have_preferences"]),
                free_text_preferences=row["free_text_preferences"],
            )

    def get_search_row(self, search_id: int) -> Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
	                    id, user_id, raw_query, city, city_options, district, district_options,
	                    neighborhood, neighborhood_options, location_city_id, location_district_id, location_neighborhood_id,
	                    preferred_city_options, preferred_district_options, preferred_neighborhood_options,
	                    preferred_location_city_ids, preferred_location_district_ids, preferred_location_neighborhood_ids,
	                    min_price, max_price, rooms,
                    rooms_options, rooms_min, rooms_max, area_min_sqm, housing_type, lease_type, no_broker,
                    pets_allowed, balcony, furniture, elevator, parking, mamad,
                    entry_date, important_preferences, nice_to_have_preferences,
                    free_text_preferences, is_active, backfill_needed, backfill_completed_at
                FROM searches
                WHERE id = ?
                """,
                (search_id,),
            ).fetchone()

    def list_active_searches(self) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    searches.id,
                    searches.user_id,
                    searches.raw_query,
                    searches.city,
                    searches.city_options,
                    searches.district,
                    searches.district_options,
                    searches.neighborhood,
                    searches.neighborhood_options,
	                    searches.location_city_id,
	                    searches.location_district_id,
	                    searches.location_neighborhood_id,
	                    searches.preferred_city_options,
	                    searches.preferred_district_options,
	                    searches.preferred_neighborhood_options,
	                    searches.preferred_location_city_ids,
	                    searches.preferred_location_district_ids,
	                    searches.preferred_location_neighborhood_ids,
	                    searches.min_price,
                    searches.max_price,
                    searches.rooms,
                    searches.rooms_options,
                    searches.rooms_min,
                    searches.rooms_max,
                    searches.area_min_sqm,
                    searches.housing_type,
                    searches.lease_type,
                    searches.no_broker,
                    searches.pets_allowed,
                    searches.balcony,
                    searches.furniture,
                    searches.elevator,
                    searches.parking,
                    searches.mamad,
                    searches.entry_date,
                    searches.important_preferences,
                    searches.nice_to_have_preferences,
                    searches.free_text_preferences,
                    searches.created_at,
                    users.first_name,
                    users.chat_id,
                    users.language,
                    users.notifications_enabled
                FROM searches
                JOIN users ON users.telegram_user_id = searches.user_id
                WHERE searches.is_active = 1 AND users.notifications_enabled = 1 AND users.telegram_blocked_at IS NULL
                ORDER BY searches.id ASC
                """
            )
            return cursor.fetchall()

    def latest_user_event_at(
        self,
        user_id: int,
        event_types: list[str] | tuple[str, ...],
        *,
        payload_source: str | None = None,
    ) -> str | None:
        if not event_types:
            return None
        placeholders = ",".join("?" for _ in event_types)
        params: list[object] = [user_id, *event_types]
        source_filter = ""
        if payload_source is not None:
            source_filter = " AND payload_json LIKE ?"
            params.append(f'%"{payload_source}"%')

        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT MAX(created_at) AS latest_at
                FROM events
                WHERE user_id = ?
                  AND event_type IN ({placeholders})
                  {source_filter}
                """,
                params,
            ).fetchone()
            return str(row["latest_at"]) if row is not None and row["latest_at"] else None

    def deactivate_user_searches(self, telegram_user_id: int) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE searches
                SET is_active = 0
                WHERE user_id = ? AND is_active = 1
                """,
                (telegram_user_id,),
            )
            return int(cursor.rowcount)

    def get_user_profile(self, telegram_user_id: int) -> UserProfile | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT telegram_user_id, chat_id, username, first_name, language, notifications_enabled
                FROM users
                WHERE telegram_user_id = ?
                """,
                (telegram_user_id,),
            ).fetchone()
            if row is None:
                return None
            return UserProfile(
                telegram_user_id=row["telegram_user_id"],
                chat_id=row["chat_id"],
                username=row["username"],
                first_name=row["first_name"],
                language=row["language"],
                notifications_enabled=bool(row["notifications_enabled"]),
            )

    def set_telegram_blocked(self, telegram_user_id: int, blocked: bool) -> None:
        # Keep the user's pause preference and searches intact across a block.
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET telegram_blocked_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE NULL END WHERE telegram_user_id = ?",
                (int(blocked), telegram_user_id),
            )
            if not blocked:
                conn.execute("""UPDATE delivery_attempts SET state='retryable', retry_at=NULL,
                    updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND state='failed' AND error_type='Forbidden'""",
                             (telegram_user_id,))
                conn.execute("""UPDATE notification_attempts SET state='retryable', retry_at=NULL,
                    updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND state='failed' AND error_type='Forbidden'""",
                             (telegram_user_id,))

    def set_notifications_enabled(self, telegram_user_id: int, enabled: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET notifications_enabled = ?
                WHERE telegram_user_id = ?
                """,
                (int(enabled), telegram_user_id),
            )

    def like_apartment(self, user_id: int, listing_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO liked_apartments (user_id, listing_id)
                VALUES (?, ?)
                """,
                (user_id, listing_id),
            )

    def list_liked_apartments(self, user_id: int) -> list[LikedApartment]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, listing_id
                FROM liked_apartments
                WHERE user_id = ?
                ORDER BY liked_at DESC
                """,
                (user_id,),
            ).fetchall()
            return [LikedApartment(user_id=row["user_id"], listing_id=row["listing_id"]) for row in rows]

    def save_listing(self, listing: Listing, *, observed_in_live_feed: bool = False) -> tuple[int, bool]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO listings (
                    source,
                    external_id,
                    url,
                    photo_url,
                    photo_count,
                    photo_urls,
                    title,
                    location,
                    city,
                    district,
                    neighborhood,
                    location_city_id,
                    location_district_id,
                    location_neighborhood_id,
                    street,
                    price,
                    rooms,
                    bedrooms,
                    is_broker,
                    area_sqm,
                    floor,
                    total_floors,
                    entry_date,
                    source_posted_at,
                    features,
                    summary,
                    raw_text
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    listing.source,
                    listing.external_id,
                    listing.url,
                    listing.photo_url,
                    listing.photo_count,
                    serialize_list(listing.photo_urls),
                    listing.title,
                    listing.location,
                    listing.city,
                    listing.district,
                    listing.neighborhood,
                    listing.location_city_id,
                    listing.location_district_id,
                    listing.location_neighborhood_id,
                    listing.street,
                    listing.price,
                    listing.rooms,
                    listing.bedrooms,
                    int(listing.is_broker),
                    listing.area_sqm,
                    listing.floor,
                    listing.total_floors,
                    listing.entry_date,
                    listing.source_posted_at,
                    serialize_list(listing.features),
                    listing.summary,
                    listing.raw_text,
                ),
            )
            conn.execute(
                """
                UPDATE listings
                SET
                    url = ?,
                    photo_url = ?,
                    photo_count = ?,
                    photo_urls = ?,
                    title = ?,
                    location = ?,
                    city = ?,
                    district = ?,
                    neighborhood = ?,
                    location_city_id = ?,
                    location_district_id = ?,
                    location_neighborhood_id = ?,
                    street = ?,
                    price = ?,
                    rooms = ?,
                    bedrooms = ?,
                    is_broker = ?,
                    area_sqm = ?,
                    floor = ?,
                    total_floors = ?,
                    entry_date = ?,
                    source_posted_at = COALESCE(?, source_posted_at),
                    last_live_seen_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE last_live_seen_at END,
                    features = ?,
                    summary = ?,
                    raw_text = ?
                WHERE source = ? AND external_id = ?
                """,
                (
                    listing.url,
                    listing.photo_url,
                    listing.photo_count,
                    serialize_list(listing.photo_urls),
                    listing.title,
                    listing.location,
                    listing.city,
                    listing.district,
                    listing.neighborhood,
                    listing.location_city_id,
                    listing.location_district_id,
                    listing.location_neighborhood_id,
                    listing.street,
                    listing.price,
                    listing.rooms,
                    listing.bedrooms,
                    int(listing.is_broker),
                    listing.area_sqm,
                    listing.floor,
                    listing.total_floors,
                    listing.entry_date,
                    listing.source_posted_at,
                    observed_in_live_feed,
                    serialize_list(listing.features),
                    listing.summary,
                    listing.raw_text,
                    listing.source,
                    listing.external_id,
                ),
            )
            created = cursor.rowcount > 0
            row = conn.execute(
                "SELECT id FROM listings WHERE source = ? AND external_id = ?",
                (listing.source, listing.external_id),
            ).fetchone()
            return int(row["id"]), created

    def was_listing_sent(self, search_id: int, listing_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM sent_notifications
                WHERE search_id = ? AND listing_id = ?
                """,
                (search_id, listing_id),
            ).fetchone()
            return row is not None

    def list_sent_listing_ids_for_search(self, search_id: int) -> set[int]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT listing_id
                FROM sent_notifications
                WHERE search_id = ?
                """,
                (search_id,),
            )
            return {int(row["listing_id"]) for row in cursor.fetchall()}

    def was_listing_shown_to_user(self, user_id: int, listing_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM shown_listings
                WHERE user_id = ? AND listing_id = ?
                """,
                (user_id, listing_id),
            ).fetchone()
            return row is not None

    def list_unavailable_delivery_ids_for_user(self, user_id: int) -> set[int]:
        """Exclude claims that send_once cannot safely acquire right now."""
        with self._connect() as conn:
            return {int(row[0]) for row in conn.execute(
                """SELECT listing_id FROM delivery_attempts WHERE user_id=? AND
                   (state NOT IN ('pending', 'retryable') OR retry_at>CURRENT_TIMESTAMP)""",
                (user_id,),
            )}

    def list_shown_listing_ids_for_user(self, user_id: int) -> set[int]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT listing_id
                FROM shown_listings
                WHERE user_id = ?
                """,
                (user_id,),
            )
            return {int(row["listing_id"]) for row in cursor.fetchall()}

    def was_listing_rejected_by_user(self, user_id: int, listing_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM rejected_listings
                WHERE user_id = ? AND listing_id = ?
                """,
                (user_id, listing_id),
            ).fetchone()
            return row is not None

    def list_rejected_listing_ids_for_user(self, user_id: int) -> set[int]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT listing_id
                FROM rejected_listings
                WHERE user_id = ?
                """,
                (user_id,),
            )
            return {int(row["listing_id"]) for row in cursor.fetchall()}

    def list_shown_listing_rows_for_user(self, user_id: int, max_age_days: int = 30) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    l.id, l.source, l.external_id, l.url, l.photo_url, l.photo_count, l.photo_urls, l.title,
                    l.location, l.city, l.district, l.neighborhood, l.location_city_id, l.location_district_id,
                    l.location_neighborhood_id, l.street, l.price, l.rooms, l.bedrooms, l.is_broker, l.area_sqm,
                    l.floor, l.total_floors, l.entry_date, l.features, l.summary, l.raw_text,
                    l.source_posted_at, l.first_seen_at
                FROM shown_listings s
                JOIN listings l ON l.id = s.listing_id
                WHERE s.user_id = ?
                  AND COALESCE(l.source_posted_at, l.first_seen_at) >= datetime('now', ?)
                ORDER BY s.shown_at DESC, l.id DESC
                """,
                (user_id, f"-{int(max_age_days)} days"),
            )
            return cursor.fetchall()

    def mark_listing_sent(self, search_id: int, listing_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sent_notifications (search_id, listing_id)
                VALUES (?, ?)
                """,
                (search_id, listing_id),
            )

    def list_recent_listing_sent_payloads_for_search(self, search_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json
                FROM events
                WHERE search_id = ?
                  AND event_type = 'listing_sent'
                ORDER BY id DESC
                LIMIT ?
                """,
                (search_id, int(limit)),
            ).fetchall()

        payloads: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            payloads.append(payload if isinstance(payload, dict) else {})
        return payloads

    def mark_listing_shown_to_user(self, user_id: int, listing_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO shown_listings (user_id, listing_id)
                VALUES (?, ?)
                """,
                (user_id, listing_id),
            )

    def mark_listing_rejected_by_user(self, user_id: int, listing_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO rejected_listings (user_id, listing_id)
                VALUES (?, ?)
                """,
                (user_id, listing_id),
            )

    def clear_listing_rejection(self, user_id: int, listing_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM rejected_listings
                WHERE user_id = ? AND listing_id = ?
                """,
                (user_id, listing_id),
            )

    def get_listing_row(self, listing_id: int) -> Row | None:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    id, source, external_id, url, photo_url, photo_count, photo_urls, title,
                    location, city, district, neighborhood, location_city_id, location_district_id,
                    location_neighborhood_id, street, price, rooms, bedrooms, is_broker, area_sqm,
                    floor, total_floors, entry_date, features, summary, raw_text,
                    source_posted_at, first_seen_at
                FROM listings
                WHERE id = ?
                """,
                (listing_id,),
            ).fetchone()

    def list_recent_listings(
        self,
        max_age_days: int,
        limit: int | None = None,
        *,
        search: Row | None = None,
        older_live_only: bool = False,
    ) -> list[Row]:
        age = "COALESCE(datetime(source_posted_at), datetime(first_seen_at))"
        fresh = f"{age} >= datetime('now', ?)"
        age_window = f"-{int(max_age_days)} days"
        location_sql, location_params = _backfill_location_filter(search)
        if older_live_only:
            # Consider older listings only after a recent observation in a direct rental feed.
            age_filter = f"{age} >= datetime('now', '-30 days') AND ({fresh} OR last_live_seen_at >= datetime('now', '-2 days'))"
            older_column = f", NOT ({fresh}) AS older_backfill_listing"
            params: list[Any] = [age_window, age_window, *location_params]
        else:
            age_filter = fresh
            older_column = ""
            params = [age_window, *location_params]
        if limit is not None:
            params.append(int(limit))
        with self._connect() as conn:
            limit_sql = " LIMIT ?" if limit is not None else ""
            cursor = conn.execute(
                f"""
                SELECT
                    id, source, external_id, url, photo_url, photo_count, photo_urls, title,
                    location, city, district, neighborhood, location_city_id, location_district_id,
                    location_neighborhood_id, street, price, rooms, bedrooms, is_broker, area_sqm,
                    floor, total_floors, entry_date, features, summary, raw_text,
                    source_posted_at, first_seen_at {older_column}
                FROM listings
                WHERE {age_filter} {location_sql}
                ORDER BY {age} DESC, id DESC
                {limit_sql}
                """,
                params,
            )
            return cursor.fetchall()

    def list_recent_source_listings(self, source: str, max_age_hours: int) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    id, source, external_id, url, photo_url, photo_count, photo_urls, title,
                    location, city, district, neighborhood, location_city_id, location_district_id,
                    location_neighborhood_id, street, price, rooms, bedrooms, is_broker, area_sqm,
                    floor, total_floors, entry_date, features, summary, raw_text,
                    source_posted_at, first_seen_at
                FROM listings
                WHERE source = ?
                  AND first_seen_at >= datetime('now', ?)
                ORDER BY first_seen_at ASC, id ASC
                """,
                (source, f"-{int(max_age_hours)} hours"),
            )
            return cursor.fetchall()

    def list_recent_delivery_listings(self, max_age_hours: int) -> list[Row]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT
                    id, source, external_id, url, photo_url, photo_count, photo_urls, title,
                    location, city, district, neighborhood, location_city_id, location_district_id,
                    location_neighborhood_id, street, price, rooms, bedrooms, is_broker, area_sqm,
                    floor, total_floors, entry_date, features, summary, raw_text,
                    source_posted_at, first_seen_at
                FROM listings
                WHERE first_seen_at >= datetime('now', ?)
                ORDER BY first_seen_at DESC, id DESC
                """,
                (f"-{int(max_age_hours)} hours",),
            )
            return cursor.fetchall()

    def count_sent_notifications_for_user_since(
        self, user_id: int, since: str, *, scheduled: bool | None = None
    ) -> int:
        # Older sends recorded the delivery mode in the event log.
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total
                FROM sent_notifications sn
                JOIN searches s ON s.id = sn.search_id
                WHERE s.user_id = ?
                  AND sn.sent_at >= ?
                  AND (
                      ? IS NULL OR COALESCE(sn.scheduled_delivery, EXISTS (
                          SELECT 1 FROM events e
                          WHERE e.search_id = sn.search_id
                            AND e.listing_id = sn.listing_id
                            AND e.event_type = 'listing_sent'
                            AND CASE WHEN json_valid(e.payload_json)
                                     THEN json_extract(e.payload_json, '$.unified_delivery') END = 1
                      )) = ?
                  )
                """,
                (user_id, since, scheduled, scheduled),
            ).fetchone()
            return int(row["total"] if row is not None else 0)

    @staticmethod
    def row_to_listing(row: Row) -> Listing:
        return Listing(
            source=row["source"],
            external_id=row["external_id"],
            url=row["url"],
            photo_url=row["photo_url"],
            title=row["title"],
            location=row["location"],
            city=row["city"],
            district=row["district"],
            neighborhood=row["neighborhood"],
            location_city_id=row["location_city_id"],
            location_district_id=row["location_district_id"],
            location_neighborhood_id=row["location_neighborhood_id"],
            price=row["price"],
            rooms=row["rooms"],
            bedrooms=row["bedrooms"] if "bedrooms" in row.keys() else None,
            is_broker=bool(row["is_broker"]),
            summary=row["summary"],
            raw_text=row["raw_text"],
            photo_count=row["photo_count"] or 0,
            photo_urls=deserialize_list(row["photo_urls"]),
            street=row["street"],
            area_sqm=row["area_sqm"],
            floor=row["floor"],
            total_floors=row["total_floors"],
            entry_date=row["entry_date"],
            source_posted_at=row["source_posted_at"] if "source_posted_at" in row.keys() else None,
            features=deserialize_list(row["features"]),
        )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    @staticmethod
    def _backfill_short_term_lease_type(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            UPDATE searches
            SET lease_type = 'short_term'
            WHERE lease_type = 'long_term'
              AND important_preferences LIKE '%саблет%'
            """
        )
        conn.execute(
            """
            UPDATE pending_searches
            SET lease_type = 'short_term'
            WHERE lease_type = 'long_term'
              AND important_preferences LIKE '%саблет%'
            """
        )

    @staticmethod
    def _backfill_rejected_listings(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            INSERT OR IGNORE INTO rejected_listings (user_id, listing_id, rejected_at)
            SELECT e.user_id, e.listing_id, e.created_at
            FROM events e
            WHERE e.event_type = 'listing_rejected_by_user'
              AND e.user_id IS NOT NULL
              AND e.listing_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM events restored
                  WHERE restored.event_type = 'listing_rejection_restored'
                    AND restored.user_id = e.user_id
                    AND restored.listing_id = e.listing_id
                    AND restored.id > e.id
              )
            """
        )

    @staticmethod
    def _ensure_user_column(conn: sqlite3.Connection, column_name: str, column_sql: str) -> None:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if column_name not in columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column_name} {column_sql}")

    @staticmethod
    def _ensure_search_column(conn: sqlite3.Connection, column_name: str, column_sql: str) -> None:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(searches)").fetchall()
        }
        if column_name not in columns:
            conn.execute(f"ALTER TABLE searches ADD COLUMN {column_name} {column_sql}")

    @staticmethod
    def _ensure_listing_column(conn: sqlite3.Connection, column_name: str, column_sql: str) -> None:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if column_name not in columns:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {column_name} {column_sql}")

    @staticmethod
    def _ensure_pending_search_column(conn: sqlite3.Connection, column_name: str, column_sql: str) -> None:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(pending_searches)").fetchall()
        }
        if column_name not in columns:
            conn.execute(f"ALTER TABLE pending_searches ADD COLUMN {column_name} {column_sql}")


def _backfill_location_filter(search: Row | None) -> tuple[str, list[str]]:
    if search is None:
        return "", []

    def options(key: str) -> list[str]:
        return deserialize_list(search[key] if key in search.keys() else None)

    def in_scope(column: str, values: list[str]) -> str:
        params.extend(values)
        placeholders = ", ".join("?" for _ in values)
        return f"{column} IN ({placeholders})"

    params: list[str] = []
    location = row_location(search)
    cities = options("city_options")
    districts = options("district_options")
    neighborhoods = options("neighborhood_options")
    legacy = []
    if cities or location.city:
        legacy.append(in_scope("city", cities or [location.city]))
    if len(districts) > 1 and neighborhoods:
        legacy.append(f"({in_scope('district', districts)} OR {in_scope('neighborhood', neighborhoods)})")
    else:
        if districts or location.district:
            legacy.append(in_scope("district", districts or [location.district]))
        if neighborhoods or location.neighborhood:
            legacy.append(in_scope("neighborhood", neighborhoods or [location.neighborhood]))

    canonical = []
    if location.neighborhood_id or location.district_id or (location.city_id and not cities):
        if location.city_id:
            canonical.append(in_scope("location_city_id", [location.city_id]))
        if location.neighborhood_id:
            canonical.append(in_scope("location_neighborhood_id", [location.neighborhood_id]))
        elif location.district_id:
            canonical.append(in_scope("location_district_id", [location.district_id]))
    if canonical:
        # Match old rows by their stored names only when canonical IDs are absent.
        legacy.insert(0, "COALESCE(NULLIF(location_city_id, ''), NULLIF(location_district_id, ''), NULLIF(location_neighborhood_id, '')) IS NULL")
        return f"AND (({' AND '.join(legacy)}) OR ({' AND '.join(canonical)}))", params
    return (f"AND {' AND '.join(legacy)}", params) if legacy else ("", [])


def _lease_type_from_row(row: Row) -> str:
    preferences = deserialize_list(row["important_preferences"] if "important_preferences" in row.keys() else None)
    if "саблет" in preferences:
        return "short_term"
    if "lease_type" in row.keys() and row["lease_type"]:
        return str(row["lease_type"])
    return "long_term"
