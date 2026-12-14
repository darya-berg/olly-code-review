import unittest

from olly.parsing import extract_bedrooms, parse_query


class ParsingTests(unittest.TestCase):
    def test_explicit_room_count_wins_over_studio_property_option(self) -> None:
        parsed = parse_query(
            "Тель-Авив, Рамат-Ган или Бат-Ям "
            "отдельная квартира/студия/дом 5 комнат до 6500 от 90 м²"
        )

        self.assertEqual(parsed.city_options, ["Тель-Авив", "Рамат-Ган", "Бат-Ям"])
        self.assertEqual(parsed.rooms, 5)
        self.assertEqual(parsed.max_price, 6500)
        self.assertEqual(parsed.area_min_sqm, 90)

    def test_apartment_or_studio_does_not_force_one_room_filter(self) -> None:
        parsed = parse_query("Рамат Ган Гиватайм Герцлия квартира или студия, не комната! До 4000")

        self.assertEqual(parsed.city_options, ["Рамат-Ган", "Гиватаим", "Герцлия"])
        self.assertEqual(parsed.max_price, 4000)
        self.assertIsNone(parsed.rooms)
        self.assertEqual(parsed.rooms_options, [])
        self.assertIsNone(parsed.rooms_min)
        self.assertIsNone(parsed.rooms_max)

    def test_negated_one_room_text_does_not_set_room_filter(self) -> None:
        for raw_query in (
            "Не надо искать 1комната!",
            "Нет 1 комната",
            "1 комната это неправильный параметр",
        ):
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)

                self.assertIsNone(parsed.rooms)
                self.assertEqual(parsed.rooms_options, [])
                self.assertIsNone(parsed.rooms_min)
                self.assertIsNone(parsed.rooms_max)

    def test_ein_kerem_short_query_maps_to_jerusalem(self) -> None:
        parsed = parse_query("3 комнаты Айн керем")

        self.assertEqual(parsed.city, "Иерусалим")
        self.assertEqual(parsed.district, "Западный Иерусалим")
        self.assertEqual(parsed.neighborhood, "Айн-Керем")
        self.assertEqual(parsed.location_city_id, "jerusalem")
        self.assertEqual(parsed.location_district_id, "west_jerusalem")
        self.assertEqual(parsed.location_neighborhood_id, "ein_kerem")
        self.assertEqual(parsed.rooms, 3)

    def test_mamad_with_and_without_makes_mamad_optional(self) -> None:
        parsed = parse_query("бат ям 2 спальни до 6000 с мамадом и без")

        self.assertEqual(parsed.city, "Бат-Ям")
        self.assertEqual(parsed.rooms, 3)
        self.assertEqual(parsed.max_price, 6000)
        self.assertFalse(parsed.mamad)
        self.assertFalse(parsed.no_broker)
        self.assertNotIn("мамад", parsed.important_preferences)
        self.assertNotIn("без агента", parsed.important_preferences)
        self.assertEqual(parsed.free_text_preferences, "мамад необязателен")

    def test_explicit_lower_price_is_kept_as_preference(self) -> None:
        parsed = parse_query("тель авив 3 комнаты до 8500 не показывай дешевле 8000")

        self.assertEqual(parsed.min_price, 8000)
        self.assertEqual(parsed.max_price, 8500)
        self.assertNotIn("не дешевле 8000", parsed.important_preferences)

    def test_explicit_lower_price_supports_short_thousands(self) -> None:
        parsed = parse_query("тель авив 3 комнаты до 8500 не ниже 8к")

        self.assertEqual(parsed.min_price, 8000)
        self.assertEqual(parsed.max_price, 8500)
        self.assertNotIn("не дешевле 8000", parsed.important_preferences)

    def test_not_more_expensive_sets_max_price(self) -> None:
        parsed = parse_query("тель авив 3 комнаты не дороже 8500")

        self.assertEqual(parsed.max_price, 8500)

    def test_short_term_rental_variants_are_sublet_preference(self) -> None:
        cases = (
            "ТОЛЬКО САБЛЕТ",
            "НЕ ДОЛГОСРОЧНАЯ АРЕНДА, А САБЛЕТ",
            "Краткосрок до 5000",
            "Крайот, Хайфа, Акко или Бат-Ям\nсабле\nдо 9000",
            "ищу краткосрочную аренду",
            "квартира на 2-6 месяцев",
            "apartment for several months",
            "סבלט בתל אביב",
        )

        for raw_query in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)
                self.assertEqual(parsed.lease_type, "short_term")
                self.assertNotIn("саблет", parsed.important_preferences)

    def test_price_range_estimate_uses_upper_bound_as_budget(self) -> None:
        cases = [
            (
                (
                    "2 комнаты, зал и отдельная спальня, новый ремонт, Нетания, "
                    "цена 4000-4500, не первый этаж (в идеале балкон, но необязательно)"
                ),
                4000,
            ),
            ("Нетания 2 комнаты бюджет 4-4.5", None),
            ("Нетания 2 комнаты цена 4–4,5к", None),
            ("Нетания 2 комнаты до 4/4.5", None),
            ("Нетания 2 комнаты в районе 4-4.5", None),
            ("Нетания 2 комнаты от 4000 до 4500", 4000),
        ]

        for raw_query, expected_min_price in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(raw_query)

                self.assertEqual(parsed.city, "Нетания")
                self.assertEqual(parsed.rooms, 2)
                self.assertEqual(parsed.min_price, expected_min_price)
                self.assertEqual(parsed.max_price, 4500)

    def test_budget_range_after_room_range_is_not_parsed_as_rooms(self) -> None:
        parsed = parse_query(
            "2-3 комнаты\n"
            "Рамат-Ган, Гиватаим\n"
            "от 5500 до 6500\n"
            "Убежище в здании"
        )

        self.assertCountEqual(parsed.city_options, ["Рамат-Ган", "Гиватаим"])
        self.assertEqual(parsed.rooms_min, 2)
        self.assertEqual(parsed.rooms_max, 3)
        self.assertEqual(parsed.min_price, 5500)
        self.assertEqual(parsed.max_price, 6500)
        self.assertTrue(parsed.mamad)

    def test_bare_large_range_is_price_not_rooms(self) -> None:
        parsed = parse_query("Рамат-Ган от 5000 до 6500")

        self.assertIsNone(parsed.rooms)
        self.assertIsNone(parsed.rooms_min)
        self.assertIsNone(parsed.rooms_max)
        self.assertEqual(parsed.min_price, 5000)
        self.assertEqual(parsed.max_price, 6500)

    def test_room_ranges_require_room_or_bedroom_signal(self) -> None:
        cases = [
            ("от 2 до 3 комнат", 2, 3),
            ("from 2 to 3 rooms", 2, 3),
            ("2-3 комнаты", 2, 3),
            ("2.5-4 комнаты", 2.5, 4),
        ]

        for raw_query, expected_min, expected_max in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(f"Рамат-Ган {raw_query} до 6500")

                self.assertEqual(parsed.rooms_min, expected_min)
                self.assertEqual(parsed.rooms_max, expected_max)
                self.assertEqual(parsed.max_price, 6500)

    def test_bedroom_ranges_convert_to_total_rooms(self) -> None:
        cases = [
            ("от 2 до 3 спален", 3, 4),
            ("2-3 bedrooms", 3, 4),
            ("from 2 to 3 bedrooms", 3, 4),
        ]

        for raw_query, expected_min, expected_max in cases:
            with self.subTest(raw_query=raw_query):
                parsed = parse_query(f"Рамат-Ган {raw_query} до 8000")

                self.assertEqual(parsed.rooms_min, expected_min)
                self.assertEqual(parsed.rooms_max, expected_max)
                self.assertEqual(parsed.max_price, 8000)

    def test_impossible_room_values_are_dropped(self) -> None:
        parsed = parse_query("Рамат-Ган от 5500 комнат до 6500")

        self.assertIsNone(parsed.rooms)
        self.assertIsNone(parsed.rooms_min)
        self.assertIsNone(parsed.rooms_max)
        self.assertEqual(parsed.max_price, 6500)

    def test_usd_daily_budget_is_converted_to_monthly_shekel_equivalent(self) -> None:
        parsed = parse_query("Саблет на 17-24 июня в Тель-Авиве Яффо до 100$ в сутки")

        self.assertEqual(parsed.lease_type, "short_term")
        self.assertEqual(parsed.max_price, 9000)
        self.assertEqual(parsed.free_text_preferences, "до ~300 ₪/сутки")

    def test_central_district_region_expands_to_city_options(self) -> None:
        parsed = parse_query("В центральном округе страны")

        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Ришон-ле-Цион", parsed.city_options)
        self.assertIn("Герцлия", parsed.city_options)
        self.assertGreater(len(parsed.city_options), 5)

    def test_all_cities_expands_to_supported_central_options(self) -> None:
        parsed = parse_query("Добавь все города")

        self.assertIn("Тель-Авив", parsed.city_options)
        self.assertIn("Бат-Ям", parsed.city_options)
        self.assertIn("Петах-Тиква", parsed.city_options)
        self.assertGreater(len(parsed.city_options), 5)

    def test_decimal_room_option_keeps_comma_decimal_separator(self) -> None:
        parsed = parse_query(
            "Квартира 3,5 или 4 комнаты. Бюджет до 6500 шекелей. "
            "Города: Тель Авив, Рамат-Ган, Герцлия."
        )

        self.assertIsNone(parsed.rooms)
        self.assertEqual(parsed.rooms_options, [3.5, 4.0])
        self.assertEqual(parsed.max_price, 6500)

    def test_hebrew_master_rooms_are_counted_with_explicit_bedrooms(self) -> None:
        text = (
            "רחוב הנשיאים בשכונת בבלי, דופלקס 5.5 חדרים עם גג פרטי וחניה פרטית\n"
            "במפלס ראשון 2 חדרי שינה + חדר מאסטר+ ממד ללא חלון\n"
            "במפלס עליון חדר מאסטר עם יציאה לגג"
        )

        self.assertEqual(extract_bedrooms(text), 4)


if __name__ == "__main__":
    unittest.main()
