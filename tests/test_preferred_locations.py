from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from olly.db import Database
from olly.matcher import match_listing_for_delivery
from olly.models import Listing, ParsedQuery
from olly.parsing import parse_query
from olly.search_flow import build_search_started_text, merge_queries


class PreferredLocationTests(unittest.TestCase):
    def test_north_tel_aviv_or_ramat_aviv_keeps_broad_scope(self) -> None:
        parsed = parse_query("север тель авива или рамат авив")

        self.assertEqual(parsed.district, "Северный Тель-Авив")
        self.assertEqual(parsed.location_district_id, "north_tel_aviv")
        self.assertIsNone(parsed.neighborhood)
        self.assertIsNone(parsed.location_neighborhood_id)
        self.assertEqual(parsed.preferred_neighborhood_options, ["Рамат-Авив"])
        self.assertEqual(parsed.preferred_location_neighborhood_ids, ["ramat_aviv"])

    def test_strict_neighborhood_stays_hard_scope(self) -> None:
        parsed = parse_query("только рамат авив")

        self.assertEqual(parsed.neighborhood, "Рамат-Авив")
        self.assertEqual(parsed.location_neighborhood_id, "ramat_aviv")
        self.assertEqual(parsed.preferred_neighborhood_options, [])

    def test_city_with_preferred_neighborhood_keeps_city_hard(self) -> None:
        parsed = parse_query("тель-авив, желательно флорентин")

        self.assertEqual(parsed.city, "Тель-Авив")
        self.assertIsNone(parsed.district)
        self.assertIsNone(parsed.neighborhood)
        self.assertEqual(parsed.preferred_neighborhood_options, ["Флорентин"])
        self.assertEqual(parsed.preferred_location_neighborhood_ids, ["florentin"])

    def test_city_siblings_remain_hard_options(self) -> None:
        parsed = parse_query("рамат-ган или гиватаим")

        self.assertEqual(set(parsed.city_options), {"Рамат-Ган", "Гиватаим"})
        self.assertEqual(parsed.preferred_city_options, [])

    def test_region_with_preferred_city(self) -> None:
        parsed = parse_query("центр страны, особенно рамат-ган")

        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Рамат-Ган", parsed.city_options)
        self.assertEqual(parsed.preferred_city_options, ["Рамат-Ган"])
        self.assertEqual(parsed.preferred_location_city_ids, ["ramat_gan"])

    def test_excluded_child_is_not_preferred(self) -> None:
        parsed = parse_query("тель-авив кроме яд элиягу")

        self.assertEqual(parsed.city, "Тель-Авив")
        self.assertIsNone(parsed.neighborhood)
        self.assertEqual(parsed.preferred_neighborhood_options, [])

    def test_shimon_regression(self) -> None:
        parsed = parse_query("До 6 тысяч, Тель-Авив, желательно север тель-авива или рамат авив")

        self.assertEqual(parsed.max_price, 6000)
        self.assertEqual(parsed.district, "Северный Тель-Авив")
        self.assertEqual(parsed.location_district_id, "north_tel_aviv")
        self.assertIsNone(parsed.neighborhood)
        self.assertIsNone(parsed.location_neighborhood_id)
        self.assertEqual(parsed.preferred_neighborhood_options, ["Рамат-Авив"])

    def test_preferred_fields_survive_search_and_pending_storage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            parsed = parse_query("север тель авива или рамат авив до 6000")

            search_id = db.create_search_filter(1, parsed)
            db.save_pending_search(1, parsed, missing_field=None)

            search = db.get_current_search_filter(1)
            pending = db.get_pending_search(1)

        self.assertIsNotNone(search)
        self.assertIsNotNone(pending)
        self.assertEqual(search.preferred_neighborhood_options, ["Рамат-Авив"])
        self.assertEqual(pending.preferred_location_neighborhood_ids, ["ramat_aviv"])
        self.assertEqual(search_id, search.id)

    def test_editing_search_replaces_stale_preferred_child_when_city_changes(self) -> None:
        base = parse_query("тель-авив, желательно флорентин до 7500")
        update = ParsedQuery(
            raw_query="Иерусалим до 7500",
            city="Иерусалим",
            city_options=["Иерусалим"],
            location_city_id="jerusalem",
            max_price=7500,
        )

        merged = merge_queries(base, update)

        self.assertEqual(merged.city, "Иерусалим")
        self.assertEqual(merged.preferred_neighborhood_options, [])
        self.assertEqual(merged.preferred_location_neighborhood_ids, [])

    def test_preferred_location_boosts_without_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(1, parse_query("север тель авива или рамат авив до 7000"))
            search = db.get_search_row(search_id)

            outside_preferred = _listing(
                "tzahala",
                neighborhood="Цахала",
                neighborhood_id="tzahala",
                raw_text="3 rooms in Tzahala",
            )
            preferred = _listing(
                "ramat-aviv",
                neighborhood="Рамат-Авив",
                neighborhood_id="ramat_aviv",
                raw_text="3 rooms in Ramat Aviv",
            )

            outside_result = match_listing_for_delivery(search, outside_preferred)
            preferred_result = match_listing_for_delivery(search, preferred)

        self.assertTrue(outside_result.is_match)
        self.assertTrue(preferred_result.is_match)
        self.assertGreater(preferred_result.sort_rank, outside_result.sort_rank)
        self.assertIn("preferred location: Рамат-Авив", preferred_result.reasons)

    def test_strict_neighborhood_rejects_sibling_listing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(1, parse_query("только рамат авив до 7000"))
            search = db.get_search_row(search_id)

            sibling = _listing(
                "tzahala",
                neighborhood="Цахала",
                neighborhood_id="tzahala",
                raw_text="3 rooms in Tzahala",
            )

            result = match_listing_for_delivery(search, sibling)

        self.assertFalse(result.is_match)
        self.assertIn("location mismatch: Цахала", result.reasons)

    def test_started_text_shows_preferred_location_separately(self) -> None:
        text = build_search_started_text(parse_query("север тель авива или рамат авив до 7000"))

        self.assertIn("📍 Тель-Авив", text)
        self.assertIn("➕ Дополнительно: район Северный Тель-Авив", text)
        self.assertIn("⭐ В приоритете: Рамат-Авив", text)


def _listing(external_id: str, *, neighborhood: str, neighborhood_id: str, raw_text: str) -> Listing:
    return Listing(
        source="test",
        external_id=external_id,
        url=f"https://example.com/{external_id}",
        photo_url=None,
        title=external_id,
        location=neighborhood,
        city="Тель-Авив",
        district="Северный Тель-Авив",
        neighborhood=neighborhood,
        location_city_id="tel_aviv_yafo",
        location_district_id="north_tel_aviv",
        location_neighborhood_id=neighborhood_id,
        price=6500,
        rooms=3,
        is_broker=False,
        summary=raw_text,
        raw_text=raw_text,
    )


if __name__ == "__main__":
    unittest.main()
