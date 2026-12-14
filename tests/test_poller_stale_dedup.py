from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from olly.db import Database
from olly.models import Listing, ParsedQuery
from olly.poller import _listings_look_equivalent, poll_sources_once, TRIAL_STARTED_TEXT


class FakeSource:
    name = "Fake"

    def __init__(self, listings: list[Listing]) -> None:
        self._listings = listings

    def fetch_listings(self) -> list[Listing]:
        return self._listings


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


class FakeTelegramMessage:
    def __init__(self, message_id: int) -> None:
        self.message_id = message_id


class PollerStaleDedupTests(unittest.TestCase):
    def test_repeat_poll_saves_duplicate_but_does_not_send_again(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_search(Path(temp_dir))
            bot = FakeBot()
            listing = _listing("fresh-1", source_posted_at=_days_ago(0))
            source = FakeSource([listing])

            first_stats = asyncio.run(poll_sources_once(db=db, bot=bot, sources=[source]))
            second_stats = asyncio.run(poll_sources_once(db=db, bot=bot, sources=[source]))

            self.assertEqual(first_stats["new_listings"], 1)
            self.assertEqual(first_stats["sent"], 1)
            self.assertEqual(second_stats["new_listings"], 0)
            self.assertEqual(second_stats["sent"], 0)
            self.assertEqual(sum(m['text'] != TRIAL_STARTED_TEXT for m in bot.sent_messages), 1)
            self.assertEqual(sum(m['text'] == TRIAL_STARTED_TEXT for m in bot.sent_messages), 1)

    def test_old_source_posted_listing_is_saved_but_not_sent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_search(Path(temp_dir))
            bot = FakeBot()
            source = FakeSource([_listing("old-1", source_posted_at=_days_ago(10))])

            stats = asyncio.run(
                poll_sources_once(
                    db=db,
                    bot=bot,
                    sources=[source],
                    max_listing_age_to_notify_days=3,
                )
            )

            self.assertEqual(stats["new_listings"], 1)
            self.assertEqual(stats["matched"], 0)
            self.assertEqual(stats["sent"], 0)
            self.assertEqual(len(bot.sent_messages), 0)

    def test_cross_source_duplicate_is_saved_but_not_sent_again(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = _db_with_search(Path(temp_dir))
            bot = FakeBot()
            komo_listing = _listing("komo-1", source_posted_at=_days_ago(0))
            realta_listing = _listing("realta-1", source_posted_at=_days_ago(0), source="Realta")

            first_stats = asyncio.run(poll_sources_once(db=db, bot=bot, sources=[FakeSource([komo_listing])]))
            second_stats = asyncio.run(poll_sources_once(db=db, bot=bot, sources=[FakeSource([realta_listing])]))

            self.assertEqual(first_stats["new_listings"], 1)
            self.assertEqual(first_stats["sent"], 1)
            self.assertEqual(second_stats["new_listings"], 1)
            self.assertEqual(second_stats["matched"], 1)
            self.assertEqual(second_stats["sent"], 0)
            self.assertEqual(sum(m['text'] != TRIAL_STARTED_TEXT for m in bot.sent_messages), 1)
            self.assertEqual(sum(m['text'] == TRIAL_STARTED_TEXT for m in bot.sent_messages), 1)

    def test_komo_photo_query_identifies_distinct_photos(self) -> None:
        left = _listing(
            "komo-left",
            source="Komo",
            source_posted_at=_days_ago(0),
            photo_urls=[
                "https://www.komo.co.il/api/modaot/tmunot/showPic/list/?picSize=b&picNum=31916516&luachNum=2",
            ],
            street="Weizmann 1",
        )
        right = _listing(
            "komo-right",
            source="Komo",
            source_posted_at=_days_ago(0),
            photo_urls=[
                "https://www.komo.co.il/api/modaot/tmunot/showPic/list/?picSize=b&picNum=31859002&luachNum=2",
            ],
            street="Herzl 20",
        )

        self.assertFalse(_listings_look_equivalent(left, right))

    def test_tracking_query_does_not_split_same_listing_url(self) -> None:
        left = _listing("left", source_posted_at=_days_ago(0), url="https://example.com/listing/1?utm_source=a")
        right = _listing("right", source_posted_at=_days_ago(0), url="https://example.com/listing/1?utm_source=b")

        self.assertTrue(_listings_look_equivalent(left, right))


def _db_with_search(temp_dir: Path) -> Database:
    db = Database(temp_dir / "olly.db")
    db.init()
    db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
    db.create_search(
        123,
        ParsedQuery(raw_query="2 комнаты в Хайфе до 4000", city="Хайфа", max_price=4000, rooms=2),
    )
    return db


def _listing(
    external_id: str,
    *,
    source_posted_at: str,
    source: str = "Fake",
    url: str | None = None,
    photo_urls: list[str] | None = None,
    street: str = "Herzl",
) -> Listing:
    return Listing(
        source=source,
        external_id=external_id,
        url=url or f"https://example.com/{external_id}",
        photo_url=photo_urls[0] if photo_urls else None,
        title="2 комнаты в Хайфе",
        location="Хайфа",
        city="Хайфа",
        district=None,
        price=3900,
        rooms=2,
        is_broker=False,
        summary="Светлая квартира",
        raw_text="2 комнаты в Хайфе до 3900",
        photo_count=len(photo_urls or []),
        photo_urls=photo_urls or [],
        source_posted_at=source_posted_at,
        street=street,
        area_sqm=50,
        floor=2,
    )


def _days_ago(days: int) -> str:
    return (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    unittest.main()
