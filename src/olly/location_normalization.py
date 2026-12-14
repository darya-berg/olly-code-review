from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from olly.config import BASE_DIR


CATALOG_PATH = BASE_DIR / "data" / "location_catalog" / "israel_locations.json"


@dataclass(frozen=True)
class NormalizedLocation:
    city_id: str | None = None
    city: str | None = None
    district_id: str | None = None
    district: str | None = None
    neighborhood_id: str | None = None
    neighborhood: str | None = None
    raw_text: str | None = None


@dataclass(frozen=True)
class _AliasMatch:
    kind: str
    alias: str
    city_id: str
    city: str
    district_id: str | None = None
    district: str | None = None
    neighborhood_id: str | None = None
    neighborhood: str | None = None


@dataclass(frozen=True)
class LocationTextMatch:
    kind: str
    alias: str
    location: NormalizedLocation
    spans: tuple[tuple[int, int], ...] = ()


def normalize_location_text(text: str | None, *, city_hint: str | None = None) -> NormalizedLocation:
    raw_text = text.strip() if text else ""
    haystack = _normalize_text(" ".join(value for value in (raw_text, city_hint or "") if value))
    if not haystack:
        return NormalizedLocation(raw_text=raw_text or None)

    matches = _find_alias_matches(haystack)
    hinted_city_id = _city_id_from_hint(city_hint)
    if hinted_city_id:
        hinted_matches = [match for match in matches if match.city_id == hinted_city_id]
        if hinted_matches:
            matches = hinted_matches
    if not matches:
        return NormalizedLocation(raw_text=raw_text or None)

    exact_city_match = _best_exact_match(matches, "city", haystack)
    if exact_city_match:
        return _location_from_match(exact_city_match, raw_text)

    city_match = _best_match(matches, "city")
    if city_match and not _has_child_match_for_any_matched_city(matches):
        return _location_from_match(city_match, raw_text)

    neighborhood_match = _best_match(matches, "neighborhood")
    if neighborhood_match:
        return _location_from_match(neighborhood_match, raw_text)

    district_match = _best_match(matches, "district")
    if district_match:
        return _location_from_match(district_match, raw_text)

    if city_match:
        return _location_from_match(city_match, raw_text)

    return NormalizedLocation(raw_text=raw_text or None)


def find_location_matches(text: str | None, *, city_hint: str | None = None) -> list[LocationTextMatch]:
    raw_text = text.strip() if text else ""
    haystack = _normalize_text(" ".join(value for value in (raw_text, city_hint or "") if value))
    if not haystack:
        return []

    matches = _find_alias_matches(haystack)
    hinted_city_id = _city_id_from_hint(city_hint)
    if hinted_city_id:
        hinted_matches = [match for match in matches if match.city_id == hinted_city_id]
        if hinted_matches:
            matches = hinted_matches

    result: list[LocationTextMatch] = []
    seen: set[tuple[str, str | None, str | None, str | None]] = set()
    for match in sorted(matches, key=lambda item: (item.kind, -len(item.alias), item.city, item.district or "", item.neighborhood or "")):
        key = (match.kind, match.city_id, match.district_id, match.neighborhood_id)
        if key in seen:
            continue
        seen.add(key)
        result.append(
            LocationTextMatch(
                kind=match.kind,
                alias=match.alias,
                location=_location_from_match(match, raw_text),
                spans=tuple(_alias_spans(haystack, match.alias)),
            )
        )
    return result


def normalize_city_id(value: str | None) -> str | None:
    return normalize_location_text(value).city_id


def normalize_district_id(value: str | None, *, city_hint: str | None = None) -> str | None:
    return normalize_location_text(value, city_hint=city_hint).district_id


def normalize_neighborhood_id(value: str | None, *, city_hint: str | None = None) -> str | None:
    return normalize_location_text(value, city_hint=city_hint).neighborhood_id


def is_location_match(search: NormalizedLocation, listing: NormalizedLocation) -> bool:
    if search.city_id and listing.city_id != search.city_id:
        return False
    if search.neighborhood_id:
        return listing.neighborhood_id == search.neighborhood_id
    if search.district_id:
        return listing.district_id == search.district_id
    return True


def row_location(row: Any) -> NormalizedLocation:
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    return NormalizedLocation(
        city_id=row["location_city_id"] if "location_city_id" in keys else None,
        city=row["city"] if "city" in keys else None,
        district_id=row["location_district_id"] if "location_district_id" in keys else None,
        district=row["district"] if "district" in keys else None,
        neighborhood_id=row["location_neighborhood_id"] if "location_neighborhood_id" in keys else None,
        neighborhood=row["neighborhood"] if "neighborhood" in keys else None,
    )


def object_location(value: Any) -> NormalizedLocation:
    return NormalizedLocation(
        city_id=getattr(value, "location_city_id", None),
        city=getattr(value, "city", None),
        district_id=getattr(value, "location_district_id", None),
        district=getattr(value, "district", None),
        neighborhood_id=getattr(value, "location_neighborhood_id", None),
        neighborhood=getattr(value, "neighborhood", None),
    )


def aliases_for_legacy_city() -> dict[str, str]:
    return {match.alias: match.city for match in _alias_index().values() if match.kind == "city"}


def aliases_for_legacy_district() -> dict[str, str]:
    result: dict[str, str] = {}
    for match in _alias_index().values():
        alias = match.alias
        if match.kind in {"district", "neighborhood"} and match.district:
            result[alias] = match.neighborhood or match.district
    return result


def _location_from_match(match: _AliasMatch, raw_text: str) -> NormalizedLocation:
    return NormalizedLocation(
        city_id=match.city_id,
        city=match.city,
        district_id=match.district_id,
        district=match.district,
        neighborhood_id=match.neighborhood_id,
        neighborhood=match.neighborhood,
        raw_text=raw_text or None,
    )


def _best_match(matches: list[_AliasMatch], kind: str) -> _AliasMatch | None:
    candidates = [match for match in matches if match.kind == kind]
    if not candidates:
        return None
    return max(candidates, key=lambda match: len(match.alias))


def _best_exact_match(matches: list[_AliasMatch], kind: str, haystack: str) -> _AliasMatch | None:
    candidates = [match for match in matches if match.kind == kind and match.alias == haystack]
    if not candidates:
        return None
    return max(candidates, key=lambda match: len(match.alias))


def _has_child_match_for_any_matched_city(matches: list[_AliasMatch]) -> bool:
    matched_city_ids = {match.city_id for match in matches if match.kind == "city"}
    return any(match.kind in {"district", "neighborhood"} and match.city_id in matched_city_ids for match in matches)


def _find_alias_matches(haystack: str) -> list[_AliasMatch]:
    matches: list[_AliasMatch] = []
    city_spans_by_city: dict[str, list[tuple[int, int]]] = {}
    for match in _alias_index().values():
        alias = match.alias
        if match.kind != "city":
            continue
        spans = _alias_spans(haystack, alias)
        if spans:
            city_spans_by_city.setdefault(match.city_id, []).extend(spans)
            matches.append(match)
    for match in _alias_index().values():
        alias = match.alias
        if match.kind == "city":
            continue
        spans = _alias_spans(haystack, alias)
        if not spans:
            continue
        if _alias_only_inside_city_alias(spans, city_spans_by_city.get(match.city_id, [])):
            continue
        matches.append(match)
    return matches


def _city_id_from_hint(city_hint: str | None) -> str | None:
    if not city_hint:
        return None
    hint_matches = _find_alias_matches(_normalize_text(city_hint))
    city_match = _best_match(hint_matches, "city")
    if city_match:
        return city_match.city_id
    district_match = _best_match(hint_matches, "district")
    if district_match:
        return district_match.city_id
    neighborhood_match = _best_match(hint_matches, "neighborhood")
    if neighborhood_match:
        return neighborhood_match.city_id
    return None


def _contains_alias(haystack: str, alias: str) -> bool:
    return bool(_alias_spans(haystack, alias))


def _alias_spans(haystack: str, alias: str) -> list[tuple[int, int]]:
    if alias not in haystack:
        return []
    if re.search(r"[\u0590-\u05FF]", alias):
        if len(alias) <= 3:
            # Short locality names such as Dan must not match inside a street
            # or a longer settlement name; a Hebrew preposition is allowed.
            pattern = rf"(?<!\w)[בלמו]?{re.escape(alias)}(?!\w)"
            return [(match.start(), match.end()) for match in re.finditer(pattern, haystack)]
        return [(match.start(), match.end()) for match in re.finditer(re.escape(alias), haystack)]
    return [(match.start(), match.end()) for match in re.finditer(rf"(?<!\w){re.escape(alias)}(?!\w)", haystack)]


def _alias_only_inside_city_alias(child_spans: list[tuple[int, int]], city_spans: list[tuple[int, int]]) -> bool:
    if not child_spans or not city_spans:
        return False
    return all(any(city_start <= start and end <= city_end for city_start, city_end in city_spans) for start, end in child_spans)


def _alias_index() -> dict[str, _AliasMatch]:
    from olly.place_catalog import registry_stamp
    return _cached_alias_index(str(CATALOG_PATH), CATALOG_PATH.stat().st_mtime_ns, registry_stamp())


@lru_cache(maxsize=2)
def _cached_alias_index(catalog_path, catalog_stamp, runtime_stamp) -> dict[str, _AliasMatch]:
    from olly.place_catalog import runtime_cities
    payload = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    payload['cities'] = payload.get('cities', []) + runtime_cities()
    index: dict[str, _AliasMatch] = {}
    for city in payload.get("cities", []):
        city_id = str(city["id"])
        city_display = str(city["display"])
        _add_alias(index, city_display, _AliasMatch(kind="city", alias=_normalize_text(city_display), city_id=city_id, city=city_display))
        for alias in city.get("aliases", []):
            _add_alias(index, alias, _AliasMatch(kind="city", alias=_normalize_text(alias), city_id=city_id, city=city_display))

        for district in city.get("districts", []):
            district_id = str(district["id"])
            district_display = str(district["display"])
            _add_alias(
                index,
                district_display,
                _AliasMatch(
                    kind="district",
                    alias=_normalize_text(district_display),
                    city_id=city_id,
                    city=city_display,
                    district_id=district_id,
                    district=district_display,
                ),
            )
            for alias in district.get("aliases", []):
                _add_alias(
                    index,
                    alias,
                    _AliasMatch(
                        kind="district",
                        alias=_normalize_text(alias),
                        city_id=city_id,
                        city=city_display,
                        district_id=district_id,
                        district=district_display,
                    ),
                )
            for neighborhood in district.get("neighborhoods", []):
                neighborhood_id = str(neighborhood["id"])
                neighborhood_display = str(neighborhood["display"])
                _add_alias(
                    index,
                    neighborhood_display,
                    _AliasMatch(
                        kind="neighborhood",
                        alias=_normalize_text(neighborhood_display),
                        city_id=city_id,
                        city=city_display,
                        district_id=district_id,
                        district=district_display,
                        neighborhood_id=neighborhood_id,
                        neighborhood=neighborhood_display,
                    ),
                )
                for alias in neighborhood.get("aliases", []):
                    _add_alias(
                        index,
                        alias,
                        _AliasMatch(
                            kind="neighborhood",
                            alias=_normalize_text(alias),
                            city_id=city_id,
                            city=city_display,
                            district_id=district_id,
                            district=district_display,
                            neighborhood_id=neighborhood_id,
                            neighborhood=neighborhood_display,
                        ),
                    )
    return index


def _add_alias(index: dict[str, _AliasMatch], alias: str, match: _AliasMatch) -> None:
    normalized = _normalize_text(alias)
    if not normalized:
        return
    # Keep same-named areas in different cities. Matching uses the parent's
    # city hint; learning one area must not erase another city's aliases.
    previous = index.get(normalized)
    slot = normalized
    if previous and previous.city_id != match.city_id:
        slot = normalized + "|" + match.city_id
    index[slot] = _AliasMatch(
        kind=match.kind,
        alias=normalized,
        city_id=match.city_id,
        city=match.city,
        district_id=match.district_id,
        district=match.district,
        neighborhood_id=match.neighborhood_id,
        neighborhood=match.neighborhood,
    )


def _normalize_text(value: str) -> str:
    lowered = value.strip().lower().replace("־", " ").replace("-", " ").replace("–", " ").replace("—", " ")
    lowered = re.sub(r"[\"״'`’]", "", lowered)
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered
