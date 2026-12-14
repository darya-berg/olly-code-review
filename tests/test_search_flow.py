import unittest

from olly.models import ParsedQuery
from olly.search_flow import build_search_started_text, merge_queries


class SearchFlowMergeTests(unittest.TestCase):
    def test_started_text_labels_multi_city_options_as_equal_locations(self) -> None:
        text = build_search_started_text(
            ParsedQuery(
                raw_query="- Рамат Ган, Ришон, Бат-Ям, Гиватаим или Тель-Авив\n- 2-3.5 комнаты\n- до 6000",
                city="Рамат-Ган",
                city_options=["Рамат-Ган", "Гиватаим", "Ришон-ле-Цион", "Тель-Авив", "Бат-Ям"],
                max_price=6000,
                rooms_min=2,
                rooms_max=3.5,
            )
        )

        self.assertIn("📍 Ищу в: Рамат-Ган, Гиватаим, Ришон-ле-Цион, Тель-Авив или Бат-Ям", text)

    def test_merge_queries_drops_stale_child_location_when_city_changes(self) -> None:
        base = ParsedQuery(
            raw_query="4 комнаты Айн керем EIN Kerem",
            city="Тель-Авив",
            city_options=["Тель-Авив"],
            district="Центр Тель-Авива",
            district_options=["Центр Тель-Авива"],
            neighborhood="Керем-ха-Тейманим",
            neighborhood_options=["Керем-ха-Тейманим"],
            location_city_id="tel_aviv_yafo",
            location_district_id="central_tel_aviv",
            location_neighborhood_id="kerem_hateimanim",
            rooms=4,
        )
        update = ParsedQuery(
            raw_query="Иерусалим 4 комнаты До 7500 шек",
            city="Иерусалим",
            city_options=["Иерусалим"],
            location_city_id="jerusalem",
            max_price=7500,
            rooms=4,
        )

        merged = merge_queries(base, update)

        self.assertEqual(merged.city, "Иерусалим")
        self.assertEqual(merged.city_options, ["Иерусалим"])
        self.assertEqual(merged.location_city_id, "jerusalem")
        self.assertIsNone(merged.district)
        self.assertEqual(merged.district_options, [])
        self.assertIsNone(merged.neighborhood)
        self.assertEqual(merged.neighborhood_options, [])
        self.assertIsNone(merged.location_district_id)
        self.assertIsNone(merged.location_neighborhood_id)
        self.assertEqual(merged.max_price, 7500)
        self.assertEqual(merged.rooms, 4)

    def test_merge_queries_keeps_new_child_location_when_city_changes(self) -> None:
        base = ParsedQuery(
            raw_query="4 комнаты Керем",
            city="Тель-Авив",
            city_options=["Тель-Авив"],
            district="Центр Тель-Авива",
            district_options=["Центр Тель-Авива"],
            neighborhood="Керем-ха-Тейманим",
            neighborhood_options=["Керем-ха-Тейманим"],
            location_city_id="tel_aviv_yafo",
            location_district_id="central_tel_aviv",
            location_neighborhood_id="kerem_hateimanim",
            rooms=4,
        )
        update = ParsedQuery(
            raw_query="Айн керем Иерусалим до 7500",
            city="Иерусалим",
            city_options=["Иерусалим"],
            district="Западный Иерусалим",
            district_options=["Западный Иерусалим"],
            neighborhood="Айн-Керем",
            neighborhood_options=["Айн-Керем"],
            location_city_id="jerusalem",
            location_district_id="west_jerusalem",
            location_neighborhood_id="ein_kerem",
            max_price=7500,
        )

        merged = merge_queries(base, update)

        self.assertEqual(merged.city, "Иерусалим")
        self.assertEqual(merged.district, "Западный Иерусалим")
        self.assertEqual(merged.neighborhood, "Айн-Керем")
        self.assertEqual(merged.location_city_id, "jerusalem")
        self.assertEqual(merged.location_district_id, "west_jerusalem")
        self.assertEqual(merged.location_neighborhood_id, "ein_kerem")

    def test_merge_queries_promotes_short_term_lease_type(self) -> None:
        base = ParsedQuery(raw_query="Хайфа 3 комнаты до 5000")
        update = ParsedQuery(raw_query="только саблет", lease_type="short_term")

        merged = merge_queries(base, update)

        self.assertEqual(merged.lease_type, "short_term")

    def test_merge_queries_drops_impossible_room_update(self) -> None:
        base = ParsedQuery(
            raw_query="2-3 комнаты Рамат-Ган Гиватаим от 5500 до 6500",
            city="Рамат-Ган",
            city_options=["Рамат-Ган", "Гиватаим"],
            min_price=5500,
            max_price=6500,
            rooms_min=2,
            rooms_max=3,
            mamad=True,
        )
        update = ParsedQuery(
            raw_query="2-3 комнаты Рамат-Ган, Гиватаим Можно с животными от 5500 до 6500",
            city="Рамат-Ган",
            city_options=["Рамат-Ган", "Гиватаим"],
            min_price=5500,
            max_price=6500,
            rooms_min=5500,
            pets_allowed=True,
        )

        merged = merge_queries(base, update)

        self.assertIsNone(merged.rooms)
        self.assertEqual(merged.rooms_min, 2)
        self.assertEqual(merged.rooms_max, 3)
        self.assertEqual(merged.max_price, 6500)
        self.assertTrue(merged.pets_allowed)


if __name__ == "__main__":
    unittest.main()
