from __future__ import annotations

from olly.models import ParsedQuery, PendingSearch


PUBLIC_BETA_CITY_NAMES = [
    "Тель-Авив",
    "Бат-Ям",
    "Рамат-Ган",
    "Гиватаим",
    "Петах-Тиква",
    "Ришон-ле-Цион",
    "Холон",
    "Нетания",
    "Хайфа",
    "Крайот",
    "Иерусалим",
    "Ашдод",
    "Беэр-Шева",
    "Герцлия",
    "Раанана",
    "Кфар-Саба",
    "Реховот",
    "Ашкелон",
    "Хадера",
    "Нагария",
    "Эйлат",
    "Тверия",
]

SUPPORTED_CANONICAL_CITY_NAMES = set(PUBLIC_BETA_CITY_NAMES) | {
    "Кирьят-Ям",
    "Кирьят-Моцкин",
    "Кирьят-Бялик",
    "Кирьят-Ата",
}


def format_public_beta_city_list() -> str:
    return "\n".join(f"{index}. {city}" for index, city in enumerate(PUBLIC_BETA_CITY_NAMES, start=1))


def unsupported_public_beta_cities(query: ParsedQuery | PendingSearch) -> list[str]:
    cities = list(getattr(query, "city_options", []) or [])
    if not cities and getattr(query, "city", None):
        cities = [str(getattr(query, "city"))]
    if not cities:
        return []
    from olly.location_normalization import normalize_location_text
    return [city for city in cities if not normalize_location_text(city).city_id]
