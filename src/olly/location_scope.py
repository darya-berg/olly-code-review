from __future__ import annotations

import re
from dataclasses import replace

from olly.location_normalization import LocationTextMatch, find_location_matches, normalize_location_text
from olly.models import ParsedQuery
from olly.listing_conditions import JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS


STRICT_LOCATION_PATTERN = re.compile(r"\b(?:только|строго|исключительно|лишь|only|strictly)\b", re.IGNORECASE)
REGION_PATTERN = re.compile(r"(?:гуш\s*дан|центр(?:е|а|ом)?\s+страны|окрестност|коридор|region|area)", re.IGNORECASE)
SOFT_LOCATION_PATTERN = re.compile(r"(?:желательно|особенно|лучше|предпочтительно|в\s+приоритете|prefer|ideally)", re.IGNORECASE)
EXCLUSION_LOOKBACK_PATTERN = re.compile(r"(?:кроме|без|исключая|excluding|without|not)\s*$", re.IGNORECASE)


def resolve_location_scope(query: ParsedQuery) -> ParsedQuery:
    if JAFFA_OR_NORTH_BAT_YAM in query.important_preferences:
        return replace(query, city='Тель-Авив', city_options=['Тель-Авив','Бат-Ям'],
                       district=None,district_options=[],neighborhood=None,neighborhood_options=[],
                       location_city_id=None,location_district_id=None,location_neighborhood_id=None)
    if JAFFA_WITH_NEIGHBORS in query.important_preferences:
        return replace(query, city='Тель-Авив', city_options=['Тель-Авив'],
                       district=None,district_options=[],neighborhood=None,neighborhood_options=[],
                       location_city_id='tel_aviv_yafo',location_district_id=None,location_neighborhood_id=None)
    raw_text = query.raw_query or ""
    all_matches = find_location_matches(raw_text)
    excluded_matches = [match for match in all_matches if _is_excluded(match, raw_text)]
    matches = [match for match in all_matches if match not in excluded_matches]
    explicit_area = bool(re.search(r"\b(?:район[еа]?|микрорайон[еа]?|neighbou?rhood)\s+", raw_text, re.I))
    strict = bool(STRICT_LOCATION_PATTERN.search(raw_text)) or (explicit_area and not SOFT_LOCATION_PATTERN.search(raw_text))

    explicit_cities = _unique_matches(matches, "city")
    explicit_districts = _unique_matches(matches, "district")
    explicit_neighborhoods = _unique_matches(matches, "neighborhood")

    preferred_cities = list(query.preferred_city_options)
    preferred_city_ids = list(query.preferred_location_city_ids)
    preferred_districts = list(query.preferred_district_options)
    preferred_district_ids = list(query.preferred_location_district_ids)
    preferred_neighborhoods = list(query.preferred_neighborhood_options)
    preferred_neighborhood_ids = list(query.preferred_location_neighborhood_ids)

    city = query.city
    city_options = list(query.city_options)
    district = query.district
    district_options = list(query.district_options)
    neighborhood = query.neighborhood
    neighborhood_options = list(query.neighborhood_options)
    location_city_id = query.location_city_id
    location_district_id = query.location_district_id
    location_neighborhood_id = query.location_neighborhood_id

    if excluded_matches:
        excluded_district_ids = {match.location.district_id for match in excluded_matches if match.kind == "district"}
        excluded_neighborhood_ids = {match.location.neighborhood_id for match in excluded_matches if match.kind == "neighborhood"}
        if location_neighborhood_id in excluded_neighborhood_ids:
            neighborhood = None
            location_neighborhood_id = None
        if location_district_id in excluded_district_ids:
            district = None
            location_district_id = None
        excluded_neighborhood_parent_ids = {
            match.location.district_id for match in excluded_matches if match.kind == "neighborhood"
        }
        if location_district_id in excluded_neighborhood_parent_ids and not explicit_districts:
            district = None
            location_district_id = None
        district_options = [
            value for value in district_options
            if value not in {match.location.district for match in excluded_matches}
            and value not in {match.location.neighborhood for match in excluded_matches}
        ]
        neighborhood_options = [
            value for value in neighborhood_options
            if value not in {match.location.neighborhood for match in excluded_matches}
        ]

    if strict or not matches:
        return _normalize_multi_option_ids(_cleanup_descendant_options(replace(
            query,
            district=district,
            district_options=_unique_strings(district_options),
            neighborhood=neighborhood,
            neighborhood_options=_unique_strings(neighborhood_options),
            location_district_id=location_district_id,
            location_neighborhood_id=location_neighborhood_id,
        )))

    if _looks_like_regional_scope(query) and explicit_cities:
        for match in explicit_cities:
            if match.location.city in city_options:
                _append_preferred_city(match, preferred_cities, preferred_city_ids)

    if explicit_districts and explicit_neighborhoods:
        hard_district_ids = {match.location.district_id for match in explicit_districts}
        child_matches = [
            match for match in explicit_neighborhoods
            if match.location.district_id in hard_district_ids
        ]
        if child_matches:
            parent = explicit_districts[0].location
            city = city or parent.city
            district = parent.district
            location_city_id = location_city_id or parent.city_id
            location_district_id = parent.district_id
            for match in child_matches:
                _append_preferred_neighborhood(match, preferred_neighborhoods, preferred_neighborhood_ids)
            if neighborhood and location_neighborhood_id in {match.location.neighborhood_id for match in child_matches}:
                neighborhood = None
                location_neighborhood_id = None
            neighborhood_options = [
                value for value in neighborhood_options
                if value not in {match.location.neighborhood for match in child_matches}
            ]
            district_options = [
                value for value in district_options
                if value not in {match.location.neighborhood for match in child_matches}
            ]

    if explicit_cities and explicit_neighborhoods and SOFT_LOCATION_PATTERN.search(raw_text):
        hard_city_ids = {match.location.city_id for match in explicit_cities}
        child_neighborhoods = [
            match for match in explicit_neighborhoods
            if match.location.city_id in hard_city_ids
        ]
        for match in child_neighborhoods:
            _append_preferred_neighborhood(match, preferred_neighborhoods, preferred_neighborhood_ids)
        if child_neighborhoods and neighborhood and location_neighborhood_id in {match.location.neighborhood_id for match in child_neighborhoods}:
            neighborhood = None
            location_neighborhood_id = None
        if child_neighborhoods and not explicit_districts and location_district_id in {match.location.district_id for match in child_neighborhoods}:
            district = None
            location_district_id = None
        neighborhood_options = [
            value for value in neighborhood_options
            if value not in {match.location.neighborhood for match in child_neighborhoods}
        ]
        if child_neighborhoods and not explicit_districts:
            district_options = [
                value for value in district_options
                if value not in {match.location.district for match in child_neighborhoods}
                and value not in {match.location.neighborhood for match in child_neighborhoods}
            ]

    if len(explicit_neighborhoods) > 1 and not explicit_districts and not explicit_cities:
        parent_district_ids = {match.location.district_id for match in explicit_neighborhoods}
        if len(parent_district_ids) == 1:
            neighborhood_options = _unique_strings(
                [match.location.neighborhood for match in explicit_neighborhoods if match.location.neighborhood]
            )
            neighborhood = neighborhood_options[0] if neighborhood_options else None
            location_neighborhood_id = None
            first = explicit_neighborhoods[0].location
            city = city or first.city
            district = district or first.district
            location_city_id = location_city_id or first.city_id
            location_district_id = location_district_id or first.district_id

    resolved = replace(
        query,
        city=city,
        city_options=_unique_strings(city_options),
        district=district,
        district_options=_unique_strings(district_options),
        neighborhood=neighborhood,
        neighborhood_options=_unique_strings(neighborhood_options),
        location_city_id=location_city_id,
        location_district_id=location_district_id,
        location_neighborhood_id=location_neighborhood_id,
        preferred_city_options=_unique_strings(preferred_cities),
        preferred_district_options=_unique_strings(preferred_districts),
        preferred_neighborhood_options=_unique_strings(preferred_neighborhoods),
        preferred_location_city_ids=_unique_strings(preferred_city_ids),
        preferred_location_district_ids=_unique_strings(preferred_district_ids),
        preferred_location_neighborhood_ids=_unique_strings(preferred_neighborhood_ids),
    )
    return _normalize_multi_option_ids(_cleanup_descendant_options(resolved))


def _cleanup_descendant_options(query: ParsedQuery) -> ParsedQuery:
    district_options = list(query.district_options)
    neighborhood_options = list(query.neighborhood_options)
    if query.neighborhood:
        district_options = [value for value in district_options if value != query.neighborhood]
    return replace(
        query,
        district_options=_unique_strings(district_options),
        neighborhood_options=_unique_strings(neighborhood_options),
    )


def _normalize_multi_option_ids(query: ParsedQuery) -> ParsedQuery:
    location_city_id = query.location_city_id
    location_district_id = query.location_district_id
    location_neighborhood_id = query.location_neighborhood_id
    if len(query.city_options) > 1:
        location_city_id = None
        location_district_id = None
        location_neighborhood_id = None
    if len(query.district_options) > 1:
        location_district_id = None
        location_neighborhood_id = None
    if len(query.neighborhood_options) > 1:
        location_neighborhood_id = None
    return replace(
        query,
        location_city_id=location_city_id,
        location_district_id=location_district_id,
        location_neighborhood_id=location_neighborhood_id,
    )


def _looks_like_regional_scope(query: ParsedQuery) -> bool:
    return len(query.city_options) > 2 and bool(REGION_PATTERN.search(query.raw_query or ""))


def _unique_matches(matches: list[LocationTextMatch], kind: str) -> list[LocationTextMatch]:
    result: list[LocationTextMatch] = []
    seen: set[tuple[str | None, str | None, str | None]] = set()
    for match in matches:
        if match.kind != kind:
            continue
        key = (match.location.city_id, match.location.district_id, match.location.neighborhood_id)
        if key not in seen:
            seen.add(key)
            result.append(match)
    return result


def _is_excluded(match: LocationTextMatch, raw_text: str) -> bool:
    normalized = normalize_location_text(raw_text).raw_text or raw_text
    normalized = _normalize_text(normalized)
    for start, _ in match.spans:
        lookback = normalized[max(0, start - 24):start]
        if EXCLUSION_LOOKBACK_PATTERN.search(lookback):
            return True
    return False


def _append_preferred_city(match: LocationTextMatch, labels: list[str], ids: list[str]) -> None:
    if match.location.city:
        labels.append(match.location.city)
    if match.location.city_id:
        ids.append(match.location.city_id)


def _append_preferred_district(match: LocationTextMatch, labels: list[str], ids: list[str]) -> None:
    if match.location.district:
        labels.append(match.location.district)
    if match.location.district_id:
        ids.append(match.location.district_id)


def _append_preferred_neighborhood(match: LocationTextMatch, labels: list[str], ids: list[str]) -> None:
    if match.location.neighborhood:
        labels.append(match.location.neighborhood)
    if match.location.neighborhood_id:
        ids.append(match.location.neighborhood_id)


def _unique_strings(values: list[str | None]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("ё", "е").replace("-", " ").lower()).strip()
