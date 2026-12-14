"""Validated, demand-driven places. Government locality codes; cached OSM areas.

Only place labels are sent to the configurable geocoder, never user queries.
Runtime additions are atomic, shared by bot/collectors, and kept out of Git.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import requests

from olly.config import BASE_DIR, env

OFFICIAL_PATH = BASE_DIR / 'data/location_catalog/official_localities.json'


def key(text):
    return re.sub(r'\s+', ' ', re.sub(r"[\"'’׳״]", '', str(text).casefold().replace('־', ' ').replace('-', ' '))).strip()


def runtime_path():
    return Path(env('OLLY_LOCATION_REGISTRY_PATH', str(BASE_DIR / 'data/locations/registry.json')))


def runtime_cities():
    path = runtime_path()
    try:
        return _read_runtime(str(path), path.stat().st_mtime_ns)
    except FileNotFoundError:
        return []


@lru_cache(maxsize=2)
def _read_runtime(path, stamp):
    return json.loads(Path(path).read_text(encoding='utf-8')).get('cities', [])


def registry_stamp():
    path = runtime_path()
    try:
        return str(path), path.stat().st_mtime_ns
    except FileNotFoundError:
        return str(path), 0


@lru_cache(maxsize=1)
def official_localities():
    return json.loads(OFFICIAL_PATH.read_text(encoding='utf-8'))['localities']


def catalog_cities():
    from olly.location_normalization import CATALOG_PATH
    return json.loads(CATALOG_PATH.read_text(encoding='utf-8'))['cities'] + runtime_cities()


def city_record(value):
    needle = key(value or '')
    if not needle:
        return None
    matches = [c for c in catalog_cities() if needle in {key(x) for x in [c['id'], c['display'], *c.get('aliases', [])]}]
    return matches[0] if len({c['id'] for c in matches}) == 1 else None


def official_record(value):
    needle = key(value or '')
    if not needle:
        return None
    matches = [c for c in official_localities() if needle in {key(c[x]) for x in ('he', 'en', 'ru') if c[x]}]
    return matches[0] if len(matches) == 1 else None


def locality_for_city(value):
    c = city_record(value)
    if c:
        for a in [*c.get('aliases', []), c['display']]:
            record = official_record(a)
            if record:
                return record
    return official_record(value)


def add_place(city, *, area=None):
    """Merge a validated record with a cross-process lock; never overwrite base data."""
    path = runtime_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cities = json.loads(path.read_text(encoding='utf-8')).get('cities', []) if path.exists() else []
        base = next((c for c in catalog_cities() if c['id'] == city['id']), city)
        current = next((c for c in cities if c['id'] == city['id']), None)
        if current is None:
            current = json.loads(json.dumps(base))
            cities.append(current)
        current['aliases'] = list(dict.fromkeys([*current.get('aliases', []), *city.get('aliases', [])]))
        if area:
            districts = current.setdefault('districts', [])
            existing = next((d for d in districts if d['id'] == area['id']), None)
            if existing is None:
                districts.append(area)
            else:
                existing['aliases'] = sorted(set(existing.get('aliases', [])) | set(area['aliases']))
        part = path.with_suffix('.part')
        part.write_text(json.dumps({'cities': cities}, ensure_ascii=False), encoding='utf-8')
        os.chmod(part, 0o600)
        part.replace(path)
    return current


def activate_city(record, *, alias=None):
    existing = city_record(record['he']) or city_record(record['en'])
    if existing:
        if alias and key(alias) not in {key(a) for a in [existing['display'], *existing.get('aliases', [])]}:
            return add_place(dict(existing, aliases=[*existing.get('aliases', []), alias]))
        return existing
    aliases = [x for x in (record['he'], record['en'], record['ru'], alias) if x]
    city = {'id': f"locality_{record['code']}", 'display': record['ru'] or alias or record['en'].title(),
            'aliases': list(dict.fromkeys(aliases)), 'districts': [], 'official_code': record['code']}
    return add_place(city)


def _safe_label(value):
    return isinstance(value, str) and 2 <= len(value) <= 90 and bool(re.fullmatch(r"[^\W\d_][^\d\n/@:<>]*", value, re.U))


def lookup_place(label, city_hint=None):
    """User-triggered lookup only. Cache failures too; serialize and pace globally."""
    if not _safe_label(label):
        return []
    query = label + (', ' + city_hint if city_hint else '')
    root = runtime_path().parent
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'geocoder.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache_path = root / 'geocoder-cache.json'
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        cached = cache.get(query)
        if cached and time.time() - cached['at'] < (86400 * 30 if cached['rows'] else 3600):
            return cached['rows']
        lock.seek(0)
        previous = float(lock.read() or '0')
        time.sleep(max(0, 1.1 - (time.time() - previous)))
        lock.seek(0); lock.truncate(); lock.write(str(time.time())); lock.flush()
        try:
            response = requests.get(env('OLLY_GEOCODER_URL', 'https://nominatim.openstreetmap.org/search'),
                params={'q': query, 'format': 'jsonv2', 'countrycodes': 'il', 'namedetails': 1,
                        'addressdetails': 1, 'limit': 5, 'accept-language': 'ru,en,he'},
                headers={'User-Agent': 'OllyRentalBot/1.0 (https://t.me/olly_home_bot)'}, timeout=6)
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list):
                return []
            rows = [r for r in rows if isinstance(r, dict) and r.get('address', {}).get('country_code') == 'il']
        except (requests.RequestException, ValueError):
            rows = []
        cache[query] = {'at': time.time(), 'rows': rows}
        part = cache_path.with_suffix('.part')
        part.write_text(json.dumps(cache, ensure_ascii=False)); os.chmod(part, 0o600); part.replace(cache_path)
        return rows


# A name variant is only a lookup hint, never proof of a real place.
_CYRILLIC = dict(zip('абвгдеёзийклмнопрстуфхцчшщыэюя',
                    ['a','b','v','g','d','e','yo','z','i','y','k','l','m','n','o','p','r','s','t','u','f','h','tz','ch','sh','shch','y','e','yu','ya']))
_CYRILLIC.update({'ь':'', 'ъ':''})


def place_candidates(label, city_hint=None):
    rows = lookup_place(label, city_hint) if city_hint else lookup_place(label)
    if not rows and re.search(r'[а-яё]', label, re.I):
        latin = ''.join(_CYRILLIC.get(c, c) for c in label.casefold()).replace('-', ' ')
        rows = lookup_place(latin, city_hint) if city_hint else lookup_place(latin)
    return rows


def _name_matches(label, row):
    from difflib import SequenceMatcher
    def compact(value):
        value = ''.join(_CYRILLIC.get(c, c) for c in key(value))
        return re.sub(r'[^\w]', '', value)
    needle = compact(label)
    for name in _names(row):
        candidate = compact(name)
        if needle == candidate:
            return True
        if min(len(needle), len(candidate)) >= 6 and SequenceMatcher(None, needle, candidate).ratio() >= 0.9:
            return True
    return False


@dataclass
class PlaceResolution:
    query: object
    clarification: str | None = None
    osm: bool = False
    learned: bool = False


def _raw_area_label(raw):
    match = re.search(r'\b(?:район[еа]?|микрорайон[еа]?|neighbou?rhood)\s+([^,;\n]+)', raw, re.I)
    if not match:
        return None
    return re.split(r'\s+(?:до\s+\d|от\s+\d|\d|в\s+|бюджет|с\s+|без\s+)', match[1], maxsplit=1, flags=re.I)[0].strip(' .') or None


def _area_label(raw, query):
    from olly.location_normalization import normalize_location_text
    # The user's explicit name takes precedence over an AI-normalized area
    # accidentally mapped to a same-named neighborhood in another city.
    raw_name = _raw_area_label(raw)
    names = [raw_name] if raw_name else [query.neighborhood, query.district]
    for name in names:
        if name:
            loc = normalize_location_text(name, city_hint=query.city)
            parent = normalize_location_text(query.city)
            if not loc.district_id or parent.city_id and loc.city_id != parent.city_id:
                return name
    return None


def _parent_of_osm(row):
    a = row.get('address', {})
    return a.get('city') or a.get('town') or a.get('village') or a.get('municipality')


def _names(row):
    nd = row.get('namedetails', {})
    return list(dict.fromkeys(str(v) for k, v in nd.items() if k == 'name' or k.startswith(('name:', 'alt_name', 'official_name'))))


def _is_area(row):
    return (row.get('category') == 'place' and row.get('type') in {'suburb', 'neighbourhood', 'quarter', 'borough'}
            or row.get('category') == 'boundary' and row.get('type') == 'administrative'
            and 20 <= int(row.get('place_rank', 0)) <= 26)


def _resolve_sync(query, raw, city_hint):
    from olly.location_normalization import normalize_location_text
    from olly.location_scope import resolve_location_scope
    result = PlaceResolution(query)
    options = query.city_options or ([query.city] if query.city else [])
    for value in options:
        if normalize_location_text(value).city_id:
            continue
        official = official_record(value)
        if official:
            activate_city(official, alias=value); result.learned = True
    # Without AI, recognize official names only at explicit place positions.
    if not options:
        candidate = re.search(r'(?:^|\b(?:в|город[еа]?|кибуц[еа]?|мошав[еа]?))\s*([^,;\n]+)', raw, re.I)
        label = re.split(r'\s+(?:до\s+\d|от\s+\d|\d|с\s+|без\s+)', candidate[1], maxsplit=1, flags=re.I)[0].strip() if candidate else ''
        # Prefer an explicit preposition over a leading "ищу квартиру ...".
        explicit = re.search(r'\b(?:в|город[еа]?|кибуц[еа]?|мошав[еа]?)\s+([^,;\n]+)', raw, re.I)
        if explicit:
            label = re.split(r'\s+(?:до\s+\d|от\s+\d|\d|с\s+|без\s+)', explicit[1], maxsplit=1, flags=re.I)[0].strip()
            label = re.sub(r'^(?:кибуц[еа]?|мошав[еа]?|город[еа]?)\s+', '', label, flags=re.I)
        official = official_record(label)
        if official:
            city = activate_city(official, alias=label); options = [city['display']]; result.learned = True
        elif (_safe_label(label)
              and ((explicit and re.search(r'\b(?:город[еа]?|кибуц[еа]?|мошав[еа]?|ищу\s+в|квартир\w*\s+в)\b', raw, re.I))
                   or (not city_hint and (query.max_price or query.rooms) and label[:1].isupper()))
              and not re.match(r'^(?:район|центр|люб|квартир|сутки|день|дом[ае]?\b|ищ|сним|нуж|студи|комнат|до\b|от\b|бюджет|этаж|меб|хорош|нов|добав|не\b|ремонт|только)', label, re.I)):
            options = [label]
    canonical = []
    unresolved = sum(not normalize_location_text(v).city_id for v in options)
    if unresolved > 2:
        result.clarification = 'Добавлю новые места по очереди. Напиши сначала один или два населённых пункта.'
        return result
    for value in options:
        location = normalize_location_text(value)
        if not location.city_id:
            result.osm = True
            candidates = {}
            for row in place_candidates(value):
                if not _name_matches(value, row) or row.get('category') != 'place' or row.get('type') not in {'city', 'town', 'village', 'hamlet'}:
                    continue
                matches = {r['code']: r for n in _names(row) if (r := official_record(n))}
                candidates.update(matches)
            if len(candidates) != 1:
                result.clarification = (
                    '✨ Упс, не уверен, что правильно понял, где именно ищем.\n\n'
                    'Напиши название города на иврите или английском ☺️'
                )
                return result
            c = activate_city(next(iter(candidates.values())), alias=value)
            result.learned = True
            location = normalize_location_text(c['display'])
        if location.city not in canonical:
            canonical.append(location.city)
    if canonical:
        query = replace(query, city=canonical[0], city_options=canonical,
                        location_city_id=normalize_location_text(canonical[0]).city_id if len(canonical) == 1 else None)
    raw_area = _raw_area_label(raw)
    if raw_area and len(query.city_options) <= 1:
        known_area = normalize_location_text(raw_area, city_hint=query.city or city_hint)
        parent_id = normalize_location_text(query.city or city_hint).city_id
        if known_area.district_id and (not parent_id or known_area.city_id == parent_id):
            query = replace(query, city=known_area.city, city_options=[known_area.city],
                location_city_id=known_area.city_id, district=known_area.district,
                district_options=[known_area.district], location_district_id=known_area.district_id,
                neighborhood=known_area.neighborhood,
                neighborhood_options=[known_area.neighborhood] if known_area.neighborhood else [],
                location_neighborhood_id=known_area.neighborhood_id)
    area_name = _area_label(raw, query)
    if area_name:
        parent = query.city or city_hint
        # Generic directions remain the established existing conditions.
        if re.fullmatch(r'(?:центр\w*|север\w*|юг\w*|запад\w*|восток\w*|рядом|окрестност\w*)', area_name, re.I):
            result.query = query
            return result
        result.osm = True
        parent_record = city_record(parent) if parent else None
        official_parent = locality_for_city(parent) if parent else None
        hint = official_parent['he'] if official_parent else parent
        candidates = {}
        for row in place_candidates(area_name, hint):
            if not _name_matches(area_name, row) or not _is_area(row):
                continue
            actual_parent = city_record(_parent_of_osm(row))
            if not actual_parent:
                record = official_record(_parent_of_osm(row))
                if record and (not official_parent or record['code'] == official_parent['code']):
                    actual_parent = activate_city(record)
            if not actual_parent or parent_record and actual_parent['id'] != parent_record['id']:
                continue
            names = _names(row)
            nd = row.get('namedetails', {})
            identity = key(nd.get('name:he') or nd.get('name:en') or row.get('name', ''))
            candidates[(actual_parent['id'], identity)] = (actual_parent, row, names)
        if len(candidates) != 1:
            result.clarification = (
                '✨ Хочу уточнить, какой район ты имеешь в виду.\n\n'
                'Напиши его название на иврите или английском и укажи город, '
                'чтобы я искал именно там ☺️'
            )
            result.query = query
            return result
        parent_record, row, names = next(iter(candidates.values()))
        area = {'id': f"osm_{row['osm_type']}_{int(row['osm_id'])}", 'display': area_name,
                'aliases': list(dict.fromkeys([area_name, *names])), 'neighborhoods': [],
                'source': 'https://www.openstreetmap.org/' + row['osm_type'] + '/' + str(int(row['osm_id']))}
        add_place(parent_record, area=area)
        query = replace(query, city=parent_record['display'], city_options=[parent_record['display']],
                        location_city_id=parent_record['id'], district=area_name, district_options=[area_name],
                        location_district_id=area['id'], neighborhood=None, neighborhood_options=[], location_neighborhood_id=None)
        if re.search(r'желательно|предпочтительно|в приоритете|prefer|ideally', raw, re.I) and not re.search(r'только|строго|only|strictly', raw, re.I):
            query = replace(query, district=None, district_options=[], location_district_id=None,
                preferred_district_options=list(dict.fromkeys([*query.preferred_district_options, area_name])),
                preferred_location_district_ids=list(dict.fromkeys([*query.preferred_location_district_ids, area['id']])))
        result.learned = True
    result.query = resolve_location_scope(query)
    return result


async def resolve_query_places(query, *, raw_text, city_hint=None):
    return await asyncio.to_thread(_resolve_sync, query, raw_text, city_hint)
