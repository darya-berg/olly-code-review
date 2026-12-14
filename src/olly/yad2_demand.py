from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from sqlite3 import Row
from typing import Iterable, Mapping, Sequence

from olly.location_normalization import normalize_location_text
from olly.search_flow import deserialize_list
from olly.sources.yad2 import YAD2_START_URLS_BY_CITY


def _normalize_key(value: str) -> str:
    lowered = value.strip().lower().replace("־", " ").replace("-", " ").replace("–", " ").replace("—", " ")
    lowered = re.sub(r"[\"״'`’]", "", lowered)
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered


KRAYOT_YAD2_CITIES = [
    "Kiryat Yam",
    "Kiryat Motzkin",
    "Kiryat Bialik",
    "Kiryat Ata",
]

YAD2_CITY_BY_LOCATION_CITY_ID = {
    "tel_aviv_yafo": "Tel Aviv",
    "haifa": "Haifa",
    "bat_yam": "Bat Yam",
    "ramat_gan": "Ramat Gan",
    "givatayim": "Givatayim",
    "herzliya": "Herzliya",
    "holon": "Holon",
    "petah_tikva": "Petah Tikva",
    "netanya": "Netanya",
    "jerusalem": "Jerusalem",
    "rishon_lezion": "Rishon LeZion",
    "rehovot": "Rehovot",
    "ashdod": "Ashdod",
    "ashkelon": "Ashkelon",
    "beer_sheva": "Beer Sheva",
    "kfar_saba": "Kfar Saba",
    "raanana": "Ra'anana",
    "hadera": "Hadera",
    "eilat": "Eilat",
    "nahariya": "Nahariya",
    "tiberias": "Tiberias",
    "kiryat_yam": "Kiryat Yam",
    "kiryat_motzkin": "Kiryat Motzkin",
    "kiryat_bialik": "Kiryat Bialik",
    "kiryat_ata": "Kiryat Ata",
}

YAD2_CITY_BY_NORMALIZED_NAME = {
    _normalize_key(city_name): city_name for city_name in YAD2_START_URLS_BY_CITY
}


@dataclass(frozen=True)
class Yad2DemandScanPlan:
    planned_locations: list[str]
    demand_counts: dict[str, int]
    skipped_unsupported_locations: list[str]
    capped_locations: list[str]
    active_search_count: int
    eligible_search_count: int

    @property
    def locations(self) -> list[str]:
        return self.planned_locations

    def to_dict(self) -> dict[str, object]:
        return {
            "planned_locations": self.planned_locations,
            "demand_counts": self.demand_counts,
            "skipped_unsupported_locations": self.skipped_unsupported_locations,
            "capped_locations": self.capped_locations,
            "active_search_count": self.active_search_count,
            "eligible_search_count": self.eligible_search_count,
        }


def build_yad2_demand_scan_plan(
    searches: Iterable[Row | Mapping[str, object]],
    *,
    max_locations: int = 8,
    active_search_count: int | None = None,
) -> Yad2DemandScanPlan:
    search_list = list(searches)
    demand_counts: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    skipped_locations: list[str] = []

    for search in search_list:
        locations, skipped = _locations_for_search(search)
        for skipped_location in skipped:
            if skipped_location not in skipped_locations:
                skipped_locations.append(skipped_location)
        for location in locations:
            if location not in first_seen:
                first_seen[location] = len(first_seen)
            demand_counts[location] += 1

    ordered_locations = sorted(
        demand_counts,
        key=lambda location: (-demand_counts[location], first_seen[location]),
    )
    planned_locations = ordered_locations[: max(0, max_locations)]
    capped_locations = ordered_locations[len(planned_locations) :]
    ordered_counts = {location: int(demand_counts[location]) for location in ordered_locations}

    return Yad2DemandScanPlan(
        planned_locations=planned_locations,
        demand_counts=ordered_counts,
        skipped_unsupported_locations=skipped_locations,
        capped_locations=capped_locations,
        active_search_count=active_search_count if active_search_count is not None else len(search_list),
        eligible_search_count=len(search_list),
    )


def canonical_yad2_city_names(value: str | None, *, location_city_id: str | None = None) -> list[str]:
    city_id = (location_city_id or "").strip()
    if city_id == "krayot":
        return list(KRAYOT_YAD2_CITIES)
    if city_id in YAD2_CITY_BY_LOCATION_CITY_ID:
        return [YAD2_CITY_BY_LOCATION_CITY_ID[city_id]]

    text = (value or "").strip()
    if not text:
        return []

    key = _normalize_key(text)
    if key in YAD2_CITY_BY_NORMALIZED_NAME:
        return [YAD2_CITY_BY_NORMALIZED_NAME[key]]

    location = normalize_location_text(text)
    if location.city_id == "krayot":
        return list(KRAYOT_YAD2_CITIES)
    if location.city_id in YAD2_CITY_BY_LOCATION_CITY_ID:
        return [YAD2_CITY_BY_LOCATION_CITY_ID[location.city_id]]
    return []


def _locations_for_search(search: Row | Mapping[str, object]) -> tuple[list[str], list[str]]:
    locations: list[str] = []
    skipped: list[str] = []

    hard_values = _hard_city_values(search)
    for value, city_id in hard_values:
        _append_canonical_locations(locations, skipped, value, location_city_id=city_id)

    if locations:
        for value, city_id in _preferred_city_values(search):
            _append_canonical_locations(locations, skipped, value, location_city_id=city_id)

    return _unique_non_empty(locations), skipped


def _hard_city_values(search: Row | Mapping[str, object]) -> list[tuple[str | None, str | None]]:
    city_options = _list_value(search, "city_options")
    if city_options:
        return [(city, None) for city in city_options]

    city = _string_value(search, "city")
    city_id = _string_value(search, "location_city_id")
    if city or city_id:
        return [(city, city_id)]
    return []


def _preferred_city_values(search: Row | Mapping[str, object]) -> list[tuple[str | None, str | None]]:
    values: list[tuple[str | None, str | None]] = []
    for city in _list_value(search, "preferred_city_options"):
        values.append((city, None))
    for city_id in _list_value(search, "preferred_location_city_ids"):
        values.append((None, city_id))
    for field_name in ("preferred_district_options", "preferred_neighborhood_options"):
        for value in _list_value(search, field_name):
            values.append((value, None))
    return values


def _append_canonical_locations(
    locations: list[str],
    skipped: list[str],
    value: str | None,
    *,
    location_city_id: str | None = None,
) -> None:
    canonical_names = canonical_yad2_city_names(value, location_city_id=location_city_id)
    if canonical_names:
        locations.extend(canonical_names)
        return
    label = (value or location_city_id or "").strip()
    if label and label not in skipped:
        skipped.append(label)


def _list_value(search: Row | Mapping[str, object], key: str) -> list[str]:
    value = _value(search, key)
    if isinstance(value, str):
        return deserialize_list(value)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return [str(item).strip() for item in value if str(item).strip()]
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
        cleaned = value.strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result
