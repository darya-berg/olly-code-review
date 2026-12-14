"""Bound the free Komo collector to configured cities plus current customer demand."""
from __future__ import annotations

from datetime import timedelta

from olly.db import Database
from olly.location_normalization import normalize_location_text
from olly.search_flow import deserialize_list
from olly.subscriptions import utcnow


KOMO_CITY_NAMES = {
    "tel_aviv_yafo": "תל אביב יפו", "haifa": "חיפה", "ramat_gan": "רמת גן",
    "bat_yam": "בת ים", "givatayim": "גבעתיים", "herzliya": "הרצליה",
    "holon": "חולון", "petah_tikva": "פתח תקווה", "netanya": "נתניה",
    "jerusalem": "ירושלים", "rishon_lezion": "ראשון לציון", "rehovot": "רחובות",
    "ashdod": "אשדוד", "ashkelon": "אשקלון", "beer_sheva": "באר שבע",
    "kfar_saba": "כפר סבא", "raanana": "רעננה", "hadera": "חדרה",
    "nahariya": "נהריה", "eilat": "אילת", "tiberias": "טבריה",
    "kiryat_yam": "קריית ים", "kiryat_motzkin": "קריית מוצקין",
    "kiryat_bialik": "קריית ביאליק", "kiryat_ata": "קריית אתא",
}


def komo_cities_for_demand(db: Database, configured: list[str], *, max_locations: int = 12) -> list[str]:
    cities = list(dict.fromkeys(KOMO_CITY_NAMES.get(normalize_location_text(city).city_id, city) for city in configured))
    seen_ids = {normalize_location_text(city).city_id for city in cities}
    cutoff = (utcnow() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    searches = sorted(db.list_active_searches(), key=lambda s: s["created_at"] or "", reverse=True)
    for search in searches:
        if (search["created_at"] or "") < cutoff or not db.user_has_delivery_access(int(search["user_id"])):
            continue
        options = deserialize_list(search["city_options"]) or [search["city"]]
        for city in options:
            city_id = normalize_location_text(city).city_id
            if city_id in seen_ids or city_id not in KOMO_CITY_NAMES or len(cities) >= max_locations:
                continue
            cities.append(KOMO_CITY_NAMES[city_id])
            seen_ids.add(city_id)
    return cities


def komo_budget_scans_for_demand(db: Database, *, max_locations: int = 4, max_budget: int = 3500) -> list[tuple[str, int]]:
    """A small extra pass prevents expensive recent cards hiding cheap apartments."""
    budgets: dict[str, int] = {}
    cutoff = (utcnow() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    searches = sorted(db.list_active_searches(), key=lambda s: s["created_at"] or "", reverse=True)
    for search in searches:
        price = search["max_price"]
        if (search["created_at"] or "") < cutoff or price is None or not 500 <= price <= max_budget:
            continue
        if search["housing_type"] != "apartment" or search["lease_type"] != "long_term":
            continue
        if not db.user_has_delivery_access(int(search["user_id"])):
            continue
        for city in deserialize_list(search["city_options"]) or [search["city"]]:
            city_id = normalize_location_text(city).city_id
            name = KOMO_CITY_NAMES.get(city_id)
            if not name:
                continue
            if name in budgets:
                budgets[name] = min(budgets[name], int(price))
            elif len(budgets) < max_locations:
                budgets[name] = int(price)
    return list(budgets.items())
