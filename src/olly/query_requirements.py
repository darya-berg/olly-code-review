"""Explicit requirements stored in the existing preference lists (no schema change)."""
from __future__ import annotations

import re
from functools import lru_cache

from olly.models import Listing
from olly.listing_conditions import NEW_OR_GOOD_CONDITION, extract_conditions, check_conditions


UNFURNISHED = "без мебели"
CITY_CENTER = "в центре города"
NEW_BUILDING = "новый дом"
STRICT_NEW_BUILDING = "только новый дом"
STREET_PREFIX = "только улица: "
STUDIO_OR_ROOM = "студия или комната"
STRICT_PREFIX = "обязательно: "
STRICT_FEATURES = {
    "мамад": re.compile(r"\bмамад\b|\bmamad\b|ממ[\"״']?ד", re.I),
    "парковка": re.compile(r"парковк\w*|стоянк\w*|\bparking\b|חניה", re.I),
    "лифт": re.compile(r"\bлифт\w*|\belevator\b|מעלית", re.I),
    "балкон": re.compile(r"балкон\w*|\bbalcony\b|מרפסת", re.I),
    "мебель": re.compile(r"с\s+мебелью|\bfurnished\b|מרוהט", re.I),
    "без агента": re.compile(r"без\s+(?:агента|маклера|комиссии)|\bno\s+(?:broker|commission)\b|ללא\s+תיווך", re.I),
}
FURNITURE_REQUEST = re.compile(
    r"без\s+мебели|без\s+меблировки|unfurnished|ללא\s+ריהוט|לא\s+מרוהט"
    r"|с\s+мебелью|(?<!un)\bfurnished\b|(?<!לא )\bמרוהטת?\b", re.I
)
NEGATIVE_FURNITURE = re.compile(r"без\s+мебел|без\s+меблиров|unfurnished|ללא\s+ריהוט|לא\s+מרוהט", re.I)
POSITIVE_FURNITURE = re.compile(r"с\s+мебелью|(?<!un)\bfurnished\b|\bמרוהטת?\b|\bריהוט\s+מלא\b", re.I)
NEW_BUILDING_PATTERN = re.compile(r"\bнов(?:ый|ом)\s+дом(?:е)?\b|\bновострой\w*|\bnew\s+building\b|בניין\s+חדש|בנין\s+חדש", re.I)
CENTER_PATTERN = re.compile(r"\b(?:в\s+)?центр(?:е)?\s+города\b|\bцентр(?:е)?(?=\s*[,.;\n]|$)|\bcity\s+cent(?:er|re)\b|מרכז\s+העיר", re.I)
STREET_PATTERN = re.compile(
    r"\bтолько\s+(?:на\s+)?(?:улиц[аеу]|ул\.)\s+([^,;.\n]+)", re.I
)
# Cross-language spellings of streets cannot be inferred from the city's name.
STREET_ALIASES = (
    ("ниссим алони", "нисим алони", "nissim aloni", "nisim aloni", "aloni nissim", "aloni nisim", "ניסים אלוני", "נסים אלוני", "אלוני ניסים", "אלוני נסים"),
)


def furniture_request(text: str) -> str | None:
    matches = list(FURNITURE_REQUEST.finditer(text))
    if not matches:
        return None
    return UNFURNISHED if NEGATIVE_FURNITURE.search(matches[-1].group()) else "мебель"


@lru_cache(maxsize=1024)
def extract_requirements(text: str) -> tuple[str, ...]:
    preferences = list(extract_conditions(text))
    if furniture_request(text) == UNFURNISHED:
        preferences.append(UNFURNISHED)
        if re.search(r"(?:только|обязательно)\s+без\s+мебел", text, re.I):
            preferences.append(STRICT_PREFIX + UNFURNISHED)
    if CENTER_PATTERN.search(text):
        preferences.append(CITY_CENTER)
        if re.search(r"(?:только|обязательно)\s+(?:в\s+)?центр", text, re.I):
            preferences.append(STRICT_PREFIX + CITY_CENTER)
    for feature, pattern in STRICT_FEATURES.items():
        if re.search(r"\b(?:только|обязательно)\s+(?:с\s+)?(?:" + pattern.pattern + ")", text, re.I):
            preferences.append(STRICT_PREFIX + feature)
    if NEW_BUILDING_PATTERN.search(text) and NEW_OR_GOOD_CONDITION not in preferences:
        strict = re.search(r"только\s+нов(?:ый|ом)\s+дом", text, re.I)
        preferences.append(STRICT_NEW_BUILDING if strict else NEW_BUILDING)
    streets = list(STREET_PATTERN.finditer(text))
    if streets:
        street = re.split(r"\s+(?:до\s+\d|\d+(?:[.,]\d+)?\s*комнат|только\b)", streets[-1].group(1), maxsplit=1, flags=re.I)[0]
        if street.strip():
            preferences.append(STREET_PREFIX + street.strip().casefold())
    return tuple(preferences)


def _normalize(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def _street_matches(street: str, listing: Listing) -> bool:
    wanted = _normalize(street)
    aliases = next((group for group in STREET_ALIASES if wanted in group), (wanted,))
    # Use the address field, not a description that might mention a nearby street.
    address = " " + _normalize(listing.street or "") + " "
    return any(" " + _normalize(alias) + " " in address for alias in aliases)


def check_requirements(preferences: list[str], listing: Listing) -> tuple[list[str], list[tuple[str, str]]]:
    """Return hard rejections and labelled deviations; unknowns are never excellent."""
    rejected: list[str] = []
    deviations: list[tuple[str, str]] = []
    text = "\n".join((listing.title, listing.summary, listing.raw_text))
    for preference in preferences:
        if preference.startswith(STRICT_PREFIX):
            feature = preference[len(STRICT_PREFIX):]
            if feature in {NEW_BUILDING, CITY_CENTER, UNFURNISHED}:
                failures, unknown = check_requirements([feature], listing)
                confirmed = not failures and not unknown
            else:
                pattern = STRICT_FEATURES.get(feature)
                # Textual negatives do not count as confirmation.
                affirmative = re.sub(r"\b(?:без|нет|no|without)\s+\S+|ללא\s+\S+", "", text, flags=re.I)
                confirmed = bool(pattern and (feature in listing.features or pattern.search(affirmative)))
                if pattern and re.search(r"(?:без|нет|no|without|ללא)\s+(?:" + pattern.pattern + ")", text, re.I):
                    confirmed = False
                if feature == "без агента":
                    confirmed = not listing.is_broker and bool(pattern and pattern.search(text))
                if feature == "мебель" and NEGATIVE_FURNITURE.search(text):
                    confirmed = False
            if not confirmed:
                rejected.append("обязательное условие не подтверждено: " + feature)
        elif preference.startswith(STREET_PREFIX):
            if not _street_matches(preference[len(STREET_PREFIX):], listing):
                rejected.append("street not confirmed: " + preference[len(STREET_PREFIX):])
        elif preference in {NEW_BUILDING, STRICT_NEW_BUILDING}:
            affirmative_text = re.sub(r"не\s+новый\s+дом|not\s+(?:a\s+)?new\s+building|לא\s+בניין\s+חדש", "", text, flags=re.I)
            if not NEW_BUILDING_PATTERN.search(affirmative_text) and "новый дом" not in listing.features:
                if preference == STRICT_NEW_BUILDING:
                    rejected.append("new building not confirmed")
                else:
                    deviations.append(("medium", "новый дом не указан"))
        elif preference == CITY_CENTER:
            location = " ".join(filter(None, (listing.neighborhood, listing.district, listing.location)))
            if not CENTER_PATTERN.search(location + "\n" + text) and not re.search(r"центр|מרכז", location, re.I):
                deviations.append(("medium", "расположение в центре города не подтверждено"))
        elif preference == UNFURNISHED:
            if NEGATIVE_FURNITURE.search(text) or UNFURNISHED in listing.features:
                continue
            if "с мебелью" in listing.features or POSITIVE_FURNITURE.search(text):
                rejected.append("furnished listing rejected")
            else:
                deviations.append(("medium", "отсутствие мебели не подтверждено"))
        elif preference == "мебель" and NEGATIVE_FURNITURE.search(text):
            deviations.append(("major", "квартира без мебели"))
    extra_rejected, extra_deviations = check_conditions(preferences, listing)
    return rejected + extra_rejected, deviations + extra_deviations
