"""Persistent, bounded locality collection driven by active customer searches.

The worker never constructs a Telegram sender. It shares Yad2's existing budget.
Area filters stay on the search; sources lacking an area ID scan the parent city.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import defusedxml.ElementTree as ET

from olly.location_normalization import normalize_location_text
from olly.place_catalog import city_record, locality_for_city, key
from olly.search_flow import deserialize_list
from olly.sources.komo import KomoSource
from olly.sources.realta import RealtaSource
from olly.sources.yad2 import Yad2Source
from olly.sources.yad2_apify import SEARCH_URL_ACTOR

SOURCES = ('Komo', 'Realta', 'yad2')
REGION_IDS = {'krayot', 'hof_hacarmel', 'misgav'}


def cities_for_query(query):
    if hasattr(query, 'keys'):
        values = deserialize_list(query['city_options']) or [query['city']]
    else:
        values = query.city_options or [query.city]
    found = {}
    for value in values:
        location = normalize_location_text(value)
        if location.city_id == 'krayot':
            for name in ['Кирьят-Ям', 'Кирьят-Моцкин', 'Кирьят-Бялик', 'Кирьят-Ата']:
                c = city_record(name)
                if c: found[c['id']] = c
        elif location.city_id and location.city_id not in REGION_IDS:
            c = city_record(location.city)
            if c: found[c['id']] = c
    return list(found.values())


def enqueue_query(db, query):
    cities = cities_for_query(query)
    with db._connect() as conn:
        for city in cities:
            for source in SOURCES:
                conn.execute('''INSERT INTO location_collection(city_id,source) VALUES (?,?)
                    ON CONFLICT(city_id,source) DO UPDATE SET requested_at=CURRENT_TIMESTAMP''', (city['id'], source))
    return cities


def active_cities(db):
    result = {}
    for search in db.list_active_searches():
        if not db.user_has_delivery_access(int(search['user_id'])):
            continue
        # list_active_searches already excludes paused/blocked users.
        for city in cities_for_query(search):
            result[city['id']] = city
    return result


def coverage_text(db, query):
    cities = cities_for_query(query)
    statuses = []
    with db._connect() as conn:
        for city in cities:
            rows = conn.execute('SELECT source,status,fetched FROM location_collection WHERE city_id=?', (city['id'],)).fetchall()
            for row in rows:
                statuses.append(row['status'])
    if not statuses:
        return 'Сохраню точную географию поиска и проверю объявления в подключённых источниках.'
    if 'budget_wait' in statuses:
        return 'Место добавлено в мониторинг. Проверяю Komo и Realta; Yad2 продолжит после обновления дневного лимита.'
    if any(s in {'pending', 'collecting', 'failed'} for s in statuses):
        return 'Место добавлено в мониторинг Komo, Realta и Yad2. Проверяю источники; пока покажу подходящее из собранной базы.'
    if all(s in {'empty', 'unsupported'} for s in statuses):
        return 'Место добавлено в мониторинг. При последней проверке новых объявлений в доступных источниках не нашёл. Продолжу проверять.'
    return 'Продолжаю мониторинг этого места. Пришлю новые объявления, которые подходят под твои условия.'


class BoundedSession:
    """Wrap an existing requests session: paced, bounded, no refusal retries."""
    def __init__(self, session, *, max_requests=18):
        self.session, self.calls, self.max_requests = session, 0, max_requests
        self.previous = 0.0

    def get(self, url, **kwargs):
        import time
        if self.calls >= self.max_requests:
            raise RuntimeError('Location request budget reached')
        time.sleep(max(0, 1.1 - (time.monotonic() - self.previous)))
        self.previous = time.monotonic(); self.calls += 1
        kwargs['timeout'] = min(kwargs.get('timeout', 15), 15)
        kwargs['allow_redirects'] = False
        response = self.session.get(url, **kwargs)
        # Existing parsers sometimes swallow HTTP errors. Raise a non-requests
        # error here so a refusal is never recorded as an empty successful page.
        if response.status_code >= 300:
            raise RuntimeError('Location source HTTP error')
        if any(marker in response.text[:50000].casefold() for marker in
               ('radware', 'shieldsquare', 'validate.perfdrive', 'access denied', 'verify you are human')):
            raise RuntimeError('Location source access blocked')
        return response

    def close(self):
        self.session.close()


class LocalRealta(RealtaSource):
    def fetch_listings(self):
        return self._fetch_sitemap_listings(set())


class ExactCitySource:
    """Do not trust providers that fall back to another or to all localities."""
    def __init__(self, inner, city_id):
        self.inner, self.city_id = inner, city_id
        self.name, self.city_name = inner.name, city_id
        self.confirms_live_presence = getattr(inner, 'confirms_live_presence', False)
        self.raw_fetched = 0

    def fetch_listings(self):
        rows = self.inner.fetch_listings()
        self.raw_fetched = len(rows)
        result = []
        for row in rows:
            # Re-normalize only structured address fields, never a description
            # mentioning a nearby city. This also enriches newly learned areas.
            loc = normalize_location_text(' '.join(x for x in [row.city, row.district, row.neighborhood, row.location] if x), city_hint=row.city)
            if loc.city_id != self.city_id:
                continue
            result.append(replace(row, city=loc.city, location_city_id=loc.city_id,
                district=loc.district or row.district, location_district_id=loc.district_id or row.location_district_id,
                neighborhood=loc.neighborhood or row.neighborhood,
                location_neighborhood_id=loc.neighborhood_id or row.location_neighborhood_id))
        return result


def _realta_slug(city, session):
    response = session.get('https://realta.co.il/sitemap-index.xml', timeout=15)
    response.raise_for_status()
    candidates = []
    names = {key(x) for x in [city['display'], *city.get('aliases', [])]}
    official = locality_for_city(city['display'])
    if official:
        names.update(key(official[x]) for x in ('he', 'en', 'ru') if official[x])
    for element in ET.fromstring(response.content).iter():
        match = re.fullmatch(r'https://realta\.co\.il/sitemap-([a-z0-9-]+)\.xml', element.text or '')
        if not match:
            continue
        slug = match[1]
        if normalize_location_text(slug).city_id == city['id'] or key(slug) in names:
            candidates.append(slug)
    return candidates[0] if len(set(candidates)) == 1 else None


def make_source(city, source, settings, *, max_results=8):
    official = locality_for_city(city['display'])
    if source == 'Komo':
        from olly.source_demand import KOMO_CITY_NAMES
        hebrew = KOMO_CITY_NAMES.get(city['id']) or (official['he'] if official else next((a for a in city['aliases'] if re.search(r'[\u0590-\u05ff]', a)), None))
        if not hebrew:
            return None
        inner = KomoSource(hebrew, enrich_details=True, max_results=max_results)
        inner.session = BoundedSession(inner.session, max_requests=28)
    elif source == 'Realta':
        inner = LocalRealta(max_results=max_results, use_api=False)
        inner.session = BoundedSession(inner.session, max_requests=28)
        try:
            slug = _realta_slug(city, inner.session)
        except Exception:
            inner.session.close()
            raise
        if not slug:
            inner.session.close()
            return None
        inner.city_slugs = [slug]
    else:
        if not official or not settings.yad2_apify_token:
            return None
        inner = Yad2Source(city_name=city['display'], provider='apify', apify_token=settings.yad2_apify_token,
            apify_actor=SEARCH_URL_ACTOR, daily_max_results=min(120, settings.yad2_daily_max_results),
            max_results=max_results, timeout_seconds=min(180, settings.yad2_provider_timeout_seconds),
            output_dir=settings.yad2_output_dir, usage_dir=settings.yad2_usage_dir,
            search_url='https://www.yad2.co.il/realestate/rent?' + urlencode({'city': official['code']}))
    return ExactCitySource(inner, city['id'])


def _finish(db, city_id, source, status, *, hours=2, fetched=0, new=0, error=None):
    due = datetime.now(timezone.utc) + timedelta(hours=hours)
    if status == 'budget_wait':
        due = datetime.now(timezone.utc).replace(hour=0, minute=5, second=0, microsecond=0) + timedelta(days=1)
    with db._connect() as conn:
        conn.execute('''UPDATE location_collection SET status=?,checked_at=CURRENT_TIMESTAMP,next_run_at=?,
            fetched=?,new_listings=?,error_type=? WHERE city_id=? AND source=?''',
            (status, due.strftime('%Y-%m-%d %H:%M:%S'), fetched, new, error, city_id, source))
    db.log_event('location_source_checked', payload={'city_id': city_id, 'source': source, 'status': status,
                                                    'fetched': fetched, 'new_listings': new, 'error_type': error})


async def collect_due(db, settings, *, max_tasks=6, only_city=None):
    from olly.poller import poll_sources_once
    cities = active_cities(db)
    for city in cities.values():
        from olly.models import ParsedQuery
        enqueue_query(db, ParsedQuery(city=city['display']))
    if only_city:
        cities = {k:v for k,v in cities.items() if k == only_city}
    with db._connect() as conn:
        rows = conn.execute('''SELECT * FROM location_collection WHERE next_run_at<=CURRENT_TIMESTAMP
            ORDER BY checked_at IS NOT NULL, next_run_at, requested_at DESC,city_id,source''').fetchall()
    reports = []
    refused = set()
    for task in rows:
        city_id, name = task['city_id'], task['source']
        if city_id not in cities or name in refused:
            continue
        if len(reports) >= max_tasks:
            break
        with db._connect() as conn:
            conn.execute('''UPDATE location_collection SET status='collecting',attempts=attempts+1,
                next_run_at=datetime('now','+15 minutes') WHERE city_id=? AND source=?''', (city_id,name))
        source = None
        try:
            source = await asyncio.to_thread(make_source, cities[city_id], name, settings)
            if source is None:
                _finish(db, city_id, name, 'unsupported', hours=24)
                reports.append({'city_id':city_id,'source':name,'status':'unsupported'}); continue
            stats = await poll_sources_once(db=db, bot=None, sources=[source], max_notifications=0,
                source_timeout_seconds=240, max_listing_age_to_notify_days=settings.max_listing_age_to_notify_days)
            if stats.get('collection_busy'):
                status = 'pending'
            elif stats.get('budget_exhausted'):
                status = 'budget_wait'
            elif stats['failed_sources']:
                status = 'failed'; refused.add(name)
            else:
                status = 'ok' if stats['fetched'] else 'empty'
            _finish(db, city_id, name, status, hours=(0.05 if status == 'pending' else 0.5 if status == 'failed' else 24 if name == 'yad2' else 2),
                fetched=stats['fetched'], new=stats['new_listings'])
            reports.append({'city_id':city_id,'source':name,'status':status,**stats})
        except Exception as exc:
            _finish(db, city_id, name, 'failed', hours=0.5, error=type(exc).__name__)
            refused.add(name)
            reports.append({'city_id':city_id,'source':name,'status':'failed','error_type':type(exc).__name__})
        finally:
            if source is not None:
                source.inner.session.close()
    return reports
