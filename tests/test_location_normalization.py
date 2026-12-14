from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from olly.db import Database
from olly.location_normalization import normalize_location_text
from olly.matcher import match_listing
from olly.models import Listing, ParsedQuery
from olly.normalization import CITY_ALIASES
from olly.parsing import parse_query
from olly.search_flow import build_search_started_text, format_housing_type


class LocationNormalizationTests(unittest.TestCase):
    def test_search_summary_shows_apartment_without_studio_when_rooms_are_specific(self) -> None:
        parsed = parse_query("Отдельная квартира, не деленка, 2 или 3 комнаты в Реховоте до 5500")

        self.assertEqual(format_housing_type(parsed), "квартира")
        summary = build_search_started_text(parsed)
        self.assertIn("🏠 квартира", summary)
        self.assertNotIn("квартира/студия", summary)

    def test_search_summary_keeps_studio_label_for_studio_search(self) -> None:
        parsed = parse_query("студия в Реховоте до 4000")

        self.assertEqual(format_housing_type(parsed), "квартира/студия")

    def test_search_summary_keeps_studio_label_when_rooms_unknown(self) -> None:
        parsed = parse_query("квартира в Реховоте до 5500")

        self.assertEqual(format_housing_type(parsed), "квартира/студия")

    def test_search_summary_localizes_city_exclusion_preference(self) -> None:
        parsed = ParsedQuery(
            raw_query="без Кфар Сабы",
            city_options=["Тель-Авив", "Рамат-Ган"],
            max_price=7000,
            rooms_options=[2, 3],
            important_preferences=["exclude Kfar Saba"],
            free_text_preferences="без Кфар Сабы",
        )

        summary = build_search_started_text(parsed)

        self.assertIn("➕ Дополнительно: без Кфар-Сабы", summary)
        self.assertNotIn("exclude Kfar Saba", summary)
        self.assertNotIn("без Кфар Сабы", summary)

    def test_query_understands_north_tel_aviv_district(self) -> None:
        parsed = parse_query("Тель-Авив, северный Тель-Авив, 3 комнаты до 7000")

        self.assertEqual(parsed.city, "Тель-Авив")
        self.assertEqual(parsed.location_city_id, "tel_aviv_yafo")
        self.assertEqual(parsed.district, "Северный Тель-Авив")
        self.assertEqual(parsed.location_district_id, "north_tel_aviv")
        self.assertIsNone(parsed.neighborhood)
        self.assertIsNone(parsed.location_neighborhood_id)

    def test_hadera_center_does_not_become_tel_aviv_district(self) -> None:
        parsed = parse_query("ищу в хадере с балконом3 комнаты в центре до 5000")

        self.assertEqual(parsed.city, "Хадера")
        self.assertEqual(parsed.location_city_id, "hadera")
        self.assertIsNone(parsed.district)
        self.assertIsNone(parsed.location_district_id)
        self.assertIsNone(parsed.neighborhood)
        self.assertIsNone(parsed.location_neighborhood_id)
        self.assertEqual(parsed.rooms, 3.0)
        self.assertEqual(parsed.max_price, 5000)
        self.assertTrue(parsed.balcony)
        self.assertIn("балкон", parsed.important_preferences)

    def test_beer_sheva_colloquial_russian_forms(self) -> None:
        parsed = parse_query("ищу в центр Беершевы до 4000 2 комнаты")

        self.assertEqual(parsed.city, "Беэр-Шева")
        self.assertEqual(parsed.location_city_id, "beer_sheva")
        self.assertIsNone(parsed.district)
        self.assertIsNone(parsed.location_district_id)
        self.assertEqual(parsed.max_price, 4000)
        self.assertEqual(parsed.rooms, 2.0)

    def test_netanya_nataniya_russian_variant_keeps_location_id(self) -> None:
        parsed = parse_query("в Натании 2 комнаты до 5000")

        self.assertEqual(parsed.city, "Нетания")
        self.assertEqual(parsed.location_city_id, "netanya")
        self.assertEqual(parsed.max_price, 5000)
        self.assertEqual(parsed.rooms, 2.0)

    def test_public_beta_city_genitive_center_phrases_keep_city_id(self) -> None:
        cases = {
            "центр Тель-Авива": "tel_aviv_yafo",
            "центр Бат-Яма": "bat_yam",
            "центр Рамат-Гана": "ramat_gan",
            "центр Гиватаима": "givatayim",
            "центр Петах-Тиквы": "petah_tikva",
            "центр Ришона": "rishon_lezion",
            "центр Холона": "holon",
            "центр Нетании": "netanya",
            "центр Хайфы": "haifa",
            "центр Крайот": "krayot",
            "центр Иерусалима": "jerusalem",
            "центр Ашдода": "ashdod",
            "центр Беэр-Шевы": "beer_sheva",
            "центр Герцлии": "herzliya",
            "центр Раананы": "raanana",
            "центр Кфар-Сабы": "kfar_saba",
            "центр Реховота": "rehovot",
            "центр Ашкелона": "ashkelon",
            "центр Хадеры": "hadera",
            "центр Нагарии": "nahariya",
        }

        for phrase, city_id in cases.items():
            with self.subTest(phrase=phrase):
                parsed = parse_query(f"ищу в {phrase} до 4000 2 комнаты")
                self.assertEqual(parsed.location_city_id, city_id)
                self.assertEqual(parsed.max_price, 4000)
                self.assertEqual(parsed.rooms, 2.0)

    def test_tel_aviv_center_aliases_keep_district_id(self) -> None:
        cases = [
            "центр Тель-Авива до 4500",
            "центр тель авив до 4500",
            "центр ТА до 4500",
            "Тель-Авив центр до 4500",
            "Тель Авив центр до 4500",
            "Тель-Авив: центральные районы до 4500",
            "Тель Авив центральные районы до 4500",
            "центральные районы Тель-Авива до 4500",
            "центральные районы Тель Авива до 4500",
        ]

        for text in cases:
            with self.subTest(text=text):
                parsed = parse_query(text)
                self.assertEqual(parsed.city, "Тель-Авив")
                self.assertEqual(parsed.location_city_id, "tel_aviv_yafo")
                self.assertEqual(parsed.district, "Центр Тель-Авива")
                self.assertEqual(parsed.location_district_id, "central_tel_aviv")
                self.assertEqual(parsed.max_price, 4500)

    def test_fuzzy_city_typos_keep_location_id(self) -> None:
        cases = {
            "Тель Ави": "tel_aviv_yafo",
            "Рамат Га": "ramat_gan",
            "Гиватаи": "givatayim",
            "Петах Тикв": "petah_tikva",
            "Ришон ле Цио": "rishon_lezion",
            "Холо": "holon",
            "Нетани": "netanya",
            "Хайф": "haifa",
            "Иерусали": "jerusalem",
            "Ашдо": "ashdod",
            "Беер Шев": "beer_sheva",
            "Герцли": "herzliya",
            "Раанан": "raanana",
            "Кфар Саб": "kfar_saba",
            "Рехово": "rehovot",
            "Ашкело": "ashkelon",
            "Хадер": "hadera",
            "Нагари": "nahariya",
        }

        for typo, city_id in cases.items():
            with self.subTest(typo=typo):
                parsed = parse_query(f"ищу в {typo} до 5000 2 комнаты")
                self.assertEqual(parsed.location_city_id, city_id)
                self.assertEqual(parsed.max_price, 5000)
                self.assertEqual(parsed.rooms, 2.0)

    def test_long_city_fuzzy_typos_allow_two_edits(self) -> None:
        cases = {
            "Иеруслим": "jerusalem",
            "Петх Тикв": "petah_tikva",
            "Ришн ле Цио": "rishon_lezion",
            "Бершев": "beer_sheva",
            "Герцля": "herzliya",
            "Ашклон": "ashkelon",
            "Рехвот": "rehovot",
            "Нагрия": "nahariya",
        }

        for typo, city_id in cases.items():
            with self.subTest(typo=typo):
                parsed = parse_query(f"ищу в {typo} до 5000 2 комнаты")
                self.assertEqual(parsed.location_city_id, city_id)
                self.assertEqual(parsed.max_price, 5000)
                self.assertEqual(parsed.rooms, 2.0)

    def test_price_range_with_shekels_is_not_parsed_as_rooms(self) -> None:
        parsed = parse_query("тель-авив не меньше 70 метров от 10 до12.000 шекелей")

        self.assertEqual(parsed.city, "Тель-Авив")
        self.assertEqual(parsed.max_price, 12000)
        self.assertIsNone(parsed.rooms)
        self.assertIsNone(parsed.rooms_min)
        self.assertIsNone(parsed.rooms_max)
        self.assertEqual(parsed.area_min_sqm, 70.0)

    def test_tel_aviv_surroundings_expands_to_gush_dan(self) -> None:
        parsed = parse_query("Тель-Авив и окрестности. От 4,5 комнат. Бюджет до 6500 шекелей")

        self.assertEqual(parsed.city, "Тель-Авив")
        self.assertIn("Рамат-Ган", parsed.city_options)
        self.assertIn("Гиватаим", parsed.city_options)
        self.assertIn("Бат-Ям", parsed.city_options)
        self.assertNotIn("Петах-Тиква", parsed.city_options)
        self.assertIsNone(parsed.location_city_id)
        self.assertEqual(parsed.rooms_min, 4.5)
        self.assertEqual(parsed.rooms_options, [])

    def test_city_exclusion_is_removed_from_regional_search(self) -> None:
        parsed = parse_query("Гуш Дан, 2 или 3 комнаты, до 7000, без Кфар Сабы")

        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Рамат-Ган", parsed.city_options)
        self.assertNotIn("Петах-Тиква", parsed.city_options)
        self.assertNotIn("Кфар-Саба", parsed.city_options)
        self.assertEqual(parsed.rooms_options, [2.0, 3.0])
        self.assertEqual(parsed.max_price, 7000)

    def test_multi_city_search_matches_non_primary_canonical_city(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("Тель-Авив и окрестности от 4,5 комнат до 9000"),
            )
            search = db.get_search_row(search_id)
            listing = Listing(
                source="Test",
                external_id="ramat-gan-45",
                url="https://example.com/rg",
                photo_url=None,
                title="Ramat Gan apartment",
                location="Ramat Gan",
                city="Рамат-Ган",
                district=None,
                price=8500,
                rooms=5,
                is_broker=False,
                summary="5 rooms",
                raw_text="5 rooms",
                location_city_id="ramat_gan",
            )

            result = match_listing(search, listing)

        self.assertTrue(result.is_match)

    def test_center_country_expands_to_rehovot_netanya_corridor(self) -> None:
        parsed = parse_query("центр страны от Реховота до Нетании до 7500 от 4,5 комнаты")

        self.assertEqual(parsed.city_options[0], "Реховот")
        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Нетания", parsed.city_options)
        self.assertIsNone(parsed.location_city_id)
        self.assertEqual(parsed.rooms_min, 4.5)
        self.assertEqual(parsed.rooms_options, [])

    def test_room_minimum_phrases_are_not_exact_room_searches(self) -> None:
        cases = [
            "не менее 3 комнат в центре страны до 6000",
            "3 комнаты и больше от Реховота до Нетании до 6000",
            "минимум 3 комнаты Тель-Авив до 6000",
        ]

        for raw_query in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)
                self.assertIsNone(parsed.rooms)
                self.assertEqual(parsed.rooms_min, 3.0)
                self.assertEqual(parsed.rooms_options, [])

    def test_budget_comma_before_rooms_is_not_room_options_list(self) -> None:
        parsed = parse_query("До 6500, 5 комнат, дом, квартира с садом, Тель-Авив, Бат-Ям, Рамат-Ган")

        self.assertEqual(parsed.max_price, 6500)
        self.assertEqual(parsed.rooms, 5.0)
        self.assertEqual(parsed.rooms_options, [])

    def test_district_alias_does_not_narrow_multi_city_search(self) -> None:
        parsed = parse_query("4,5 комнаты\nТель-Авив, Яффо, Рамат-Ган, Бат-Ям\nдо 6000")

        self.assertEqual(parsed.city_options, ["Тель-Авив", "Рамат-Ган", "Бат-Ям"])
        self.assertIsNone(parsed.district)
        self.assertEqual(parsed.district_options, [])
        self.assertIsNone(parsed.location_district_id)
        self.assertEqual(parsed.rooms, 4.5)
        self.assertEqual(parsed.rooms_options, [])

    def test_house_or_garden_apartment_is_preference_not_hard_house_filter(self) -> None:
        parsed = parse_query("5 комнат, дом, квартира с садом, Тель-Авив, Бат-Ям, Рамат-Ган")

        self.assertEqual(parsed.housing_type, "apartment")
        self.assertIn("квартира с садом/двором", parsed.important_preferences)
        self.assertIn("дом или квартира", parsed.nice_to_have_preferences)

    def test_area_min_filter_matches_listing_area(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("Тель-Авив от 70 м2 до 12000"),
            )
            search = db.get_search_row(search_id)
            listing = Listing(
                source="Test",
                external_id="tel-aviv-70sqm",
                url="https://example.com/70",
                photo_url=None,
                title="Tel Aviv apartment",
                location="Tel Aviv",
                city="Тель-Авив",
                district=None,
                price=11000,
                rooms=3,
                is_broker=False,
                summary="3 rooms, 75 sqm",
                raw_text="3 rooms, 75 sqm",
                location_city_id="tel_aviv_yafo",
                area_sqm=75,
            )

            result = match_listing(search, listing)

        self.assertTrue(result.is_match)
        self.assertIn("area matched", result.reasons)

    def test_neighborhood_knows_parent_district(self) -> None:
        location = normalize_location_text("Ramat Aviv")

        self.assertEqual(location.city_id, "tel_aviv_yafo")
        self.assertEqual(location.district_id, "north_tel_aviv")
        self.assertEqual(location.neighborhood_id, "ramat_aviv")
        self.assertEqual(location.neighborhood, "Рамат-Авив")

    def test_catalog_covers_more_israeli_cities(self) -> None:
        cases = [
            ("מרום נווה רמת גן", "ramat_gan", "north_ramat_gan", "marom_nave"),
            ("בורוכוב גבעתיים", "givatayim", "north_givatayim", "borochov"),
            ("רמת יוסף בת ים", "bat_yam", "north_bat_yam", "ramat_yosef"),
            ("מרכז הכרמל חיפה", "haifa", "haifa_carmel", "merkaz_hacarmel"),
            ("Address: Haifa, Upper Hadar, Bar Giora 25", "haifa", "haifa_hadar", "hadar_elyon"),
            ("Address: Ramat Gan, Hillel Neighborhood, HaRaa 90", "ramat_gan", "ramat_gan_center", "hillel_ramat_gan"),
            ("Address: Petakh Tikva, Neve Ganim, HaKhermon 6", "petah_tikva", "east_south_petah_tikva", "neve_ganim_petah_tikva"),
            ("Address: Herzliya, HaMarina, HaSunit 10", "herzliya", "west_herzliya", "herzliya_marina"),
            ("עיר ימים נתניה", "netanya", "south_netanya", "ir_yamim"),
            ("קטמון ירושלים", "jerusalem", "south_jerusalem", "katamon"),
            ("קרית שרת חולון", "holon", "east_holon", "kiryat_sharet_holon"),
            ("דירה בנווה אביבים", "tel_aviv_yafo", "north_tel_aviv", "neve_avivim"),
            ("באזורי חן, גימל החדשה", "tel_aviv_yafo", "north_tel_aviv", "azorei_chen"),
            ("כוכב הצפון תל אביב", "tel_aviv_yafo", "north_tel_aviv", "kochav_hatzafon"),
            ("Address: Bat Yam, Veterans Housing, Kiriti 24", "bat_yam", "north_bat_yam", "shikun_vatikim_bat_yam"),
            ("Address: Bat Yam, Amidar; Nitzana, Nahaisi Eliyahu 3", "bat_yam", "north_bat_yam", "amidar_bat_yam"),
            ("Комплекс Колони Бич, Бат Ям", "bat_yam", "south_bat_yam", "colony_beach"),
            ("Address: Haifa, Tel Amal, Yad LaBanim Road 120", "haifa", "haifa_west", "neve_shaanan_haifa"),
            ("ул. הנמל 42, Хайфа", "haifa", "haifa_lower_city", "lower_city_haifa"),
            ("Айн керем", "jerusalem", "west_jerusalem", "ein_kerem"),
            ("EIN Kerem", "jerusalem", "west_jerusalem", "ein_kerem"),
        ]

        for text, city_id, district_id, neighborhood_id in cases:
            with self.subTest(text=text):
                location = normalize_location_text(text)
                self.assertEqual(location.city_id, city_id)
                self.assertEqual(location.district_id, district_id)
                self.assertEqual(location.neighborhood_id, neighborhood_id)

    def test_city_hint_filters_hashtags_from_other_cities(self) -> None:
        location = normalize_location_text(
            "Долгосрочная аренда, Бат Ям #аренда #ришонлецион",
            city_hint="Бат-Ям",
        )

        self.assertEqual(location.city_id, "bat_yam")
        self.assertEqual(location.city, "Бат-Ям")

    def test_catalog_covers_competitor_facebook_comment_cities(self) -> None:
        cases = [
            ("אני קריות", "krayot", "Крайот"),
            ("אני קרית מוצקין", "kiryat_motzkin", "Кирьят-Моцкин"),
            ("אני קרית אתא", "kiryat_ata", "Кирьят-Ата"),
            ("אני + טירת כרמל", "tirat_carmel", "Тират-Кармель"),
            ("אני אזור חוף הכרמל", "hof_hacarmel", "Хоф-ха-Кармель"),
            ("אני+באר שבע", "beer_sheva", "Беэр-Шева"),
            ("אני ראשון", "rishon_lezion", "Ришон-ле-Цион"),
            ("אני בנהריה", "nahariya", "Нагария"),
            ("אני רעננה", "raanana", "Раанана"),
            ("אני פרדס חנה", "pardes_hanna", "Пардес-Хана"),
            ("I’m in Haifa", "haifa", "Хайфа"),
        ]

        for text, city_id, city in cases:
            with self.subTest(text=text):
                location = normalize_location_text(text)
                self.assertEqual(location.city_id, city_id)
                self.assertEqual(location.city, city)

    def test_catalog_covers_legacy_city_alias_displays(self) -> None:
        for city in sorted(set(CITY_ALIASES.values())):
            with self.subTest(city=city):
                self.assertEqual(normalize_location_text(city).city, city)

    def test_exact_city_display_beats_shorter_district_alias(self) -> None:
        location = normalize_location_text("Тират-Кармель")

        self.assertEqual(location.city_id, "tirat_carmel")
        self.assertEqual(location.city, "Тират-Кармель")
        self.assertIsNone(location.district_id)

    def test_tel_aviv_yafo_city_name_does_not_imply_yafo_district(self) -> None:
        cases = [
            ("Tel Aviv-Yafo, Kfar Shalem", "kfar_shalem"),
            ("Tel Aviv-Yafo, Neve Shanan", "neve_shaanan_tel_aviv"),
            ("תל אביב יפו, כפר שלם", "kfar_shalem"),
        ]

        for text, neighborhood_id in cases:
            with self.subTest(text=text):
                location = normalize_location_text(text, city_hint="Tel Aviv-Yafo")
                self.assertEqual(location.city_id, "tel_aviv_yafo")
                self.assertEqual(location.district_id, "east_south_tel_aviv")
                self.assertEqual(location.neighborhood_id, neighborhood_id)

    def test_explicit_yafo_still_matches_yafo_district(self) -> None:
        cases = [
            "Yafo, Tel Aviv-Yafo",
            "Jaffa, Tel Aviv-Yafo",
            "יפו, תל אביב יפו",
            "Яффо",
            "Яффа",
        ]

        for text in cases:
            with self.subTest(text=text):
                location = normalize_location_text(text, city_hint="Tel Aviv-Yafo")
                self.assertEqual(location.city_id, "tel_aviv_yafo")
                self.assertEqual(location.district_id, "yafo")

    def test_yafo_or_florentin_search_treats_district_and_neighborhood_as_alternatives(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("Тель-Авив: центральные районы, Яффо или Флорентин, строго не выше 4500 ₪"),
            )
            search = db.get_search_row(search_id)

            yafo_listing = Listing(
                source="Test",
                external_id="yafo",
                url="https://example.com/yafo",
                photo_url=None,
                title="Old Jaffa apartment",
                location="Old Jaffa, Tel Aviv-Yafo",
                city="Тель-Авив",
                district="Яффо",
                neighborhood="Северная Яффо",
                location_city_id="tel_aviv_yafo",
                location_district_id="yafo",
                location_neighborhood_id="north_yafo",
                price=4300,
                rooms=1,
                is_broker=False,
                summary="1 room in Old Jaffa",
                raw_text="1 room in Old Jaffa",
            )
            florentin_listing = Listing(
                source="Test",
                external_id="florentin",
                url="https://example.com/florentin",
                photo_url=None,
                title="Florentin apartment",
                location="Florentin, Tel Aviv-Yafo",
                city="Тель-Авив",
                district="Центр Тель-Авива",
                neighborhood="Флорентин",
                location_city_id="tel_aviv_yafo",
                location_district_id="central_tel_aviv",
                location_neighborhood_id="florentin",
                price=3900,
                rooms=1,
                is_broker=False,
                summary="1 room in Florentin",
                raw_text="1 room in Florentin",
            )
            kfar_shalem_listing = Listing(
                source="Test",
                external_id="kfar-shalem",
                url="https://example.com/kfar-shalem",
                photo_url=None,
                title="Kfar Shalem apartment",
                location="Kfar Shalem, Tel Aviv-Yafo",
                city="Тель-Авив",
                district="Юго-Восточный Тель-Авив",
                neighborhood="Кфар-Шалем",
                location_city_id="tel_aviv_yafo",
                location_district_id="east_south_tel_aviv",
                location_neighborhood_id="kfar_shalem",
                price=3900,
                rooms=1,
                is_broker=False,
                summary="1 room in Kfar Shalem",
                raw_text="1 room in Kfar Shalem",
            )

            yafo_result = match_listing(search, yafo_listing)
            florentin_result = match_listing(search, florentin_listing)
            kfar_shalem_result = match_listing(search, kfar_shalem_listing)

        self.assertTrue(yafo_result.is_match)
        self.assertTrue(florentin_result.is_match)
        self.assertFalse(kfar_shalem_result.is_match)
        self.assertEqual(kfar_shalem_result.reasons, ["district/neighborhood mismatch: Кфар-Шалем"])

    def test_single_florentin_search_does_not_expand_to_all_central_tel_aviv(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(1, parse_query("Флорентин до 4500"))
            search = db.get_search_row(search_id)
            listing = Listing(
                source="Test",
                external_id="lev-tel-aviv",
                url="https://example.com/lev",
                photo_url=None,
                title="Lev Tel Aviv apartment",
                location="Lev Tel Aviv, Tel Aviv-Yafo",
                city="Тель-Авив",
                district="Центр Тель-Авива",
                neighborhood="Лев-Тель-Авив",
                location_city_id="tel_aviv_yafo",
                location_district_id="central_tel_aviv",
                location_neighborhood_id="lev_tel_aviv",
                price=4300,
                rooms=1,
                is_broker=False,
                summary="1 room in Lev Tel Aviv",
                raw_text="1 room in Lev Tel Aviv",
            )

            result = match_listing(search, listing)

        self.assertFalse(result.is_match)
        self.assertEqual(result.reasons, ["location mismatch: Лев-Тель-Авив"])

    def test_yafo_search_rejects_kfar_shalem_listing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("Минимум 4 комнаты\nВ Тель-Авиве, желательно Яффо\nДо 6500"),
            )
            search = db.get_search_row(search_id)
            listing_location = normalize_location_text("Tel Aviv-Yafo, Kfar Shalem", city_hint="Tel Aviv-Yafo")
            listing = Listing(
                source="Realta",
                external_id="24268",
                url="https://example.com/24268",
                photo_url=None,
                title="4 rooms Apartment in Kfar Shalem, Tel Aviv-Yafo — 6,100 NIS/mo | Realta",
                location="Tel Aviv-Yafo, Kfar Shalem",
                city=listing_location.city,
                district=listing_location.district,
                neighborhood=listing_location.neighborhood,
                location_city_id=listing_location.city_id,
                location_district_id=listing_location.district_id,
                location_neighborhood_id=listing_location.neighborhood_id,
                price=6100,
                rooms=4,
                is_broker=False,
                summary="Realta listing",
                raw_text="4 rooms in Tel Aviv-Yafo, Kfar Shalem",
            )

            result = match_listing(search, listing)

        self.assertFalse(result.is_match)
        self.assertEqual(result.reasons, ["location mismatch: Кфар-Шалем"])

    def test_district_search_matches_listing_in_child_neighborhood(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("Тель-Авив, северный Тель-Авив, 3 комнаты до 7000"),
            )
            search = db.get_search_row(search_id)
            listing = Listing(
                source="Test",
                external_id="ramat-aviv-1",
                url="https://example.com/1",
                photo_url=None,
                title="Ramat Aviv apartment",
                location="Ramat Aviv, Tel Aviv",
                city="Тель-Авив",
                district="Северный Тель-Авив",
                neighborhood="Рамат-Авив",
                location_city_id="tel_aviv_yafo",
                location_district_id="north_tel_aviv",
                location_neighborhood_id="ramat_aviv",
                price=6500,
                rooms=3,
                is_broker=False,
                summary="3 rooms in Ramat Aviv",
                raw_text="3 rooms in Ramat Aviv",
            )

            result = match_listing(search, listing)

        self.assertTrue(result.is_match)
        self.assertIn("district matched", result.reasons)

    def test_district_search_matches_child_neighborhood_outside_tel_aviv(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db = Database(Path(temp_dir) / "olly.db")
            db.init()
            db.upsert_user(telegram_user_id=1, chat_id=1, username=None, first_name=None)
            search_id = db.create_search_filter(
                1,
                parse_query("северный Рамат-Ган до 7000"),
            )
            search = db.get_search_row(search_id)
            listing_location = normalize_location_text("Marom Nave Ramat Gan")
            listing = Listing(
                source="Test",
                external_id="marom-nave-1",
                url="https://example.com/2",
                photo_url=None,
                title="Marom Nave apartment",
                location="Marom Nave, Ramat Gan",
                city=listing_location.city,
                district=listing_location.district,
                neighborhood=listing_location.neighborhood,
                location_city_id=listing_location.city_id,
                location_district_id=listing_location.district_id,
                location_neighborhood_id=listing_location.neighborhood_id,
                price=6500,
                rooms=3,
                is_broker=False,
                summary="3 rooms in Marom Nave",
                raw_text="3 rooms in Marom Nave",
            )

            result = match_listing(search, listing)

        self.assertTrue(result.is_match)
        self.assertIn("district matched", result.reasons)

    def test_realta_english_neighborhood_aliases(self) -> None:
        cases = [
            ("Ramat Gan HaBursa", "ramat_gan", "ramat_gan_center", "bursa_ramat_gan"),
            ("Holon Raseko B", "holon", "central_holon", None),
            ("Ra'anana South Center", "raanana", "central_raanana", None),
            ("Haifa North Carmel", "haifa", "haifa_carmel", None),
            ("Rekhovot", "rehovot", None, None),
            ("Givat Savyon", "ganei_tikva", "central_ganei_tikva", None),
            ("Sea Park", "bat_yam", "central_bat_yam", "bat_yam_tayelet"),
            ("Harish", "harish", None, None),
        ]

        for text, city_id, district_id, neighborhood_id in cases:
            with self.subTest(text=text):
                location = normalize_location_text(text)
                self.assertEqual(location.city_id, city_id)
                self.assertEqual(location.district_id, district_id)
                self.assertEqual(location.neighborhood_id, neighborhood_id)


if __name__ == "__main__":
    unittest.main()
