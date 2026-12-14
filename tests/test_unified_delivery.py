from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from telegram.error import Forbidden

from olly.db import Database
from olly.matcher import UNCONFIRMED_SHORT_TERM_DATES_REASON, match_listing_for_delivery
from olly.models import Listing, ParsedQuery
from olly.poller import (
    ACTIVATION_SEARCH_FOLLOWUP_TEXT,
    ACTIVATION_SEARCH_REMINDER_TEXT,
    ALL_OPTIONS_SENT_TEXT,
    DAILY_LIMIT_TEXT,
    PAUSED_SHOW_MORE_TEXT,
    STALE_SEARCH_FOLLOWUP_SOURCE,
    SHOW_MORE_LOADING_TEXT,
    SHOW_MORE_TEXT,
    SUBSCRIPTION_PAYWALL_TEXT,
    TRIAL_STARTED_TEXT,
    build_stale_search_followup_text,
    notify_saved_listings,
    send_more_listings,
)


class FakeBot:
    def __init__(self) -> None:
        self.sent_messages: list[dict] = []
        self.sent_photos: list[dict] = []

    async def send_message(self, **kwargs) -> object:
        self.sent_messages.append(kwargs)
        return FakeTelegramMessage(100 + len(self.sent_messages))

    async def send_photo(self, **kwargs) -> object:
        self.sent_photos.append(kwargs)
        return FakeTelegramMessage(200 + len(self.sent_photos))


class BlockingPhotoBot(FakeBot):
    async def send_message(self, **kwargs) -> object:
        raise Forbidden("Forbidden: bot was blocked by the user")

    async def send_photo(self, **kwargs) -> object:
        raise Forbidden("Forbidden: bot was blocked by the user")


class FakeTelegramMessage:
    def __init__(self, message_id: int) -> None:
        self.message_id = message_id


class UnifiedDeliveryTests(unittest.TestCase):
    def test_recovery_only_delivers_new_listing_to_current_search_and_never_nudges_old_users(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            current = db.list_active_searches()[0]
            db.upsert_user(telegram_user_id=999, chat_id=999, username=None, first_name=None)
            old = db.create_search(999, ParsedQuery(raw_query="Хайфа до 5000", city="Хайфа", max_price=5000))
            _set_search_created_at(db, old, "2026-01-01 00:00:00")
            archive_id, _ = db.save_listing(_listing("archive"))
            fresh_id, _ = db.save_listing(_listing("fresh", price=4100))
            boundary = _hours_ago(1)
            with db._connect() as conn:
                conn.execute("UPDATE listings SET first_seen_at = ? WHERE id = ?", (_hours_ago(2), archive_id))
            bot = FakeBot()
            with patch("olly.poller._send_due_subscription_nudges") as nudges, patch("olly.poller._send_due_activation_search_nudges") as activation:
                stats = asyncio.run(notify_saved_listings(
                    db, bot, searches_created_since=boundary, listings_first_seen_since=boundary))
                nudges.assert_awaited_once()
                activation.assert_awaited_once()
                self.assertEqual(activation.await_args.kwargs['started_since'], boundary)
            self.assertEqual(stats["searches"], 1)
            self.assertEqual(stats["listings"], 1)
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(db.list_sent_listing_ids_for_search(current["id"]), {fresh_id})
            self.assertFalse(db.list_sent_listing_ids_for_search(old))
            self.assertTrue(all(m["chat_id"] != 999 for m in bot.sent_messages))
            again = asyncio.run(notify_saved_listings(
                db, bot, searches_created_since=boundary, listings_first_seen_since=boundary))
            self.assertEqual(again["sent"], 0)

    def test_recovery_with_no_current_search_does_not_send_any_messages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_search_created_at(db, db.list_active_searches()[0]["id"], "2026-01-01 00:00:00")
            bot = FakeBot()
            with patch("olly.poller._send_due_activation_search_nudges") as nudges:
                stats = asyncio.run(notify_saved_listings(
                    db, bot, searches_created_since=_hours_ago(1), listings_first_seen_since=_hours_ago(1)))
                nudges.assert_awaited_once()
                self.assertIsNotNone(nudges.await_args.kwargs['started_since'])
            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_recovery_expired_trial_gets_one_reminder_without_catching_up_series(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-28 08:00:00")
            _set_search_created_at(db, db.list_active_searches()[0]["id"], "2026-05-28 09:00:00")
            db.maybe_start_trial_after_listing_sent(123, now=datetime(2026, 5, 28, 10))
            now = datetime(2026, 6, 5, 10, tzinfo=timezone.utc)
            bot = FakeBot()
            kwargs = dict(closing_now=now, searches_created_since="2026-05-28 00:00:00",
                          listings_first_seen_since="2026-05-28 00:00:00")
            stats = asyncio.run(notify_saved_listings(db, bot, **kwargs))
            with db._connect() as conn:
                conn.execute("UPDATE events SET created_at = ? WHERE event_type = ?",
                             ("2026-06-05 10:00:00", "trial_expired_paywall_sent"))
            self.assertEqual(stats["subscription_nudges_sent"], 1)
            self.assertEqual(len(bot.sent_messages), 1)
            self.assertEqual(bot.sent_messages[0]["text"], SUBSCRIPTION_PAYWALL_TEXT)
            self.assertEqual(asyncio.run(notify_saved_listings(db, bot, **kwargs))["subscription_nudges_sent"], 0)
            self.assertEqual(db.list_subscription_nudges_due(now=now + timedelta(hours=23)), [])
            due = db.list_subscription_nudges_due(now=now + timedelta(hours=24))
            self.assertEqual([r["nudge_type"] for r in due], ["renewal_check"])
            day1 = db.log_event("trial_expired_day1_sent", user_id=123, chat_id=456)
            _set_event_created_at(db, day1, "2026-06-06 10:00:00")
            self.assertEqual(db.list_subscription_nudges_due(now=now + timedelta(hours=47)), [])
            plans = db.list_subscription_nudges_due(now=now + timedelta(hours=48))
            self.assertEqual([r["nudge_type"] for r in plans], ["renewal_check"])
            self.assertTrue(plans[0]["fallback_sent"])
            from olly.poller import _send_due_subscription_nudges
            self.assertEqual(asyncio.run(_send_due_subscription_nudges(db, bot, now=now + timedelta(hours=48))), 0)
            _set_search_created_at(db, db.list_active_searches()[0]["id"], "2026-01-01 00:00:00")
            self.assertEqual(db.list_subscription_nudges_due(now=now + timedelta(days=3),
                             searches_created_since="2026-05-28 00:00:00"), [])

    def test_recovery_subscription_reminders_exclude_paused_blocked_and_paid_users(self) -> None:
        for exclusion in ("paused", "blocked", "paid", "notifications_off"):
            with self.subTest(exclusion=exclusion), tempfile.TemporaryDirectory() as temp_dir:
                db = _db_with_searches(Path(temp_dir), search_count=1)
                _set_user_created_at(db, 123, "2026-05-28 08:00:00")
                _set_search_created_at(db, db.list_active_searches()[0]["id"], "2026-05-28 09:00:00")
                db.maybe_start_trial_after_listing_sent(123, now=datetime(2026, 5, 28, 10))
                statements = {
                    "paused": "UPDATE searches SET is_active = 0",
                    "blocked": "UPDATE users SET telegram_blocked_at = '2026-06-01 10:00:00'",
                    "paid": "UPDATE user_access SET paid_until = '2026-07-01 10:00:00'",
                    "notifications_off": "UPDATE users SET notifications_enabled = 0",
                }
                with db._connect() as conn:
                    conn.execute(statements[exclusion])
                bot = FakeBot()
                stats = asyncio.run(notify_saved_listings(db, bot,
                    closing_now=datetime(2026, 6, 5, 10, tzinfo=timezone.utc),
                    searches_created_since="2026-05-28 00:00:00",
                    listings_first_seen_since="2026-05-28 00:00:00"))
                self.assertEqual(stats["subscription_nudges_sent"], 0)
                self.assertEqual(bot.sent_messages, [])

    def test_activation_nudge_reminds_started_user_without_search_after_one_hour(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            event_id = db.log_event("start_command_received", user_id=123, chat_id=456)
            _set_event_created_at(db, event_id, "2026-05-28 10:00:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 28, 11, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["activation_nudges_sent"], 1)
            self.assertEqual(bot.sent_messages[0]["text"], ACTIVATION_SEARCH_REMINDER_TEXT)
            keyboard = bot.sent_messages[0]["reply_markup"].inline_keyboard
            self.assertEqual(keyboard[0][0].text, "🔎 Новый поиск")
            self.assertEqual(keyboard[0][0].callback_data, "new_search")

    def test_activation_nudge_waits_until_one_hour_after_start(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            event_id = db.log_event("start_command_received", user_id=123, chat_id=456)
            _set_event_created_at(db, event_id, "2026-05-28 10:30:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 28, 11, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["activation_nudges_sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_blocked_user_does_not_fail_activation_nudges(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            event_id = db.log_event("start_command_received", user_id=123, chat_id=456)
            _set_event_created_at(db, event_id, "2026-05-28 10:00:00")
            bot = BlockingPhotoBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 28, 11, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["activation_nudges_sent"], 0)
            with db._connect() as conn:
                event = conn.execute(
                    "SELECT event_type, payload_json FROM events WHERE event_type = 'activation_search_reminder_blocked'"
                ).fetchone()
            self.assertIsNotNone(event)
            self.assertIn("bot was blocked", json.loads(event["payload_json"])["error"])

    def test_activation_followup_reminds_next_morning_after_first_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            start_event_id = db.log_event("start_command_received", user_id=123, chat_id=456)
            _set_event_created_at(db, start_event_id, "2026-05-28 11:00:00")
            first_nudge_id = db.log_event("activation_search_reminder_sent", user_id=123, chat_id=456)
            _set_event_created_at(db, first_nudge_id, "2026-05-28 13:00:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 29, 7, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["activation_nudges_sent"], 0)
            self.assertEqual(stats["activation_followups_sent"], 1)
            self.assertEqual(bot.sent_messages[0]["text"], ACTIVATION_SEARCH_FOLLOWUP_TEXT)
            keyboard = bot.sent_messages[0]["reply_markup"].inline_keyboard
            self.assertEqual(keyboard[0][0].callback_data, "new_search")

    def test_activation_followup_only_uses_morning_window_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            start_event_id = db.log_event("start_command_received", user_id=123, chat_id=456)
            _set_event_created_at(db, start_event_id, "2026-05-28 11:00:00")
            first_nudge_id = db.log_event("activation_search_reminder_sent", user_id=123, chat_id=456)
            _set_event_created_at(db, first_nudge_id, "2026-05-28 13:00:00")
            bot = FakeBot()

            early_stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 29, 6, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(early_stats["activation_followups_sent"], 0)
            self.assertEqual(bot.sent_messages, [])

            morning_stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 29, 7, 0, tzinfo=timezone.utc),
                )
            )
            with db._connect() as conn:
                followup_event = conn.execute(
                    """
                    SELECT id
                    FROM events
                    WHERE event_type = 'activation_search_followup_sent'
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ).fetchone()
            self.assertIsNotNone(followup_event)
            _set_event_created_at(db, int(followup_event["id"]), "2026-05-29 07:00:00")
            repeat_stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    closing_now=datetime(2026, 5, 30, 7, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(morning_stats["activation_followups_sent"], 1)
            self.assertEqual(repeat_stats["activation_followups_sent"], 0)
            self.assertEqual(len(bot.sent_messages), 1)

    def test_first_post_launch_listing_starts_two_day_trial(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-28 08:00:00")
            db.save_listing(_listing("trial-start"))
            bot = FakeBot()
            now = datetime(2026, 5, 28, 10, 0, tzinfo=timezone.utc)

            with patch("olly.poller.utcnow", return_value=now.replace(tzinfo=None)):
                stats = asyncio.run(
                    notify_saved_listings(
                        db=db,
                        bot=bot,
                        max_age_hours=24,
                        max_per_search=15,
                        max_per_user=30,
                        max_per_user_daily=150,
                        closing_now=now,
                    )
                )

            access = db.get_user_access(123)
            self.assertEqual(stats["sent"], 1)
            self.assertIsNotNone(access)
            self.assertEqual(access["trial_started_at"], "2026-05-28 10:00:00")
            self.assertEqual(access["trial_ends_at"], "2026-05-30 10:00:00")
            self.assertTrue(any(message["text"] == TRIAL_STARTED_TEXT for message in bot.sent_messages))

    def test_expired_trial_blocks_delivery_and_sends_paywall_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-28 08:00:00")
            db.maybe_start_trial_after_listing_sent(123, now=datetime(2026, 5, 28, 10, 0))
            db.save_listing(_listing("blocked-after-trial"))
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 30, 10, 1, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertGreater(stats["access_skipped"], 0)
            self.assertEqual(stats["subscription_nudges_sent"], 1)
            self.assertTrue(any(message["text"] == SUBSCRIPTION_PAYWALL_TEXT for message in bot.sent_messages))

    def test_prelaunch_user_keeps_free_access_even_with_expired_access_row(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-26 08:00:00")
            with db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO user_access (user_id, trial_started_at, trial_ends_at)
                    VALUES (?, ?, ?)
                    """,
                    (123, "2026-05-27 10:00:00", "2026-05-29 10:00:00"),
                )
            db.save_listing(_listing("expired-prelaunch-user"))
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 30, 10, 1, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats["access_skipped"], 0)
            self.assertFalse(any(message["text"] == SUBSCRIPTION_PAYWALL_TEXT for message in bot.sent_messages))

    def test_prelaunch_user_is_excluded_from_subscription_nudges(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-26 08:00:00")
            with db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO user_access (user_id, trial_started_at, trial_ends_at)
                    VALUES (?, ?, ?)
                    """,
                    (123, "2026-05-27 10:00:00", "2026-05-29 10:00:00"),
                )

            due = db.list_subscription_nudges_due(now=datetime(2026, 5, 30, 10, 1, tzinfo=timezone.utc))

            self.assertEqual(due, [])

    def test_blocked_user_does_not_fail_subscription_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-05-28 08:00:00")
            db.maybe_start_trial_after_listing_sent(123, now=datetime(2026, 5, 28, 10, 0))
            db.save_listing(_listing("blocked-after-trial"))
            bot = BlockingPhotoBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 30, 10, 1, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(stats["subscription_nudges_sent"], 0)
            with db._connect() as conn:
                event = conn.execute(
                    "SELECT event_type, payload_json FROM events WHERE event_type = 'trial_expired_paywall_sent_blocked'"
                ).fetchone()
            self.assertIsNotNone(event)
            self.assertIn("bot was blocked", json.loads(event["payload_json"])["error"])

    def test_delivers_saved_listings_with_search_and_user_caps(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=2)
            for index in range(50):
                db.save_listing(_listing(f"listing-{index}"))
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 20)
            self.assertEqual(len(_listing_texts(bot)), 20)
            self.assertEqual([message["text"] for message in bot.sent_messages[-2:]], [SHOW_MORE_TEXT, SHOW_MORE_TEXT])

    def test_blocked_telegram_user_does_not_fail_delivery_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            _set_user_created_at(db, 123, "2026-01-01 00:00:00")
            search_id = db.list_active_searches()[0]["id"]
            listing_id, _ = db.save_listing(_listing("blocked-user"))
            bot = BlockingPhotoBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(stats["telegram_blocked_skipped"], 1)
            self.assertFalse(db.list_active_searches())
            self.assertFalse(db.was_listing_sent(search_id, listing_id))
            with db._connect() as conn:
                event = conn.execute(
                    "SELECT event_type, payload_json FROM events WHERE event_type = 'telegram_delivery_blocked'"
                ).fetchone()
            self.assertIsNotNone(event)
            self.assertEqual(json.loads(event["payload_json"])["deactivated_searches"], 0)
            self.assertIsNotNone(db.get_user_row(123)["telegram_blocked_at"])

    def test_respects_daily_user_cap(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search_id = db.list_active_searches()[0]["id"]
            for index in range(20):
                existing_listing_id, _ = db.save_listing(_listing(f"already-sent-{index}"))
                db.mark_listing_sent(search_id, existing_listing_id)
                db.log_event(
                    "listing_sent", user_id=123, search_id=search_id, listing_id=existing_listing_id,
                    payload={"backfill": True} if index < 10 else {"show_more": True},
                )
            historical_id, _ = db.save_listing(_listing("historical-scheduled"))
            db.mark_listing_sent(search_id, historical_id)
            db.log_event(
                "listing_sent", user_id=123, search_id=search_id, listing_id=historical_id,
                payload={"unified_delivery": True},
            )
            fresh_ids = {db.save_listing(_listing(f"new-{index}"))[0] for index in range(12)}
            bot = FakeBot()

            async def deliver_windows():
                results = []
                for _ in range(4):
                    result = await notify_saved_listings(
                        db=db,
                        bot=bot,
                        max_age_hours=24,
                        max_per_search=3,
                        max_per_user=3,
                        max_per_user_daily=10,
                        closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                    )
                    results.append(result)
                return results

            stats = asyncio.run(deliver_windows())
            self.assertEqual([run["sent"] for run in stats], [3, 3, 3, 0])
            self.assertEqual(stats[-1]["daily_cap_skipped"], 3)
            self.assertEqual(len(_listing_texts(bot)), 9)
            self.assertEqual(len(db.list_sent_listing_ids_for_search(search_id) & fresh_ids), 9)
            self.assertEqual(db.count_sent_notifications_for_user_since(123, "2000-01-01", scheduled=True), 10)
            self.assertEqual(db.count_sent_notifications_for_user_since(123, "2000-01-01", scheduled=False), 20)

    def test_show_more_sends_remaining_delivery_batches(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            for index in range(23):
                db.save_listing(_listing(f"listing-{index}"))
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=10,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )
            first_prompt = bot.sent_messages[-1]
            second = asyncio.run(
                send_more_listings(
                    db, bot, search_id=search["id"], chat_id=456, user_id=123,
                    source="delivery", max_per_user_daily=19,
                )
            )
            second_loading_message = bot.sent_messages[len(bot.sent_messages) - 12]
            third = asyncio.run(
                send_more_listings(
                    db, bot, search_id=search["id"], chat_id=456, user_id=123,
                    source="delivery", max_per_user_daily=19,
                )
            )

            self.assertEqual(stats["sent"], 10)
            self.assertEqual(first_prompt["text"], SHOW_MORE_TEXT)
            self.assertEqual(first_prompt["reply_markup"].inline_keyboard[0][0].callback_data, f"show_more:delivery:{search['id']}")
            self.assertEqual(second_loading_message["text"], SHOW_MORE_LOADING_TEXT)
            self.assertEqual(second["sent"], 10)
            self.assertEqual(second["remaining"], 1)
            self.assertEqual(third["sent"], 3)
            self.assertEqual(third["remaining"], 0)
            self.assertEqual(bot.sent_messages[-1]["text"], ALL_OPTIONS_SENT_TEXT)

    def test_show_more_excludes_uncertain_claim_for_both_sources(self) -> None:
        for source in ("delivery", "backfill"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as temp_dir:
                db = _db_with_searches(Path(temp_dir), search_count=1)
                search = db.list_active_searches()[0]
                listing_id, _ = db.save_listing(_listing("uncertain"))
                with db._connect() as conn:
                    conn.execute("INSERT INTO delivery_attempts (user_id, listing_id, search_id, state) VALUES (123, ?, ?, 'uncertain')",
                                 (listing_id, search["id"]))
                bot = FakeBot()
                result = asyncio.run(send_more_listings(
                    db, bot, search_id=search["id"], chat_id=456, user_id=123, source=source))
                self.assertEqual(result["status"], "empty")
                self.assertFalse(any(m["text"] == SHOW_MORE_TEXT for m in bot.sent_messages))
                with db._connect() as conn:
                    self.assertEqual(conn.execute("SELECT state FROM delivery_attempts").fetchone()[0], "uncertain")

    def test_show_more_timeout_does_not_offer_same_card_again(self) -> None:
        from telegram.error import TimedOut
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            db.save_listing(_listing("timeout"))
            bot = FakeBot()
            with patch("olly.poller._send_listing", new=AsyncMock(side_effect=TimedOut())):
                result = asyncio.run(send_more_listings(
                    db, bot, search_id=search["id"], chat_id=456, user_id=123, source="backfill"))
            self.assertEqual(result["status"], "delivery_failed")
            self.assertFalse(any(m["text"] == SHOW_MORE_TEXT for m in bot.sent_messages))
            again = asyncio.run(send_more_listings(
                db, bot, search_id=search["id"], chat_id=456, user_id=123, source="backfill"))
            self.assertEqual(again["status"], "empty")

    def test_show_more_respects_daily_user_cap(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            for index in range(150):
                listing_id, _ = db.save_listing(_listing(f"sent-{index}"))
                db.mark_listing_sent(search["id"], listing_id)
            db.save_listing(_listing("new-option"))
            bot = FakeBot()

            result = asyncio.run(
                send_more_listings(db, bot, search_id=search["id"], chat_id=456, user_id=123, source="delivery")
            )

            self.assertEqual(result["status"], "daily_limit")
            self.assertEqual(bot.sent_messages[-1]["text"], DAILY_LIMIT_TEXT)

    def test_show_more_paused_search_does_not_send_listings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            db.save_listing(_listing("new-option"))
            db.set_search_active(search["id"], False)
            bot = FakeBot()

            result = asyncio.run(
                send_more_listings(db, bot, search_id=search["id"], chat_id=456, user_id=123, source="delivery")
            )

            self.assertEqual(result["status"], "paused")
            self.assertEqual(bot.sent_messages[-1]["text"], PAUSED_SHOW_MORE_TEXT)
            keyboard = bot.sent_messages[-1]["reply_markup"].inline_keyboard
            self.assertEqual(keyboard[0][0].text, "▶️ Возобновить")
            self.assertEqual(keyboard[1][0].text, "🔎 Новый поиск")

    def test_delivery_expands_and_labels_nearby_options(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Ришон 4 комнаты до 10000 без агента",
                    city="Ришон-ле-Цион",
                    max_price=10000,
                    rooms=4,
                    no_broker=True,
                ),
            )
            db.save_listing(
                _listing(
                    "exact",
                    raw_text="Без агента",
                    city="Ришон-ле-Цион",
                    price=9000,
                    rooms=4,
                    source_posted_at=_hours_ago(1),
                )
            )
            db.save_listing(
                _listing(
                    "bigger",
                    raw_text="Без агента",
                    city="Ришон-ле-Цион",
                    price=9500,
                    rooms=5,
                    source_posted_at=_hours_ago(1),
                )
            )
            db.save_listing(
                _listing(
                    "agent-over-budget",
                    city="Ришон-ле-Цион",
                    price=11000,
                    rooms=3.5,
                    is_broker=True,
                    source_posted_at=_hours_ago(1),
                )
            )
            db.save_listing(
                _listing(
                    "too-small",
                    city="Ришон-ле-Цион",
                    price=8000,
                    rooms=3,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 2)
            texts = _listing_texts(bot)
            self.assertTrue(texts[0].startswith("✅ Отлично подходит"))
            self.assertTrue(texts[1].startswith("🔎 Хороший вариант"))
            self.assertIn("5 комнат вместо 4 комнаты", texts[1])

    def test_no_broker_unknown_is_a_labelled_good_match(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Флорентин студия до 4500 без риелтора",
                    city="Тель-Авив",
                    max_price=4500,
                    rooms_min=1,
                    rooms_max=2,
                    no_broker=True,
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("unknown-broker", city="Тель-Авив", price=3900, rooms=1, raw_text="Студия во Флорентине")

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "good")
            self.assertIn("риелтор не указан", result.reasons)

    def test_requested_unknown_nice_to_have_features_are_notes_not_deviations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Ришон 3 комнаты до 6000 балкон с 1 августа",
                    city="Ришон-ле-Цион",
                    max_price=6000,
                    rooms=3,
                    balcony=True,
                    entry_date="2026-08-01",
                    important_preferences=["балкон"],
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("unknown-wishes", city="Ришон-ле-Цион", price=5500, rooms=3)

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "excellent")
            self.assertIn("балкон не указан", result.reasons)
            self.assertIn("дата въезда не указана", result.reasons)

    def test_missing_mamad_downgrades_delivery_quality(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Ришон 5 комнат до 8000 мамад",
                    city="Ришон-ле-Цион",
                    max_price=8000,
                    rooms=5,
                    mamad=True,
                    important_preferences=["мамад"],
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("missing-mamad", city="Ришон-ле-Цион", price=6700, rooms=5)

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "compromise")
            self.assertIn("мамад не указан", result.reasons)

    def test_missing_parking_downgrades_delivery_quality_to_good(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Ришон 5 комнат до 8000 парковка",
                    city="Ришон-ле-Цион",
                    max_price=8000,
                    rooms=5,
                    parking=True,
                    important_preferences=["парковка"],
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("missing-parking", city="Ришон-ле-Цион", price=6700, rooms=5)

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "good")
            self.assertIn("парковка не указан", result.reasons)

    def test_missing_mamad_and_parking_downgrades_v_case_to_compromise(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="5 комнат ришон ле цион 8000 Мамад, парковка",
                    city="Ришон-ле-Цион",
                    max_price=8000,
                    rooms=5,
                    mamad=True,
                    parking=True,
                    important_preferences=["мамад", "парковка"],
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("v-case", city="Ришон-ле-Цион", price=6700, rooms=5)

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "compromise")
            self.assertIn("мамад не указан", result.reasons)
            self.assertIn("парковка не указан", result.reasons)

    def test_dated_short_term_listing_without_dates_is_compromise(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Саблет на 17-24 июня в Хайфе, 2 комнаты до 4500",
                    city="Хайфа",
                    max_price=4500,
                    rooms=2,
                    lease_type="short_term",
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("sublet-no-dates", city="Хайфа", price=4300, rooms=2, raw_text="sublet 2 rooms in Haifa")

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "compromise")
            self.assertIn(UNCONFIRMED_SHORT_TERM_DATES_REASON, result.reasons)

    def test_dated_short_term_listing_with_dates_is_not_downgraded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Саблет на 17-24 июня в Хайфе, 2 комнаты до 4500",
                    city="Хайфа",
                    max_price=4500,
                    rooms=2,
                    lease_type="short_term",
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("sublet-with-dates", city="Хайфа", price=4300, rooms=2, raw_text="sublet 17-24 июня in Haifa")

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "excellent")
            self.assertNotIn(UNCONFIRMED_SHORT_TERM_DATES_REASON, result.reasons)

    def test_unconfirmed_dated_short_term_is_not_sent_by_regular_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Саблет на 17-24 июня в Хайфе, 2 комнаты до 4500",
                    city="Хайфа",
                    max_price=4500,
                    rooms=2,
                    lease_type="short_term",
                ),
            )
            db.save_listing(_listing("sublet-no-dates", city="Хайфа", price=4300, rooms=2, raw_text="sublet 2 rooms in Haifa"))
            bot = FakeBot()

            stats = asyncio.run(notify_saved_listings(db=db, bot=bot, max_age_hours=24))

            self.assertEqual(stats["matched"], 1)
            self.assertEqual(stats["sent"], 0)
            self.assertEqual(stats["incomplete_short_term_skipped"], 1)
            self.assertEqual(bot.sent_messages, [])

    def test_explicit_agent_remains_compromise_for_no_broker_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Тель Авив до 4500 без риелтора",
                    city="Тель-Авив",
                    max_price=4500,
                    no_broker=True,
                ),
            )
            search = db.list_active_searches()[0]
            listing = _listing("agent", city="Тель-Авив", price=4300, rooms=1, is_broker=True)

            result = match_listing_for_delivery(search, listing)

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "compromise")
            self.assertIn("есть агент", result.reasons)

    def test_delivery_labels_room_range_differences_in_plain_language(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Ришон от 3 до 4.5 комнат до 10000",
                    city="Ришон-ле-Цион",
                    max_price=10000,
                    rooms_min=3,
                    rooms_max=4.5,
                ),
            )
            db.save_listing(
                _listing(
                    "range-bigger",
                    city="Ришон-ле-Цион",
                    price=9000,
                    rooms=5,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 1)
            self.assertTrue(any("5 комнат вместо до 4.5 комнаты" in text for text in _listing_texts(bot)))

    def test_delivery_allows_regular_apartment_well_below_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="3 комнаты Бат Ям до 5200",
                    city="Бат-Ям",
                    max_price=5200,
                    rooms=3,
                ),
            )
            search = db.list_active_searches()[0]

            result = match_listing_for_delivery(search, _listing("low", city="Бат-Ям", price=3000, rooms=3))

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "excellent")
            self.assertEqual(result.reasons, ["цена заметно ниже бюджета"])

    def test_delivery_notes_low_price_without_turning_a_good_match_into_compromise(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="3 комнаты Бат Ям до 5200",
                    city="Бат-Ям",
                    max_price=5200,
                    rooms=3,
                ),
            )
            search = db.list_active_searches()[0]

            result = match_listing_for_delivery(search, _listing("low", city="Бат-Ям", price=3850, rooms=3.5))

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "good")
            self.assertIn("цена заметно ниже бюджета", result.reasons)

    def test_delivery_rejects_listing_below_explicit_lower_price(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Тель-Авив 3 комнаты до 8500 не показывай дешевле 8000",
                    city="Тель-Авив",
                    min_price=8000,
                    max_price=8500,
                    rooms=3,
                ),
            )
            search = db.list_active_searches()[0]

            result = match_listing_for_delivery(search, _listing("too-low", city="Тель-Авив", price=7900, rooms=3))

            self.assertFalse(result.is_match)
            self.assertEqual(result.reasons, ["price below explicit minimum: 7900"])

    def test_delivery_allows_listing_inside_explicit_price_range(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Тель-Авив 3 комнаты от 8000 до 8500",
                    city="Тель-Авив",
                    min_price=8000,
                    max_price=8500,
                    rooms=3,
                ),
            )
            search = db.list_active_searches()[0]

            result = match_listing_for_delivery(search, _listing("inside-range", city="Тель-Авив", price=8500, rooms=3))

            self.assertTrue(result.is_match)
            self.assertEqual(result.quality, "excellent")

    def test_delivery_rejects_over_budget_listing_when_budget_is_strict(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Тель-Авив 4 комнаты строго до 6500, всё очень строго",
                    city="Тель-Авив",
                    max_price=6500,
                    rooms=4,
                ),
            )
            search = db.list_active_searches()[0]

            result = match_listing_for_delivery(search, _listing("over-strict", city="Тель-Авив", price=6600, rooms=4))

            self.assertFalse(result.is_match)
            self.assertEqual(result.reasons, ["price too high: 6600"])

    def test_delivery_rejects_listing_below_explicit_room_minimum(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="не менее 3 комнат от Реховота до Нетании до 6000",
                    city="Реховот",
                    city_options=["Реховот", "Тель-Авив", "Нетания"],
                    max_price=6000,
                    rooms_min=3,
                ),
            )
            db.save_listing(
                _listing(
                    "below-min",
                    city="Тель-Авив",
                    price=5800,
                    rooms=2.5,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_delivery_rejects_four_rooms_for_four_and_half_minimum(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Тель-Авив и окрестности от 4,5 комнат до 6500",
                    city="Тель-Авив",
                    city_options=["Тель-Авив", "Рамат-Ган", "Гиватаим"],
                    max_price=6500,
                    rooms_min=4.5,
                ),
            )
            db.save_listing(
                _listing(
                    "four-rooms",
                    city="Рамат-Ган",
                    price=6400,
                    rooms=4,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_delivery_rejects_lower_rooms_for_exact_room_request(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="4,5 комнаты Тель-Авив до 6000",
                    city="Тель-Авив",
                    city_options=["Тель-Авив", "Рамат-Ган"],
                    max_price=6000,
                    rooms=4.5,
                ),
            )
            db.save_listing(
                _listing(
                    "three-and-half-rooms",
                    city="Тель-Авив",
                    price=5100,
                    rooms=3.5,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_delivery_matches_room_search_by_bedroom_equivalent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="Холон 4 комнаты до 10000",
                    city="Холон",
                    max_price=10000,
                    rooms=4,
                ),
            )
            db.save_listing(
                _listing(
                    "bedrooms-only",
                    city="Холон",
                    price=9500,
                    rooms=None,
                    bedrooms=3,
                    raw_text="3 bedrooms in Holon",
                    source_posted_at=_hours_ago(1),
                )
            )
            db.save_listing(
                _listing(
                    "misparsed-bedrooms",
                    city="Холон",
                    price=9600,
                    rooms=3,
                    bedrooms=3,
                    raw_text="3 bedrooms in Holon",
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 2)
            texts = _listing_texts(bot)
            self.assertTrue(all(text.startswith("✅ Отлично подходит") for text in texts))
            self.assertTrue(all("3 спальни" in text for text in texts))

    def test_delivery_rejects_far_larger_room_count_for_studio_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="1 комната или студия Тель Авив до 4000",
                    city="Тель-Авив",
                    max_price=4000,
                    rooms=1,
                ),
            )
            db.save_listing(
                _listing(
                    "four-room",
                    city="Тель-Авив",
                    price=2490,
                    rooms=4,
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_match_listing_for_delivery_rejects_room_rental_for_apartment_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            search_id = db.create_search(
                123,
                ParsedQuery(
                    raw_query="3 комнаты в Тель-Авиве до 7000",
                    city="Тель-Авив",
                    max_price=7000,
                    rooms=3,
                    housing_type="apartment",
                ),
            )
            search = db.get_search_row(search_id)
            listing = _listing(
                "shared-room",
                city="Тель-Авив",
                price=2900,
                rooms=3,
                raw_text="חדר מרווח להשכרה בדירת 3 שותפים, נשארים שותף ושותפה",
            )

            result = match_listing_for_delivery(search, listing)

        self.assertFalse(result.is_match)
        self.assertEqual(result.quality, "rejected")
        self.assertEqual(result.reasons, ["room rental rejected"])

    def test_delivery_sends_room_only_listing_for_room_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="ищу комнату в Тель Авиве до 3000",
                    city="Тель-Авив",
                    max_price=3000,
                    housing_type="room",
                ),
            )
            db.save_listing(
                _listing(
                    "room-only",
                    city="Тель-Авив",
                    price=2490,
                    rooms=4,
                    raw_text="4 beds · 1 bath · Room Only",
                    source_posted_at=_hours_ago(1),
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 12, 0, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 1)
            self.assertEqual(len(_listing_texts(bot)), 1)
            self.assertEqual(bot.sent_messages[-1]["text"], ALL_OPTIONS_SENT_TEXT)

    def test_delivery_sends_final_message_for_last_slot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            db.save_listing(_listing("night-slot"))
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                    closing_now=datetime(2026, 5, 19, 22, 5, tzinfo=ZoneInfo("Asia/Jerusalem")),
                )
            )

            self.assertEqual(stats["sent"], 1)
            self.assertEqual(bot.sent_messages[-1]["text"], ALL_OPTIONS_SENT_TEXT)

    def test_empty_delivery_slot_does_not_send_closing_message(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_stale_delivery_slot_sends_warm_followup_after_quiet_period(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1, first_name="Анна")
            search = db.list_active_searches()[0]
            _set_search_created_at(db, search["id"], "2026-05-21 00:00:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    stale_followup_after_hours=12,
                    stale_followup_cooldown_hours=24,
                    stale_followup_user_quiet_hours=2,
                    stale_followup_now=datetime(2026, 5, 22, 16, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["sent"], 0)
            self.assertEqual(stats["stale_followups_sent"], 1)
            self.assertEqual(len(bot.sent_messages), 1)
            self.assertIn("Анна, привет!", bot.sent_messages[0]["text"])
            self.assertIn("Пока нет ничего подходящего", bot.sent_messages[0]["text"])
            self.assertIn("Хайфа", bot.sent_messages[0]["text"])
            self.assertIsNotNone(
                db.latest_user_event_at(
                    123,
                    ("bot_message_sent",),
                    payload_source=STALE_SEARCH_FOLLOWUP_SOURCE,
                )
            )

    def test_stale_followup_waits_when_user_recently_wrote(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            _set_search_created_at(db, search["id"], "2026-05-21 00:00:00")
            event_id = db.log_event("user_message_received", user_id=123, chat_id=456, payload={"text": "а что там?"})
            _set_event_created_at(db, event_id, "2026-05-22 15:30:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    stale_followup_after_hours=12,
                    stale_followup_user_quiet_hours=2,
                    stale_followup_now=datetime(2026, 5, 22, 16, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["stale_followups_sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_blocked_user_does_not_fail_stale_followup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            _set_search_created_at(db, search["id"], "2026-05-21 00:00:00")
            bot = BlockingPhotoBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    stale_followup_after_hours=12,
                    stale_followup_cooldown_hours=24,
                    stale_followup_user_quiet_hours=2,
                    stale_followup_now=datetime(2026, 5, 22, 16, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["stale_followups_sent"], 0)
            with db._connect() as conn:
                event = conn.execute(
                    "SELECT event_type, payload_json FROM events WHERE event_type = 'stale_search_followup_blocked'"
                ).fetchone()
            self.assertIsNotNone(event)
            payload = json.loads(event["payload_json"])
            self.assertEqual(payload["source"], STALE_SEARCH_FOLLOWUP_SOURCE)
            self.assertIn("bot was blocked", payload["error"])

    def test_stale_followup_has_daily_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            _set_search_created_at(db, search["id"], "2026-05-21 00:00:00")
            event_id = db.log_event(
                "bot_message_sent",
                user_id=123,
                chat_id=456,
                search_id=search["id"],
                payload={"source": STALE_SEARCH_FOLLOWUP_SOURCE, "text": "old"},
            )
            _set_event_created_at(db, event_id, "2026-05-22 08:00:00")
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    stale_followup_after_hours=12,
                    stale_followup_cooldown_hours=24,
                    stale_followup_now=datetime(2026, 5, 22, 16, 0, tzinfo=timezone.utc),
                )
            )

            self.assertEqual(stats["stale_followups_sent"], 0)
            self.assertEqual(bot.sent_messages, [])

    def test_stale_followup_text_uses_search_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name="Анна")
            db.create_search(
                123,
                ParsedQuery(
                    raw_query="дом в Яд Элиягу до 6500",
                    city="Тель-Авив",
                    city_options=["Тель-Авив"],
                    neighborhood="Яд-Элиягу",
                    neighborhood_options=["Яд-Элиягу"],
                    max_price=6500,
                    housing_type="house",
                    important_preferences=["дом, не квартира", "любое количество комнат"],
                ),
            )
            text = build_stale_search_followup_text(db.list_active_searches()[0])

            self.assertIn("Анна, привет!", text)
            self.assertIn("Тель-Авив", text)
            self.assertIn("район Яд-Элиягу", text)
            self.assertIn("до 6 500 ₪", text)
            self.assertIn("дом, не квартира", text)
            self.assertNotIn("любое количество комнат", text)

    def test_counts_already_delivered_matches_separately(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            search = db.list_active_searches()[0]
            listing_id, _ = db.save_listing(_listing("already-delivered"))
            db.mark_listing_sent(search["id"], listing_id)
            db.mark_listing_shown_to_user(search["user_id"], listing_id)
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["matched"], 1)
            self.assertEqual(stats["sent"], 0)
            self.assertEqual(stats["already_delivered_skipped"], 1)
            self.assertEqual(stats["already_sent_skipped"], 1)
            self.assertEqual(stats["already_shown_skipped"], 1)
            self.assertEqual(bot.sent_messages, [])

    def test_suppresses_cross_source_duplicate_inside_delivery_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_searches(Path(temp_dir), search_count=1)
            shared_url = "https://www.komo.co.il/code/nadlan/details/?modaaNum=4861498"
            db.save_listing(
                _listing(
                    "realta-komo-duplicate",
                    source="Realta",
                    url=shared_url,
                    city="Хайфа",
                    price=3900,
                    rooms=2,
                )
            )
            db.save_listing(
                _listing(
                    "komo-duplicate",
                    source="Komo",
                    url=shared_url,
                    city="Хайфа",
                    price=3900,
                    rooms=2,
                )
            )
            bot = FakeBot()

            stats = asyncio.run(
                notify_saved_listings(
                    db=db,
                    bot=bot,
                    max_age_hours=24,
                    max_per_search=15,
                    max_per_user=30,
                    max_per_user_daily=150,
                )
            )

            self.assertEqual(stats["matched"], 2)
            self.assertEqual(stats["sent"], 1)
            self.assertEqual(stats["duplicates_suppressed"], 1)


def _db_with_searches(temp_dir: Path, *, search_count: int, first_name: str | None = None) -> Database:
    db = Database(temp_dir / "olly.db")
    db.init()
    db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=first_name)
    for index in range(search_count):
        db.create_search(
            123,
            ParsedQuery(
                raw_query=f"2 комнаты в Хайфе до 4000 #{index}",
                city="Хайфа",
                max_price=4000,
                rooms=2,
            ),
        )
    return db


def _set_search_created_at(db: Database, search_id: int, value: str) -> None:
    with db._connect() as conn:
        conn.execute("UPDATE searches SET created_at = ? WHERE id = ?", (value, search_id))


def _set_user_created_at(db: Database, user_id: int, value: str) -> None:
    with db._connect() as conn:
        conn.execute("UPDATE users SET created_at = ? WHERE telegram_user_id = ?", (value, user_id))


def _set_event_created_at(db: Database, event_id: int, value: str) -> None:
    with db._connect() as conn:
        conn.execute("UPDATE events SET created_at = ? WHERE id = ?", (value, event_id))


def _listing(
    external_id: str,
    *,
    source: str = "Test",
    url: str | None = None,
    city: str = "Хайфа",
    price: int = 3900,
    rooms: float | None = 2,
    bedrooms: float | None = None,
    is_broker: bool = False,
    raw_text: str | None = None,
    source_posted_at: str | None = None,
) -> Listing:
    room_text = f"{rooms} комнаты" if rooms is not None else f"{bedrooms} спальни"
    text = raw_text or f"{room_text} в {city} до {price}"
    return Listing(
        source=source,
        external_id=external_id,
        url=url or f"https://example.com/{external_id}",
        photo_url=None,
        title=f"{room_text} в {city}",
        location=city,
        city=city,
        district=None,
        price=price,
        rooms=rooms,
        bedrooms=bedrooms,
        is_broker=is_broker,
        summary=text,
        raw_text=text,
        source_posted_at=source_posted_at or _hours_ago(1),
    )


def _listing_texts(bot: FakeBot) -> list[str]:
    return [
        message["text"]
        for message in bot.sent_messages
        if message.get("text", "").startswith(("✅ Отлично подходит", "🔎 Хороший вариант", "🤔 Компромиссный вариант"))
    ]


def _hours_ago(hours: int) -> str:
    return (datetime.utcnow() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    unittest.main()
