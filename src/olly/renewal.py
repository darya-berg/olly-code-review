"""One access-renewal sequence per expiry, including historic manual notices."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from olly.subscriptions import parse_db_datetime, format_db_datetime

RENEWAL_MATCHES_TEXT = (
    '✨ Привет! По твоему поиску появились новые классные квартиры 🏡\n\n'
    'Чтобы их увидеть, выбери один из тарифов ниже, и я буду продолжать '
    'присылать объявления по твоему запросу ☺️'
)
RENEWAL_EVENT_TYPES = (
    'trial_ending_reminder_sent', 'trial_expired_paywall_sent',
    'paid_expired_paywall_sent', 'trial_expired_day1_sent',
    'trial_expired_day2_sent', 'new_matches_renewal_notice_sent',
    'show_more_subscription_paywall_sent',
)
EXPIRY_EVENTS = {'trial_expired_paywall_sent', 'paid_expired_paywall_sent'}


def _role(kind):
    if kind == 'new_matches_renewal_notice_sent' or kind.startswith('renewal_new_matches:') or ':new_matches:' in kind:
        return 'matches'
    if kind in EXPIRY_EVENTS or kind == 'show_more_subscription_paywall_sent' or kind.endswith(':expired'):
        return 'expired'
    if kind == 'trial_expired_day1_sent' or kind.endswith(':followup'):
        return 'followup'
    return 'other'


def plan_renewal(access, events, attempts, *, now):
    now = parse_db_datetime(format_db_datetime(now))
    trial_end = parse_db_datetime(access['trial_ends_at'])
    paid_end = parse_db_datetime(access['paid_until'])
    end = max((v for v in [trial_end, paid_end] if v is not None), default=None)
    if end is None:
        return None
    cycle_end = format_db_datetime(end)
    cycle = hashlib.sha256(cycle_end.encode()).hexdigest()[:16]
    rows = []
    unresolved = False
    for source, items in [('event', events), ('attempt', attempts)]:
        for item in items:
            item = dict(item)
            at = parse_db_datetime(item.get('created_at') if source == 'event' else item.get('updated_at'))
            if at is None or at > now or at < end - timedelta(hours=6):
                continue
            payload = item.get('payload_json') or '{}'
            try: payload = json.loads(payload)
            except (ValueError, TypeError): payload = {}
            if not isinstance(payload, dict): payload = {}
            if payload.get('cycle_end') and payload['cycle_end'] != cycle_end:
                continue
            kind = item.get('event_type') if source == 'event' else item['notification_key']
            if source == 'attempt' and kind.startswith('subscription:') and not kind.startswith(f'subscription:{cycle}:'):
                continue
            if source == 'attempt':
                if item['state'] in {'sending', 'uncertain'}:
                    unresolved = True
                if item['state'] != 'sent':
                    continue
            role = _role(kind)
            rows.append({'at': at, 'role': role, 'message_id': item.get('telegram_message_id'),
                         'ids': payload.get('listing_ids') or [], 'source': source})
    if unresolved:
        return None
    # Prefer event payloads (they have listing snapshots), deduplicate transport receipts.
    rows.sort(key=lambda x: (x['source'] != 'event', x['role'] == 'other'))
    unique = []; receipts = set()
    for row in rows:
        receipt = row['message_id']
        if receipt is not None and receipt in receipts:
            continue
        if receipt is not None: receipts.add(receipt)
        unique.append(row)
    last_contact = max((r['at'] for r in unique), default=None)
    if last_contact and now < last_contact + timedelta(hours=24):
        return None
    common = {'cycle_end': cycle_end, 'cycle_key': cycle}
    if now < end:
        # The existing pre-expiry warning is for the first free period only.
        if paid_end and paid_end >= end:
            return None
        if now >= end - timedelta(hours=6) and not unique:
            return {**common, 'nudge_type': 'trial_ending', 'notification_key': f'subscription:{cycle}:ending'}
        return None
    after = [r for r in unique if r['at'] >= end]
    promos = [r for r in after if r['role'] == 'matches']
    if len(promos) >= 3:
        return None
    last_promo = max((r['at'] for r in promos), default=None)
    if last_promo and now < last_promo + timedelta(days=3):
        return None
    covered = any(r['role'] in {'expired', 'matches', 'followup'} for r in after)
    if not covered:
        return {**common, 'nudge_type': 'paid_expired' if paid_end and paid_end >= end else 'trial_expired',
                'notification_key': f'subscription:{cycle}:expired'}
    if now < end + timedelta(hours=24):
        return None
    announced = {lid for r in promos for lid in r['ids'] if isinstance(lid, int)}
    return {**common, 'nudge_type': 'renewal_check', 'promo_count': len(promos),
            'last_promo_at': format_db_datetime(last_promo) if last_promo else None,
            'announced_listing_ids': sorted(announced),
            'fallback_sent': any(r['role'] == 'followup' for r in after),
            'notification_key': f'subscription:{cycle}:new_matches:{len(promos)+1}'}


def new_candidate_ids(matches, plan):
    cutoff = parse_db_datetime(plan['last_promo_at'])
    announced = set(plan['announced_listing_ids'])
    ids = []
    for lid, row, match in matches:
        if match.quality != 'excellent' or lid in announced:
            continue
        first_seen = parse_db_datetime(row['first_seen_at'])
        if cutoff is None or (first_seen is not None and first_seen > cutoff):
            ids.append(lid)
    return ids


def reserve_contact(db, *, user_id, key, now):
    """Serialize different renewal message types across workers, without a new table."""
    stamp = format_db_datetime(now)
    cutoff = format_db_datetime(now - timedelta(hours=24))
    with db._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute("INSERT OR IGNORE INTO notification_attempts(user_id,notification_key) VALUES(?,?)", (user_id,key))
        return bool(conn.execute("""UPDATE notification_attempts SET state='sending', updated_at=?,
            telegram_message_id=NULL, error_type=NULL, retry_at=NULL
            WHERE user_id=? AND notification_key=? AND
              (state='pending' OR (state='retryable' AND (retry_at IS NULL OR retry_at<=?))
               OR (state='sent' AND updated_at<=?))""", (stamp,user_id,key,stamp,cutoff)).rowcount)


def finish_contact(db, *, user_id, key, notice_key, now):
    with db._connect() as conn:
        attempt = conn.execute('SELECT * FROM notification_attempts WHERE user_id=? AND notification_key=?',
                               (user_id,notice_key)).fetchone()
        state = attempt['state'] if attempt is not None else 'pending'
        conn.execute('''UPDATE notification_attempts SET state=?,telegram_message_id=?,error_type=?,
            retry_at=?,updated_at=? WHERE user_id=? AND notification_key=?''',
            (state, attempt['telegram_message_id'] if attempt else None,
             attempt['error_type'] if attempt else None, attempt['retry_at'] if attempt else None,
             format_db_datetime(now),user_id,key))
