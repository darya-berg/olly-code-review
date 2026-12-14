"""Evidence and loss checks shared by local parsing, AI parsing and support reports.

A model proposes fields, never a replacement for the saved search. Evidence is
kept in events, alongside the existing structured search, without a DB migration.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from olly.models import ParsedQuery
from olly.location_normalization import find_location_matches, normalize_location_text
from olly.query_requirements import UNFURNISHED, furniture_request
from olly.listing_conditions import ABOVE_GROUND, NOT_FIRST, TAMA_COMPLETED, NEW_OR_GOOD_CONDITION, JAFFA_WITH_NEIGHBORS, JAFFA_OR_NORTH_BAT_YAM, BATHROOM_PREFIX, FLOOR_LIFT_PREFIX

ROOM_FIELDS = ("rooms", "rooms_options", "rooms_min", "rooms_max")
LOCATION_FIELDS = ("city", "city_options", "district", "district_options", "neighborhood", "neighborhood_options",
                   "location_city_id", "location_district_id", "location_neighborhood_id")
PREFERENCE_FIELDS = ("important_preferences", "nice_to_have_preferences", "free_text_preferences")
BOOL_PREFERENCES = {"no_broker": "без агента", "pets_allowed": "можно с питомцами", "balcony": "балкон",
                    "furniture": "мебель", "elevator": "лифт", "parking": "парковка", "mamad": "мамад"}
ALLOWED_FIELDS = tuple(f.name for f in fields(ParsedQuery)
                       if f.name != "raw_query" and not f.name.startswith(("location_", "preferred_")))
STRICT_PREFIX = "обязательно: "
UNVERIFIED_PREFIX = "проверить: "
PREFERENCE_ALIASES = {"parking": "парковка", "elevator": "лифт", "balcony": "балкон",
                      "furniture": "мебель", "furnished": "мебель", "unfurnished": "без мебели",
                      "no broker": "без агента", "без маклера": "без агента", "mamad": "мамад"}


def normalize_preference(value: str) -> str:
    prefix = STRICT_PREFIX if value.startswith(STRICT_PREFIX) else ""
    body = value[len(prefix):] if prefix else value
    if body in {ABOVE_GROUND, NOT_FIRST, TAMA_COMPLETED, NEW_OR_GOOD_CONDITION, JAFFA_WITH_NEIGHBORS, JAFFA_OR_NORTH_BAT_YAM} or body.startswith((BATHROOM_PREFIX, FLOOR_LIFT_PREFIX)):
        return body
    return prefix + PREFERENCE_ALIASES.get(body.casefold(), body)


@dataclass(frozen=True)
class ConditionEvidence:
    field: str
    quote: str
    priority: str = "required"


def validate_evidence(raw: str, payload: dict[str, Any]) -> list[ConditionEvidence]:
    """Reject missing/fabricated provenance, including unquoted model additions."""
    evidence = []
    for item in payload.get("evidence", []):
        field, quote, priority = item.get("field"), item.get("quote"), item.get("priority")
        if field not in ALLOWED_FIELDS or not isinstance(quote, str) or not quote.strip() or quote not in raw:
            raise ValueError("invalid_condition_evidence")
        if priority not in {"required", "preferred"}:
            raise ValueError("invalid_condition_priority")
        if field in BOOL_PREFERENCES and payload.get(field) is False:
            explicit_unfurnished = field == "furniture" and re.search(r"без\s+мебел|unfurnished|ללא\s+ריהוט", quote, re.I)
            if not explicit_unfurnished and not re.search(r"убер|убра|удал|не\s+(?:нуж|обязател|важ)|необязател|можно\s+(?:и\s+)?(?:с|без|через)|без\s+разницы|remove|optional|doesn.?t\s+matter", quote, re.I):
                raise ValueError("unconfirmed_condition_removal")
        evidence.append(ConditionEvidence(field, quote, priority))
    covered = {e.field for e in evidence}
    for field in ALLOWED_FIELDS:
        value = payload.get(field)
        # Default enum values are not claims; explicit changes to them need evidence.
        if field in {"housing_type", "lease_type"} and value in {"apartment", "long_term"}:
            continue
        if value not in (None, False, "", [], 0) and field not in covered:
            raise ValueError("unquoted_condition:" + field)
    for quote in payload.get("unresolved_conditions", []):
        if not isinstance(quote, str) or not quote.strip() or quote not in raw:
            raise ValueError("invalid_unresolved_condition")
    return evidence


def apply_evidenced_fields(base: ParsedQuery, candidate: ParsedQuery, evidence: list[ConditionEvidence]) -> ParsedQuery:
    """Only explicit fields can overwrite defaults/false values in an edit."""
    changes: dict[str, Any] = {}
    names = {e.field for e in evidence}
    if names.intersection(ROOM_FIELDS):
        names.update(ROOM_FIELDS)
    if names.intersection({"city", "city_options"}):
        candidate = _recover_city_from_evidence(candidate, evidence)
        names.update({"city", "city_options", "location_city_id"})
    if names.intersection({"district", "district_options"}):
        names.update({"district", "district_options", "location_district_id"})
    if names.intersection({"neighborhood", "neighborhood_options"}):
        names.update({"neighborhood", "neighborhood_options", "location_neighborhood_id"})
    for name in names:
        value = getattr(candidate, name)
        if name in {"important_preferences", "nice_to_have_preferences"}:
            value = list(dict.fromkeys(getattr(base, name) + value))
        elif name == "free_text_preferences" and value and base.free_text_preferences:
            value = base.free_text_preferences if value in base.free_text_preferences else base.free_text_preferences + "; " + value
        changes[name] = value
    result = replace(base, **changes)
    result.important_preferences = list(dict.fromkeys(normalize_preference(p) for p in result.important_preferences))
    result.nice_to_have_preferences = list(dict.fromkeys(normalize_preference(p) for p in result.nice_to_have_preferences))
    for e in evidence:
        preference = BOOL_PREFERENCES.get(e.field)
        if not preference:
            continue
        result.important_preferences = [p for p in result.important_preferences
                                       if p != preference and not (e.priority == "preferred" and p == STRICT_PREFIX + preference)]
        result.nice_to_have_preferences = [p for p in result.nice_to_have_preferences if p not in {preference, STRICT_PREFIX + preference}]
        if getattr(candidate, e.field):
            target = result.nice_to_have_preferences if e.priority == "preferred" else result.important_preferences
            target.append(preference)
            if e.priority == "preferred":
                setattr(result, e.field, False)
        else:
            result.important_preferences = [p for p in result.important_preferences if p != STRICT_PREFIX + preference]
    result.nice_to_have_preferences = list(dict.fromkeys(
        p[len(STRICT_PREFIX):] if p.startswith(STRICT_PREFIX) else p
        for p in result.nice_to_have_preferences))
    furniture = furniture_request(candidate.raw_query)
    if furniture:
        opposite = "мебель" if furniture == UNFURNISHED else UNFURNISHED
        result.furniture = furniture != UNFURNISHED
        result.important_preferences = [p for p in result.important_preferences if p not in {opposite, STRICT_PREFIX + opposite}]
        if furniture not in result.important_preferences and furniture not in result.nice_to_have_preferences:
            result.important_preferences.append(furniture)
    if any(p.startswith(FLOOR_LIFT_PREFIX) and p.endswith(' или лифт') for p in result.important_preferences) and 'обязательно: лифт' not in result.important_preferences:
        result.elevator = False
        result.important_preferences = [p for p in result.important_preferences if p != 'лифт']
    if {JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS}.intersection(result.important_preferences):
        from olly.location_scope import resolve_location_scope
        result = resolve_location_scope(result)
    return result


def _recover_city_from_evidence(candidate: ParsedQuery, evidence: list[ConditionEvidence]) -> ParsedQuery:
    """Recover malformed model labels only from an unambiguous source quote."""
    cities = candidate.city_options or ([candidate.city] if candidate.city else [])
    if len(cities) != 1 or normalize_location_text(cities[0]).city:
        return candidate
    source_cities = {}
    for item in evidence:
        if item.field not in {"city", "city_options"} or not item.quote or item.quote not in candidate.raw_query:
            continue
        if re.search(r"\b(?:не|кроме|без|исключая|not|excluding|without)\b", item.quote, re.I):
            continue
        for match in find_location_matches(item.quote):
            if match.kind == "city":
                source_cities[match.location.city_id] = match.location
    if len(source_cities) != 1:
        return candidate
    location = next(iter(source_cities.values()))
    return replace(candidate, city=location.city, city_options=[location.city], location_city_id=location.city_id)


def local_loss_issues(raw: str, query: ParsedQuery) -> list[str]:
    """Independent checks run even when AI is disabled, times out or is rejected."""
    issues = []
    if re.search(r"\d\s*[-хx]?\s*комн|\b(?:двушк|тр[её]шк)|\b(?:две|три|четыре)\s+комнат", raw, re.I) and not re.search(r"не\s+(?:надо\s+)?искать", raw, re.I):
        if not any(getattr(query, f) for f in ROOM_FIELDS) and not re.search(r"комнат\w*\s+не\s*важ|любые\s+комнат", raw, re.I):
            issues.append("число комнат")
    if re.search(r"без\s+(?:комисси\w*|маклера|агента|посредник\w*)", raw, re.I) and not query.no_broker:
        if not re.search(r"убери|убрать|не\s+важ", raw, re.I):
            issues.append("отсутствие комиссии")
    if re.search(r"\bна\s+(?:\d+|два|две|три|пару|несколько)\s+месяц", raw, re.I) and query.lease_type != "short_term":
        issues.append("срок аренды")
    # Unsupported mandatory conditions must not disappear during a fallback.
    if re.search(r"(?:только|обязательно)\b[^\n,.]{0,30}(?:туалет|залог|депозит|гарант|сад|двор|ремонт)", raw, re.I):
        if not re.search(r"необязательно|не\s+важ|убери", raw, re.I):
            issues.append("обязательное условие, которое пока нельзя проверить по объявлениям")
    return issues


def local_evidence(raw: str, query: ParsedQuery) -> list[ConditionEvidence]:
    """For deterministic extraction the complete message is the source span."""
    defaults = asdict(ParsedQuery())
    return [ConditionEvidence(key, raw) for key, value in asdict(query).items()
            if key in ALLOWED_FIELDS and value != defaults[key] and raw.strip()]


def contract_audit(raw: str, query: ParsedQuery, *, before: ParsedQuery | None = None,
                   evidence: list[ConditionEvidence] | None = None, issues: list[str] | None = None) -> dict[str, Any]:
    now = asdict(query)
    previous = asdict(before) if before else {}
    return {
        "version": 1,
        "intent": "update" if before else "create",
        "changed_fields": [key for key in now if key != "raw_query" and now[key] != previous.get(key)],
        "evidence": [asdict(e) for e in (evidence or [])],
        "issues": list(dict.fromkeys((issues or []) + local_loss_issues(raw, query))),
    }
