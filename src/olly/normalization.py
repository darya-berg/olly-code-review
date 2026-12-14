from __future__ import annotations

import re
import unicodedata


def _load_city_aliases() -> dict[str, str]:
    from olly.location_normalization import aliases_for_legacy_city

    return aliases_for_legacy_city()


CITY_ALIASES = _load_city_aliases()

FUZZY_CITY_ALIAS_EXCLUDES = {"ta", "tlv", "та", "rg", "рг", "rahat", "рахат", "рахате"}

DISTRICT_ALIASES = {
    "florentin": "Флорентин",
    "פלורנטין": "Флорентин",
    "флорентин": "Флорентин",
    "yafo": "Яффо",
    "jaffa": "Яффо",
    "יפו": "Яффо",
    "яффо": "Яффо",
    "yafo-d": "Яффо",
    "neve tzedek": "Неве-Цедек",
    "נווה צדק": "Неве-Цедек",
    "неве цедек": "Неве-Цедек",
    "bavli": "Бавли",
    "בבלי": "Бавли",
    "бавли": "Бавли",
    "batzaron": "Бицарон",
    "ביצרון": "Бицарон",
    "бицарон": "Бицарон",
    "kfar shalem": "Кфар-Шалем",
    "כפר שלם": "Кфар-Шалем",
    "кфар шалем": "Кфар-Шалем",
    "yad eliyahu": "Яд-Элиягу",
    "יד אליהו": "Яд-Элиягу",
    "яд элиягу": "Яд-Элиягу",
    "neve shaanan": "Неве-Шаанан",
    "נווה שאנן": "Неве-Шаанан",
    "неве шаанан": "Неве-Шаанан",
    "old north": "Старый Север",
    "הצפון הישן": "Старый Север",
    "הצפון הישן - צפון": "Старый Север",
    "הצפון הישן - דרום": "Старый Север",
    "старый север": "Старый Север",
    "new north": "Новый Север",
    "הצפון החדש": "Новый Север",
    "הצפון החדש - צפון": "Новый Север",
    "הצפון החדש - דרום": "Новый Север",
    "הצפון החדש - כיכר המדינה": "Новый Север",
    "новый север": "Новый Север",
    "lev tel aviv": "Лев-Тель-Авив",
    "לב תל אביב": "Лев-Тель-Авив",
    "לב העיר צפון": "Лев-Тель-Авив",
    "лев тель авив": "Лев-Тель-Авив",
    "ramat aviv": "Рамат-Авив",
    "רמת אביב": "Рамат-Авив",
    "רמת אביב ג": "Рамат-Авив",
    "רמת אביב ג'": "Рамат-Авив",
    "רמת אביב החדשה": "Рамат-Авив",
    "рамат авив": "Рамат-Авив",
    "park tzameret": "Парк-Цамерет",
    "פארק צמרת": "Парк-Цамерет",
    "צמרות איילון": "Парк-Цамерет",
    "парк цамерет": "Парк-Цамерет",
    "hadar yosef": "Хадар-Йосеф",
    "הדר יוסף": "Хадар-Йосеф",
    "хадар йосеф": "Хадар-Йосеф",
    "neve sharet": "Неве-Шарет",
    "נווה שרת": "Неве-Шарет",
    "неве шарет": "Неве-Шарет",
    "neve chen": "Неве-Хен",
    "נווה חן": "Неве-Хен",
    "неве хен": "Неве-Хен",
    "neve ofer": "Неве-Офер",
    "נווה עופר": "Неве-Офер",
    "תל כביר": "Неве-Офер",
    "неве офер": "Неве-Офер",
    "hatikva": "Ха-Тиква",
    "התקוה": "Ха-Тиква",
    "התקווה": "Ха-Тиква",
    "ха тиква": "Ха-Тиква",
    "kiryat shalom": "Кирьят-Шалом",
    "קרית שלום": "Кирьят-Шалом",
    "קריית שלום": "Кирьят-Шалом",
    "кирьят шалом": "Кирьят-Шалом",
    "kiryat hamemshala": "Кирьят-ха-Мемшала",
    "קרית הממשלה": "Кирьят-ха-Мемшала",
    "קריית הממשלה": "Кирьят-ха-Мемшала",
    "ganei sarona": "Ганей-Сарона",
    "גני שרונה": "Ганей-Сарона",
    "montifiore": "Монтефиоре",
    "montefiore": "Монтефиоре",
    "מונטיפיורי": "Монтефиоре",
    "монтефиоре": "Монтефиоре",
    "kerem hateimanim": "Керем-ха-Тейманим",
    "כרם התימנים": "Керем-ха-Тейманим",
    "керем ха тейманим": "Керем-ха-Тейманим",
    "agami": "Аджами",
    "ajami": "Аджами",
    "עג'מי": "Аджами",
    "גבעת העליה": "Аджами",
    "аджами": "Аджами",
    "givat herzl": "Гиват-Герцль",
    "גבעת הרצל": "Гиват-Герцль",
    "гиват герцль": "Гиват-Герцль",
    "ramat hatayasim": "Рамат-ха-Таясим",
    "רמת הטייסים": "Рамат-ха-Таясим",
    "рамат ха таясим": "Рамат-ха-Таясим",
    "kfir": "Кфир",
    "כפיר": "Кфир",
    "נווה כפיר": "Кфир",
    "кфир": "Кфир",
    "ezra": "Эзра",
    "עזרא": "Эзра",
    "הארגזים": "Эзра",
    "эзра": "Эзра",
    "shapira": "Шапира",
    "שפירא": "Шапира",
    "шапира": "Шапира",
    "maoz aviv": "Маоз-Авив",
    "מעוז אביב": "Маоз-Авив",
    "маоз авив": "Маоз-Авив",
    "tzahala": "Цахала",
    "צהלה": "Цахала",
    "גני צהלה": "Цахала",
    "רמות צהלה": "Цахала",
    "цахала": "Цахала",
    "neot afeka": "Неот-Афека",
    "נאות אפקה": "Неот-Афека",
    "נאות אפקה ב": "Неот-Афека",
    "נאות אפקה ב'": "Неот-Афека",
    "неот афека": "Неот-Афека",
    "tel baruch": "Тель-Барух",
    "תל ברוך": "Тель-Барух",
    "תל ברוך צפון": "Тель-Барух",
    "тель барух": "Тель-Барух",
    "nachalat yitzhak": "Нахалат-Ицхак",
    "נחלת יצחק": "Нахалат-Ицхак",
    "нахалат ицхак": "Нахалат-Ицхак",
    "hagush hagadol": "Ха-Гуш-ха-Гадоль",
    "הגוש הגדול": "Ха-Гуш-ха-Гадоль",
    "haargazim": "Аргазим",
    "argazim": "Аргазим",
    "ארגזים": "Аргазим",
    "nopi yam": "Нофей-Ям",
    "נופי ים": "Нофей-Ям",
    "lamed": "Ламед",
    "למד": "Ламед",
    "תכנית ל": "Ламед",
    "תכנית ל'": "Ламед",
    "nir aviv": "Нир-Авив",
    "ניר אביב": "Нир-Авив",
    "tzahalon": "Цахалон",
    "צהלון": "Цахалон",
}


def normalize_city(value: str | None) -> str | None:
    if not value:
        return None

    from olly.location_normalization import normalize_location_text

    location = normalize_location_text(value)
    if location.city:
        return location.city

    normalized = value.strip().lower()
    return CITY_ALIASES.get(normalized) or _catalog_city_aliases().get(normalized)


def fuzzy_city_options(text: str | None) -> list[str]:
    if not text:
        return []

    tokens = _search_tokens(text)
    if not tokens:
        return []

    aliases = {**CITY_ALIASES, **_catalog_city_aliases()}
    found: list[str] = []
    for alias in sorted(aliases, key=len, reverse=True):
        if not _is_fuzzy_city_alias(alias):
            continue
        if _contains_fuzzy_alias(tokens, alias):
            value = aliases[alias]
            if value not in found:
                found.append(value)
    return found


def fuzzy_normalize_city_in_text(text: str | None) -> str | None:
    options = fuzzy_city_options(text)
    return options[0] if options else None


def normalize_district(value: str | None) -> str | None:
    if not value:
        return None

    normalized = value.strip().lower()
    return DISTRICT_ALIASES.get(normalized) or _catalog_district_aliases().get(normalized)


def _catalog_city_aliases() -> dict[str, str]:
    from olly.location_normalization import aliases_for_legacy_city

    return aliases_for_legacy_city()


def _catalog_district_aliases() -> dict[str, str]:
    from olly.location_normalization import aliases_for_legacy_district

    return aliases_for_legacy_district()


def _is_fuzzy_city_alias(alias: str) -> bool:
    normalized = _normalize_for_fuzzy(alias)
    if alias in FUZZY_CITY_ALIAS_EXCLUDES or len(normalized) < 5:
        return False
    tokens = normalized.split()
    if not tokens:
        return False
    if any(len(token) < 3 for token in tokens):
        return False
    return True


def _contains_fuzzy_alias(tokens: list[str], alias: str) -> bool:
    alias_tokens = _search_tokens(alias)
    if not alias_tokens or len(alias_tokens) > len(tokens):
        return False

    alias_value = " ".join(alias_tokens)
    window_size = len(alias_tokens)
    for index in range(0, len(tokens) - window_size + 1):
        window_value = " ".join(tokens[index : index + window_size])
        if _is_close_city_text(window_value, alias_value):
            return True
    return False


def _is_close_city_text(value: str, alias: str) -> bool:
    if value == alias:
        return True
    if abs(len(value) - len(alias)) > _max_city_distance(alias):
        return False
    return _levenshtein_distance(value, alias, max_distance=_max_city_distance(alias)) <= _max_city_distance(alias)


def _max_city_distance(alias: str) -> int:
    return 1 if len(alias) < 8 else 2


def _search_tokens(text: str) -> list[str]:
    normalized = _normalize_for_fuzzy(text)
    return re.findall(r"[a-zа-яёא-ת]+", normalized, flags=re.IGNORECASE)


def _normalize_for_fuzzy(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.strip().lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.replace("-", " ")
    text = text.replace("ё", "е")
    return text


def _levenshtein_distance(left: str, right: str, max_distance: int) -> int:
    if left == right:
        return 0
    if abs(len(left) - len(right)) > max_distance:
        return max_distance + 1

    previous = list(range(len(right) + 1))
    for left_index, left_char in enumerate(left, start=1):
        current = [left_index]
        row_min = current[0]
        for right_index, right_char in enumerate(right, start=1):
            insert_cost = current[right_index - 1] + 1
            delete_cost = previous[right_index] + 1
            replace_cost = previous[right_index - 1] + (left_char != right_char)
            best = min(insert_cost, delete_cost, replace_cost)
            current.append(best)
            row_min = min(row_min, best)
        if row_min > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]
