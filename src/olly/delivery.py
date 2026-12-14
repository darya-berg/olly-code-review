"""Durable claims shared by all listing senders.

A timeout can mean Telegram accepted a message. Such attempts are quarantined
as uncertain, never automatically retried. Stale sending rows also need review.
"""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Awaitable, Callable

from telegram.error import BadRequest, Forbidden, RetryAfter

from olly.db import Database


def delivery_paused(db: Database) -> bool:
    # Telegram's RetryAfter applies to the bot's sending rate, not just one card.
    # Share the pause across workers so the next candidate cannot hammer the API.
    with db._connect() as conn:
        return conn.execute("""SELECT 1 FROM delivery_attempts
            WHERE state='retryable' AND retry_at>CURRENT_TIMESTAMP
            UNION ALL SELECT 1 FROM notification_attempts
            WHERE state='retryable' AND retry_at>CURRENT_TIMESTAMP LIMIT 1""").fetchone() is not None


async def send_once(db: Database, *, user_id: int, search_id: int, listing_id: int,
                    send: Callable[[], Awaitable[int | None]], scheduled: bool = False) -> tuple[bool, int | None]:
    if delivery_paused(db):
        return False, None
    with db._connect() as conn:
        conn.execute("INSERT OR IGNORE INTO delivery_attempts (user_id, listing_id, search_id) VALUES (?, ?, ?)",
                     (user_id, listing_id, search_id))
        claimed = conn.execute("""
            UPDATE delivery_attempts SET state='sending', search_id=?, updated_at=CURRENT_TIMESTAMP,
                attempts=attempts+1, error_type=NULL
            WHERE user_id=? AND listing_id=? AND state IN ('pending','retryable')
              AND (retry_at IS NULL OR retry_at<=CURRENT_TIMESTAMP)
        """, (search_id, user_id, listing_id)).rowcount
    if not claimed:
        return False, None
    started = time.monotonic()
    try:
        message_id = await send()
    except RetryAfter as exc:
        delay = exc.retry_after.total_seconds() if isinstance(exc.retry_after, timedelta) else float(exc.retry_after)
        with db._connect() as conn:
            conn.execute("""UPDATE delivery_attempts SET state='retryable', error_type='RetryAfter',
                retry_at=datetime('now', ?), updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND listing_id=?""",
                         (f'+{max(1, int(delay) + 1)} seconds', user_id, listing_id))
        return False, None
    except (Exception, asyncio.CancelledError) as exc:
        state = 'failed' if isinstance(exc, (Forbidden, BadRequest)) else 'uncertain'
        if isinstance(exc, Forbidden):
            db.set_telegram_blocked(user_id, True)
            db.log_event("telegram_delivery_blocked", user_id=user_id, search_id=search_id, listing_id=listing_id,
                         payload={"deactivated_searches": 0, "error_type": "Forbidden"})
        with db._connect() as conn:
            conn.execute("""UPDATE delivery_attempts SET state=?, error_type=?, updated_at=CURRENT_TIMESTAMP
                WHERE user_id=? AND listing_id=?""", (state, type(exc).__name__, user_id, listing_id))
        db.log_event('listing_delivery_failed', user_id=user_id, search_id=search_id, listing_id=listing_id,
                     payload={'state': state, 'error_type': type(exc).__name__,
                              'cause_type': type(exc.__cause__).__name__ if exc.__cause__ else None,
                              'duration_ms': round((time.monotonic() - started) * 1000)})
        if isinstance(exc, asyncio.CancelledError):
            raise
        return False, None
    # Commit delivery identity together: a restart cannot resend between these writes.
    with db._connect() as conn:
        conn.execute("""UPDATE delivery_attempts SET state='sent', telegram_message_id=?, updated_at=CURRENT_TIMESTAMP
            WHERE user_id=? AND listing_id=?""", (message_id, user_id, listing_id))
        conn.execute('INSERT OR IGNORE INTO shown_listings (user_id, listing_id) VALUES (?, ?)', (user_id, listing_id))
        conn.execute(
            'INSERT OR IGNORE INTO sent_notifications (search_id, listing_id, scheduled_delivery) VALUES (?, ?, ?)',
            (search_id, listing_id, scheduled),
        )
    return True, message_id


async def send_notification_once(db: Database, *, user_id: int, notification_key: str,
                                 send: Callable[[], Awaitable[object]]) -> object | None:
    """Claim automatic messages durably; never replay a transport-uncertain send."""
    if delivery_paused(db):
        return None
    with db._connect() as conn:
        conn.execute("INSERT OR IGNORE INTO notification_attempts (user_id, notification_key) VALUES (?, ?)",
                     (user_id, notification_key))
        claimed = conn.execute("""UPDATE notification_attempts SET state='sending', error_type=NULL,
            updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND notification_key=?
            AND state IN ('pending','retryable') AND (retry_at IS NULL OR retry_at<=CURRENT_TIMESTAMP)""",
            (user_id, notification_key)).rowcount
    if not claimed:
        return None
    try:
        message = await send()
    except (Exception, asyncio.CancelledError) as exc:
        state = 'failed' if isinstance(exc, (Forbidden, BadRequest)) else 'uncertain'
        retry_at = None
        if isinstance(exc, RetryAfter):
            state = 'retryable'
            delay = exc.retry_after.total_seconds() if isinstance(exc.retry_after, timedelta) else float(exc.retry_after)
            retry_at = f'+{max(1, int(delay) + 1)} seconds'
        if isinstance(exc, Forbidden):
            db.set_telegram_blocked(user_id, True)
        with db._connect() as conn:
            conn.execute("""UPDATE notification_attempts SET state=?, error_type=?,
                retry_at=CASE WHEN ? IS NULL THEN NULL ELSE datetime('now', ?) END,
                updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND notification_key=?""",
                (state, type(exc).__name__, retry_at, retry_at, user_id, notification_key))
        db.log_event(notification_key.split(':', 1)[0] + '_blocked' if isinstance(exc, Forbidden) else 'notification_delivery_failed',
                     user_id=user_id, payload={'notification_key': notification_key,
                     'state': state, 'error_type': type(exc).__name__,
                     'error': 'bot was blocked by the user' if isinstance(exc, Forbidden) else type(exc).__name__})
        if isinstance(exc, asyncio.CancelledError):
            raise
        return None
    with db._connect() as conn:
        conn.execute("""UPDATE notification_attempts SET state='sent', telegram_message_id=?,
            updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND notification_key=?""",
            (getattr(message, 'message_id', None), user_id, notification_key))
    return message
