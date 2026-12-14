from __future__ import annotations

from sqlite3 import Row
from typing import Iterable, Mapping, Sequence

from .search_flow import deserialize_list


FOCUSED_NEIGHBORHOOD_LOCATIONS = {
    "yad_eliyahu": [
        "Yad Eliyahu Tel Aviv",
        "Shapira Tel Aviv",
        "HaTikva Tel Aviv",
        "Ramat HaTayasim Tel Aviv",
        "Kfar Shalem Tel Aviv",
        "Bitzaron Tel Aviv",
        "Nahalat Yitzhak Tel Aviv",
    ],
    "shapira": [
        "Shapira Tel Aviv",
        "Yad Eliyahu Tel Aviv",
        "HaTikva Tel Aviv",
        "Florentin Tel Aviv",
        "Kiryat Shalom Tel Aviv",
    ],
    "hatikva": [
        "HaTikva Tel Aviv",
        "Yad Eliyahu Tel Aviv",
        "Shapira Tel Aviv",
        "Kfar Shalem Tel Aviv",
        "Ramat HaTayasim Tel Aviv",
    ],
    "ramat_hatayasim": [
        "Ramat HaTayasim Tel Aviv",
        "Yad Eliyahu Tel Aviv",
        "HaTikva Tel Aviv",
        "Kfar Shalem Tel Aviv",
        "Neve Chen Tel Aviv",
    ],
}

FOCUSED_DISTRICT_LOCATIONS = {
    "east_south_tel_aviv": [
        "Yad Eliyahu Tel Aviv",
        "Shapira Tel Aviv",
        "HaTikva Tel Aviv",
        "Ramat HaTayasim Tel Aviv",
        "Kfar Shalem Tel Aviv",
    ],
}

COMPLEX_PREFERENCE_MARKERS = (
    "дом",
    "не квартира",
    "с питомцами",
    "можно с питомцами",
    "без агента",
    "мамад",
    "мамак",
    "миклат",
    "въезд:",
)

YAD2_CITY_ALIASES = {
    "Тель-Авив": "Tel Aviv",
    "Тель Авив": "Tel Aviv",
    "Реховот": "Rehovot",
    "Холон": "Holon",
    "Ришон-ле-Цион": "Rishon LeZion",
    "Рамат-Ган": "Ramat Gan",
    "Гиватаим": "Givatayim",
    "Бат-Ям": "Bat Yam",
    "Петах-Тиква": "Petah Tikva",
    "Герцлия": "Herzliya",
    "Кфар-Саба": "Kfar Saba",
    "Раанана": "Ra'anana",
    "Иерусалим": "Jerusalem",
    "Хайфа": "Haifa",
}

YAD2_NEIGHBORHOOD_ALIASES = {
    "Яд-Элиягу": "Yad Eliyahu",
    "Шапира": "Shapira",
    "Ха-Тиква": "HaTikva",
    "Рамат-ха-Таясим": "Ramat HaTayasim",
    "Кфар-Шалем": "Kfar Shalem",
    "Бицарон": "Bitzaron",
    "Нахалат-Ицхак": "Nahalat Yitzhak",
}


def build_focused_yad2_locations(
    searches: Iterable[Row | Mapping[str, object]],
    *,
    max_locations_per_search: int = 8,
) -> list[str]:
    locations: list[str] = []
    for search in searches:
        if not is_focused_scan_candidate(search):
            continue
        for location in _locations_for_search(search)[:max_locations_per_search]:
            if location not in locations:
                locations.append(location)
    return locations


def is_focused_scan_candidate(search: Row | Mapping[str, object]) -> bool:
    if _value(search, "housing_type", "apartment") != "apartment":
        return True
    if _value(search, "no_broker"):
        return True
    preferences = " ".join(_list_value(search, "important_preferences")).lower()
    if any(marker in preferences for marker in COMPLEX_PREFERENCE_MARKERS):
        return True
    return bool(
        _value(search, "location_neighborhood_id")
        or _value(search, "location_district_id")
        or _list_value(search, "neighborhood_options")
        or _list_value(search, "district_options")
    )


def _locations_for_search(search: Row | Mapping[str, object]) -> list[str]:
    locations: list[str] = []
    neighborhood_id = _string_value(search, "location_neighborhood_id")
    district_id = _string_value(search, "location_district_id")

    if neighborhood_id in FOCUSED_NEIGHBORHOOD_LOCATIONS:
        locations.extend(FOCUSED_NEIGHBORHOOD_LOCATIONS[neighborhood_id])
    if district_id in FOCUSED_DISTRICT_LOCATIONS:
        locations.extend(FOCUSED_DISTRICT_LOCATIONS[district_id])

    for neighborhood in _list_value(search, "neighborhood_options"):
        locations.append(_with_city_suffix(neighborhood, search))
    neighborhood = _string_value(search, "neighborhood")
    if neighborhood:
        locations.append(_with_city_suffix(neighborhood, search))

    city_options = _list_value(search, "city_options")
    if city_options:
        locations.extend(city_options)
    city = _string_value(search, "city")
    if city:
        locations.append(city)

    return _unique_non_empty(locations)


def _with_city_suffix(value: str, search: Row | Mapping[str, object]) -> str:
    if " " in value and any(part.lower() in value.lower() for part in ("tel aviv", "тель", "תל אביב")):
        return _yad2_location_name(value)
    city = _string_value(search, "city")
    if city and city != value:
        return f"{_yad2_location_name(value)} {_yad2_location_name(city)}"
    return _yad2_location_name(value)


def _list_value(search: Row | Mapping[str, object], key: str) -> list[str]:
    value = _value(search, key)
    if isinstance(value, str):
        return deserialize_list(value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return [str(item) for item in value if str(item).strip()]
    return []


def _string_value(search: Row | Mapping[str, object], key: str) -> str | None:
    value = _value(search, key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _value(search: Row | Mapping[str, object], key: str, default: object = None) -> object:
    if isinstance(search, Mapping):
        return search.get(key, default)
    if key not in search.keys():
        return default
    return search[key]


def _unique_non_empty(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        cleaned = _yad2_location_name(value.strip())
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _yad2_location_name(value: str) -> str:
    return YAD2_NEIGHBORHOOD_ALIASES.get(value, YAD2_CITY_ALIASES.get(value, value))
