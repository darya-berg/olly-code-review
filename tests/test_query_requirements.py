import json
import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from olly.db import Database
from olly.llm import _merge_llm_query
from olly.matcher import match_listing_for_delivery
from olly.models import Listing, ParsedQuery
from olly.parsing import parse_query
from olly.query_requirements import STREET_PREFIX, UNFURNISHED, extract_requirements
from olly.search_flow import merge_queries
from olly.source_demand import komo_budget_scans_for_demand, komo_cities_for_demand
from olly.poller import _send_listing_once
from unittest.mock import AsyncMock, patch
from scripts.repair_search_requirements import repair_search_requirements


def listing(**kwargs):
    base = Listing(source="Test", external_id="1", url="https://example.com/1", photo_url=None,
                   title="Квартира", location="Тель-Авив", city="Тель-Авив", district=None,
                   price=8000, rooms=3, is_broker=False, summary="Квартира", raw_text="Квартира")
    return replace(base, **kwargs)


class QueryRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")
        self.db.init()
        self.db.upsert_user(123, 123, None, "Test")

    def match(self, query, candidate):
        sid = self.db.create_search(123, parse_query(query))
        return match_listing_for_delivery(self.db.get_search_row(sid), candidate)

    def test_negative_furniture_survives_merge_and_llm(self):
        base = parse_query("Кирьят Бялик 3-4 комнаты до 4500 с мебелью")
        edited = merge_queries(base, parse_query("Без мебели"))
        self.assertEqual((edited.city, edited.rooms_min, edited.rooms_max, edited.max_price), ("Кирьят-Бялик", 3, 4, 4500))
        self.assertFalse(edited.furniture)
        self.assertIn(UNFURNISHED, edited.important_preferences)
        self.assertNotIn("мебель", edited.important_preferences)
        merged = _merge_llm_query(parse_query("Без мебели"), ParsedQuery(furniture=True, important_preferences=["мебель"]))
        self.assertFalse(merged.furniture)
        self.assertNotIn("мебель", merged.important_preferences)
        restored = merge_queries(edited, parse_query("С мебелью"))
        self.assertTrue(restored.furniture)
        self.assertNotIn(UNFURNISHED, restored.important_preferences)

    def test_only_street_accepts_cross_language_address_but_not_nearby_mention(self):
        query = "Тель Авив 2-3 комнаты до 9000 Только улица Ниссим Алони"
        for street in ("Nissim Aloni 5", "Aloni Nissim", "ניסים אלוני 8", "Ниссим Алони 10"):
            with self.subTest(street=street):
                self.assertTrue(self.match(query, listing(street=street)).is_match)
        for street in (None, "Dizengof", "Nissim Aloniya"):
            with self.subTest(street=street):
                result = self.match(query, listing(street=street, raw_text="Рядом с Nissim Aloni"))
                self.assertFalse(result.is_match)

    def test_last_street_replaces_previous_street(self):
        merged = merge_queries(parse_query("Только улица Ниссим Алони"), parse_query("Только улица Dizengof"))
        self.assertEqual([p for p in merged.important_preferences if p.startswith(STREET_PREFIX)], [STREET_PREFIX + "dizengof"])

    def test_new_building_is_not_new_renovation(self):
        query = "Тель Авив 3 комнаты до 9000 Только новый дом."
        self.assertFalse(self.match(query, listing(raw_text="Новый ремонт")).is_match)
        self.assertTrue(self.match(query, listing(raw_text="בניין חדש")).is_match)
        self.assertFalse(self.match(query, listing(raw_text="Не новый дом")).is_match)

    def test_center_unknown_keeps_option_with_honest_label(self):
        query = "Тель Авив 3 комнаты до 9000 в центре города"
        unknown = self.match(query, listing())
        self.assertTrue(unknown.is_match)
        self.assertEqual(unknown.quality, "good")
        self.assertIn("расположение в центре города не подтверждено", unknown.reasons)
        self.assertEqual(self.match(query, listing(neighborhood="Центр Тель-Авива")).quality, "excellent")

    def test_unknown_furniture_does_not_hide_option_or_call_it_excellent(self):
        query = "Тель Авив 3 комнаты до 9000 с мебелью"
        self.assertEqual(self.match(query, listing()).quality, "good")
        self.assertEqual(self.match(query, listing(features=["с мебелью"])).quality, "excellent")
        self.assertEqual(self.match(query, listing(raw_text="Без мебели", features=["с мебелью"])).quality, "compromise")

    def test_unfurnished_rejects_furnished_and_labels_unknown(self):
        query = "Тель Авив 3 комнаты до 9000 без мебели"
        self.assertFalse(self.match(query, listing(features=["с мебелью"])).is_match)
        self.assertTrue(self.match(query, listing(raw_text="ללא ריהוט", features=["с мебелью"])).is_match)
        self.assertEqual(self.match(query, listing()).quality, "good")

    def test_storage_unknown_is_labelled(self):
        query = "Тель Авив 3 комнаты до 9000 махсан"
        self.assertEqual(self.match(query, listing()).quality, "good")
        self.assertEqual(self.match(query, listing(features=["махсан"])).quality, "excellent")

    def test_repair_preview_apply_and_idempotence_preserve_other_filters(self):
        sid = self.db.create_search(123, ParsedQuery(raw_query="Кирьят Бялик 3 комнаты до 4500", city="Кирьят-Бялик", rooms=3, max_price=4500))
        self.db.save_pending_search(123, parse_query("Без мебели"), "city")
        self.assertEqual(len(repair_search_requirements(self.db.db_path, since="2026-01-01")), 1)
        self.assertIsNotNone(self.db.get_pending_search(123))
        repair_search_requirements(self.db.db_path, since="2026-01-01", apply=True)
        row = self.db.get_search_row(sid)
        self.assertEqual((row["city"], row["rooms"], row["max_price"]), ("Кирьят-Бялик", 3, 4500))
        self.assertIn(UNFURNISHED, json.loads(row["important_preferences"]))
        self.assertIsNone(self.db.get_pending_search(123))
        self.assertEqual(repair_search_requirements(self.db.db_path, since="2026-01-01", apply=True), [])

    def test_demand_adds_verified_city_spelling_but_not_expired_or_paused_searches(self):
        self.db.create_search(123, parse_query("Кирьят Моцкин 3 комнаты до 3800"))
        self.assertEqual(komo_cities_for_demand(self.db, ["חיפה"]), ["חיפה", "קריית מוצקין"])
        self.assertEqual(komo_cities_for_demand(self.db, ["חיפה"], max_locations=1), ["חיפה"])
        self.db.set_notifications_enabled(123, False)
        self.assertEqual(komo_cities_for_demand(self.db, ["חיפה"]), ["חיפה"])

    def test_city_change_drops_previous_street(self):
        merged = merge_queries(parse_query("Тель Авив до 9000 только улица Ниссим Алони"), parse_query("Иерусалим до 8000"))
        self.assertFalse(any(p.startswith(STREET_PREFIX) for p in merged.important_preferences))

    def test_budget_scans_follow_current_eligible_demand_and_merge_city_budgets(self):
        self.db.create_search(123, parse_query("Ашдод 2700"))
        self.db.upsert_user(124, 124, None, "Test")
        self.db.create_search(124, parse_query("Ашдод 3000"))
        self.assertEqual(komo_budget_scans_for_demand(self.db), [("אשדוד", 2700)])
        self.db.set_notifications_enabled(123, False)
        self.assertEqual(komo_budget_scans_for_demand(self.db), [("אשדוד", 3000)])
        self.assertEqual(komo_budget_scans_for_demand(self.db, max_locations=0), [])
        self.db.deactivate_user_searches(124)
        self.db.create_search(124, parse_query("Ашдод 7000"))
        self.assertEqual(komo_budget_scans_for_demand(self.db), [])

    def test_background_batch_cannot_send_using_old_filters(self):
        sid = self.db.create_search(123, parse_query("Тель Авив 3 комнаты до 9000"))
        stale = self.db.get_search_row(sid)
        candidate = listing(street="Dizengof")
        lid, _ = self.db.save_listing(candidate)
        with self.db._connect() as conn:
            conn.execute("UPDATE searches SET important_preferences=? WHERE id=?", (json.dumps([STREET_PREFIX + "ниссим алони"]), sid))
        with patch("olly.poller._send_listing", new=AsyncMock()) as send:
            result = asyncio.run(_send_listing_once(self.db, None, 123, candidate, lid, search=stale))
        self.assertEqual(result, (False, None))
        send.assert_not_called()
