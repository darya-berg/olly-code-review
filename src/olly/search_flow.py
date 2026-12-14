from __future__ import annotations

import json
import random
import re
from dataclasses import replace

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from olly.location_normalization import normalize_location_text
from olly.location_scope import resolve_location_scope
from olly.models import ParsedQuery, PendingSearch, SearchFilter
from olly.parsing import sanitize_room_filters
from olly.query_requirements import CITY_CENTER, UNFURNISHED, STREET_PREFIX, furniture_request
from olly.listing_conditions import JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS, NEW_OR_GOOD_CONDITION, TAMA_COMPLETED


CITY_QUESTIONS = [
    "Где ищем квартиру?",
    "В каком городе смотреть варианты?",
    "Окей, а в каком городе искать?",
    "Запомнил. Теперь скажи город, чтобы я не искал по всему Израилю.",
    "В каком городе запускаем поиск?",
]

BUDGET_QUESTIONS = [
    "Какой максимальный бюджет в месяц?",
    "До какой суммы смотреть варианты?",
    "До какой цены искать?",
    "Скажи бюджет, и я отфильтрую слишком дорогие варианты.",
    "До какой цены искать?",
]

ROOM_QUESTIONS = [
    "Сколько комнат нужно?",
    "На сколько комнат ориентируемся?",
    "1, 2, 3 комнаты или студия?",
    "Сколько комнат будет комфортно?",
    "Окей, а по комнатам что ищем?",
]

ACKNOWLEDGEMENTS = [
    "Запомнил.",
    "Окей, это записал.",
    "Понял, добавил к поиску.",
    "Принял, двигаемся дальше.",
    "Хорошо, это учту.",
]

ANY_ROOMS_PREFERENCE = "любое количество комнат"

CITY_WITHOUT_FORMS = {
    "Ашдод": "Ашдода",
    "Ашкелон": "Ашкелона",
    "Бат-Ям": "Бат-Яма",
    "Беэр-Шева": "Беэр-Шевы",
    "Бней-Брак": "Бней-Брака",
    "Герцлия": "Герцлии",
    "Гиватаим": "Гиватаима",
    "Иерусалим": "Иерусалима",
    "Кфар-Саба": "Кфар-Сабы",
    "Нетания": "Нетании",
    "Петах-Тиква": "Петах-Тиквы",
    "Раанана": "Раананы",
    "Рамат-Ган": "Рамат-Гана",
    "Реховот": "Реховота",
    "Ришон-ле-Цион": "Ришон-ле-Циона",
    "Тель-Авив": "Тель-Авива",
    "Хайфа": "Хайфы",
    "Холон": "Холона",
}


def get_missing_field(parsed_query: ParsedQuery) -> str | None:
    if not has_city_filter(parsed_query):
        return "city"
    if parsed_query.max_price is None:
        return "max_price"
    return None


def missing_field_prompt(field_name: str, seed_text: str) -> str:
    if field_name == "city":
        return _pick(CITY_QUESTIONS, seed_text)
    if field_name == "max_price":
        return _pick(BUDGET_QUESTIONS, seed_text)
    if field_name == "rooms":
        return _pick(ROOM_QUESTIONS, seed_text)
    return "Можешь чуть уточнить поиск?"


def merge_queries(base_query: PendingSearch | ParsedQuery, new_query: ParsedQuery) -> ParsedQuery:
    new_query = sanitize_room_filters(replace(new_query, rooms_options=list(new_query.rooms_options)))
    important_preferences = _merge_lists(
        getattr(base_query, "important_preferences", []),
        new_query.important_preferences,
    )
    if NEW_OR_GOOD_CONDITION in new_query.important_preferences:
        important_preferences = [p for p in important_preferences if p not in {'новый дом','только новый дом',TAMA_COMPLETED} or p in new_query.important_preferences]
    furniture_change = furniture_request(new_query.raw_query)
    if furniture_change:
        opposite = "мебель" if furniture_change == UNFURNISHED else UNFURNISHED
        important_preferences = [p for p in important_preferences if p not in {opposite, "обязательно: " + opposite}]
    if any(p.startswith(STREET_PREFIX) for p in new_query.important_preferences):
        important_preferences = [p for p in important_preferences if not p.startswith(STREET_PREFIX) or p in new_query.important_preferences]
    nice_to_have_preferences = _merge_lists(
        getattr(base_query, "nice_to_have_preferences", []),
        new_query.nice_to_have_preferences,
    )
    free_text_preferences = _merge_text(
        getattr(base_query, "free_text_preferences", None),
        new_query.free_text_preferences,
    )
    new_has_room_filter = has_room_filter(new_query)
    new_has_any_rooms_preference = has_any_rooms_preference(new_query)
    if new_has_room_filter:
        important_preferences = [
            preference
            for preference in important_preferences
            if preference != ANY_ROOMS_PREFERENCE
        ]
    new_city_id = _query_location_city_id(new_query)
    base_city_id = _query_location_city_id(base_query)
    new_changes_city = (
        new_city_id is not None
        and base_city_id is not None
        and new_city_id != base_city_id
    )
    if new_changes_city:
        important_preferences = [p for p in important_preferences if p in new_query.important_preferences
                                 or (not p.startswith(STREET_PREFIX) and p not in {CITY_CENTER, JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS})]

    combined_raw_query = f"{base_query.raw_query} {new_query.raw_query}".strip()
    base_jaffa = (getattr(base_query, 'location_district_id', None) == 'yafo'
                  or getattr(base_query, 'district', None) == 'Яффо'
                  or bool({JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS}.intersection(getattr(base_query, 'important_preferences', []))))
    adding_north = base_jaffa and bool(re.search(r'добав(?:ь|ить).*север\w*\s+бат[ -]?ям', new_query.raw_query, re.I))
    adding_neighbors = base_jaffa and bool(re.search(r'добав(?:ь|ить).*соседн\w*\s+район', new_query.raw_query, re.I))
    if adding_north and JAFFA_OR_NORTH_BAT_YAM not in important_preferences:
        important_preferences.append(JAFFA_OR_NORTH_BAT_YAM)
    if adding_neighbors or (adding_north and JAFFA_WITH_NEIGHBORS in getattr(base_query, 'important_preferences', [])):
        if JAFFA_WITH_NEIGHBORS not in important_preferences:
            important_preferences.append(JAFFA_WITH_NEIGHBORS)
    if adding_neighbors and JAFFA_OR_NORTH_BAT_YAM in getattr(base_query, 'important_preferences', []) and JAFFA_OR_NORTH_BAT_YAM not in important_preferences:
        important_preferences.append(JAFFA_OR_NORTH_BAT_YAM)
    scope_raw_query = new_query.raw_query if new_changes_city else combined_raw_query
    merged_query = ParsedQuery(
        raw_query=scope_raw_query,
        city=new_query.city or base_query.city,
        city_options=new_query.city_options or getattr(base_query, "city_options", []),
        district=new_query.district or (None if new_changes_city else base_query.district),
        district_options=new_query.district_options
        or ([] if new_changes_city else getattr(base_query, "district_options", [])),
        neighborhood=new_query.neighborhood or (None if new_changes_city else getattr(base_query, "neighborhood", None)),
        neighborhood_options=new_query.neighborhood_options
        or ([] if new_changes_city else getattr(base_query, "neighborhood_options", [])),
        location_city_id=new_query.location_city_id or getattr(base_query, "location_city_id", None),
        location_district_id=new_query.location_district_id
        or (None if new_changes_city else getattr(base_query, "location_district_id", None)),
        location_neighborhood_id=new_query.location_neighborhood_id
        or (None if new_changes_city else getattr(base_query, "location_neighborhood_id", None)),
        preferred_city_options=new_query.preferred_city_options
        or ([] if new_changes_city else getattr(base_query, "preferred_city_options", [])),
        preferred_district_options=new_query.preferred_district_options
        or ([] if new_changes_city else getattr(base_query, "preferred_district_options", [])),
        preferred_neighborhood_options=new_query.preferred_neighborhood_options
        or ([] if new_changes_city else getattr(base_query, "preferred_neighborhood_options", [])),
        preferred_location_city_ids=new_query.preferred_location_city_ids
        or ([] if new_changes_city else getattr(base_query, "preferred_location_city_ids", [])),
        preferred_location_district_ids=new_query.preferred_location_district_ids
        or ([] if new_changes_city else getattr(base_query, "preferred_location_district_ids", [])),
        preferred_location_neighborhood_ids=new_query.preferred_location_neighborhood_ids
        or ([] if new_changes_city else getattr(base_query, "preferred_location_neighborhood_ids", [])),
        min_price=new_query.min_price if new_query.min_price is not None else getattr(base_query, "min_price", None),
        max_price=new_query.max_price if new_query.max_price is not None else base_query.max_price,
        rooms=None if new_has_any_rooms_preference else (
            new_query.rooms if new_has_room_filter else base_query.rooms
        ),
        rooms_options=[] if new_has_any_rooms_preference else (
            new_query.rooms_options if new_has_room_filter else getattr(base_query, "rooms_options", [])
        ),
        rooms_min=None if new_has_any_rooms_preference else (
            new_query.rooms_min if new_has_room_filter else getattr(base_query, "rooms_min", None)
        ),
        rooms_max=None if new_has_any_rooms_preference else (
            new_query.rooms_max if new_has_room_filter else getattr(base_query, "rooms_max", None)
        ),
        area_min_sqm=new_query.area_min_sqm if new_query.area_min_sqm is not None else getattr(base_query, "area_min_sqm", None),
        housing_type=new_query.housing_type if new_query.housing_type != "apartment" else getattr(base_query, "housing_type", "apartment"),
        lease_type=new_query.lease_type if new_query.lease_type != "long_term" else getattr(base_query, "lease_type", "long_term"),
        no_broker=new_query.no_broker or base_query.no_broker,
        pets_allowed=new_query.pets_allowed or getattr(base_query, "pets_allowed", False),
        balcony=new_query.balcony or getattr(base_query, "balcony", False),
        furniture=(furniture_change == "мебель") if furniture_change else (new_query.furniture or getattr(base_query, "furniture", False)),
        elevator=new_query.elevator or getattr(base_query, "elevator", False),
        parking=new_query.parking or getattr(base_query, "parking", False),
        mamad=new_query.mamad or getattr(base_query, "mamad", False),
        entry_date=new_query.entry_date or getattr(base_query, "entry_date", None),
        important_preferences=important_preferences,
        nice_to_have_preferences=nice_to_have_preferences,
        free_text_preferences=free_text_preferences,
    )
    return sanitize_room_filters(replace(resolve_location_scope(merged_query), raw_query=combined_raw_query))


def parsed_query_has_signal(parsed_query: ParsedQuery) -> bool:
    return any(
        [
            has_city_filter(parsed_query),
            has_district_filter(parsed_query),
            has_neighborhood_filter(parsed_query),
            has_preferred_location_filter(parsed_query),
            parsed_query.min_price is not None,
            parsed_query.max_price is not None,
            has_room_filter(parsed_query),
            getattr(parsed_query, "housing_type", "apartment") != "apartment",
            parsed_query.area_min_sqm is not None,
            parsed_query.no_broker,
            parsed_query.pets_allowed,
            parsed_query.balcony,
            parsed_query.furniture,
            parsed_query.elevator,
            parsed_query.parking,
            parsed_query.mamad,
            parsed_query.entry_date is not None,
            bool(parsed_query.important_preferences),
            bool(parsed_query.nice_to_have_preferences),
            bool(parsed_query.free_text_preferences),
        ]
    )


def extract_new_facts(before_query: PendingSearch | None, after_query: ParsedQuery) -> list[str]:
    facts: list[str] = []

    if before_query is None or not has_city_filter(before_query):
        city_text = format_city_filter(after_query)
        if city_text:
            facts.append(city_text)

    if before_query is None or (
        not has_room_filter(before_query) and not has_any_rooms_preference(before_query)
    ):
        room_text = format_room_filter(after_query)
        if room_text:
            facts.append(room_text)

    price_text = format_price_filter(after_query)
    if price_text and (
        before_query is None
        or getattr(before_query, "min_price", None) != after_query.min_price
        or before_query.max_price != after_query.max_price
    ):
        facts.append(f"бюджет {price_text}")

    if before_query is None or getattr(before_query, "area_min_sqm", None) is None:
        if after_query.area_min_sqm is not None:
            facts.append(format_area_min_filter(after_query))

    for preference in after_query.important_preferences:
        if preference == ANY_ROOMS_PREFERENCE:
            continue
        if before_query is None or preference not in getattr(before_query, "important_preferences", []):
            facts.append(preference)

    for preference in after_query.nice_to_have_preferences:
        if before_query is None or preference not in getattr(before_query, "nice_to_have_preferences", []):
            facts.append(f"желательно {preference}")

    return facts


def build_partial_reply(
    before_query: PendingSearch | None,
    after_query: ParsedQuery,
    missing_field: str,
) -> str:
    facts = extract_new_facts(before_query, after_query)
    question = missing_field_prompt(missing_field, after_query.raw_query)
    known_required = _known_required_summary(after_query)

    if not facts:
        if known_required:
            return f"✨ Понял: {known_required}.\n\n{question}"
        return f"✨ {question}"

    if len(facts) == 1:
        return f"✨ {_single_fact_reply(facts[0])}\n\n{question}"

    if known_required:
        return f"✨ Понял: {known_required}.\n\n{question}"

    acknowledgement = _pick(ACKNOWLEDGEMENTS, after_query.raw_query)
    joined = ", ".join(facts)
    return f"✨ {acknowledgement}\n\nУже вижу: {joined}.\n\n{question}"


def build_search_started_text(parsed_query: ParsedQuery, *, updated: bool = False) -> str:
    lines = [
        "✨ Обновил поиск. Остальные условия сохранил." if updated else "✨ Отлично, я пошёл искать и буду присылать сюда все подходящие варианты.",
        "",
        f"📍 {_format_started_location_filter(parsed_query)}",
        f"🏠 {format_housing_type(parsed_query)}",
        f"🚪 {format_room_filter(parsed_query)}"
        if has_room_filter(parsed_query) or has_any_rooms_preference(parsed_query)
        else "🚪 Не указано",
        f"💰 {format_price_filter(parsed_query)}" if format_price_filter(parsed_query) else "💰 Не указано",
    ]

    if parsed_query.area_min_sqm is not None:
        lines.append(f"📐 {format_area_min_filter(parsed_query)}")
    if parsed_query.lease_type == "short_term":
        lines.append("📅 Краткосрочная аренда; точные даты нужно подтвердить у владельца")

    extras = collect_extra_preferences(parsed_query)
    preferred_text = format_preferred_location_filter(parsed_query)
    if preferred_text:
        lines.append(f"⭐ В приоритете: {preferred_text}")
    if extras:
        lines.append(f"➕ Дополнительно: {', '.join(extras)}")

    return "\n".join(lines)


def _format_started_location_filter(parsed_query: ParsedQuery) -> str:
    city_options = getattr(parsed_query, "city_options", [])
    if len(city_options) > 1:
        return f"Ищу в: {_join_options(city_options)}"
    return format_city_filter(parsed_query) or "Не указан"


def build_post_launch_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✏️ Изменить", callback_data="edit_search")],
            [InlineKeyboardButton("⏸ Пауза", callback_data="pause_notifications")],
        ]
    )


def build_paused_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("▶️ Возобновить", callback_data="resume_search")],
        ]
    )


def collect_extra_preferences(parsed_query: ParsedQuery) -> list[str]:
    extras: list[str] = []
    neighborhood_text = format_neighborhood_filter(parsed_query)
    if neighborhood_text:
        extras.append(neighborhood_text)
    else:
        district_text = format_district_filter(parsed_query)
        if district_text:
            extras.append(district_text)
    extras.extend(
        _format_extra_preference(preference)
        for preference in parsed_query.important_preferences
        if preference not in {ANY_ROOMS_PREFERENCE, "саблет"}
    )
    extras.extend(f"желательно {item}" for item in parsed_query.nice_to_have_preferences)
    if parsed_query.free_text_preferences:
        extras.append(_format_extra_preference(parsed_query.free_text_preferences))
    return _merge_lists([], extras)


def _format_extra_preference(preference: str) -> str:
    normalized_exclusion = _format_city_exclusion_preference(preference)
    if normalized_exclusion:
        return normalized_exclusion
    return preference


def _format_city_exclusion_preference(preference: str) -> str | None:
    cleaned = preference.strip().strip(".")
    match = re.match(r"^(?:exclude|excluding|without|not)\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if not match:
        match = re.match(r"^(?:без|кроме)\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if not match:
        return None

    location = normalize_location_text(match.group(1))
    if not location.city_id or not location.city:
        return None
    return f"без {_city_without_form(location.city)}"


def _city_without_form(city: str) -> str:
    return CITY_WITHOUT_FORMS.get(city, city)


def format_housing_type(query: PendingSearch | ParsedQuery) -> str:
    if is_short_term_search(query):
        return "саблет/краткосрок"
    housing_type = getattr(query, "housing_type", "apartment")
    if housing_type == "room":
        return "комната в общей квартире"
    if housing_type == "house":
        return "дом"
    if getattr(query, "rooms", None) == 1:
        return "квартира/студия"
    return "квартира" if has_room_filter(query) else "квартира/студия"


def format_price(value: int | None) -> str:
    if value is None:
        return "не указан"
    return format_price_value(value)


def format_price_filter(query: ParsedQuery | PendingSearch | SearchFilter) -> str | None:
    min_price = getattr(query, "min_price", None)
    max_price = query.max_price
    if min_price is not None and max_price is not None:
        return f"от {format_price_value(min_price)} до {format_price_value(max_price)}"
    if min_price is not None:
        return f"от {format_price_value(min_price)}"
    if max_price is not None:
        return f"до {format_price_value(max_price)}"
    return None


def format_price_value(value: int | None) -> str:
    if value is None:
        return "не указан"
    return f"{value:,}".replace(",", " ") + " ₪"


def format_rooms(value: float | None) -> str:
    if value is None:
        return "не указаны"
    if float(value).is_integer():
        return str(int(value))
    return str(value).replace(".0", "")


def format_room_count(value: float | None) -> str:
    display = format_rooms(value)
    if value is None or not float(value).is_integer():
        return f"{display} комнаты"
    integer = int(value)
    if integer == 1:
        return f"{display} комната"
    if 2 <= integer <= 4:
        return f"{display} комнаты"
    return f"{display} комнат"


def has_city_filter(query: PendingSearch | ParsedQuery) -> bool:
    return bool(getattr(query, "city_options", [])) or getattr(query, "city", None) is not None


def has_district_filter(query: PendingSearch | ParsedQuery) -> bool:
    return bool(getattr(query, "district_options", [])) or getattr(query, "district", None) is not None or getattr(query, "location_district_id", None) is not None


def has_neighborhood_filter(query: PendingSearch | ParsedQuery) -> bool:
    return bool(getattr(query, "neighborhood_options", [])) or getattr(query, "neighborhood", None) is not None or getattr(query, "location_neighborhood_id", None) is not None


def has_preferred_location_filter(query: PendingSearch | ParsedQuery) -> bool:
    return bool(
        getattr(query, "preferred_city_options", [])
        or getattr(query, "preferred_district_options", [])
        or getattr(query, "preferred_neighborhood_options", [])
        or getattr(query, "preferred_location_city_ids", [])
        or getattr(query, "preferred_location_district_ids", [])
        or getattr(query, "preferred_location_neighborhood_ids", [])
    )


def format_city_filter(query: PendingSearch | ParsedQuery) -> str | None:
    city_options = getattr(query, "city_options", [])
    if city_options:
        return _join_options(city_options)
    return getattr(query, "city", None)


def format_district_filter(query: PendingSearch | ParsedQuery) -> str | None:
    district_options = getattr(query, "district_options", [])
    if district_options:
        prefix = "районы" if len(district_options) > 1 else "район"
        return f"{prefix} {_join_options(district_options)}"
    district = getattr(query, "district", None)
    if district:
        return f"район {district}"
    return None


def format_neighborhood_filter(query: PendingSearch | ParsedQuery) -> str | None:
    neighborhood_options = getattr(query, "neighborhood_options", [])
    if neighborhood_options:
        prefix = "районы" if len(neighborhood_options) > 1 else "район"
        return f"{prefix} {_join_options(neighborhood_options)}"
    neighborhood = getattr(query, "neighborhood", None)
    if neighborhood:
        return f"район {neighborhood}"
    return None


def format_preferred_location_filter(query: PendingSearch | ParsedQuery) -> str | None:
    parts: list[str] = []
    parts.extend(getattr(query, "preferred_city_options", []))
    parts.extend(getattr(query, "preferred_district_options", []))
    parts.extend(getattr(query, "preferred_neighborhood_options", []))
    return _join_options(_merge_lists([], parts)) if parts else None


def has_room_filter(query: PendingSearch | ParsedQuery) -> bool:
    return bool(getattr(query, "rooms_options", [])) or getattr(query, "rooms_min", None) is not None or getattr(query, "rooms_max", None) is not None or getattr(query, "rooms", None) is not None


def has_any_rooms_preference(query: PendingSearch | ParsedQuery) -> bool:
    return ANY_ROOMS_PREFERENCE in getattr(query, "important_preferences", [])


def is_short_term_search(query: PendingSearch | ParsedQuery | SearchFilter) -> bool:
    return getattr(query, "lease_type", "long_term") == "short_term" or "саблет" in getattr(query, "important_preferences", [])


def format_room_filter(query: PendingSearch | ParsedQuery) -> str | None:
    if has_any_rooms_preference(query):
        return "любые комнаты"

    rooms_options = getattr(query, "rooms_options", [])
    rooms_min = getattr(query, "rooms_min", None)
    rooms_max = getattr(query, "rooms_max", None)
    rooms = getattr(query, "rooms", None)

    if rooms_options:
        values = ", ".join(format_rooms(value) for value in rooms_options)
        return f"{values} комнаты"
    if rooms_min is not None and rooms_max is not None:
        return f"{format_rooms(rooms_min)}-{format_rooms(rooms_max)} комнаты"
    if rooms_min is not None:
        return f"от {format_rooms(rooms_min)} комнат"
    if rooms_max is not None:
        return f"до {format_rooms(rooms_max)} комнат"
    if rooms is not None:
        return format_room_count(rooms)
    return None


def format_area_min_filter(query: PendingSearch | ParsedQuery) -> str:
    return f"от {format_sqm(getattr(query, 'area_min_sqm', None))}"


def format_sqm(value: float | None) -> str:
    if value is None:
        return "не указано"
    if float(value).is_integer():
        return f"{int(value)} м²"
    return f"{str(value).replace('.0', '')} м²"


def serialize_list(values: list[str]) -> str:
    return json.dumps(values, ensure_ascii=False)


def deserialize_list(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except json.JSONDecodeError:
        return []
    if isinstance(loaded, list):
        return [str(item) for item in loaded]
    return []


def serialize_float_list(values: list[float]) -> str:
    return json.dumps(values, ensure_ascii=False)


def deserialize_float_list(value: str | None) -> list[float]:
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    result: list[float] = []
    for item in loaded:
        try:
            result.append(float(item))
        except (TypeError, ValueError):
            continue
    return result


def _pick(pool: list[str], seed_text: str) -> str:
    if not seed_text:
        return random.choice(pool)
    return pool[sum(ord(ch) for ch in seed_text) % len(pool)]


def _merge_lists(left: list[str], right: list[str]) -> list[str]:
    merged: list[str] = []
    for value in left + right:
        if value and value not in merged:
            merged.append(value)
    return merged


def _query_location_city_id(query: PendingSearch | ParsedQuery) -> str | None:
    location_city_id = getattr(query, "location_city_id", None)
    if location_city_id:
        return location_city_id
    city = getattr(query, "city", None)
    if not city:
        return None
    return normalize_location_text(city).city_id


def _merge_text(left: str | None, right: str | None) -> str | None:
    if left and right and right not in left:
        return f"{left}; {right}"
    return right or left


def _single_fact_reply(fact: str) -> str:
    if fact.startswith("бюджет "):
        return f"{fact.capitalize()} записал."
    if " или " in fact and "район" not in fact:
        return f"{fact} записал."
    if "комнат" in fact or "комнаты" in fact or "комната" in fact:
        return f"Окей, {fact} запомнил."
    if "м²" in fact:
        return f"Окей, {fact} запомнил."
    if fact.startswith("желательно "):
        return f"{fact.capitalize()} тоже учту."
    if fact.startswith("без агента"):
        return "Понял, без агента учту."
    if fact.startswith("можно с питомцами"):
        return "Окей, можно с питомцами учту."
    return f"{fact} записал."


def _known_required_summary(parsed_query: ParsedQuery) -> str:
    parts: list[str] = []
    city_text = format_city_filter(parsed_query)
    if city_text:
        parts.append(city_text)
    price_text = format_price_filter(parsed_query)
    if price_text:
        parts.append(price_text)
    room_text = format_room_filter(parsed_query)
    if room_text:
        parts.append(room_text)
    if parsed_query.area_min_sqm is not None:
        parts.append(format_area_min_filter(parsed_query))
    return ", ".join(parts)


def _join_options(values: list[str]) -> str:
    if len(values) <= 2:
        return " или ".join(values)
    return ", ".join(values[:-1]) + f" или {values[-1]}"
