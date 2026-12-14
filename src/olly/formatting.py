from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlencode

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from olly.models import Listing


TELEGRAM_MESSAGE_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024
RESERVED_TRAILER_LENGTH = 180
MAX_DESCRIPTION_LINES = 5
UNCONFIRMED_SHORT_TERM_DATES_REASON = "dates not confirmed"


def format_listing_message(listing: Listing, match_title: str | None = None, match_reasons: list[str] | None = None, search=None) -> str:
    return _truncate_text(_build_listing_text(listing, match_title, match_reasons, search), TELEGRAM_MESSAGE_LIMIT)


def format_listing_caption(listing: Listing, match_title: str | None = None, match_reasons: list[str] | None = None, search=None) -> str:
    return _truncate_text(_build_listing_text(listing, match_title, match_reasons, search), TELEGRAM_CAPTION_LIMIT)


def format_rejected_listing_message(listing: Listing) -> str:
    return _truncate_text(_build_rejected_listing_text(listing), TELEGRAM_MESSAGE_LIMIT)


def format_rejected_listing_caption(listing: Listing) -> str:
    return _truncate_text(_build_rejected_listing_text(listing), TELEGRAM_CAPTION_LIMIT)


def build_listing_keyboard(listing: Listing, listing_id: int) -> InlineKeyboardMarkup:
    links = []
    map_url = _listing_map_url(listing)
    if map_url:
        links.append(InlineKeyboardButton("📍 На карте", url=map_url))
    if listing.url:
        links.append(InlineKeyboardButton("🔗 Объявление", url=listing.url, api_kwargs={"style": "primary"}))
    buttons = [links] if links else []
    buttons.append([InlineKeyboardButton("👎 Не подходит", callback_data=f"reject_listing:{listing_id}")])
    return InlineKeyboardMarkup(buttons)


def _listing_map_url(listing: Listing) -> str | None:
    # A city alone would put a misleading pin in its centre. Use only the
    # address supplied by the source, never infer one from the description.
    street = " ".join((listing.street or "").split())
    city = " ".join((listing.city or "").split())
    if not street or not city:
        return None
    query = urlencode({"api": "1", "query": f"{street}, {city}, Israel"})
    url = f"https://www.google.com/maps/search/?{query}"
    return url if len(url) <= 2048 else None


def build_rejected_listing_keyboard(listing_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("↩️ Вернуть", callback_data=f"restore_listing:{listing_id}")]])


def _build_rejected_listing_text(listing: Listing) -> str:
    return f"{_build_listing_text(listing, None, None)}\n\n⏭ Пропущено"


def _build_listing_text(listing: Listing, match_title: str | None, match_reasons: list[str] | None, search=None) -> str:
    title = match_title or "✨ Подходящий вариант"
    clean_reasons, unknown_notes = _split_match_reasons(match_reasons or [])
    if clean_reasons:
        lines: list[str] = [f"{title} — {' · '.join(clean_reasons[:3])}"]
    else:
        lines = [title]
    lines.append("")

    location_text = _format_location(listing)
    if location_text:
        lines.append(f"📍 {_force_ltr(location_text)}")
        lines.append("")

    if listing.price is not None:
        lines.append(_format_price(listing.price))

    is_room_rental = _looks_like_room_rental(listing)
    if is_room_rental:
        lines.append("🏠 Комната в общей квартире")

    room_area_parts: list[str] = []
    property_type = _format_property_type_label(listing)
    if property_type and not is_room_rental:
        room_area_parts.append(property_type)

    if listing.rooms is not None and not is_room_rental:
        room_area_parts.append(_format_rooms_label(listing.rooms))

    if listing.bedrooms is not None and not is_room_rental:
        room_area_parts.append(_format_bedrooms_label(listing.bedrooms))

    if listing.area_sqm is not None:
        room_area_parts.append(_format_area(listing.area_sqm))

    if room_area_parts:
        lines.append(" · ".join(room_area_parts))

    floor_text = _format_floor_info(listing)
    if floor_text:
        lines.append(floor_text)

    short_term_note = _format_short_term_date_note(search)
    if short_term_note:
        lines.append("")
        lines.append(short_term_note)
    incomplete_short_term_note = _format_incomplete_short_term_note(listing, match_reasons or [])
    if incomplete_short_term_note:
        lines.append("")
        lines.extend(incomplete_short_term_note)

    if unknown_notes:
        lines.append("")
        lines.append("ℹ️ Не указано:")
        lines.append(", ".join(unknown_notes[:5]))

    protection_text = _format_protection_highlight(listing)
    if protection_text:
        lines.append("")
        lines.append(protection_text)

    description_parts = []
    entry_date_line = _format_entry_date_description_line(listing.entry_date)
    if entry_date_line:
        description_parts.append(entry_date_line)
    description = _format_description(listing)
    if description:
        description_parts.append(description)
    if description_parts:
        lines.append("")
        lines.append("Описание:")
        lines.append(_limit_description_lines("\n".join(description_parts)))

    features = _collect_features(listing)
    if features:
        lines.append("")
        lines.append("➕ Плюсы:")
        lines.append(", ".join(features))

    if listing.url:
        lines.append("")
        if _should_show_facebook_link_note(listing):
            lines.append("👉 Примечание: ссылка на Facebook может открыть сразу чат с продавцом")
            lines.append("")
        lines.append("Ссылка:")
        lines.append(listing.url)

    return "\n".join(lines)


def _format_short_term_date_note(search) -> str | None:
    if search is None:
        return None
    lease_type = getattr(search, "lease_type", None)
    if lease_type is None and hasattr(search, "keys") and "lease_type" in search.keys():
        lease_type = search["lease_type"]
    if lease_type != "short_term":
        return None
    return "📅 По датам: можно договориться с владельцем на конкретные дни напрямую."


def _format_incomplete_short_term_note(listing: Listing, match_reasons: list[str]) -> list[str]:
    if UNCONFIRMED_SHORT_TERM_DATES_REASON not in match_reasons:
        return []
    lines = [
        "📅 Срок: не подтвержден.",
    ]
    if not _listing_has_period_price_signal(listing):
        lines.append("₪ Цена: неясно, возможно за месяц.")
    lines.append("Почему показал: район и бюджет похожи, даты нужно уточнить.")
    return lines


def _listing_has_period_price_signal(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
        re.search(pattern, text, re.IGNORECASE)
        for pattern in (
            r"(?:за|в)\s+(?:ночь|сутки|сут\.?|день|период)",
            r"(?:per|a)\s+(?:night|day|period)",
            r"(?:₪|nis|шек).{0,32}(?:ночь|сутки|сут\.?|день|период)",
            r"(?:ночь|сутки|сут\.?|день|период).{0,32}(?:₪|nis|шек)",
            r"(?:₪|nis|шек)\s*/\s*(?:ночь|сутки|сут\.?|день)",
        )
    )


def _split_match_reasons(match_reasons: list[str]) -> tuple[list[str], list[str]]:
    regular_reasons: list[str] = []
    unknown_notes: list[str] = []
    for reason in match_reasons:
        if not reason:
            continue
        if reason == UNCONFIRMED_SHORT_TERM_DATES_REASON:
            continue
        unknown_label = _unknown_note_label(reason)
        if unknown_label:
            unknown_notes.append(unknown_label)
        else:
            regular_reasons.append(reason)
    return regular_reasons, _dedupe_preserving_order(unknown_notes)


def _unknown_note_label(reason: str) -> str | None:
    cleaned = " ".join(reason.split()).strip(" .,:;")
    for suffix in (" не указан", " не указана", " не указано", " не указаны"):
        if cleaned.endswith(suffix):
            return cleaned[: -len(suffix)]
    return None


def _dedupe_preserving_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _format_location(listing: Listing) -> str | None:
    parts: list[str] = []
    if listing.city:
        parts.append(listing.city)
    if listing.district:
        parts.append(listing.district)
    if listing.neighborhood and listing.neighborhood not in parts:
        parts.append(listing.neighborhood)
    if listing.street:
        parts.append(_format_street(listing.street))

    if parts:
        return ", ".join(_bidi_safe(part) for part in parts)

    return listing.location or None


def _should_show_facebook_link_note(listing: Listing) -> bool:
    source = (listing.source or "").casefold()
    url = (listing.url or "").casefold()
    if source in {"facebook", "facebook marketplace"}:
        return True
    return "facebook.com/marketplace/" in url or "facebook.com/commerce/listing/" in url


def _format_price(price: int) -> str:
    return f"{price:,}".replace(",", " ") + " ₪"


def _format_rooms_label(rooms: float) -> str:
    display = _format_number(rooms)
    if not float(rooms).is_integer():
        return f"{display} комнаты"

    value = int(rooms)
    tail = value % 10
    teen = value % 100
    if tail == 1 and teen != 11:
        word = "комната"
    elif tail in (2, 3, 4) and teen not in (12, 13, 14):
        word = "комнаты"
    else:
        word = "комнат"
    return f"{display} {word}"


def _format_bedrooms_label(bedrooms: float) -> str:
    display = _format_number(bedrooms)
    if not float(bedrooms).is_integer():
        return f"{display} спальни"

    value = int(bedrooms)
    tail = value % 10
    teen = value % 100
    if tail == 1 and teen != 11:
        word = "спальня"
    elif tail in (2, 3, 4) and teen not in (12, 13, 14):
        word = "спальни"
    else:
        word = "спален"
    return f"{display} {word}"


def _format_area(area_sqm: float) -> str:
    return f"{_format_number(area_sqm)} м²"


def _format_floor_info(listing: Listing) -> str | None:
    if listing.floor is None:
        return None
    if listing.total_floors is not None:
        return f"{listing.floor} этаж из {listing.total_floors}"
    return f"{listing.floor} этаж"


def _format_property_type_label(listing: Listing) -> str | None:
    text = "\n".join(value for value in [listing.summary, listing.raw_text, listing.title] if value)
    label = _extract_property_type_label(text)
    if not label or label in {"квартира", "комната"}:
        return None
    return label[:1].upper() + label[1:]


def _extract_property_type_label(text: str) -> str | None:
    patterns = [
        r"(?:^|[·\n])\s*Тип:\s*([А-Яа-яA-Za-z /-]+)",
        r"\b\d+(?:[.,]\d+)?\s*rooms?\s+([A-Za-z ]+?)\s+in\b",
        r"\b(Property type|Type):\s*([A-Za-z ]+)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            raw_value = match.group(match.lastindex or 1).strip(" .,:;|-")
            label = _translate_realta_property_type(raw_value)
            normalized = _normalize_property_type_label(label)
            if normalized:
                return normalized
    return None


def _normalize_property_type_label(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip(" .,:;|-").lower()
    aliases = {
        "apartment/condo": "квартира",
        "condo": "квартира",
        "flat": "квартира",
        "garden apartment": "квартира с садом",
        "garden_apartment": "квартира с садом",
        "private house": "дом",
        "house": "дом",
        "villa": "вилла",
    }
    cleaned = aliases.get(cleaned, cleaned)
    allowed = {
        "квартира",
        "квартира с садом",
        "комната",
        "коттедж",
        "пентхаус",
        "студия",
        "дуплекс",
        "дом",
        "вилла",
        "дом/коттедж",
    }
    return cleaned if cleaned in allowed else None


def _format_entry_date_description_line(entry_date: str | None) -> str | None:
    if not entry_date:
        return None

    value = entry_date.strip()
    if not value or value.lower() in {"none", "null", "nil"}:
        return None
    if value in {"מיידית", "מידית"} or value.lower() in {"immediate", "immediately"}:
        return "Доступна сразу."

    parsed_date = _parse_entry_date(value)
    if parsed_date and parsed_date <= date.today():
        return "Доступна сразу."

    display_date = _format_display_entry_date(value)
    return f"Доступна с {display_date}."


def _format_display_entry_date(value: str) -> str:
    parsed_date = _parse_entry_date(value)
    if parsed_date:
        return parsed_date.strftime("%d/%m/%Y")

    match = re.fullmatch(r"(\d{1,2})[./](\d{1,2})", value)
    if match:
        return f"{int(match.group(1)):02d}/{int(match.group(2)):02d}"

    return value


def _parse_entry_date(value: str) -> date | None:
    normalized = value.strip()
    if not normalized:
        return None

    iso_value = normalized.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(iso_value).date()
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(normalized, fmt).date()
        except ValueError:
            continue

    return None


def _collect_features(listing: Listing) -> list[str]:
    seen: list[str] = []
    for feature in listing.features:
        normalized = feature.strip()
        if normalized in {"мамад", "мамак", "миклат"}:
            continue
        if normalized and normalized not in seen:
            seen.append(normalized)
    return seen


def _format_protection_highlight(listing: Listing) -> str | None:
    protection_features = []
    has_miklat = False
    for feature in listing.features:
        normalized = feature.strip()
        if normalized in {"мамад", "мамак"} and normalized not in protection_features:
            protection_features.append(normalized)
        if normalized == "миклат":
            has_miklat = True
    lines: list[str] = []
    if protection_features:
        if len(protection_features) == 1:
            lines.append(f"⚡️ Есть {protection_features[0]}!")
        else:
            lines.append(f"⚡️ Есть {' и '.join(protection_features)}!")
    if has_miklat:
        lines.append("🛡 Есть укрытие в здании")
    return "\n".join(lines) if lines else None


def _looks_like_room_rental(listing: Listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return any(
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


def _format_description(listing: Listing) -> str | None:
    if not listing.summary:
        return None

    text = listing.summary.strip()
    if not text or text == "No summary parsed":
        return None

    if listing.source.lower() == "telegram":
        return _format_telegram_description(text)
    if listing.source.lower() == "realta":
        return _format_realta_description(listing)
    if listing.source.lower() in {"facebook", "facebook marketplace"}:
        return _format_facebook_marketplace_description(listing)

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    summary_lines: list[str] = []

    for line in lines:
        translated = _translate_description(line)
        cleaned = _remove_technical_fragments(translated, listing)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-|")

        if len(cleaned) < 10:
            continue
        if re.search(r"[\u0590-\u05FF]", cleaned):
            continue
        if not re.search(r"[А-Яа-я]", cleaned):
            continue
        if cleaned not in summary_lines:
            summary_lines.append(cleaned)
        if len(summary_lines) == 3:
            break

    if not summary_lines:
        generated = _generate_feature_summary(listing)
        return generated

    result = " ".join(_ensure_period(line) for line in summary_lines)
    return result


def _format_telegram_description(text: str) -> str:
    lines = [line.strip() for line in text.splitlines()]
    cleaned_lines: list[str] = []
    previous_blank = False

    for line in lines:
        if not line:
            if not previous_blank and cleaned_lines:
                cleaned_lines.append("")
            previous_blank = True
            continue
        cleaned_lines.append(line)
        previous_blank = False

    return "\n".join(cleaned_lines).strip()


def _limit_description_lines(text: str, *, max_lines: int = MAX_DESCRIPTION_LINES) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) == 1:
        lines = _split_description_sentences(lines[0])
    return "\n".join(lines[:max_lines])


def _split_description_sentences(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return [sentence.strip() for sentence in sentences if sentence.strip()]


def _format_realta_description(listing: Listing) -> str | None:
    parts: list[str] = []
    for raw_part in re.split(r"\s*·\s*", listing.summary or ""):
        part = raw_part.strip()
        if not part:
            continue
        translated = _translate_realta_summary_part(part)
        if translated and translated not in parts:
            parts.append(_ensure_period(translated))

    if not parts:
        return None
    return " ".join(parts[:4])


def _format_facebook_marketplace_description(listing: Listing) -> str | None:
    source_text = listing.raw_text or listing.summary
    lines = [line.strip() for line in source_text.splitlines() if line.strip()]
    description_lines: list[str] = []

    for line in lines:
        if _is_facebook_ui_noise_line(line):
            break
        cleaned = _clean_facebook_marketplace_description_line(line, listing)
        if not cleaned:
            continue
        if cleaned not in description_lines:
            description_lines.append(cleaned)
        if len(description_lines) == 5:
            break

    if not description_lines and listing.source.lower() in {"facebook", "facebook marketplace"}:
        return None
    if not description_lines:
        return _generate_feature_summary(listing)
    return "\n".join(description_lines)


def _clean_facebook_marketplace_description_line(line: str, listing: Listing) -> str | None:
    cleaned = re.sub(r"\s+", " ", line).strip(" ,;:-|")
    cleaned = _strip_facebook_inline_see_more(cleaned)
    if len(cleaned) < 8:
        return None
    if _is_facebook_ui_noise_line(cleaned):
        return None
    if re.match(r"^(?:Group|Group URL|Post timestamp):", cleaned, flags=re.IGNORECASE):
        return None
    if re.fullmatch(r"english\s+below", cleaned, flags=re.IGNORECASE):
        return None
    if re.match(r"^(?:Location|Локация|Price|Цена):", cleaned, flags=re.IGNORECASE):
        return None
    if re.search(r"(?:Сдается|Объявление об аренде)\.?\s*(?:Локация:|Цена:)", cleaned, flags=re.IGNORECASE):
        return None
    if _is_listing_attribute_line(cleaned):
        return None
    if re.fullmatch(r"[\d\s,.]+(?:₪|nis|ils|שח|ש\"ח|ש״ח)|(?:₪|nis|ils|שח|ש\"ח|ש״ח)\s*[\d\s,.]+", cleaned, flags=re.IGNORECASE):
        return None
    if listing.location and _same_text(cleaned, listing.location):
        return None
    if listing.city and _same_text(cleaned, listing.city):
        return None
    if _is_probably_facebook_marketplace_location(cleaned):
        return None

    if _is_contact_or_license_line(cleaned):
        return None

    translated = _translate_description(cleaned)
    translated = re.sub(r"\s+", " ", translated).strip(" ,;:-|")
    if len(translated) < 8:
        return None
    if _contains_hebrew(translated):
        return None
    return translated


def _strip_facebook_inline_see_more(text: str) -> str:
    return re.sub(r"(?:\s*(?:…|\.\.\.)\s*)?see\s+more\s*$", "", text, flags=re.IGNORECASE).strip(" ,;:-|")


def _is_facebook_ui_noise_line(line: str) -> bool:
    cleaned = re.sub(r"\s+", " ", line).strip(" ,;:-|")
    cleaned = re.sub(r"^(?:·|…|\.\.\.)\s*", "", cleaned).strip()
    normalized = cleaned.lower()
    exact_markers = {
        "see more",
        "view more comments",
        "view more answers",
        "view previous comments",
        "write a public comment…",
        "write a public comment...",
        "see original",
        "rate this translation",
    }
    if normalized in exact_markers:
        return True
    return bool(
        re.fullmatch(r"anonymous participant(?: \d+)?", normalized)
        or re.fullmatch(r"view (?:more|previous) (?:comments?|answers?)", normalized)
    )


def _is_probably_facebook_marketplace_location(text: str) -> bool:
    if "," not in text:
        return False
    return bool(re.search(r",\s*(?:TA|M|JM|HA|D|Z|S|C)\s*$", text, flags=re.IGNORECASE))


def _same_text(left: str, right: str) -> bool:
    return re.sub(r"\s+", " ", left).strip().lower() == re.sub(r"\s+", " ", right).strip().lower()


def _is_contact_or_license_line(text: str) -> bool:
    return bool(
        re.search(
            r"(?:wa\.me|\b\+?972[\s-]?\d(?:[\s-]?\d){7,9}\b|\b0\d{1,2}[\s-]?\d{3}[\s-]?\d{4}\b|\b0\d{8,9}\b|hidden information|רישיון|תיווך|לתיאום סיור|לפרטים)",
            text,
            flags=re.IGNORECASE,
        )
    )


def _is_listing_attribute_line(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:\d+(?:[.,]\d+)?\s*(?:beds?|rooms?)\s*·\s*)?\d+(?:[.,]\d+)?\s*baths?\s*·\s*(?:room only|apartment|house|condo)|\d+(?:[.,]\d+)?\s*(?:beds?|rooms?)\s*·\s*\d+(?:[.,]\d+)?\s*baths?\s*·\s*(?:room only|apartment|house|condo)",
            text,
            flags=re.IGNORECASE,
        )
    )


def _format_source_text(listing: Listing) -> str | None:
    if not listing.source:
        return None
    if listing.source.lower() == "realta":
        return None
    return listing.source


def _extract_original_source(listing: Listing) -> str | None:
    text = "\n".join(value for value in [listing.summary, listing.raw_text] if value)
    patterns = [
        r"Original source:\s*([A-Za-z0-9 _-]+)",
        r"\bsource=([A-Za-z0-9 _-]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1).strip()
    return None


def _translate_realta_summary_part(part: str) -> str | None:
    cleaned = part.strip()
    if not cleaned or cleaned.startswith("Original source:"):
        return None
    if cleaned.lower().startswith("актуально:"):
        return None
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*(?:sqm|м²)", cleaned, flags=re.IGNORECASE):
        return None
    match = re.fullmatch(r"floor\s*(-?\d+)(?:/(\d+))?", cleaned, flags=re.IGNORECASE)
    if match:
        return None
    if cleaned.lower().startswith("street:"):
        return None
    if cleaned.lower().startswith("тип:"):
        return None
    if cleaned.lower().startswith("type:"):
        return None
    if cleaned.lower().startswith("улица:") or cleaned.lower().startswith("этаж"):
        return None
    return cleaned if re.search(r"[А-Яа-я]", cleaned) else None


def _translate_realta_property_type(value: str) -> str:
    mapping = {
        "apartment": "квартира",
        "room": "комната",
        "cottage": "коттедж",
        "penthouse": "пентхаус",
        "studio": "студия",
        "duplex": "дуплекс",
        "house": "дом",
    }
    return mapping.get(value.strip().lower(), value)


def _translate_description(text: str) -> str:
    translated = _translate_hebrew_marketplace_description(text)
    translated = _translate_english_description(translated)
    replacements = [
        ("להשכרה", "сдается"),
        ("נדירה להשכרה", "редкая квартира в аренду"),
        ("מתאימה לכולם", "подходит для разных арендаторов"),
        ("מתאים לכולם", "подходит для разных арендаторов"),
        ("דירה", "квартира"),
        ("חדרים", "комнаты"),
        ("חדר", "комната"),
        ("מרווחת", "просторная"),
        ("מרווח", "просторная"),
        ("מרווחים", "просторные"),
        ("מוארת", "светлая"),
        ("שקטה", "тихая"),
        ("נעימה", "приятная"),
        ("משופצת", "после ремонта"),
        ("משופץ", "после ремонта"),
        ("כ-", "около "),
        ("בקומה", "на этаже"),
        ("קומה", "этаж"),
        ("עורפית", "тихая, окна во двор"),
        ("נדירה", "редкая"),
        ("מושלמת לטווח ארוך", "подходит для долгой аренды"),
        ("לטווח ארוך", "для долгой аренды"),
        ("חדר שירות צמוד למטבח", "есть хозяйственная комната рядом с кухней"),
        ("קרובה לתחבורה ציבורית", "рядом общественный транспорт"),
        ("בתי ספר", "школы"),
        ("גנים", "детские сады"),
        ("פארקים וגינות", "парки и зеленые зоны"),
        ("זוגות", "парам"),
        ("שותפים", "соседям/руммейтам"),
        ("יחידים", "одному человеку"),
        ("משפחות", "семьям"),
        ("מיזוג", "кондиционер"),
        ("מיזוג אוויר בכל חדר", "кондиционер в каждой комнате"),
        ("מעלית", "лифт"),
        ("מעלון להעלאת קניות וחפצים", "есть подъемник для покупок и вещей"),
        ("מרפסת", "балкон"),
        ("חניה", "парковка"),
        ("הרבה חניה בסביבה", "рядом обычно есть парковка"),
        ("מחסן", "махсан"),
        ("מרחב מוגן", "бомбоубежище"),
        ('ממ"ד', "мамад"),
        ('ממ״ד', "мамад"),
        ('ממ"ק', "мамак"),
        ('ממ״ק', "мамак"),
        ("מקלט", "миклат"),
        ("ללא תיווך", "без агента"),
        ("לא מתיווך", "без агента"),
        ("מרוהטת", "с мебелью"),
        ("מרוהט", "с мебелью"),
        ("בעלי חיים", "можно с животными"),
        ("חיות מחמד", "можно с животными"),
        ("אפשר בעלי חיים", "можно с животными"),
        ("כניסה מיידית", "въезд сразу"),
        ("מתאים למשפחות, זוגות, שותפים או יחידים", "подходит семьям, парам, соседям и одному человеку"),
    ]
    for source, target in replacements:
        translated = translated.replace(source, target)
    translated = translated.replace("комה", "этаж")
    translated = translated.replace("מתוך", "из")
    translated = translated.replace('מ"ר', "м²")
    return translated


def _translate_hebrew_marketplace_description(text: str) -> str:
    cleaned = text.strip()

    match = re.fullmatch(
        r"דירת\s+(\d+(?:[.,]\d+)?)\s+חדרים\s+מקסימה\s+ומוארת\.\s+נמצאת\s+במרכז\s+העיר,\s+קרובה\s+לכל\s+המוסדות\s+החשובים:\s+עירייה,\s+קופ\"ח,\s+סופרמרקט,\s+רכבת\s+ותחנה\s+מרכזית\.",
        cleaned,
    )
    if match:
        rooms = _format_number(float(match.group(1).replace(",", ".")))
        return (
            f"Милая и светлая {rooms}-комнатная квартира в центре города. "
            "Рядом все важное: мэрия, купат холим, супермаркет, поезд и центральная станция."
        )

    match = re.fullmatch(
        r"כוללת\s+(\d+)\s+חדרי\s+שינה\s+\(אחד\s+ממ[\"״]ד\),\s+סלון,\s+שירותים\s+ומקלחת,\s+מרפסת\s+שמש,\s+חניה\s+פרטית\s+בטאבו\s+ומחסן\.\s+מזגן\s+מיני\s+מרכזי\s+קומה\s+(\d+)\s+עם\s+מעלית\.\s+בניין\s+שקט\s+עם\s+מעט\s+דיירים\.",
        cleaned,
    )
    if match:
        return (
            f"Есть {match.group(1)} спальни, одна из них мамад, салон, туалет и душ, "
            "солнечный балкон, частная парковка в табу и махсан. "
            f"Мини-центральный кондиционер, {match.group(2)} этаж с лифтом; "
            "тихий дом с небольшим количеством жильцов."
        )

    if re.fullmatch(r"מתאימה\s+לזוג\s+או\s+משפחה\s+קטנה\.\s+מתפנה\s+בחודש\s+אוגוסט", cleaned):
        return "Подходит паре или небольшой семье, освобождается в августе."

    match = re.fullmatch(
        r"(\d+(?:[.,]\d+)?)\s*חד[׳']?\s+(\d+(?:[.,]\d+)?)\s*מ[״\"]?ר\s+ו?מרפסת\s+ענקית\s*!*",
        cleaned,
    )
    if match:
        rooms = _format_rooms_label(float(match.group(1).replace(",", ".")))
        area = _format_number(float(match.group(2).replace(",", ".")))
        return f"{rooms}, {area} м² и большой балкон."

    if re.fullmatch(r"מאובזרת\s+עם\s+מוצרי\s+חשמל\s*!*", cleaned):
        return "Оснащена техникой."

    match = re.fullmatch(r"מושכרת\s+עם\s+(\d+)\s+חניות\s+ומחסן\s*!*", cleaned)
    if match:
        return f"Сдается с {match.group(1)} парковочными местами и кладовой."

    if re.fullmatch(r"לכניסה\s+מיידית\s*!*", cleaned):
        return "Въезд сразу."

    if re.fullmatch(r"קרבה\s+למתחם\s+פיאנו\s*,?\s+ירידה\s+לחוף\s+ולטיילת\s*-\s*לנוחות\s+ואיכות\s+חיים\s+לא\s+מתפשרת\s*!*", cleaned):
        return "Рядом комплекс Piano, спуск к пляжу и набережной - комфорт и качество жизни без компромиссов."

    return cleaned


def _translate_english_description(text: str) -> str:
    cleaned = text.strip()

    match = re.fullmatch(
        r"looking\s+for\s+a\s+roommate\s+for\s+a\s+nice,\s+neat\s+and\s+furnished\s+(\d+)\s+bedroom\s+apartment\s+with\s+(\d+)\s+toilets?\.?\s+apartment\s+for\s+rent\s+in\s+the\s+heart\s+of\s+tel\s+aviv,\s+right\s+on\s+dizengoff!?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return (
            f"Ищут соседа в аккуратную меблированную квартиру с {match.group(1)} спальнями "
            f"и {match.group(2)} туалетами в центре Тель-Авива, прямо на Дизенгоф."
        )

    match = re.fullmatch(r"rent:\s*(?:nis|₪)\s*([\d,.\s]+)\s*per\s+month\s*\+\s*bills?", cleaned, flags=re.IGNORECASE)
    if match:
        return f"Аренда: {_format_price_amount_text(match.group(1))} ₪ в месяц + счета."

    if re.fullmatch(r"fully\s+furnished\.?", cleaned, flags=re.IGNORECASE):
        return "Полностью меблирована."

    if re.fullmatch(r"flexible\s+entry\.?", cleaned, flags=re.IGNORECASE):
        return "Гибкая дата въезда."

    match = re.fullmatch(
        r"fully\s+furnished\s+apartment,\s+fully\s+furnished,\s+including:\s*(.+)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        items = _translate_english_furniture_list(match.group(1))
        return f"Полностью меблирована, есть: {items}."

    if re.fullmatch(r"bright\s+apartment\s+near\s+the\s+beach\.?", cleaned, flags=re.IGNORECASE):
        return "Светлая квартира рядом с пляжем."

    if re.fullmatch(r"renovated\s+apartment\s+with\s+more\s+storage\s+space\.?", cleaned, flags=re.IGNORECASE):
        return "Квартира после ремонта с дополнительным местом для хранения."

    if re.fullmatch(r"shared\s+apartment\s+option\s+is\s+possible\.?", cleaned, flags=re.IGNORECASE):
        return "Можно рассмотреть вариант для соседей/руммейтов."

    if re.fullmatch(r"why\s+pay\s+more\??\s+a\s+minute\s+from\s+the\s+sea\s+at\s+a\s+bargain\s+price\.?", cleaned, flags=re.IGNORECASE):
        return "Минута от моря по выгодной цене."

    match = re.fullmatch(
        r"(\d+(?:[.,]\d+)?)\s*rooms?\s*\|\s*building\s+after\s+TAMA\s*\|\s*elevator\s*\+\s*parking\.?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return f"{_format_rooms_label(float(match.group(1).replace(',', '.')))}; дом после ТАМА, есть лифт и парковка."

    match = re.fullmatch(r"sokolov\s+bat\s+yam\s*-\s*one\s+of\s+the\s+most\s+requested\s+streets\s+in\s+the\s+city\.?", cleaned, flags=re.IGNORECASE)
    if match:
        return "Улица Соколов в Бат-Яме - одна из самых востребованных в городе."

    match = re.fullmatch(r"rented\s+at\s+([\d,.\s]+)\s*(?:nis|₪)\s+for\s+a\s+charming\s+tenant\.?", cleaned, flags=re.IGNORECASE)
    if match:
        return f"Сдается за {_format_price_amount_text(match.group(1))} ₪."

    match = re.fullmatch(
        r"\^\^\s*huge\s+and\s+luxurious\s+penthouse\s+apartment\s*-\s*(\d+(?:[.,]\d+)?)\s*rooms?\s+with\s+(\d+)\s+parking\s+spaces?\s+and\s+a\s+huge\s+roof\s+in\s+(.+?)\s*\^\^",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return (
            f"Большой роскошный пентхаус: {_format_rooms_label(float(match.group(1).replace(',', '.')))}, "
            f"{match.group(2)} парковочных места и большая крыша в {match.group(3)}."
        )

    match = re.fullmatch(
        r"[•*-]?\s*(\d+(?:[.,]\d+)?)\s*m2\s*-\s*(\d+(?:[.,]\d+)?)\s*m2\s+built\s*\+\s*(\d+(?:[.,]\d+)?)\s*m2\s+huge\s+private\s+roof\.?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return (
            f"{_format_number(float(match.group(1).replace(',', '.')))} м²: "
            f"{_format_number(float(match.group(2).replace(',', '.')))} м² жилая площадь + "
            f"{_format_number(float(match.group(3).replace(',', '.')))} м² частная крыша."
        )

    if re.fullmatch(r"[•*-]?\s*MMC\s+adjacent\s+to\s+the\s+apartment\.?", cleaned, flags=re.IGNORECASE):
        return "Мамак рядом с квартирой."

    if re.fullmatch(r"[•*-]?\s*amazing\s+view\s+of\s+the\s+sea\s+and\s+the\s+city\.?", cleaned, flags=re.IGNORECASE):
        return "Красивый вид на море и город."

    match = re.fullmatch(
        r"(\d+(?:[.,]\d+)?)\s*rooms?\s+(\d+(?:[.,]\d+)?)\s*(?:square\s+meters|sqm|sq\.?\s*m|m2)\s+and\s+a\s+huge\s+balcony\.?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        rooms = _format_rooms_label(float(match.group(1).replace(",", ".")))
        area = _format_number(float(match.group(2).replace(",", ".")))
        return f"{rooms}, {area} м² и большой балкон."

    if re.fullmatch(r"equipped\s+with\s+electronics\.?", cleaned, flags=re.IGNORECASE):
        return "Оснащена техникой."

    match = re.fullmatch(
        r"rented\s+with\s+(\d+)\s+parking\s+spaces?\s+and\s+a\s+storage\s+room!?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        count = match.group(1)
        return f"Сдается с {count} парковочными местами и кладовой."

    if re.fullmatch(r"for\s+immediate\s+admission\.?", cleaned, flags=re.IGNORECASE):
        return "Въезд сразу."

    if re.fullmatch(
        r"proximity\s+to\s+the\s+Piano\s+Complex,\s+down\s+to\s+the\s+beach\s+and\s+the\s+promenade\s*-\s*for\s+comfort\s+and\s+quality\s+of\s+life\s+is\s+not\s+compromising!?",
        cleaned,
        flags=re.IGNORECASE,
    ):
        return "Рядом комплекс Piano, спуск к пляжу и набережной - комфорт и качество жизни без компромиссов."

    return cleaned


def _format_price_amount_text(value: str) -> str:
    digits = re.sub(r"[^\d]", "", value)
    if not digits:
        return value.strip()
    return f"{int(digits):,}".replace(",", " ")


def _translate_english_furniture_list(value: str) -> str:
    replacements = [
        (r"\bwashing\s+machine\b", "стиральная машина"),
        (r"\bdryer\b", "сушилка"),
        (r"\bdishwasher\b", "посудомоечная машина"),
        (r"\bgarbage\s+dispenser\s+for\s+sink\b", "измельчитель в раковине"),
        (r"\bfurniture\b", "мебель"),
        (r"\bbed\b", "кровать"),
    ]
    result = value
    for pattern, replacement in replacements:
        result = re.sub(pattern, replacement, result, flags=re.IGNORECASE)
    result = re.sub(r"\betc\.?\.?", "и т.д.", result, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", result).strip(" ,.;:-|")


def _remove_technical_fragments(text: str, listing: Listing) -> str:
    cleaned = text
    if listing.rooms is not None:
        room_variants = [
            rf"\b{re.escape(_format_number(listing.rooms))}\s*חדר(?:ים)?\b",
            rf"\b{re.escape(_format_number(listing.rooms))}\s*комнат\w*\b",
        ]
        for pattern in room_variants:
            cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)

    cleaned = re.sub(r"\(\s*\d+(?:[.,]\d+)?\s*м²\s*\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"этаж\s*\d+\s*из\s*\d+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"этаж\s*\d+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bиз\s*\d+\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b\d+(?:[.,]\d+)?\s*м²\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bчерез (?:агента|брокера)\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    return cleaned


def _format_number(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return str(value).replace(".0", "")


def _contains_hebrew(text: str) -> bool:
    return bool(re.search(r"[\u0590-\u05FF]", text))


def _bidi_safe(text: str) -> str:
    if _contains_hebrew(text):
        return f"\u2067{text}\u2069"
    return text


def _force_ltr(text: str) -> str:
    return f"\u200e{text}"


def _truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text

    available = max(limit - RESERVED_TRAILER_LENGTH, 0)
    if available <= 0:
        return text[:limit]

    head = text[:available].rstrip()
    if "\n" in head:
        head = head.rsplit("\n", 1)[0].rstrip() or head

    return f"{head}\n\nОписание обрезалось. Полный текст можно открыть по кнопке ниже."


def _format_street(street: str) -> str:
    value = street.strip()
    if _contains_hebrew(value) and not value.startswith("ул."):
        return f"ул. {value}"
    return value


def _ensure_period(text: str) -> str:
    if re.search(r"[.!?]$", text):
        return text
    return f"{text}."


def _generate_feature_summary(listing: Listing) -> str | None:
    if not listing.features:
        return None
    if _collect_features(listing):
        return None
    return f"В квартире есть {', '.join(listing.features)}."
