from __future__ import annotations

import re

from olly.config import env_float
from olly.models import ParsedQuery
from olly.query_requirements import UNFURNISHED, STUDIO_OR_ROOM, extract_requirements, furniture_request
from olly.location_normalization import aliases_for_legacy_city, normalize_location_text
from olly.location_scope import resolve_location_scope
from olly.normalization import DISTRICT_ALIASES, fuzzy_city_options, normalize_district


DEFAULT_USD_TO_ILS_RATE = env_float("OLLY_USD_TO_ILS_RATE", 3.0)
DAILY_BUDGET_MONTHLY_MULTIPLIER = 30
MAX_REASONABLE_ROOM_COUNT = 10.0

GUSH_DAN_CITY_OPTIONS = [
    "Тель-Авив",
    "Рамат-Ган",
    "Гиватаим",
    "Бат-Ям",
    "Холон",
    "Ришон-ле-Цион",
    "Герцлия",
    "Раанана",
    "Кфар-Саба",
]
CENTRAL_CORRIDOR_CITY_OPTIONS = [
    "Реховот",
    "Ришон-ле-Цион",
    "Холон",
    "Бат-Ям",
    "Тель-Авив",
    "Рамат-Ган",
    "Гиватаим",
    "Петах-Тиква",
    "Герцлия",
    "Раанана",
    "Кфар-Саба",
    "Нетания",
]
ROOM_WORDS = {
    "трешка": 3.0,
    "трёшка": 3.0,
    "трешку": 3.0,
    "трёшку": 3.0,
    "двушка": 2.0,
    "двушку": 2.0,
    "одна": 1.0,
    "однокомнатную": 1.0,
    "однокомнатная": 1.0,
    "две": 2.0,
    "двухкомнатную": 2.0,
    "двухкомнатная": 2.0,
    "три": 3.0,
    "трехкомнатную": 3.0,
    "трёхкомнатную": 3.0,
    "трехкомнатная": 3.0,
    "трёхкомнатная": 3.0,
}

STUDIO_PATTERN = re.compile(r"\b(?:студи(?:я|ю|и|ей|е)|студя|studio)\b", re.IGNORECASE)

ROOMS_PATTERNS = [
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*[хx]\s*[- ]?\s*комнат\w*", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*(?:room|rooms)\b", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*(?:комнат\w*|комн\w*)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*к\b", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*חד[׳']?\b", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*חדר(?:ים)?", re.IGNORECASE),
]

BEDROOMS_PATTERNS = [
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*(?:спал\w*)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*(?:bed|beds|bedroom|bedrooms)\b", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*חדרי\s+שינה", re.IGNORECASE),
]
BEDROOMS_RANGE_PATTERNS = [
    re.compile(r"(?:от|from)\s*(\d+(?:[.,]\d+)?)\s*(?:до|-|–|—|to)\s*(\d+(?:[.,]\d+)?)\s*(?:спал\w*|bedrooms?|beds?)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:спал\w*|bedrooms?|beds?)", re.IGNORECASE),
]
ADDITIONAL_BEDROOM_PATTERNS = [
    re.compile(r"\bחדר\s+מאסטר\b", re.IGNORECASE),
]

ROOMS_LIST_PATTERNS = [
    re.compile(
        r"((?:\d+(?:[.,]\d+)?\s*(?:,\s+|/|или|or|и)\s*)+\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms|חדר(?:ים)?)",
        re.IGNORECASE,
    ),
]

ROOMS_RANGE_PATTERNS = [
    re.compile(r"(?:от|from)\s*(\d+(?:[.,]\d+)?)\s*(?:до|-|–|—|to)\s*(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)?", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)", re.IGNORECASE),
]

ROOMS_MIN_PATTERNS = [
    re.compile(r"(?:не\s+меньше|не\s+менее|минимум|at\s+least|min(?:imum)?)\s*(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)", re.IGNORECASE),
    re.compile(r"(?:от|from)\s*(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)\s+(?:и\s+)?(?:больше|выше|плюс|more|plus)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*\+\s*(?:комнат\w*|комн\w*|room|rooms)?", re.IGNORECASE),
]

ROOMS_MAX_PATTERNS = [
    re.compile(r"(?:до|up to|max(?:imum)?|максимум)\s*(\d+(?:[.,]\d+)?)\s*(?:комнат\w*|комн\w*|room|rooms)", re.IGNORECASE),
]

PRICE_AMOUNT_PATTERN = r"(\d{1,3}(?:[,\s.]\d{3})+|\d{3,6}|\d+(?:[.,]\d+)?)"

PRICE_PATTERNS = [
    re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*(?:k|к)\b", re.IGNORECASE),
    re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*(?:тыс\.?|тысяч[аи]?|thousand)\b", re.IGNORECASE),
    re.compile(rf"(?:₪|nis|ils|שח|ש\"ח|ש״ח)\s*{PRICE_AMOUNT_PATTERN}", re.IGNORECASE),
    re.compile(rf"(?:\bдо\b|не\s+(?:дороже|выше|больше|более)|up to|under|less than|budget|бюджет|цена|потолок|max(?:imum)?|максимум)\s*{PRICE_AMOUNT_PATTERN}", re.IGNORECASE),
    re.compile(rf"{PRICE_AMOUNT_PATTERN}\s*(?:максимум|₪|nis|ils|shekels|שח|ש\"ח|ש״ח|шек|шекелей)\b", re.IGNORECASE),
]
DAILY_USD_PRICE_PATTERNS = [
    re.compile(
        rf"(?:\bдо\b|up to|under|budget|бюджет|цена|price|max(?:imum)?|максимум)?\s*\$\s*{PRICE_AMOUNT_PATTERN}\s*(?:в\s+сутки|за\s+сутки|/сут(?:ки)?|сутки|в\s+день|за\s+день|per\s+day|a\s+day|daily)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:\bдо\b|up to|under|budget|бюджет|цена|price|max(?:imum)?|максимум)?\s*{PRICE_AMOUNT_PATTERN}\s*(?:usd|dollars?|\$)\s*(?:в\s+сутки|за\s+сутки|/сут(?:ки)?|сутки|в\s+день|за\s+день|per\s+day|a\s+day|daily)\b",
        re.IGNORECASE,
    ),
]
PRICE_UNIT_PATTERN = r"(?:₪|nis|ils|שח|ש\"ח|ש״ח|шек(?:елей)?|k\b|к\b|тыс\.?|тысяч[аи]?|thousand)?"
PRICE_HINT_PATTERN = r"(?:\bдо\b|budget|бюджет|цена|price|потолок|max(?:imum)?|максимум|примерно|около|в\s+районе|around|about)"
PRICE_RANGE_SEPARATOR_PATTERN = r"(?:-|–|—|/|to)"
PRICE_RANGE_PATTERNS = [
    re.compile(
        rf"(?:\bот\b|from)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*(?:\bдо\b|{PRICE_RANGE_SEPARATOR_PATTERN})\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:{PRICE_HINT_PATTERN})\D{{0,24}}{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*{PRICE_RANGE_SEPARATOR_PATTERN}\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*(?:-|–|—|to)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\b",
        re.IGNORECASE,
    ),
]
EXPLICIT_MIN_PRICE_PATTERNS = [
    re.compile(
        rf"(?:\bот\b|from)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*(?:\bдо\b|-|–|—|to)\s*{PRICE_AMOUNT_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*(?:-|–|—|to)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"не\s+(?:показывай|показывать|присылай|присылать|отправляй|отправлять)\D{{0,40}}(?:дешевле|ниже)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:дешевле|ниже)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\D{{0,40}}не\s+(?:показывай|показывать|присылай|присылать|отправляй|отправлять)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:не\s+(?:дешевле|ниже|меньше|менее)|минимум|min(?:imum)?|at\s+least|from)\s*{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{PRICE_AMOUNT_PATTERN}\s*{PRICE_UNIT_PATTERN}\s*(?:и\s+)?(?:дороже|выше|больше|plus)",
        re.IGNORECASE,
    ),
]

AREA_MIN_PATTERNS = [
    re.compile(r"(?:не\s+меньше|не\s+менее|минимум|от|from|at\s+least|min(?:imum)?)\s*(\d+(?:[.,]\d+)?)\s*(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\b", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*\+\s*(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\b", re.IGNORECASE),
    re.compile(r"(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\s*(\d+(?:[.,]\d+)?)\s*\+", re.IGNORECASE),
]

ENTRY_DATE_PATTERNS = [
    re.compile(r"\bсейчас\b", re.IGNORECASE),
    re.compile(r"\bнемедленно\b", re.IGNORECASE),
    re.compile(r"\b(?:с|from)\s+(?:\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:с|from)\s+\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря|january|february|march|april|may|june|july|august|september|october|november|december)(?:\s+\d{2,4})?\b",
        re.IGNORECASE,
    ),
]
ENTRY_DATE_WORD_MONTH_PATTERN = re.compile(
    r"\b(?:с|from)\s+(\d{1,2})\s+"
    r"(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)"
    r"(?:\s+(\d{2,4}))?\b",
    re.IGNORECASE,
)
ENTRY_DATE_NUMERIC_PATTERN = re.compile(
    r"\b(?:с|from)\s+(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?\b",
    re.IGNORECASE,
)
ENTRY_MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

NO_BROKER_PATTERNS = [
    re.compile(r"без\s+комисси\w*|\bno\s+commission\b", re.IGNORECASE),
    re.compile(r"\bno broker\b", re.IGNORECASE),
    re.compile(r"\bno agent\b", re.IGNORECASE),
    re.compile(r"\bno realtor\b", re.IGNORECASE),
    re.compile(r"\bowner only\b", re.IGNORECASE),
    re.compile(r"\bdirect\s+from\s+owner\b", re.IGNORECASE),
    re.compile(r"\bprivate\s+owner\b", re.IGNORECASE),
    re.compile(r"без\s+(?:маклера|брокера|риэлтора|риелтора|агента|посредник(?:а|ов))", re.IGNORECASE),
    re.compile(r"от\s+(?:хозяина|собственника|владельца)", re.IGNORECASE),
    re.compile(r"(?:לא\s+מתיווך|ללא\s+תיווך|(?<![\w\u0590-\u05FF])פרטי(?![\w\u0590-\u05FF]))", re.IGNORECASE),
]

PETS_PATTERNS = [
    re.compile(r"можно\s+с\s+(?:собакой|котом|кошкой)", re.IGNORECASE),
    re.compile(r"с\s+животн", re.IGNORECASE),
    re.compile(r"\bpet friendly\b", re.IGNORECASE),
]

BALCONY_PATTERNS = [
    re.compile(r"желательно\s+балкон", re.IGNORECASE),
    re.compile(r"\bбалкон[а-яё]*", re.IGNORECASE),
    re.compile(r"\bbalcony\b", re.IGNORECASE),
    re.compile(r"\bמרפסת\b", re.IGNORECASE),
]

FURNITURE_PATTERNS = [
    re.compile(r"\bмебел", re.IGNORECASE),
    re.compile(r"\bfurnished\b", re.IGNORECASE),
]

ELEVATOR_PATTERNS = [
    re.compile(r"\bлифт[а-яё]*\b", re.IGNORECASE),
    re.compile(r"\belevator\b", re.IGNORECASE),
    re.compile(r"\bמעלית\b", re.IGNORECASE),
]

PARKING_PATTERNS = [
    re.compile(r"\bпарковк", re.IGNORECASE),
    re.compile(r"\bparking\b", re.IGNORECASE),
    re.compile(r"\bחניה\b", re.IGNORECASE),
]

MAMAD_PATTERNS = [
    re.compile(r"\bмамад(?:а|е|ом|у)?\b", re.IGNORECASE),
    re.compile(r"\bмама\s+дом\b", re.IGNORECASE),
    re.compile(r"\bзащищ[её]нн(?:ая|ую|ой)\s+комнат\w*\b", re.IGNORECASE),
    re.compile(r"\bбомбоубежищ\w*\b", re.IGNORECASE),
    re.compile(r"\bубежищ\w*\b", re.IGNORECASE),
    re.compile(r"\bmamad\b", re.IGNORECASE),
    re.compile(r"\bsafe room\b", re.IGNORECASE),
    re.compile(r"\bprotected room\b", re.IGNORECASE),
    re.compile(r"\bbomb shelter\b", re.IGNORECASE),
    re.compile(r'ממ["״׳\']ד', re.IGNORECASE),
    re.compile(r"(?<![\u0590-\u05FF])ממד(?![\u0590-\u05FF])", re.IGNORECASE),
    re.compile(r"\bמרחב\s+מוגן\b", re.IGNORECASE),
]

MAMAK_PATTERNS = [
    re.compile(r"\bмамак\b", re.IGNORECASE),
    re.compile(r"\bмамк\b", re.IGNORECASE),
    re.compile(r"\bmamak\b", re.IGNORECASE),
    re.compile(r"\bmamk\b", re.IGNORECASE),
    re.compile(r"\bmmc\b", re.IGNORECASE),
    re.compile(r'ממ["״׳\']ק', re.IGNORECASE),
    re.compile(r"(?<![\u0590-\u05FF])ממק(?![\u0590-\u05FF])", re.IGNORECASE),
]

MIKLAT_PATTERNS = [
    re.compile(r"\bмиклат\w*\b", re.IGNORECASE),
    re.compile(r"\bmiklat\b", re.IGNORECASE),
    re.compile(r"\bמקלט\b", re.IGNORECASE),
]

STORAGE_PATTERNS = [
    re.compile(r"\bstorage\b", re.IGNORECASE),
    re.compile(r"\bмахсан\b", re.IGNORECASE),
    re.compile(r"\bמחסן\b", re.IGNORECASE),
]

SHORT_TERM_RENTAL_PATTERNS = [
    re.compile(r"\bна\s+(?:\d+|один|одну|два|две|три|четыре|пять|шесть)\s+(?:месяц(?:а|ев)?|недел[юиь]|дн(?:я|ей)|сут(?:ки|ок))\b", re.IGNORECASE),
    re.compile(r"\bsublet\b", re.IGNORECASE),
    re.compile(r"\bсаблет\w*\b", re.IGNORECASE),
    re.compile(r"\bсабле\b", re.IGNORECASE),
    re.compile(r"\bкраткосрок\w*\b", re.IGNORECASE),
    re.compile(r"\bкраткосрочн\w*\b", re.IGNORECASE),
    re.compile(r"\bне\s+долгосрочн\w*\s+аренд\w*\b", re.IGNORECASE),
    re.compile(r"\bна\s+\d+\s*[-–—]\s*\d+\s+месяц(?:а|ев)?\b", re.IGNORECASE),
    re.compile(r"\bна\s+(?:несколько|пару)\s+месяц(?:а|ев)?\b", re.IGNORECASE),
    re.compile(r"\bfor\s+(?:a\s+)?(?:few|several|\d+|one|two|three|four|five|six)\s+months?\b", re.IGNORECASE),
    re.compile(r"\bסא?בלט\b", re.IGNORECASE),
]

NEAR_SEA_PATTERNS = [
    re.compile(r"(?:возле|рядом\s+с|около|у)\s+мор(?:я|е|ем)\b", re.IGNORECASE),
    re.compile(r"\bnear\s+(?:the\s+)?(?:sea|beach)\b", re.IGNORECASE),
]

NOT_OLD_APARTMENT_PATTERNS = [
    re.compile(r"не\s+(?:совсем\s+)?стар(?:ую|ая|ое|ый)\s+квартир\w*", re.IGNORECASE),
    re.compile(r"не\s+убит(?:ую|ая|ое|ый)\s+квартир\w*", re.IGNORECASE),
]

NEAR_UNIVERSITY_PATTERNS = [
    re.compile(r"(?:возле|рядом\s+с|около|у)\s+университет\w*", re.IGNORECASE),
    re.compile(r"\bnear\s+(?:the\s+)?university\b", re.IGNORECASE),
]

ROOM_HOUSING_PATTERNS = [
    re.compile(r"\b(?:ищу|нужна|нужен|снять|сниму|найти|хочу)\s+(?:себе\s+)?комнат[ау]\b", re.IGNORECASE),
    re.compile(r"\bкомнат[ау]\s+(?:в|у)\s+(?:общей|съёмной|съемной|shared|коммунальн\w*)", re.IGNORECASE),
    re.compile(r"\b(?:сосед[аи]?|соседк[аи]?|руммейт[аы]?|roommate)s?\b", re.IGNORECASE),
    re.compile(r"\b(?:private\s+room|room\s+only|room\s+in\s+(?:a\s+)?shared\s+(?:apartment|flat)|looking\s+for\s+(?:a\s+)?room)\b", re.IGNORECASE),
    re.compile(r"\bshared\s+(?:apartment|flat)\b", re.IGNORECASE),
    re.compile(r"חדר\s+בדירת\s+שותפים", re.IGNORECASE),
]


NO_DIVIDED_APARTMENT_PATTERNS = [
    re.compile(r"\bне\s+дел[её]нк\w*\b", re.IGNORECASE),
    re.compile(r"\bбез\s+дел[её]нок\b", re.IGNORECASE),
    re.compile(r"\bне\s+раздел[её]нн\w*\s+квартир\w*\b", re.IGNORECASE),
    re.compile(r"\b(?:not|no)\s+(?:a\s+)?(?:divided|split)\s+(?:apartment|flat|unit)\b", re.IGNORECASE),
    re.compile(r"\bотдельн\w+\s+квартир\w+[^.\n,;]*(?:не\s+дел[её]нк\w*|без\s+дел[её]нок)\b", re.IGNORECASE),
]


HOUSE_HOUSING_PATTERNS = [
    re.compile(r"\b(?:ищу|нужен|нужна|хочу|снять|сниму|найти)\s+(?:частный\s+)?дом\b", re.IGNORECASE),
    re.compile(r"\bдом\s+(?:а|,?\s*но)\s+не\s+квартир", re.IGNORECASE),
    re.compile(r"\bне\s+квартир[ау]?\b.*\bдом\b", re.IGNORECASE),
    re.compile(r"\b(?:house|private\s+house|villa|cottage|duplex)\b", re.IGNORECASE),
    re.compile(r"\b(?:בית\s+פרטי|וילה|קוטג'|דופלקס)\b", re.IGNORECASE),
]

GARDEN_APARTMENT_PATTERNS = [
    re.compile(r"\bквартир[ауые]?\s+с\s+(?:садом|двором|гарденом)\b", re.IGNORECASE),
    re.compile(r"\bgarden\s+(?:apartment|flat)\b", re.IGNORECASE),
    re.compile(r"\b(?:сад|двор|garden|yard)\b", re.IGNORECASE),
]

FLEXIBLE_HOUSE_OR_APARTMENT_PATTERNS = [
    re.compile(r"\bдом\s+или\s+квартир", re.IGNORECASE),
    re.compile(r"\bдом\s*[,/]\s*квартир", re.IGNORECASE),
    re.compile(r"\bдом\b\s*[,/]\s*(?:или\s+)?квартир", re.IGNORECASE),
    re.compile(r"\bквартир\w*\s+или\s+дом\b", re.IGNORECASE),
    re.compile(r"\bквартир\w*\s*[,/]\s*дом\b", re.IGNORECASE),
    re.compile(r"\b(?:house|private\s+house)\s+or\s+(?:apartment|flat)\b", re.IGNORECASE),
]


def parse_query(raw_query: str) -> ParsedQuery:
    normalized = raw_query.strip()
    lowered = normalized.lower()

    location = normalize_location_text(lowered)
    city_options = _extract_city_options(lowered)
    regional_city_options = _extract_regional_city_options(lowered)
    if regional_city_options:
        city_options = regional_city_options
    excluded_city_options = _extract_excluded_city_options(lowered)
    if excluded_city_options:
        city_options = [city for city in city_options if city not in excluded_city_options]
    district_options = _extract_district_options(lowered)
    neighborhood_options: list[str] = []
    if location.city and location.city not in city_options and location.city not in excluded_city_options:
        city_options.insert(0, location.city)
    if location.district and location.district not in district_options:
        district_options.insert(0, location.district)
    if location.neighborhood:
        neighborhood_options.append(location.neighborhood)
    city = city_options[0] if city_options else None
    district = district_options[0] if district_options else None
    neighborhood = neighborhood_options[0] if neighborhood_options else None
    if len(city_options) > 1 and district:
        district = None
        district_options = []
        neighborhood = None
        neighborhood_options = []
    city_location = normalize_location_text(city) if city and not location.city_id else None
    if district and city is None:
        city = "Тель-Авив"
        city_options = ["Тель-Авив"]
        city_location = normalize_location_text(city)
    location_city_id = location.city_id or (city_location.city_id if city_location else None)
    if regional_city_options and len(city_options) > 1 and not district and not neighborhood:
        location_city_id = None
    location_district_id = location.district_id if district else None
    location_neighborhood_id = location.neighborhood_id if neighborhood else None

    important_preferences: list[str] = []
    nice_to_have_preferences: list[str] = []

    pets_allowed = _has_any(PETS_PATTERNS, lowered)
    if pets_allowed:
        important_preferences.append("можно с питомцами")

    no_broker = _has_any(NO_BROKER_PATTERNS, lowered)
    if no_broker:
        important_preferences.append("без агента")

    if _has_any(NO_DIVIDED_APARTMENT_PATTERNS, lowered):
        important_preferences.append("не деленка")

    balcony_match = _first_match(BALCONY_PATTERNS, lowered)
    balcony = balcony_match is not None
    if balcony_match:
        if "желательно" in balcony_match.group(0).lower():
            nice_to_have_preferences.append("балкон")
        else:
            important_preferences.append("балкон")

    furniture = _has_any(FURNITURE_PATTERNS, lowered) and furniture_request(lowered) != UNFURNISHED
    if furniture:
        important_preferences.append("мебель")
    important_preferences.extend(extract_requirements(normalized))

    elevator = _has_any(ELEVATOR_PATTERNS, lowered)
    if elevator:
        important_preferences.append("лифт")

    parking = _has_any(PARKING_PATTERNS, lowered)
    if parking:
        important_preferences.append("парковка")

    optional_mamad = _has_optional_mamad(lowered)
    mamad = _has_any(MAMAD_PATTERNS, lowered) and not optional_mamad
    if mamad:
        important_preferences.append("мамад")

    if _has_any(MAMAK_PATTERNS, lowered):
        important_preferences.append("мамак")

    if _has_any(MIKLAT_PATTERNS, lowered):
        important_preferences.append("миклат")

    if _has_any(STORAGE_PATTERNS, lowered):
        important_preferences.append("махсан")

    lease_type = "short_term" if _has_any(SHORT_TERM_RENTAL_PATTERNS, lowered) else "long_term"

    daily_usd_budget = _extract_daily_usd_budget(lowered)
    free_text_preferences = _extract_free_text_preferences(lowered)
    if daily_usd_budget is not None:
        free_text_preferences = _merge_free_text_preferences(
            free_text_preferences,
            f"до ~{daily_usd_budget[1]} ₪/сутки",
        )
    if optional_mamad:
        free_text_preferences = _merge_free_text_preferences(free_text_preferences, "мамад необязателен")

    wants_flexible_house_or_apartment = _has_any(FLEXIBLE_HOUSE_OR_APARTMENT_PATTERNS, lowered)
    wants_garden_apartment = _has_any(GARDEN_APARTMENT_PATTERNS, lowered)
    if wants_garden_apartment:
        important_preferences.append("квартира с садом/двором")

    if _has_any(ROOM_HOUSING_PATTERNS, lowered):
        housing_type = "room"
    elif _has_any(HOUSE_HOUSING_PATTERNS, lowered) and not wants_flexible_house_or_apartment:
        housing_type = "house"
    else:
        housing_type = "apartment"
    if housing_type == "room":
        important_preferences.append("комната в общей квартире")
    elif housing_type == "house":
        important_preferences.append("дом, не квартира")
    elif wants_flexible_house_or_apartment:
        nice_to_have_preferences.append("дом или квартира")
    if re.search(r"студи\w*\s+или\s+комнат\w*", lowered):
        housing_type = "apartment"
        important_preferences.append(STUDIO_OR_ROOM)

    entry_date = _extract_entry_date(lowered)
    if entry_date:
        important_preferences.append(f"въезд: {entry_date}")

    area_min_sqm = _extract_area_min_sqm(lowered)
    amount_query = _strip_entry_date_phrases_for_amounts(lowered)
    room_query = _strip_price_range_phrases_for_rooms(_strip_area_phrases_for_rooms(lowered))
    max_price = _extract_price(amount_query)
    rooms = _extract_rooms(room_query)
    rooms_min = _extract_rooms_min(room_query)
    rooms_max = _extract_rooms_max(room_query)
    rooms_options = [] if rooms_min is not None or rooms_max is not None else _extract_rooms_options(room_query)
    if max_price is None:
        max_price = _extract_bare_budget(amount_query, has_search_context=bool(city or district or rooms or rooms_options or rooms_min or rooms_max))
    min_price = extract_explicit_min_price(normalized)

    query = sanitize_room_filters(resolve_location_scope(ParsedQuery(
        raw_query=normalized,
        city=city,
        city_options=city_options,
        district=district,
        district_options=district_options,
        neighborhood=neighborhood,
        neighborhood_options=neighborhood_options,
        location_city_id=location_city_id,
        location_district_id=location_district_id,
        location_neighborhood_id=location_neighborhood_id,
        min_price=min_price,
        max_price=max_price,
        rooms=rooms,
        rooms_options=rooms_options,
        rooms_min=rooms_min,
        rooms_max=rooms_max,
        area_min_sqm=area_min_sqm,
        housing_type=housing_type,
        lease_type=lease_type,
        no_broker=no_broker,
        pets_allowed=pets_allowed,
        balcony=balcony,
        furniture=furniture,
        elevator=elevator,
        parking=parking,
        mamad=mamad,
        entry_date=entry_date,
        important_preferences=_unique_strings(important_preferences),
        nice_to_have_preferences=_unique_strings(nice_to_have_preferences),
        free_text_preferences=free_text_preferences,
    )))
    # Keep unstructured conditions visible and demote unverified matches rather
    # than promising that bathroom/floor/guarantee conditions are enforced.
    unchecked = re.findall(r"[^,;\n.]*\b(?:сануз\w*|туалет\w*|залог\w*|депозит\w*|этаж\w*)[^,;\n.]*", normalized, re.I)
    if unchecked:
        query.free_text_preferences = _merge_free_text_preferences(query.free_text_preferences, "проверить: " + "; ".join(unchecked))
    for preference, field_name, pattern in (
        ("балкон", "balcony", r"балкон\w*"), ("мебель", "furniture", r"(?:с\s+)?мебел\w*"),
        ("парковка", "parking", r"парковк\w*|стоянк\w*"), ("лифт", "elevator", r"лифт\w*"),
        ("мамад", "mamad", r"мамад\w*"),
    ):
        if re.search(r"желательно\s+(?:с\s+)?(?:" + pattern + ")", lowered):
            query.important_preferences = [p for p in query.important_preferences if p != preference]
            if preference not in query.nice_to_have_preferences:
                query.nice_to_have_preferences.append(preference)
            setattr(query, field_name, False)
    if any(p.startswith('этаж до ') and p.endswith(' или лифт') for p in query.important_preferences) and 'обязательно: лифт' not in query.important_preferences:
        query.elevator = False
        query.important_preferences = [p for p in query.important_preferences if p != 'лифт']
    return query


def sanitize_room_filters(parsed_query: ParsedQuery) -> ParsedQuery:
    parsed_query.rooms = _safe_room_value(parsed_query.rooms)
    parsed_query.rooms_options = [value for value in (_safe_room_value(value) for value in parsed_query.rooms_options) if value is not None]
    parsed_query.rooms_min = _safe_room_value(parsed_query.rooms_min)
    parsed_query.rooms_max = _safe_room_value(parsed_query.rooms_max)
    if parsed_query.rooms_min is not None and parsed_query.rooms_max is not None and parsed_query.rooms_min > parsed_query.rooms_max:
        parsed_query.rooms_min, parsed_query.rooms_max = parsed_query.rooms_max, parsed_query.rooms_min
    return parsed_query


def format_parsed_query(parsed: ParsedQuery) -> str:
    parts: list[str] = [
        f"city={parsed.city or 'unknown'}",
        f"city_options={parsed.city_options or 'unknown'}",
        f"district={parsed.district or 'unknown'}",
        f"district_options={parsed.district_options or 'unknown'}",
        f"neighborhood={parsed.neighborhood or 'unknown'}",
        f"neighborhood_options={parsed.neighborhood_options or 'unknown'}",
        f"location_city_id={parsed.location_city_id or 'unknown'}",
        f"location_district_id={parsed.location_district_id or 'unknown'}",
        f"location_neighborhood_id={parsed.location_neighborhood_id or 'unknown'}",
        f"preferred_city_options={parsed.preferred_city_options or 'unknown'}",
        f"preferred_district_options={parsed.preferred_district_options or 'unknown'}",
        f"preferred_neighborhood_options={parsed.preferred_neighborhood_options or 'unknown'}",
        f"min_price={parsed.min_price if parsed.min_price is not None else 'unknown'}",
        f"max_price={parsed.max_price if parsed.max_price is not None else 'unknown'}",
        f"rooms={parsed.rooms if parsed.rooms is not None else 'unknown'}",
        f"rooms_options={parsed.rooms_options or 'unknown'}",
        f"rooms_min={parsed.rooms_min if parsed.rooms_min is not None else 'unknown'}",
        f"rooms_max={parsed.rooms_max if parsed.rooms_max is not None else 'unknown'}",
        f"area_min_sqm={parsed.area_min_sqm if parsed.area_min_sqm is not None else 'unknown'}",
        f"housing_type={parsed.housing_type}",
        f"no_broker={'yes' if parsed.no_broker else 'no'}",
    ]
    if parsed.important_preferences:
        parts.append(f"extras={', '.join(parsed.important_preferences)}")
    if parsed.nice_to_have_preferences:
        parts.append(f"nice_to_have={', '.join(parsed.nice_to_have_preferences)}")
    if parsed.free_text_preferences:
        parts.append(f"free_text={parsed.free_text_preferences}")
    return ", ".join(parts)


def _extract_city(lowered_query: str) -> str | None:
    options = _extract_city_options(lowered_query)
    return options[0] if options else None


def _extract_district(lowered_query: str) -> str | None:
    options = _extract_district_options(lowered_query)
    return options[0] if options else None


def _extract_city_options(lowered_query: str) -> list[str]:
    exact = _extract_alias_options(lowered_query, aliases_for_legacy_city())
    # An explicit named area must not create similarly spelled Kiryat cities.
    if exact and re.search(r"\b(?:район[еа]?|микрорайон[еа]?|neighbou?rhood)\s+", lowered_query):
        return _unique_strings(exact)
    return _unique_strings(exact + fuzzy_city_options(lowered_query))


def _extract_excluded_city_options(lowered_query: str) -> list[str]:
    excluded: list[str] = []
    for alias, city in sorted(aliases_for_legacy_city().items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"\b(?:без|кроме)\s+{re.escape(alias)}\b", lowered_query) and city not in excluded:
            excluded.append(city)
    return excluded


def _extract_regional_city_options(lowered_query: str) -> list[str]:
    if re.search(r"\b(?:гуш[-\s]?дан|gush[-\s]?dan)\b", lowered_query):
        return GUSH_DAN_CITY_OPTIONS
    if re.search(r"(?:от\s+)?реховот[а-я-]*\s+(?:и\s+)?до\s+нетани[ия]", lowered_query):
        return CENTRAL_CORRIDOR_CITY_OPTIONS
    if re.search(
        r"\b(?:"
        r"центр\s+страны|"
        r"центральн(?:ый|ом)\s+израил[ьяе]|"
        r"центральн(?:ый|ом)\s+округ(?:е|а)?(?:\s+страны)?|"
        r"(?:добавь\s+)?все\s+города|"
        r"(?:ищи\s+)?во\s+всех\s+городах|"
        r"всех\s+городах"
        r")\b",
        lowered_query,
    ):
        return CENTRAL_CORRIDOR_CITY_OPTIONS
    if re.search(r"\bтель[-\s]?авив[а-я-]*\s+(?:и|\+)\s+окрестност", lowered_query):
        return GUSH_DAN_CITY_OPTIONS
    return []


def _extract_district_options(lowered_query: str) -> list[str]:
    return _extract_alias_options(lowered_query, DISTRICT_ALIASES)


def _extract_alias_options(lowered_query: str, aliases: dict[str, str]) -> list[str]:
    found: list[str] = []
    for alias in sorted(aliases, key=len, reverse=True):
        if _contains_alias(lowered_query, alias):
            value = aliases[alias]
            if value not in found:
                found.append(value)
    return found


def _contains_alias(lowered_query: str, alias: str) -> bool:
    if not alias:
        return False
    if re.search(r"[\u0590-\u05FF]", alias):
        return alias in lowered_query
    return re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", lowered_query, re.IGNORECASE) is not None


def _extract_price(lowered_query: str) -> int | None:
    price_query = _strip_urls_for_price(lowered_query)
    daily_usd_budget = _extract_daily_usd_budget(price_query)
    if daily_usd_budget is not None:
        return daily_usd_budget[0]
    range_max = _extract_price_range_max(price_query)
    if range_max is not None:
        return range_max
    price_query = _strip_room_phrases_for_price(price_query)
    for index, pattern in enumerate(PRICE_PATTERNS):
        match = pattern.search(price_query)
        if not match:
            continue
        if index <= 1:
            return _parse_scaled_int(match.group(1))
        value = _parse_int(match.group(1))
        if value is not None and value < 500:
            continue
        return value
    return None


def _extract_daily_usd_budget(lowered_query: str) -> tuple[int, int] | None:
    for pattern in DAILY_USD_PRICE_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        value = _parse_float(match.group(1).replace(" ", "").replace("\u00a0", ""))
        if value is None or value <= 0:
            continue
        daily_ils = round(value * DEFAULT_USD_TO_ILS_RATE)
        return (daily_ils * DAILY_BUDGET_MONTHLY_MULTIPLIER, daily_ils)
    return None


def extract_bare_budget(raw_query: str) -> int | None:
    return _extract_bare_budget(raw_query.lower(), has_search_context=True)


def extract_explicit_min_price(raw_query: str) -> int | None:
    lowered_query = _strip_urls_for_price(raw_query.lower())
    for index, pattern in enumerate(EXPLICIT_MIN_PRICE_PATTERNS):
        match = pattern.search(lowered_query)
        if not match:
            continue
        if index <= 1 and _price_range_match_has_room_unit(match):
            continue
        return _parse_explicit_price_amount(match.group(1), match.group(0))
    return None


def _extract_price_range_max(lowered_query: str) -> int | None:
    for pattern in PRICE_RANGE_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        if _price_range_match_has_room_unit(match):
            continue
        has_price_hint = _has_price_hint(match.group(0))
        left = _parse_price_range_amount(match.group(1), match.group(0), has_price_hint=has_price_hint)
        right = _parse_price_range_amount(match.group(2), match.group(0), has_price_hint=has_price_hint)
        if left is None or right is None:
            continue
        if left < 1000 or right < 1000:
            continue
        return max(left, right)
    return None


def _strip_price_range_phrases_for_rooms(lowered_query: str) -> str:
    result = lowered_query
    for pattern in PRICE_RANGE_PATTERNS:
        result = pattern.sub(lambda match: " " if _looks_like_price_range_for_rooms(match) else match.group(0), result)
    return result


def _looks_like_price_range_for_rooms(match: re.Match[str]) -> bool:
    if _price_range_match_has_room_unit(match):
        return False
    has_price_hint = _has_price_hint(match.group(0))
    left = _parse_price_range_amount(match.group(1), match.group(0), has_price_hint=has_price_hint)
    right = _parse_price_range_amount(match.group(2), match.group(0), has_price_hint=has_price_hint)
    return left is not None and right is not None and left >= 1000 and right >= 1000


def _has_price_hint(raw_match: str) -> bool:
    return re.search(PRICE_HINT_PATTERN, raw_match, re.IGNORECASE) is not None


def _price_range_match_has_room_unit(match: re.Match[str]) -> bool:
    text = match.group(0) + match.string[match.end() : match.end() + 24]
    return re.search(r"\b(?:комнат\w*|комн\w*|room|rooms|спал\w*|bedrooms?|beds?|חדר(?:ים)?|חדרי\s+שינה)\b", text, re.IGNORECASE) is not None


def _parse_price_range_amount(raw_value: str, raw_match: str, *, has_price_hint: bool) -> int | None:
    compact = raw_value.replace(" ", "").replace("\u00a0", "")
    if re.search(r"\d[,.]\d{3}$", compact):
        return _parse_int(raw_value)

    value = _parse_float(compact)
    if value is None or value <= 0:
        return None
    if value >= 500:
        return int(value)

    has_short_thousand_unit = re.search(r"(?:k|к|тыс\.?|тысяч[аи]?|thousand)\b", raw_match, re.IGNORECASE) is not None
    if has_short_thousand_unit or has_price_hint:
        return int(value * 1000)
    return None


def extract_bedrooms(raw_query: str) -> float | None:
    return _extract_bedrooms(raw_query.lower())


def _extract_bare_budget(lowered_query: str, has_search_context: bool) -> int | None:
    if not has_search_context:
        return None

    lowered_query = _strip_urls_for_price(lowered_query)
    numbers = [int(value) for value in re.findall(r"\b\d{4,6}\b", lowered_query)]
    plausible_prices = [value for value in numbers if 1000 <= value <= 100000]
    if len(plausible_prices) == 1:
        return plausible_prices[0]
    return None


def _strip_room_phrases_for_price(lowered_query: str) -> str:
    cleaned = lowered_query
    room_phrase_patterns = [
        r"(?:от|from)\s*\d+(?:[.,]\d+)?\s*(?:до|-|–|—|to)\s*\d+(?:[.,]\d+)?\s*(?:комнат\w*|комн\w*|room|rooms|спал\w*|bedrooms?|beds?)",
        r"(?:до|up to|max(?:imum)?|максимум)\s*\d+(?:[.,]\d+)?\s*(?:комнат\w*|комн\w*|room|rooms|спал\w*|bedrooms?|beds?)",
        r"(?:\d+(?:[.,]\d+)?\s*(?:,\s+|/|или|or|и)\s*)+\d+(?:[.,]\d+)?\s*(?:комнат\w*|комн\w*|room|rooms|спал\w*|bedrooms?|beds?|חדר(?:ים)?)",
        r"\d+(?:[.,]\d+)?\s*[-–—]\s*\d+(?:[.,]\d+)?\s*(?:комнат\w*|комн\w*|room|rooms|спал\w*|bedrooms?|beds?)",
        r"\d+(?:[.,]\d+)?\s*\+\s*(?:комнат\w*|комн\w*|room|rooms)?",
        r"\d+(?:[.,]\d+)?\s*[- ]?\s*(?:комнат\w*|комн\w*|room|rooms|bedroom|bedrooms|спал\w*|к\b|חדר(?:ים)?|חדרי\s+שינה)",
    ]
    for pattern in room_phrase_patterns:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _strip_area_phrases_for_rooms(lowered_query: str) -> str:
    cleaned = lowered_query
    area_phrase_patterns = [
        r"(?:не\s+меньше|не\s+менее|минимум|от|from|at\s+least|min(?:imum)?)\s*\d+(?:[.,]\d+)?\s*(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\b",
        r"\d+(?:[.,]\d+)?\s*\+\s*(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\b",
        r"(?:м2|м²|кв\.?\s*м|метр(?:ов|а)?|sqm|sq\.?\s*m|m2)\s*\d+(?:[.,]\d+)?\s*\+",
    ]
    for pattern in area_phrase_patterns:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE)
    return cleaned


def _strip_urls_for_price(lowered_query: str) -> str:
    return re.sub(r"https?://\S+|www\.\S+", " ", lowered_query, flags=re.IGNORECASE)


def _extract_free_text_preferences(lowered_query: str) -> str | None:
    preferences: list[str] = []
    if _has_any(NEAR_SEA_PATTERNS, lowered_query):
        preferences.append("возле моря")
    if _has_any(NEAR_UNIVERSITY_PATTERNS, lowered_query):
        preferences.append("возле университета")
    if _has_any(NOT_OLD_APARTMENT_PATTERNS, lowered_query):
        preferences.append("не старая квартира")
    return ", ".join(_unique_strings(preferences)) or None


def _has_optional_mamad(lowered_query: str) -> bool:
    return bool(
        re.search(
            r"\bмамад(?:а|е|ом|у)?\b\s*(?:и|или|/)?\s*без\b|"
            r"\b(?:с|с\s+наличием)\s+мамад(?:а|е|ом|у)?\s*(?:и|или|/)?\s*без\b",
            lowered_query,
            re.IGNORECASE,
        )
    )


def _merge_free_text_preferences(existing: str | None, value: str) -> str:
    parts = [part.strip() for part in (existing or "").split(",") if part.strip()]
    parts.append(value)
    return ", ".join(_unique_strings(parts))


def _extract_rooms(lowered_query: str) -> float | None:
    if _extract_rooms_options(lowered_query) or _extract_rooms_min(lowered_query) is not None or _extract_rooms_max(lowered_query) is not None:
        return None

    bedrooms = _extract_bedrooms(lowered_query)
    if bedrooms is not None:
        return bedrooms + 1

    for word, value in ROOM_WORDS.items():
        index = lowered_query.find(word)
        if index >= 0 and not _room_match_is_negated(lowered_query, index):
            return value

    for pattern in ROOMS_PATTERNS:
        match = pattern.search(lowered_query)
        if match and not _room_match_is_negated(lowered_query, match.start(), match.end()):
            return _parse_float(match.group(1))
    if STUDIO_PATTERN.search(lowered_query) and not _studio_is_broad_property_option(lowered_query):
        return 1.0
    return None


def _room_match_is_negated(lowered_query: str, match_start: int, match_end: int | None = None) -> bool:
    prefix = lowered_query[max(0, match_start - 32) : match_start]
    suffix = lowered_query[match_end or match_start : (match_end or match_start) + 40]
    return bool(
        re.search(r"(?:\bне\b|\bнет\b|\bбез\b|\bубери\b|\bисключи\b).{0,24}$", prefix, re.IGNORECASE)
        or re.search(r"^.{0,24}\b(?:не\s+подходит|неправильн\w*\s+параметр|не\s+то)\b", suffix, re.IGNORECASE)
    )


def _studio_is_broad_property_option(lowered_query: str) -> bool:
    return bool(
        re.search(r"\bквартир\w*\s*(?:/|,|\s+или\s+)\s*студи", lowered_query)
        or re.search(r"\bстуди\w*\s*(?:/|,|\s+или\s+)\s*квартир", lowered_query)
    )


def _extract_bedrooms(lowered_query: str) -> float | None:
    for pattern in BEDROOMS_PATTERNS:
        match = pattern.search(lowered_query)
        if match:
            bedrooms = _parse_float(match.group(1))
            if bedrooms is None:
                return None
            return bedrooms + _count_additional_bedrooms(lowered_query)
    return None


def _count_additional_bedrooms(lowered_query: str) -> int:
    return sum(len(pattern.findall(lowered_query)) for pattern in ADDITIONAL_BEDROOM_PATTERNS)


def _extract_rooms_options(lowered_query: str) -> list[float]:
    for pattern in ROOMS_LIST_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        raw_values = re.split(r"\s*(?:,\s+|/|или|or|и)\s*", match.group(1))
        parsed_values = [_parse_float(value) for value in raw_values]
        values = [value for value in parsed_values if value is not None and 0 < value <= 10]
        if len(values) >= 2:
            return _unique_numbers(values)
    return []


def _extract_rooms_min(lowered_query: str) -> float | None:
    bedroom_range_values = _extract_bedroom_room_range(lowered_query)
    if bedroom_range_values:
        return bedroom_range_values[0]

    range_values = _extract_rooms_range(lowered_query)
    if range_values:
        return range_values[0]

    for pattern in ROOMS_MIN_PATTERNS:
        match = pattern.search(lowered_query)
        if match:
            return _safe_room_value(_parse_float(match.group(1)))
    return None


def _extract_rooms_max(lowered_query: str) -> float | None:
    bedroom_range_values = _extract_bedroom_room_range(lowered_query)
    if bedroom_range_values:
        return bedroom_range_values[1]

    range_values = _extract_rooms_range(lowered_query)
    if range_values:
        return range_values[1]

    for pattern in ROOMS_MAX_PATTERNS:
        match = pattern.search(lowered_query)
        if match:
            return _safe_room_value(_parse_float(match.group(1)))
    return None


def _extract_bedroom_room_range(lowered_query: str) -> tuple[float, float] | None:
    for pattern in BEDROOMS_RANGE_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        left = _safe_room_value(_parse_float(match.group(1)))
        right = _safe_room_value(_parse_float(match.group(2)))
        if left is None or right is None:
            continue
        return (min(left, right) + 1, max(left, right) + 1)
    return None


def _extract_rooms_range(lowered_query: str) -> tuple[float, float] | None:
    for pattern in ROOMS_RANGE_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        if _looks_like_price_range(match):
            continue
        left = _parse_float(match.group(1))
        right = _parse_float(match.group(2))
        if left is None or right is None:
            continue
        if not _plausible_room_count(left) or not _plausible_room_count(right):
            continue
        return (min(left, right), max(left, right))
    return None


def _extract_area_min_sqm(lowered_query: str) -> float | None:
    for pattern in AREA_MIN_PATTERNS:
        match = pattern.search(lowered_query)
        if not match:
            continue
        value = _parse_float(match.group(1))
        if value is not None and 5 <= value <= 1000:
            return value
    return None


def _looks_like_price_range(match: re.Match[str]) -> bool:
    tail = match.string[match.end() : match.end() + 24]
    if _price_range_match_has_room_unit(match):
        return False
    if re.search(r"(?:₪|nis|ils|shekels|שח|ש\"ח|ש״ח|шек|шекелей|тыс|thousand)", tail, re.IGNORECASE):
        return True
    return _extract_price_range_max(match.group(0)) is not None


def _plausible_room_count(value: float) -> bool:
    return 0 < value <= MAX_REASONABLE_ROOM_COUNT


def _safe_room_value(value: float | None) -> float | None:
    if value is None:
        return None
    if not _plausible_room_count(value):
        return None
    return value


def _extract_entry_date(lowered_query: str) -> str | None:
    word_month_match = ENTRY_DATE_WORD_MONTH_PATTERN.search(lowered_query)
    if word_month_match:
        return _format_entry_date(
            day=word_month_match.group(1),
            month=ENTRY_MONTHS.get(word_month_match.group(2).lower()),
            year=word_month_match.group(3),
        )

    numeric_match = ENTRY_DATE_NUMERIC_PATTERN.search(lowered_query)
    if numeric_match:
        return _format_entry_date(
            day=numeric_match.group(1),
            month=_parse_int(numeric_match.group(2)),
            year=numeric_match.group(3),
        )

    for pattern in ENTRY_DATE_PATTERNS:
        match = pattern.search(lowered_query)
        if match:
            return match.group(0).strip()
    return None


def _strip_entry_date_phrases_for_amounts(lowered_query: str) -> str:
    text = ENTRY_DATE_WORD_MONTH_PATTERN.sub(" ", lowered_query)
    return ENTRY_DATE_NUMERIC_PATTERN.sub(" ", text)


def _format_entry_date(day: str, month: int | None, year: str | None) -> str | None:
    parsed_day = _parse_int(day)
    if parsed_day is None or month is None:
        return None
    if not 1 <= parsed_day <= 31 or not 1 <= month <= 12:
        return None
    if not year:
        return f"{parsed_day}.{month}"
    parsed_year = _parse_int(year)
    if parsed_year is None:
        return None
    if parsed_year < 100:
        parsed_year += 2000
    return f"{parsed_year:04d}-{month:02d}-{parsed_day:02d}"


def _parse_int(raw_value: str) -> int | None:
    digits = re.sub(r"[^\d]", "", raw_value)
    return int(digits) if digits else None


def _parse_float(raw_value: str) -> float | None:
    normalized = raw_value.replace(",", ".").strip()
    try:
        return float(normalized)
    except ValueError:
        return None


def _parse_scaled_int(raw_value: str) -> int | None:
    value = _parse_float(raw_value)
    if value is None:
        return None
    return int(value * 1000)


def _parse_explicit_price_amount(raw_value: str, raw_match: str) -> int | None:
    value = _parse_float(raw_value.replace(" ", "").replace("\u00a0", ""))
    if value is None or value <= 0:
        return None
    unit_after_value = rf"{re.escape(raw_value)}\s*(?:k|к|тыс\.?|тысяч[аи]?|thousand)\b"
    if re.search(unit_after_value, raw_match, re.IGNORECASE):
        return int(value * 1000)
    if value < 500:
        return None
    return int(value)


def _has_any(patterns: list[re.Pattern[str]], lowered_query: str) -> bool:
    return any(pattern.search(lowered_query) for pattern in patterns)


def _first_match(patterns: list[re.Pattern[str]], lowered_query: str) -> re.Match[str] | None:
    for pattern in patterns:
        match = pattern.search(lowered_query)
        if match:
            return match
    return None


def _unique_strings(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


def _unique_numbers(values: list[float]) -> list[float]:
    seen: list[float] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen
