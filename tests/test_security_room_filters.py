from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from olly.db import Database
from olly.matcher import match_listing, match_listing_for_delivery
from olly.models import Listing
from olly.parsing import parse_query
from olly.sources.yad2_json import _extract_features as extract_yad2_features


class SecurityRoomFilterTests(unittest.TestCase):
    def test_parse_query_distinguishes_security_room_types(self) -> None:
        self.assertIn("мамад", parse_query("Хайфа до 5000 3 комнаты мамад").important_preferences)
        self.assertIn("мамак", parse_query("Хайфа до 5000 3 комнаты мамак").important_preferences)
        self.assertIn("миклат", parse_query("Хайфа до 5000 3 комнаты миклат").important_preferences)
        self.assertIn("мамад", parse_query("Хайфа до 5000 3 комнаты бомбоубежище").important_preferences)
        self.assertIn("мамад", parse_query("Хайфа до 5000 3 комнаты защищенная комната").important_preferences)

    def test_hebrew_mamak_requires_standalone_token(self) -> None:
        text = "דירה מסודרת רחוקה מהרעש ממקומת במיקום טוב"

        self.assertNotIn("мамак", extract_yad2_features(text))
        self.assertNotIn("мамак", parse_query(text).important_preferences)

        self.assertIn("мамак", extract_yad2_features('יש ממ"ק בקומה'))
        self.assertIn("мамак", parse_query('יש ממ״ק בקומה').important_preferences)
        self.assertIn("мамак", extract_yad2_features("ממק צמוד לדירה"))
        self.assertIn("мамак", parse_query("ממק צמוד לדירה").important_preferences)
        self.assertIn("мамак", extract_yad2_features("MMC adjacent to the apartment"))
        self.assertIn("мамак", parse_query("MMC adjacent to the apartment").important_preferences)

        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Хайфа до 5000 3 комнаты мамак"))
            search = db.list_active_searches()[0]

            missing_result = match_listing(search, _listing(features=[], raw_text=text))
            self.assertTrue(missing_result.is_match)
            self.assertIn("мамак не указан", missing_result.reasons)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text='3 rooms in Haifa, יש ממ"ק בקומה')).is_match)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text="3 rooms in Haifa, ממק צמוד לדירה")).is_match)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text="3 rooms in Haifa, MMC adjacent to the apartment")).is_match)

    def test_hebrew_mamad_requires_standalone_token_or_quote(self) -> None:
        text = "דירה מסודרת עם תיאור ממדי ותקרה גבוהה"

        self.assertNotIn("мамад", extract_yad2_features(text))
        self.assertNotIn("мамад", parse_query(text).important_preferences)

        self.assertIn("мамад", extract_yad2_features('יש ממ"ד בדירה'))
        self.assertIn("мамад", parse_query('יש ממ״ד בדירה').important_preferences)
        self.assertIn("мамад", extract_yad2_features("יש ממ׳ד בדירה"))
        self.assertIn("мамад", parse_query("ממד בדירה").important_preferences)
        self.assertIn("мамад", extract_yad2_features("safe room in the apartment"))
        self.assertIn("мамад", parse_query("protected room in the apartment").important_preferences)

        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Хайфа до 5000 3 комнаты мамад"))
            search = db.list_active_searches()[0]

            missing_result = match_listing(search, _listing(features=[], raw_text=text))
            self.assertTrue(missing_result.is_match)
            self.assertIn("мамад не указан", missing_result.reasons)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text='3 rooms in Haifa, יש ממ"ד בדירה')).is_match)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text="3 rooms in Haifa, ממד בדירה")).is_match)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text="3 rooms in Haifa, protected room")).is_match)

    def test_yad2_hebrew_parking_text_is_extracted(self) -> None:
        cases = (
            "חניה בטאבו",
            "חנייה כפולה",
            "2 חניות צמודות מול המעלית",
        )

        for text in cases:
            with self.subTest(text=text):
                self.assertIn("парковка", extract_yad2_features(text))

    def test_parse_query_understands_full_russian_entry_date(self) -> None:
        self.assertEqual(parse_query("Мне надо с 1 августа 2026").entry_date, "2026-08-01")
        self.assertEqual(parse_query("С 1.8.2026 квартира в Реховоте").entry_date, "2026-08-01")
        self.assertIsNone(parse_query("С 1.8.2026 квартира в Реховоте").max_price)

    def test_parse_query_understands_mamad_user_variants(self) -> None:
        cases = (
            "Ришон 2 комнаты с мамадом до 5000",
            "Ришон 2 комнаты мамада до 5000",
            "Ришон 2 комнаты с мама дом до 5000",
        )

        for query in cases:
            with self.subTest(query=query):
                parsed = parse_query(query)
                self.assertTrue(parsed.mamad)
                self.assertIn("мамад", parsed.important_preferences)

    def test_parse_query_understands_no_agent_synonyms(self) -> None:
        cases = (
            "Хайфа 3 комнаты до 5000 без агента",
            "Хайфа 3 комнаты до 5000 без посредника",
            "Хайфа 3 комнаты до 5000 от собственника",
            "Haifa 3 rooms up to 5000 direct from owner",
            "Haifa 3 rooms up to 5000 private owner",
            "חיפה 3 חדרים עד 5000 פרטי",
        )

        for query in cases:
            with self.subTest(query=query):
                parsed = parse_query(query)
                self.assertTrue(parsed.no_broker)
                self.assertIn("без агента", parsed.important_preferences)

    def test_parse_query_distinguishes_room_search_from_one_room_apartment(self) -> None:
        room_query = parse_query("ищу комнату в Тель Авиве до 3000")
        apartment_query = parse_query("ищу 1 комнату или студию в Тель Авиве до 4000")

        self.assertEqual(room_query.housing_type, "room")
        self.assertEqual(apartment_query.housing_type, "apartment")

    def test_parse_query_understands_studio_variants(self) -> None:
        for raw_query in ("ищу студию в Хайфе до 4000", "ищу студя в Хайфе до 4000"):
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)

                self.assertEqual(parsed.housing_type, "apartment")
                self.assertEqual(parsed.rooms, 1)

    def test_parse_query_keeps_ramat_gan_and_givatayim_without_rahat(self) -> None:
        cases = (
            "подойдет рамат ган или гиватаим, если есть мамад можно чуть дороже",
            "рамат ган или гиватаим, без рахата, до 6500",
        )

        for raw_query in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)

                self.assertEqual(parsed.city_options[:2], ["Рамат-Ган", "Гиватаим"])
                self.assertNotIn("Рахат", parsed.city_options)

    def test_parse_query_understands_gush_dan_as_region(self) -> None:
        parsed = parse_query("Гуш Дан, 2 или 3 комнаты, до 7000")

        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Рамат-Ган", parsed.city_options)
        self.assertEqual(parsed.max_price, 7000)
        self.assertEqual(parsed.rooms_options, [2.0, 3.0])

    def test_parse_query_understands_shared_room_near_university(self) -> None:
        parsed = parse_query("ищу комнату у соседей до 3500 возле университета")

        self.assertEqual(parsed.housing_type, "room")
        self.assertEqual(parsed.max_price, 3500)
        self.assertIn("комната в общей квартире", parsed.important_preferences)
        self.assertEqual(parsed.free_text_preferences, "возле университета")

    def test_parse_query_understands_not_divided_apartment(self) -> None:
        cases = (
            "С 1 августа 2026. Отдельная квартира (не деленка), 2 или 3 комнаты в Реховоте до 5500",
            "Реховот 3 комнаты до 5500 без делёнок",
            "Rehovot 3 rooms up to 5500 not a divided apartment",
        )

        for raw_query in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)

                self.assertEqual(parsed.housing_type, "apartment")
                self.assertIn("не деленка", parsed.important_preferences)

    def test_mamad_and_mamak_searches_match_each_other_but_not_miklat(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Хайфа до 5000 3 комнаты мамак"))
            search = db.list_active_searches()[0]

            self.assertTrue(match_listing(search, _listing(features=["мамак"])).is_match)
            self.assertTrue(match_listing(search, _listing(features=["мамад"])).is_match)
            miklat_result = match_listing(search, _listing(features=["миклат"]))
            self.assertTrue(miklat_result.is_match)
            self.assertIn("мамак не указан", miklat_result.reasons)

            db.upsert_user(telegram_user_id=124, chat_id=457, username=None, first_name=None)
            db.create_search(124, parse_query("Хайфа до 5000 3 комнаты мамад"))
            mamad_search = db.list_active_searches()[1]

            self.assertTrue(match_listing(mamad_search, _listing(features=["мамак"])).is_match)
            miklat_result = match_listing(mamad_search, _listing(features=["миклат"]))
            self.assertTrue(miklat_result.is_match)
            self.assertIn("мамад не указан", miklat_result.reasons)

    def test_bomb_shelter_search_matches_mamad_or_mamak_but_not_miklat(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Хайфа до 5000 3 комнаты бомбоубежище"))
            search = db.list_active_searches()[0]

            self.assertTrue(match_listing(search, _listing(features=["мамад"])).is_match)
            self.assertTrue(match_listing(search, _listing(features=["мамак"])).is_match)
            miklat_result = match_listing(search, _listing(features=["миклат"]))
            self.assertTrue(miklat_result.is_match)
            self.assertIn("мамад не указан", miklat_result.reasons)

    def test_security_room_filter_can_match_old_listing_raw_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Хайфа до 5000 3 комнаты миклат"))
            search = db.list_active_searches()[0]

            listing = _listing(features=[], raw_text="3 rooms in Haifa, near מקלט")

            self.assertTrue(match_listing(search, listing).is_match)

    def test_realta_room_rental_is_rejected_for_apartment_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("3 комнаты в Тель-Авиве до 7000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text=(
                    "Realta listing 20686 Room, 3 rooms in Florentin, Tel Aviv-Yafo. "
                    "7,000 NIS/mo. Realta listing source=Yad2"
                ),
            )
            listing.source = "Realta"
            listing.title = "3 rooms Apartment in Florentin, Tel Aviv-Yafo — 7,000 NIS/mo | Realta"
            listing.summary = "Original source: Yad2 · Тип: комната · Улица: Benvenisti"
            listing.city = "Тель-Авив"
            listing.location_city_id = "tel_aviv_yafo"
            listing.location_district_id = "central_tel_aviv"
            listing.location_neighborhood_id = "florentin"

            result = match_listing(search, listing)

            self.assertFalse(result.is_match)
            self.assertIn("room rental rejected", result.reasons)

    def test_facebook_room_only_listing_is_rejected_for_apartment_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("1 комната или студия Тель Авив до 4000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text=(
                    "Group: Looking for an apartment/room or sublet in Tel Aviv (No Realtors)\n"
                    "₪2,490\n"
                    "4 beds · 1 bath · Room Only"
                ),
            )
            listing.source = "Facebook"
            listing.title = "Looking for an apartment/room or sublet in Tel Aviv (No Realtors): ₪2,490"
            listing.summary = "₪2,490 · 4 beds · 1 bath · Room Only"
            listing.city = "Тель-Авив"
            listing.location_city_id = "tel_aviv_yafo"
            listing.price = 2490
            listing.rooms = 4

            result = match_listing(search, listing)

            self.assertFalse(result.is_match)
            self.assertIn("room rental rejected", result.reasons)

    def test_shared_room_language_is_rejected_for_apartment_search(self) -> None:
        cases = [
            "חדר מרווח להשכרה בדירת 3 שותפים, נשארים שותף ושותפה",
            "Room available in a shared apartment near Florentin",
            "Looking for a roommate for a room in an apartment",
            "Сдается комната в общей квартире в Яффо",
        ]

        for raw_text in cases:
            with self.subTest(raw_text=raw_text):
                with tempfile.TemporaryDirectory() as temp_dir:
                    db = Database(Path(temp_dir) / "olly.db")
                    db.init()
                    db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
                    db.create_search(123, parse_query("3 комнаты в Тель-Авиве до 7000"))
                    search = db.list_active_searches()[0]
                    listing = _listing(features=[], raw_text=raw_text)
                    listing.source = "Facebook"
                    listing.title = raw_text
                    listing.summary = raw_text
                    listing.city = "Тель-Авив"
                    listing.location_city_id = "tel_aviv_yafo"
                    listing.price = 2900
                    listing.rooms = 3

                    result = match_listing(search, listing)

                self.assertFalse(result.is_match)
                self.assertIn("room rental rejected", result.reasons)

    def test_partner_friendly_apartment_is_not_rejected_as_room_rental(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("3 комнаты в Тель-Авиве до 7000"))
            search = db.list_active_searches()[0]
            listing = _listing(
                features=[],
                raw_text="דירת 3 חדרים בתל אביב. מתאים למשפחות, זוגות, שותפים או יחידים.",
            )
            listing.title = "3 rooms Apartment in Tel Aviv-Yafo"
            listing.summary = "מתאים למשפחות, זוגות, שותפים או יחידים"
            listing.city = "Тель-Авив"
            listing.location_city_id = "tel_aviv_yafo"
            listing.price = 6500
            listing.rooms = 3

            result = match_listing(search, listing)

        self.assertTrue(result.is_match)

    def test_suspiciously_cheap_central_marketplace_listing_is_rejected_for_apartment_search(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Гуш Дан, 2 или 3 комнаты, до 7000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text=(
                    "3 rooms in Giv'atayim, Sheinkin — 3,000 ₪/mo\n"
                    "3 rooms in Sheinkin, Giv'atayim. 3,000 NIS/mo. 90 sqm. Floor 4. המרי. Parking.\n"
                    "Original source: Facebook Marketplace · Тип: квартира · 90 м²"
                ),
            )
            listing.source = "Realta"
            listing.title = "3 rooms Apartment in Sheinkin, Giv'atayim — 3,000 NIS/mo | Realta"
            listing.summary = "Original source: Facebook Marketplace · Тип: квартира · Этаж 4"
            listing.city = "Гиватаим"
            listing.price = 3000
            listing.rooms = 3
            listing.area_sqm = 90

            result = match_listing(search, listing)

            self.assertFalse(result.is_match)
            self.assertIn("room rental rejected", result.reasons)

    def test_normal_priced_central_marketplace_listing_is_not_rejected_as_room_rental(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("Гуш Дан, 2 или 3 комнаты, до 7000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text="3 rooms in Giv'atayim. 6,200 NIS/mo. 90 sqm. Original source: Facebook Marketplace",
            )
            listing.source = "Realta"
            listing.title = "3 rooms Apartment in Giv'atayim — 6,200 NIS/mo | Realta"
            listing.summary = "Original source: Facebook Marketplace · Тип: квартира · 90 м²"
            listing.city = "Гиватаим"
            listing.price = 6200
            listing.rooms = 3
            listing.area_sqm = 90

            result = match_listing(search, listing)

            self.assertTrue(result.is_match)

    def test_room_search_accepts_facebook_room_only_listing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("ищу комнату в Тель Авиве до 3000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text=(
                    "Group: Looking for an apartment/room or sublet in Tel Aviv (No Realtors)\n"
                    "₪2,490\n"
                    "4 beds · 1 bath · Room Only"
                ),
            )
            listing.source = "Facebook"
            listing.title = "Looking for an apartment/room or sublet in Tel Aviv (No Realtors): ₪2,490"
            listing.summary = "₪2,490 · 4 beds · 1 bath · Room Only"
            listing.city = "Тель-Авив"
            listing.location_city_id = "tel_aviv_yafo"
            listing.price = 2490
            listing.rooms = 4

            result = match_listing(search, listing)

            self.assertTrue(result.is_match)

    def test_not_divided_apartment_search_rejects_divided_units(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("отдельная квартира не деленка в Хайфе до 5000"))
            search = db.list_active_searches()[0]

            self.assertFalse(match_listing(search, _listing(features=[], raw_text="3 rooms in Haifa, divided apartment")).is_match)
            self.assertFalse(match_listing(search, _listing(features=[], raw_text="יחידת דיור 3 חדרים בחיפה")).is_match)
            self.assertTrue(match_listing(search, _listing(features=[], raw_text="3 rooms apartment in Haifa")).is_match)

    def test_sublet_search_rejects_long_term_listing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("саблет на 2-6 месяцев Хайфа 3 комнаты до 5000"))
            search = db.list_active_searches()[0]

            self.assertEqual(search["lease_type"], "short_term")
            long_term = _listing(features=[], raw_text="3 rooms apartment in Haifa, long term rental")
            sublet = _listing(features=[], raw_text="Саблет на несколько месяцев, 3 комнаты в Хайфе")
            several_months = _listing(features=[], raw_text="3 rooms apartment in Haifa for several months")

            self.assertFalse(match_listing(search, long_term).is_match)
            self.assertEqual(
                match_listing_for_delivery(search, long_term).reasons,
                ["long-term listing rejected for short-term search"],
            )
            self.assertTrue(match_listing(search, sublet).is_match)
            self.assertTrue(match_listing_for_delivery(search, sublet).is_match)
            self.assertTrue(match_listing(search, several_months).is_match)
            self.assertTrue(match_listing_for_delivery(search, several_months).is_match)

    def test_sublet_search_ignores_generic_group_name(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=123, chat_id=456, username=None, first_name=None)
            db.create_search(123, parse_query("саблет Хайфа 3 комнаты до 5000"))
            search = db.list_active_searches()[0]

            listing = _listing(
                features=[],
                raw_text=(
                    "Group: Looking for an apartment/room or sublet in Tel Aviv (No Realtors)\n"
                    "Group URL: https://www.facebook.com/groups/example\n"
                    "3 rooms apartment in Haifa, long term rental"
                ),
            )
            listing.title = "Looking for an apartment/room or sublet in Tel Aviv (No Realtors): Condition"
            listing.summary = "3 rooms apartment in Haifa, long term rental"

            self.assertFalse(match_listing(search, listing).is_match)


def _listing(features: list[str], raw_text: str = "3 rooms in Haifa") -> Listing:
    return Listing(
        source="Test",
        external_id="test-1",
        url="https://example.com/listing",
        photo_url=None,
        title="Test listing",
        location="Хайфа",
        city="Хайфа",
        district=None,
        price=4500,
        rooms=3,
        is_broker=False,
        summary=raw_text,
        raw_text=raw_text,
        features=features,
    )


if __name__ == "__main__":
    unittest.main()
