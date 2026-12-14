from __future__ import annotations

import math
import re
from dataclasses import dataclass
from sqlite3 import Row

from olly.location_normalization import is_location_match, object_location, row_location
from olly.models import Listing
from olly.query_requirements import NEGATIVE_FURNITURE, STUDIO_OR_ROOM, check_requirements
from olly.listing_conditions import contains_only_handled_details
from olly.parsing import extract_explicit_min_price
from olly.search_flow import deserialize_float_list, deserialize_list

SECURITY_FEATURE_PATTERNS = {
    "мамад": re.compile(r"(?:\bмамад\b|\bзащищ[её]нн(?:ая|ую|ой)\s+комнат\w*\b|\bбомбоубежищ\w*\b|\bубежищ\w*\b|\bmamad\b|\bsafe room\b|\bprotected room\b|\bbomb shelter\b|ממ[\"״׳']ד|(?<![\u0590-\u05FF])ממד(?![\u0590-\u05FF])|\bמרחב\s+מוגן\b)", re.IGNORECASE),
    "мамак": re.compile(r"(?:\bмамак\b|\bмамк\b|\bmamak\b|\bmamk\b|\bmmc\b|ממ[\"״׳']ק|(?<![\u0590-\u05FF])ממק(?![\u0590-\u05FF]))", re.IGNORECASE),
    "миклат": re.compile(r"(?:\bмиклат\w*\b|\bmiklat\b|\bמקלט\b)", re.IGNORECASE),
}
SECURITY_FEATURE_GROUPS = {
    "мамад": {"мамад", "мамак"},
    "мамак": {"мамад", "мамак"},
    "миклат": {"миклат"},
}
PROTECTED_ROOM_FEATURES = {"мамад", "мамак", "миклат"}
DEMOTING_UNKNOWN_PREFERENCE_SEVERITY = {
    "риелтор не указан": "medium",
    "мебель не указан": "medium",
    "махсан не указан": "medium",
    "мамад не указан": "major",
    "мамак не указан": "major",
    "мамад или миклат не указан": "major",
    "парковка не указан": "medium",
}
SOFT_FEATURE_REQUESTS = {
    "махсан": {"махсан", "storage", "מחסן"},
    "можно с питомцами": {"можно с животными"},
    "балкон": {"балкон"},
    "мебель": {"с мебелью"},
    "лифт": {"лифт"},
    "парковка": {"парковка"},
    "квартира с садом/двором": {"сад", "двор", "garden", "yard", "квартира с садом"},
}
BOOLEAN_FEATURE_REQUESTS = (
    ("pets_allowed", "можно с питомцами"),
    ("balcony", "балкон"),
    ("furniture", "мебель"),
    ("elevator", "лифт"),
    ("parking", "парковка"),
)
NO_BROKER_FEATURES = {"без агента"}
NO_BROKER_TEXT_PATTERN = re.compile(
    r"(?:без\s+(?:маклера|агента|посредник(?:а|ов))|от\s+(?:хозяина|собственника|владельца)|"
    r"\bno\s+(?:broker|agent|realtor)\b|\bdirect\s+from\s+owner\b|\bprivate\s+owner\b|"
    r"ללא\s+תיווך|לא\s+מתיווך|(?<![\w\u0590-\u05FF])פרטי(?![\w\u0590-\u05FF]))",
    re.IGNORECASE,
)
NO_DIVIDED_APARTMENT_PREFERENCE = "не деленка"
CENTRAL_ROOM_PRICE_CITIES = {
    "Тель-Авив",
    "Гиватаим",
    "Рамат-Ган",
    "Бат-Ям",
    "Холон",
    "Ришон-ле-Цион",
    "Петах-Тиква",
    "Герцлия",
}
LOW_PRICE_NOTE_RATIO = 0.75
LOW_PRICE_NOTE = "цена заметно ниже бюджета"
STANDALONE_STORAGE_PATTERN = re.compile(
    r"(?:^|[\n·])[^\S\n]*(?:"
    r"(?:тип|type|סוג(?:\s+הנכס)?)\s*:\s*(?:кладовка|склад|storage(?:\s+(?:unit|room))?|מחסן)\b"
    r"|(?:сдам|сда[её]тся|сдаю)\s+(?:кладовк[ау]|склад)\b"
    r"|(?:кладовка|склад)\s+в\s+аренду\b"
    r"|(?:private\s+)?storage\s+(?:unit|room)\s+for\s+rent\b"
    r"|מחסן(?:\s+פרטי)?\s+להשכרה\b|להשכרה\s+מחסן\b"
    r")",
    re.IGNORECASE,
)
UNCONFIRMED_SHORT_TERM_DATES_REASON = "dates not confirmed"


@dataclass
class MatchResult:
    is_match: bool
    reasons: list[str]


@dataclass
class DeliveryMatchResult:
    is_match: bool
    quality: str
    title: str
    reasons: list[str]
    sort_rank: int


def match_listing(search: Row, listing: Listing) -> MatchResult:
    reasons: list[str] = []
    search_important_preferences = deserialize_list(
        search["important_preferences"] if "important_preferences" in search.keys() else None
    )
    search_wants_short_term = _search_wants_short_term(search, search_important_preferences)
    missing_security_features = _missing_security_features(search, listing, search_important_preferences)
    requirement_rejects, _ = check_requirements(search_important_preferences, listing)
    if requirement_rejects:
        return MatchResult(False, requirement_rejects)

    if search_wants_short_term and not _looks_like_short_term_listing(listing):
        return MatchResult(False, ["long-term listing rejected for short-term search"])
    if _looks_like_daily_short_term(listing) and not search_wants_short_term:
        return MatchResult(False, ["daily short-term listing rejected"])
    if _looks_unavailable(listing):
        return MatchResult(False, ["unavailable listing rejected"])
    if _looks_like_sale_listing(listing):
        return MatchResult(False, ["sale listing rejected"])
    if _looks_like_non_housing_item(listing):
        return MatchResult(False, ["non-housing item rejected"])
    wants_room = _search_wants_room(search)
    wants_house = _search_wants_house(search)
    if _looks_like_room_rental(listing) and not wants_room and STUDIO_OR_ROOM not in search_important_preferences:
        return MatchResult(False, ["room rental rejected"])
    if wants_room and not _looks_like_room_rental(listing) and STUDIO_OR_ROOM not in search_important_preferences:
        return MatchResult(False, ["apartment listing rejected for room search"])
    if wants_house and _looks_like_apartment_listing(listing) and not _looks_like_house_listing(listing):
        return MatchResult(False, ["apartment listing rejected for house search"])
    if _search_rejects_divided_apartment(search_important_preferences) and _looks_like_divided_apartment(listing):
        return MatchResult(False, ["divided apartment rejected"])
    if listing.price is not None and listing.price < 500:
        return MatchResult(False, [f"price implausibly low: {listing.price}"])

    search_city = search["city"]
    search_city_options = deserialize_list(search["city_options"] if "city_options" in search.keys() else None)
    search_district = search["district"]
    search_district_options = deserialize_list(search["district_options"] if "district_options" in search.keys() else None)
    search_neighborhood = search["neighborhood"] if "neighborhood" in search.keys() else None
    search_neighborhood_options = deserialize_list(search["neighborhood_options"] if "neighborhood_options" in search.keys() else None)
    search_min_price = _search_min_price(search)
    search_price = search["max_price"]
    search_rooms = search["rooms"]
    search_rooms_options = deserialize_float_list(search["rooms_options"] if "rooms_options" in search.keys() else None)
    search_rooms_min = search["rooms_min"] if "rooms_min" in search.keys() else None
    search_rooms_max = search["rooms_max"] if "rooms_max" in search.keys() else None
    search_area_min_sqm = search["area_min_sqm"] if "area_min_sqm" in search.keys() else None
    search_no_broker = bool(search["no_broker"])

    search_location = row_location(search)
    listing_location = object_location(listing)
    has_canonical_location_filter = bool(
        search_location.neighborhood_id
        or search_location.district_id
        or (search_location.city_id and not search_city_options)
    )
    has_canonical_listing_location = any(
        (listing_location.city_id, listing_location.district_id, listing_location.neighborhood_id)
    )
    if has_canonical_location_filter and has_canonical_listing_location:
        if not is_location_match(search_location, listing_location):
            return MatchResult(False, [f"location mismatch: {listing.neighborhood or listing.district or listing.city or 'unknown'}"])
        if search_location.city_id:
            reasons.append("city matched")
        if search_location.district_id:
            reasons.append("district matched")
        if search_location.neighborhood_id:
            reasons.append("neighborhood matched")
    else:
        if search_city_options and listing.city not in search_city_options:
            return MatchResult(False, [f"city mismatch: {listing.city or 'unknown'}"])
        if search_city and not search_city_options and listing.city != search_city:
            return MatchResult(False, [f"city mismatch: {listing.city or 'unknown'}"])
        if search_city or search_city_options:
            reasons.append("city matched")

        location_reject = _legacy_district_neighborhood_reject_reason(
            search_district,
            search_district_options,
            search_neighborhood,
            search_neighborhood_options,
            listing,
        )
        if location_reject:
            return MatchResult(False, location_reject)
        if search_district or search_district_options:
            reasons.append("district matched")
        if search_neighborhood or search_neighborhood_options:
            reasons.append("neighborhood matched")

    if search_min_price is not None or search_price is not None:
        if listing.price is None:
            return MatchResult(False, ["listing has no parsed price"])
        if search_min_price is not None and listing.price < search_min_price:
            return MatchResult(False, [f"price too low: {listing.price}"])
        if search_price is not None and listing.price > search_price:
            return MatchResult(False, [f"price too high: {listing.price}"])
        reasons.append("price matched")

    if search_rooms_options or search_rooms_min is not None or search_rooms_max is not None or search_rooms is not None:
        listing_room_candidates = _listing_room_candidates(listing)
        if not listing_room_candidates:
            return MatchResult(False, ["listing has no parsed room count"])
        if search_rooms_options:
            if not any(_same_rooms(candidate, option) for candidate in listing_room_candidates for option in search_rooms_options):
                return MatchResult(False, [f"room mismatch: {_format_room_candidates(listing_room_candidates)}"])
        elif search_rooms_min is not None or search_rooms_max is not None:
            if not any(
                (search_rooms_min is None or candidate >= float(search_rooms_min))
                and (search_rooms_max is None or candidate <= float(search_rooms_max))
                for candidate in listing_room_candidates
            ):
                if search_rooms_min is not None and all(candidate < float(search_rooms_min) for candidate in listing_room_candidates):
                    return MatchResult(False, [f"room too low: {_format_room_candidates(listing_room_candidates)}"])
                if search_rooms_max is not None and all(candidate > float(search_rooms_max) for candidate in listing_room_candidates):
                    return MatchResult(False, [f"room too high: {_format_room_candidates(listing_room_candidates)}"])
                return MatchResult(False, [f"room mismatch: {_format_room_candidates(listing_room_candidates)}"])
        elif search_rooms is not None and not any(_same_rooms(candidate, search_rooms) for candidate in listing_room_candidates):
            return MatchResult(False, [f"room mismatch: {_format_room_candidates(listing_room_candidates)}"])
        reasons.append("rooms matched")

    if search_no_broker and listing.is_broker:
        return MatchResult(False, ["broker listing rejected"])
    if search_no_broker:
        if _listing_explicitly_no_broker(listing):
            reasons.append("no broker matched")
        else:
            reasons.append("broker not specified")

    if search_area_min_sqm is not None:
        if listing.area_sqm is None:
            reasons.append("area not specified")
        elif float(listing.area_sqm) < float(search_area_min_sqm):
            return MatchResult(False, [f"area too small: {listing.area_sqm}"])
        else:
            reasons.append("area matched")

    reasons.extend(_unknown_preference_notes(search, listing, missing_security_features))
    preferred_location = _preferred_location_label(search, listing)
    if preferred_location:
        reasons.append(f"preferred location: {preferred_location}")

    return MatchResult(True, reasons)


def match_listing_for_delivery(search: Row, listing: Listing) -> DeliveryMatchResult:
    hard_reject = _hard_reject_for_delivery(search, listing)
    if hard_reject:
        return DeliveryMatchResult(False, "rejected", "", hard_reject, 0)

    deviations: list[tuple[str, str]] = []
    notes: list[str] = []
    search_important_preferences = deserialize_list(
        search["important_preferences"] if "important_preferences" in search.keys() else None
    )
    _, requirement_deviations = check_requirements(search_important_preferences, listing)
    deviations.extend(requirement_deviations)
    notes.extend(_unknown_preference_notes(search, listing, _missing_security_features(search, listing, search_important_preferences)))
    notes = _apply_demoting_unknown_preferences(deviations, notes)
    free_text = search["free_text_preferences"] if "free_text_preferences" in search.keys() else None
    if free_text and "проверить:" in free_text and not contains_only_handled_details(free_text, search_important_preferences):
        severity = "major" if re.search(r"нужно уточнить|район", free_text, re.I) else "medium"
        deviations.append((severity, "условие требует проверки у владельца: " + free_text.replace("проверить:", "").strip()))
    preferred_location = _preferred_location_label(search, listing)
    preferred_boost = 0
    if preferred_location:
        notes.append(f"preferred location: {preferred_location}")
        preferred_boost = 20
    search_price = search["max_price"]
    explicit_min_price = _search_min_price(search)
    if explicit_min_price is not None or search_price is not None:
        if listing.price is None:
            return DeliveryMatchResult(False, "rejected", "", ["listing has no parsed price"], 0)
        if explicit_min_price is not None and listing.price < explicit_min_price:
            return DeliveryMatchResult(False, "rejected", "", [f"price below explicit minimum: {listing.price}"], 0)
        if search_price is not None:
            max_allowed_price = int(search_price) if _search_has_strict_max_price(search) else int(search_price * 1.15)
            if listing.price > max_allowed_price:
                return DeliveryMatchResult(False, "rejected", "", [f"price too high: {listing.price}"], 0)
            if _is_price_well_below_budget(search, listing):
                notes.append(LOW_PRICE_NOTE)
            if listing.price > search_price:
                over_percent = round((listing.price - search_price) / search_price * 100)
                label = "чуть выше бюджета" if over_percent <= 10 else f"на {over_percent}% выше бюджета"
                deviations.append(("medium", label))

    rooms_check = _delivery_rooms_check(search, listing)
    if rooms_check is None:
        return DeliveryMatchResult(False, "rejected", "", ["listing has no parsed room count"], 0)
    if rooms_check[0] == "reject":
        return DeliveryMatchResult(False, "rejected", "", [rooms_check[1]], 0)
    if rooms_check[0] != "exact":
        deviations.append(rooms_check)

    area_check = _delivery_area_check(search, listing)
    if area_check[0] == "reject":
        return DeliveryMatchResult(False, "rejected", "", [area_check[1]], 0)
    if area_check[0] != "exact":
        deviations.append(area_check)

    if bool(search["no_broker"]) and listing.is_broker:
        deviations.append(("major", "есть агент"))
    if _search_has_dated_short_term_request(search, search_important_preferences) and not _listing_has_confirmed_short_term_dates(listing):
        deviations.append(("major", UNCONFIRMED_SHORT_TERM_DATES_REASON))

    if not deviations:
        return DeliveryMatchResult(True, "excellent", "✅ Отлично подходит", notes, 300 + preferred_boost)

    reasons = [reason for _, reason in deviations]
    reasons.extend(notes)
    worst = _worst_deviation(deviations)
    if worst == "minor":
        return DeliveryMatchResult(True, "good", "🔎 Хороший вариант", reasons, 200 + preferred_boost)
    if worst == "medium" and len(deviations) == 1:
        return DeliveryMatchResult(True, "good", "🔎 Хороший вариант", reasons, 190 + preferred_boost)
    return DeliveryMatchResult(True, "compromise", "🤔 Компромиссный вариант", reasons, 100 + preferred_boost)


def _hard_reject_for_delivery(search: Row, listing: Listing) -> list[str]:
    search_important_preferences = deserialize_list(
        search["important_preferences"] if "important_preferences" in search.keys() else None
    )
    requirement_rejects, _ = check_requirements(search_important_preferences, listing)
    if requirement_rejects:
        return requirement_rejects
    search_wants_short_term = _search_wants_short_term(search, search_important_preferences)
    if search_wants_short_term and not _looks_like_short_term_listing(listing):
        return ["long-term listing rejected for short-term search"]
    if _looks_like_daily_short_term(listing) and not search_wants_short_term:
        return ["daily short-term listing rejected"]
    if _looks_unavailable(listing):
        return ["unavailable listing rejected"]
    if _looks_like_sale_listing(listing):
        return ["sale listing rejected"]
    if _looks_like_non_housing_item(listing):
        return ["non-housing item rejected"]
    wants_room = _search_wants_room(search)
    if _looks_like_room_rental(listing) and not wants_room and STUDIO_OR_ROOM not in search_important_preferences:
        return ["room rental rejected"]
    if wants_room and not _looks_like_room_rental(listing) and STUDIO_OR_ROOM not in search_important_preferences:
        return ["apartment listing rejected for room search"]
    if _search_rejects_divided_apartment(search_important_preferences) and _looks_like_divided_apartment(listing):
        return ["divided apartment rejected"]
    if listing.price is not None and listing.price < 500:
        return [f"price implausibly low: {listing.price}"]

    return _location_reject_reason(search, listing)


def _is_price_well_below_budget(search: Row, listing: Listing) -> bool:
    search_price = search["max_price"]
    if search_price is None or search_price < 4500 or listing.price is None:
        return False
    if _search_wants_room(search):
        return False
    if listing.rooms is not None and listing.rooms <= 1.5:
        return False
    return listing.price < int(search_price * LOW_PRICE_NOTE_RATIO)


def _search_min_price(search: Row) -> int | None:
    if "min_price" in search.keys() and search["min_price"] is not None:
        return int(search["min_price"])
    important_preferences = deserialize_list(search["important_preferences"] if "important_preferences" in search.keys() else None)
    text = f"{search['raw_query']} {' '.join(important_preferences)}"
    return extract_explicit_min_price(text)


def _search_has_strict_max_price(search: Row) -> bool:
    if 'important_preferences' in search.keys() and 'строгий бюджет' in deserialize_list(search['important_preferences']):
        return True
    raw_query = (search["raw_query"] or "").lower().replace("ё", "е")
    return bool(
        re.search(r"\b(?:строго|только|strictly|only)\b.{0,40}\b(?:до|не\s+(?:дороже|выше|больше|более)|max(?:imum)?|under)\b", raw_query)
        or re.search(r"\b(?:до|не\s+(?:дороже|выше|больше|более)|max(?:imum)?|under)\b.{0,40}\b(?:строго|только|strictly|only)\b", raw_query)
        or re.search(r"\bвсе\s+очень\s+строго\b", raw_query)
    )


def _location_reject_reason(search: Row, listing: Listing) -> list[str]:
    search_city = search["city"]
    search_city_options = deserialize_list(search["city_options"] if "city_options" in search.keys() else None)
    search_district = search["district"]
    search_district_options = deserialize_list(search["district_options"] if "district_options" in search.keys() else None)
    search_neighborhood = search["neighborhood"] if "neighborhood" in search.keys() else None
    search_neighborhood_options = deserialize_list(search["neighborhood_options"] if "neighborhood_options" in search.keys() else None)

    search_location = row_location(search)
    listing_location = object_location(listing)
    has_canonical_location_filter = bool(
        search_location.neighborhood_id
        or search_location.district_id
        or (search_location.city_id and not search_city_options)
    )
    has_canonical_listing_location = any(
        (listing_location.city_id, listing_location.district_id, listing_location.neighborhood_id)
    )
    if has_canonical_location_filter and has_canonical_listing_location:
        if not is_location_match(search_location, listing_location):
            return [f"location mismatch: {listing.neighborhood or listing.district or listing.city or 'unknown'}"]
        return []

    if search_city_options and listing.city not in search_city_options:
        return [f"city mismatch: {listing.city or 'unknown'}"]
    if search_city and not search_city_options and listing.city != search_city:
        return [f"city mismatch: {listing.city or 'unknown'}"]
    return _legacy_district_neighborhood_reject_reason(
        search_district,
        search_district_options,
        search_neighborhood,
        search_neighborhood_options,
        listing,
    )


def _legacy_district_neighborhood_reject_reason(
    search_district: str | None,
    search_district_options: list[str],
    search_neighborhood: str | None,
    search_neighborhood_options: list[str],
    listing: Listing,
) -> list[str]:
    if len(search_district_options) > 1 and search_neighborhood_options:
        district_matches = listing.district in search_district_options
        neighborhood_matches = listing.neighborhood in search_neighborhood_options
        if not (district_matches or neighborhood_matches):
            label = listing.neighborhood or listing.district or "unknown"
            return [f"district/neighborhood mismatch: {label}"]
        return []

    if search_district_options and listing.district not in search_district_options:
        return [f"district mismatch: {listing.district or 'unknown'}"]
    if search_district and not search_district_options and listing.district != search_district:
        return [f"district mismatch: {listing.district or 'unknown'}"]
    if search_neighborhood_options and listing.neighborhood not in search_neighborhood_options:
        return [f"neighborhood mismatch: {listing.neighborhood or 'unknown'}"]
    if search_neighborhood and not search_neighborhood_options and listing.neighborhood != search_neighborhood:
        return [f"neighborhood mismatch: {listing.neighborhood or 'unknown'}"]
    return []


def _preferred_location_label(search: Row, listing: Listing) -> str | None:
    keys = set(search.keys())
    preferred_city_options = deserialize_list(search["preferred_city_options"] if "preferred_city_options" in keys else None)
    preferred_district_options = deserialize_list(search["preferred_district_options"] if "preferred_district_options" in keys else None)
    preferred_neighborhood_options = deserialize_list(search["preferred_neighborhood_options"] if "preferred_neighborhood_options" in keys else None)
    preferred_city_ids = set(deserialize_list(search["preferred_location_city_ids"] if "preferred_location_city_ids" in keys else None))
    preferred_district_ids = set(deserialize_list(search["preferred_location_district_ids"] if "preferred_location_district_ids" in keys else None))
    preferred_neighborhood_ids = set(deserialize_list(search["preferred_location_neighborhood_ids"] if "preferred_location_neighborhood_ids" in keys else None))

    listing_location = object_location(listing)
    if listing_location.neighborhood_id and listing_location.neighborhood_id in preferred_neighborhood_ids:
        return listing.neighborhood or listing_location.neighborhood
    if listing.neighborhood and listing.neighborhood in preferred_neighborhood_options:
        return listing.neighborhood
    if listing_location.district_id and listing_location.district_id in preferred_district_ids:
        return listing.district or listing_location.district
    if listing.district and listing.district in preferred_district_options:
        return listing.district
    if listing_location.city_id and listing_location.city_id in preferred_city_ids:
        return listing.city or listing_location.city
    if listing.city and listing.city in preferred_city_options:
        return listing.city
    return None


def _delivery_rooms_check(search: Row, listing: Listing) -> tuple[str, str] | None:
    if _search_wants_room(search):
        return ("exact", "")

    search_rooms = search["rooms"]
    search_rooms_options = deserialize_float_list(search["rooms_options"] if "rooms_options" in search.keys() else None)
    search_rooms_min = search["rooms_min"] if "rooms_min" in search.keys() else None
    search_rooms_max = search["rooms_max"] if "rooms_max" in search.keys() else None
    if not (search_rooms_options or search_rooms_min is not None or search_rooms_max is not None or search_rooms is not None):
        return ("exact", "")
    listing_room_candidates = _listing_room_candidates(listing)
    if not listing_room_candidates:
        return None

    if search_rooms_options:
        if any(_same_rooms(candidate, option) for candidate in listing_room_candidates for option in search_rooms_options):
            return ("exact", "")
        lower_bound = _expanded_rooms_lower_bound(min(search_rooms_options))
        if all(candidate < lower_bound for candidate in listing_room_candidates):
            return ("reject", f"room too low: {_format_room_candidates(listing_room_candidates)}")
        upper_bound = _expanded_rooms_upper_bound(max(search_rooms_options))
        if all(candidate > upper_bound for candidate in listing_room_candidates):
            return ("reject", f"room too high: {_format_room_candidates(listing_room_candidates)}")
        listing_rooms, target = _closest_room_candidate(listing_room_candidates, search_rooms_options)
        severity = "minor" if listing_rooms > max(search_rooms_options) else "major"
        return (severity, f"{_format_rooms_label(listing_rooms)} вместо {_format_rooms_label(target)}")

    if search_rooms_min is not None or search_rooms_max is not None:
        if any(
            (search_rooms_min is None or candidate >= float(search_rooms_min))
            and (search_rooms_max is None or candidate <= float(search_rooms_max))
            for candidate in listing_room_candidates
        ):
            return ("exact", "")
        reference_min = float(search_rooms_min if search_rooms_min is not None else search_rooms_max)
        lower_bound = _expanded_rooms_lower_bound(reference_min)
        if all(candidate < lower_bound for candidate in listing_room_candidates):
            return ("reject", f"room too low: {_format_room_candidates(listing_room_candidates)}")
        if search_rooms_min is not None and all(candidate < float(search_rooms_min) for candidate in listing_room_candidates):
            return ("reject", f"room too low: {_format_room_candidates(listing_room_candidates)}")
        if search_rooms_max is not None and all(candidate > float(search_rooms_max) for candidate in listing_room_candidates):
            upper_bound = _expanded_rooms_upper_bound(float(search_rooms_max))
            listing_rooms = min(listing_room_candidates)
            if all(candidate > upper_bound for candidate in listing_room_candidates):
                return ("reject", f"room too high: {_format_room_candidates(listing_room_candidates)}")
            return ("minor", f"{_format_rooms_label(listing_rooms)} вместо до {_format_rooms_label(float(search_rooms_max))}")
        return ("exact", "")

    target = float(search_rooms)
    lower_bound = _expanded_rooms_lower_bound(target)
    if any(_same_rooms(candidate, target) for candidate in listing_room_candidates):
        return ("exact", "")
    if all(candidate < target for candidate in listing_room_candidates):
        return ("reject", f"room too low: {_format_room_candidates(listing_room_candidates)}")
    upper_bound = _expanded_rooms_upper_bound(target)
    if all(candidate > upper_bound for candidate in listing_room_candidates):
        return ("reject", f"room too high: {_format_room_candidates(listing_room_candidates)}")
    listing_rooms, _ = _closest_room_candidate(listing_room_candidates, [target])
    severity = "minor" if listing_rooms > target else "major"
    return (severity, f"{_format_rooms_label(listing_rooms)} вместо {_format_rooms_label(target)}")


def _delivery_area_check(search: Row, listing: Listing) -> tuple[str, str]:
    search_area_min = search["area_min_sqm"] if "area_min_sqm" in search.keys() else None
    if search_area_min is None:
        return ("exact", "")
    if listing.area_sqm is None:
        return ("medium", "метраж не указан")
    min_allowed_area = float(search_area_min) * 0.85
    if float(listing.area_sqm) < min_allowed_area:
        return ("reject", f"area too small: {listing.area_sqm}")
    if float(listing.area_sqm) < float(search_area_min):
        return ("major", f"{_format_area_value(float(listing.area_sqm))} вместо {_format_area_value(float(search_area_min))}")
    return ("exact", "")


def _expanded_rooms_lower_bound(value: float) -> float:
    if value <= 1:
        return 1.0
    if value <= 2:
        return 1.5
    if value <= 3:
        return 2.5
    if value <= 4:
        return 3.5
    return max(1.0, value - 1.0)


def _expanded_rooms_upper_bound(value: float) -> float:
    if value <= 1:
        return 1.5
    return value + 1.0


def _search_wants_room(search: Row) -> bool:
    if "housing_type" not in search.keys():
        return False
    return search["housing_type"] == "room"


def _search_wants_house(search: Row) -> bool:
    if "housing_type" not in search.keys():
        return False
    return search["housing_type"] == "house"


def _search_rejects_divided_apartment(important_preferences: list[str]) -> bool:
    return NO_DIVIDED_APARTMENT_PREFERENCE in important_preferences


def _worst_deviation(deviations: list[tuple[str, str]]) -> str:
    order = {"minor": 1, "medium": 2, "major": 3}
    return max((severity for severity, _ in deviations), key=lambda severity: order[severity])


def _apply_demoting_unknown_preferences(deviations: list[tuple[str, str]], notes: list[str]) -> list[str]:
    remaining_notes: list[str] = []
    for note in notes:
        severity = DEMOTING_UNKNOWN_PREFERENCE_SEVERITY.get(note)
        if severity is None:
            remaining_notes.append(note)
            continue
        deviations.append((severity, note))
    return remaining_notes


def _format_rooms_value(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value).replace(".0", "")


def _format_rooms_label(value: float) -> str:
    display = _format_rooms_value(value)
    if not float(value).is_integer():
        return f"{display} комнаты"

    integer_value = int(value)
    tail = integer_value % 10
    teen = integer_value % 100
    if tail == 1 and teen != 11:
        word = "комната"
    elif tail in (2, 3, 4) and teen not in (12, 13, 14):
        word = "комнаты"
    else:
        word = "комнат"
    return f"{display} {word}"


def _format_area_value(value: float) -> str:
    return f"{_format_rooms_value(value)} м²"


def _listing_room_candidates(listing: Listing) -> list[float]:
    candidates: list[float] = []
    bedrooms = getattr(listing, "bedrooms", None)
    if bedrooms is not None:
        candidates.append(float(bedrooms) + 1.0)
    if listing.rooms is not None and not (bedrooms is not None and _same_rooms(listing.rooms, bedrooms)):
        candidates.append(float(listing.rooms))
    return _unique_room_candidates(candidates)


def _unique_room_candidates(values: list[float]) -> list[float]:
    unique: list[float] = []
    for value in values:
        if not any(_same_rooms(value, existing) for existing in unique):
            unique.append(value)
    return unique


def _closest_room_candidate(candidates: list[float], targets: list[float]) -> tuple[float, float]:
    return min(
        ((candidate, float(target)) for candidate in candidates for target in targets),
        key=lambda item: abs(item[0] - item[1]),
    )


def _format_room_candidates(candidates: list[float]) -> str:
    return "/".join(_format_rooms_value(candidate) for candidate in candidates)


def _same_rooms(left: float, right: float) -> bool:
    return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=0.01)


def _listing_has_any_security_feature(listing: Listing, features: set[str]) -> bool:
    if any(feature in listing.features for feature in features):
        return True
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(SECURITY_FEATURE_PATTERNS[feature].search(text) for feature in features)


def _listing_explicitly_no_broker(listing: Listing) -> bool:
    if any(feature in listing.features for feature in NO_BROKER_FEATURES):
        return True
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return bool(NO_BROKER_TEXT_PATTERN.search(text))


def _unknown_preference_notes(search: Row, listing: Listing, missing_security_features: list[str]) -> list[str]:
    notes: list[str] = []
    if bool(search["no_broker"]) and not listing.is_broker and not _listing_explicitly_no_broker(listing):
        notes.append("риелтор не указан")

    for feature in missing_security_features:
        notes.append(f"{feature} не указан")

    important_preferences = deserialize_list(search["important_preferences"] if "important_preferences" in search.keys() else None)
    nice_to_have_preferences = deserialize_list(search["nice_to_have_preferences"] if "nice_to_have_preferences" in search.keys() else None)
    requested_preferences = set(important_preferences) | set(nice_to_have_preferences)
    for column_name, preference in BOOLEAN_FEATURE_REQUESTS:
        if column_name in search.keys() and bool(search[column_name]):
            requested_preferences.add(preference)

    for preference in sorted(requested_preferences):
        if preference in SECURITY_FEATURE_PATTERNS or preference in {NO_DIVIDED_APARTMENT_PREFERENCE, "без агента"}:
            continue
        features = SOFT_FEATURE_REQUESTS.get(preference)
        if not features:
            continue
        if preference == "мебель" and NEGATIVE_FURNITURE.search(f"{listing.title}\n{listing.summary}\n{listing.raw_text}"):
            continue  # Already described as an explicit deviation, not an unknown.
        if not _listing_has_any_soft_feature(listing, features):
            prefix = "желательно: " if preference in nice_to_have_preferences and preference not in important_preferences else ""
            notes.append(f"{prefix}{preference} не указан")

    if "entry_date" in search.keys() and search["entry_date"] and not listing.entry_date:
        notes.append("дата въезда не указана")

    return _dedupe_notes(notes)


def _listing_has_any_soft_feature(listing: Listing, features: set[str]) -> bool:
    if "с мебелью" in features and NEGATIVE_FURNITURE.search(f"{listing.title}\n{listing.summary}\n{listing.raw_text}"):
        return False
    normalized_features = {feature.casefold() for feature in listing.features}
    if any(feature.casefold() in normalized_features for feature in features):
        return True
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}".casefold()
    return any(feature.casefold() in text for feature in features)


def _dedupe_notes(notes: list[str]) -> list[str]:
    seen = set()
    unique = []
    for note in notes:
        if note in seen:
            continue
        seen.add(note)
        unique.append(note)
    return unique


def _missing_security_features(search: Row, listing: Listing, important_preferences: list[str]) -> list[str]:
    if _search_accepts_protected_room_alternative(search, important_preferences):
        if _listing_has_any_security_feature(listing, PROTECTED_ROOM_FEATURES):
            return []
        return ["мамад или миклат"]

    return [
        preference
        for preference in SECURITY_FEATURE_PATTERNS
        if preference in important_preferences and not _listing_has_any_security_feature(listing, SECURITY_FEATURE_GROUPS[preference])
    ]


def _search_accepts_protected_room_alternative(search: Row, important_preferences: list[str]) -> bool:
    text = f"{search['raw_query']} {' '.join(important_preferences)}".lower().replace("ё", "е")
    wants_mamad_like = bool(SECURITY_FEATURE_PATTERNS["мамад"].search(text) or SECURITY_FEATURE_PATTERNS["мамак"].search(text))
    wants_miklat = bool(SECURITY_FEATURE_PATTERNS["миклат"].search(text))
    has_alternative_cue = bool(re.search(r"\b(?:или|либо|or)\b|хотя\s+бы", text, re.IGNORECASE))
    return wants_mamad_like and wants_miklat and has_alternative_cue


def _search_wants_short_term(search: Row, important_preferences: list[str]) -> bool:
    if "lease_type" in search.keys() and search["lease_type"] == "short_term":
        return True
    text = f"{search['raw_query']} {' '.join(important_preferences)}".lower()
    return any(term in text for term in ("саблет", "сабле", "sublet", "краткоср", "краткосрок", "посуточ", "суточ"))


def _search_has_dated_short_term_request(search: Row, important_preferences: list[str]) -> bool:
    if not _search_wants_short_term(search, important_preferences):
        return False
    if "entry_date" in search.keys() and search["entry_date"]:
        return True
    raw_query = search["raw_query"] or ""
    return _text_mentions_specific_short_term_dates(raw_query)


def _listing_has_confirmed_short_term_dates(listing: Listing) -> bool:
    if listing.entry_date:
        return True
    return _text_mentions_specific_short_term_dates(_listing_body_text(listing))


def _text_mentions_specific_short_term_dates(text: str) -> bool:
    month = r"(?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|сент|окт|ноя|дек|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)"
    return bool(
        re.search(rf"\b\d{{1,2}}\s*[-–—/]\s*\d{{1,2}}\s*{month}", text, re.IGNORECASE)
        or re.search(rf"\b(?:с|от|from)\s+\d{{1,2}}\s*{month}", text, re.IGNORECASE)
        or re.search(rf"\b\d{{1,2}}\s*{month}\w*\s*(?:-|–|—|по|до|to)\s*\d{{1,2}}", text, re.IGNORECASE)
        or re.search(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\s*(?:-|–|—|по|до|to)\s*\d{1,2}[./]\d{1,2}", text, re.IGNORECASE)
    )


def _looks_like_daily_short_term(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"(?:за|в)\s+(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
            re.compile(r"\b(?:посуточн|суточн)", re.IGNORECASE),
            re.compile(r"(?:per|a)\s+(?:night|day)", re.IGNORECASE),
            re.compile(r"(?:₪|nis|шек).{0,32}(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
            re.compile(r"(?:ночь|сутки|сут\.?|день).{0,32}(?:₪|nis|шек)", re.IGNORECASE),
            re.compile(r"(?:₪|nis|шек)\s*/\s*(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
        )
    )


def _looks_like_short_term_listing(listing: Listing) -> bool:
    text = _listing_body_text(listing)
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\bsublet(?:ting)?\b", re.IGNORECASE),
            re.compile(r"\bсаблет\w*\b", re.IGNORECASE),
            re.compile(r"סא?בלט"),
            re.compile(r"\bкраткоср\w*\b", re.IGNORECASE),
            re.compile(r"\bпосуточн\w*\b|\bсуточн\w*\b", re.IGNORECASE),
            re.compile(r"\bна\s+(?:несколько\s+)?(?:дн(?:я|ей)|недел[юьиь]?\w*|месяц(?:а|ев)?)\b", re.IGNORECASE),
            re.compile(r"\bfor\s+(?:a\s+)?(?:few|several|\d+|one|two|three|four|five|six)\s+(?:days?|weeks?|months?)\b", re.IGNORECASE),
            re.compile(r"\b(?:short[\s-]?term|temporary)\b", re.IGNORECASE),
        )
    )


def _listing_body_text(listing: Listing) -> str:
    title = listing.title or ""
    if ":" in title:
        title = title.split(":", 1)[1]
    raw_lines = [
        line
        for line in (listing.raw_text or "").splitlines()
        if not line.startswith("Group:") and not line.startswith("Group URL:")
    ]
    return "\n".join([title, listing.summary or "", "\n".join(raw_lines)])


def _looks_unavailable(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"(?:^|[\s#.])сдан[аоы]?(?:\b|[.!])", re.IGNORECASE),
            re.compile(r"\bуже\s+сдан[аоы]?\b", re.IGNORECASE),
        )
    )


def _looks_like_sale_listing(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\bfor\s+sale\b", re.IGNORECASE),
            re.compile(r"\bto\s+buy\b", re.IGNORECASE),
            re.compile(r"\bbuy/sell\b", re.IGNORECASE),
            re.compile(r"\bלמכירה\b", re.IGNORECASE),
            re.compile(r"\bמכירה\b", re.IGNORECASE),
            re.compile(r"\bпрода[её]тся\b", re.IGNORECASE),
            re.compile(r"\bна\s+продажу\b", re.IGNORECASE),
        )
    )


def _looks_like_non_housing_item(listing: Listing) -> bool:
    text = listing.summary
    if re.search(r"(?:^|\n)\s*(?:חניה|חניון)\s+להשכרה\b", text):
        return True
    if STANDALONE_STORAGE_PATTERN.search(f"{listing.title}\n{text}\n{listing.raw_text}"):
        return True
    # Some feeds label storage units as apartments and omit the original description.
    if (
        listing.area_sqm is not None
        and 0 < listing.area_sqm < 8
        and listing.rooms is not None
        and listing.rooms <= 1.5
        and _looks_like_apartment_listing(listing)
        and not _looks_like_room_rental(listing)
    ):
        return True
    has_item_term = any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\bmattress(?:es)?\b", re.IGNORECASE),
            re.compile(r"\bbed\s+frame\b", re.IGNORECASE),
            re.compile(r"\bfurniture\s+for\s+sale\b", re.IGNORECASE),
            re.compile(r"\bsofa\b", re.IGNORECASE),
            re.compile(r"\bfridge\b", re.IGNORECASE),
            re.compile(r"מיטה", re.IGNORECASE),
            re.compile(r"מזרנים?", re.IGNORECASE),
            re.compile(r"ארגז\s+מצעים", re.IGNORECASE),
        )
    )
    if not has_item_term:
        return False

    return not any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\bapartment\b", re.IGNORECASE),
            re.compile(r"\bflat\b", re.IGNORECASE),
            re.compile(r"\bfor\s+rent\b", re.IGNORECASE),
            re.compile(r"\bלהשכרה\b", re.IGNORECASE),
            re.compile(r"\bדירה\b", re.IGNORECASE),
        )
    )


def _looks_like_room_rental(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    explicit_room_signal = any(
        pattern.search(text)
        for pattern in (
            re.compile(r"(?:^|[·\n])\s*тип:\s*комнат[ауы]?\b", re.IGNORECASE),
            re.compile(r"\broom\s*,\s*\d+(?:[.,]\d+)?\s*rooms?\s+in\b", re.IGNORECASE),
            re.compile(r"\broom\s+in\s+(?:an?\s+)?(?:apartment|flat)\b", re.IGNORECASE),
            re.compile(r"\broom\s+in\s+(?:a\s+)?shared\s+(?:apartment|apt|flat)\b", re.IGNORECASE),
            re.compile(r"\b(?:shared\s+(?:apartment|apt|flat)|flatshare)\b", re.IGNORECASE),
            re.compile(r"\b(?:room|bedroom)\s+(?:available|for\s+rent)\b", re.IGNORECASE),
            re.compile(r"\b(?:looking\s+for|seeking)\s+(?:a\s+)?(?:roommate|flatmate)\b", re.IGNORECASE),
            re.compile(r"\b(?:roommate|flatmate)\s+(?:wanted|needed)\b", re.IGNORECASE),
            re.compile(r"\broom\s+only\b", re.IGNORECASE),
            re.compile(r"\bprivate\s+room\b", re.IGNORECASE),
            re.compile(r"\bсдаются\s+комнаты\b", re.IGNORECASE),
            re.compile(r"\bсаблет\s+комнат[ыау]?\b", re.IGNORECASE),
            re.compile(r"\bкомнат[ауы]?\s+в\s+(?:общей|съемной|съ[её]мной)?\s*квартир", re.IGNORECASE),
            re.compile(r"\bкомнат[аы]\s+в\s+коммунальн", re.IGNORECASE),
            re.compile(r"\b(?:ищем|ищу|нужен|нужна)\s+(?:сосед[а-я]*|руммейт[а-я]*)\b", re.IGNORECASE),
            re.compile(r"\bподселени[еяю]\b", re.IGNORECASE),
            re.compile(r"\bотдельные\s+закрывающиеся\s+комнаты\b", re.IGNORECASE),
            re.compile(r"חדר\s+(?:מרווח\s+)?להשכרה", re.IGNORECASE),
            re.compile(r"להשכרה\s+חדר", re.IGNORECASE),
            re.compile(r"(?:ב)?דירת\s+\d+\s+שותפ", re.IGNORECASE),
            re.compile(r"דירת\s+שותפ", re.IGNORECASE),
            re.compile(r"נשאר(?:ים|ות)?\s+שות", re.IGNORECASE),
            re.compile(r"מחפש(?:ים|ות)?\s+שות", re.IGNORECASE),
        )
    )
    return explicit_room_signal or _looks_like_suspicious_shared_room_price(listing, text)


def _looks_like_suspicious_shared_room_price(listing: Listing, text: str) -> bool:
    if listing.price is None or listing.rooms is None:
        return False
    if listing.city not in CENTRAL_ROOM_PRICE_CITIES:
        return False
    if float(listing.rooms) < 2:
        return False
    if listing.price > 3500:
        return False
    if listing.area_sqm is not None and float(listing.area_sqm) < 55:
        return False
    if not re.search(r"(?:facebook\s+marketplace|source=facebook|original\s+source:\s*facebook)", text, re.IGNORECASE):
        return False
    return True


def _looks_like_divided_apartment(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\b(?:divided|split)\s+(?:apartment|flat|unit)\b", re.IGNORECASE),
            re.compile(r"\bhousing\s+unit\b", re.IGNORECASE),
            re.compile(r"\bunit\s+in\s+(?:a\s+)?(?:house|villa|apartment|flat)\b", re.IGNORECASE),
            re.compile(r"\bдел[её]нк\w*\b", re.IGNORECASE),
            re.compile(r"\bраздел[её]нн\w+\s+квартир\w*\b", re.IGNORECASE),
            re.compile(r"דירה\s+מחולקת", re.IGNORECASE),
            re.compile(r"יחידת\s+דיור", re.IGNORECASE),
        )
    )



def _looks_like_house_listing(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\b(?:house|private\s+house|villa|cottage|duplex)\b", re.IGNORECASE),
            re.compile(r"\b(?:дом|частный\s+дом|коттедж|котедж|вилл[ауы]|дуплекс)\b", re.IGNORECASE),
            re.compile(r"(?:בית\s+פרטי|וילה|קוטג'|דופלקס)", re.IGNORECASE),
        )
    )


def _looks_like_apartment_listing(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        pattern.search(text)
        for pattern in (
            re.compile(r"\bapartment\b", re.IGNORECASE),
            re.compile(r"\bflat\b", re.IGNORECASE),
            re.compile(r"\bквартир[ауы]?\b", re.IGNORECASE),
            re.compile(r"\bדירה\b", re.IGNORECASE),
        )
    )
