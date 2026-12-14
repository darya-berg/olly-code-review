"""Read-only cohort funnel and source outcomes; no user text or identifiers exported."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def product_metrics(db_path: Path, *, days: int = 30, now: datetime | None = None, snapshot: bool = False) -> dict:
    if days < 1:
        raise ValueError('days must be positive')
    end = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    since = (datetime.strptime(end, '%Y-%m-%d %H:%M:%S') - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    uri = db_path.resolve().as_uri() + '?mode=ro' + ('&immutable=1' if snapshot else '')
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Cumulative ordered steps for the SAME signup cohort; no cross-cohort percentages.
        cohort = conn.execute('''
            WITH cohort AS (SELECT telegram_user_id AS user_id, created_at FROM users WHERE created_at BETWEEN ? AND ?),
            searched AS (SELECT c.user_id, MIN(s.created_at) at FROM cohort c JOIN searches s ON s.user_id=c.user_id
                        WHERE s.created_at BETWEEN c.created_at AND ? GROUP BY c.user_id),
            received AS (SELECT s.user_id, MIN(e.created_at) at FROM searched s JOIN events e ON e.user_id=s.user_id
                        WHERE e.event_type='listing_sent' AND e.created_at BETWEEN s.at AND ? GROUP BY s.user_id),
            paid AS (SELECT r.user_id, MIN(p.created_at) at FROM received r JOIN telegram_payments p ON p.user_id=r.user_id
                        WHERE p.created_at BETWEEN r.at AND ? GROUP BY r.user_id)
            SELECT (SELECT count(*) FROM cohort) registered,
                   (SELECT count(*) FROM searched) searched,
                   (SELECT count(*) FROM received) received,
                   (SELECT count(*) FROM paid) paid,
                   (SELECT count(*) FROM received r WHERE EXISTS (
                       SELECT 1 FROM liked_apartments a WHERE a.user_id=r.user_id AND a.liked_at BETWEEN r.at AND ?)) interested,
                   (SELECT count(*) FROM received r WHERE EXISTS (
                       SELECT 1 FROM events e WHERE e.user_id=r.user_id AND e.event_type='message_received'
                       AND e.created_at>r.at AND e.created_at<=?)) returned
        ''', (since, end, end, end, end, end, end)).fetchone()
        sources = conn.execute('''
            SELECT l.source, count(*) AS sends, count(DISTINCT e.user_id) AS recipients,
                sum(CASE WHEN json_extract(e.payload_json,'$.match_quality') IN ('excellent','good') THEN 1 ELSE 0 END) AS strong_matches,
                sum(CASE WHEN json_extract(e.payload_json,'$.match_quality') IS NULL THEN 1 ELSE 0 END) AS unclassified
            FROM events e JOIN listings l ON l.id=e.listing_id
            WHERE e.event_type='listing_sent' AND e.created_at BETWEEN ? AND ? GROUP BY l.source ORDER BY sends DESC
        ''', (since, end)).fetchall()
        liked = dict(conn.execute('''SELECT l.source,count(*) FROM liked_apartments a JOIN listings l ON l.id=a.listing_id
            WHERE a.liked_at BETWEEN ? AND ? GROUP BY l.source''', (since, end)).fetchall())
        activity = dict(conn.execute('''SELECT event_type,count(DISTINCT user_id) FROM events
            WHERE created_at BETWEEN ? AND ? AND event_type IN
            ('message_received','listing_sent','listing_rejected_by_user','payment_successful') GROUP BY event_type''', (since, end)).fetchall())
        ads = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ad_attribution'").fetchone():
            ads = conn.execute('''
                SELECT a.ad_tag, COUNT(*) AS starts, COUNT(s.id) AS first_searches,
                    SUM(EXISTS (
                        SELECT 1 FROM events e
                        WHERE e.user_id = a.user_id AND e.event_type = 'listing_sent'
                          AND e.created_at BETWEEN s.created_at AND :end
                    )) AS first_listings,
                    COUNT(CASE WHEN (
                        SELECT MIN(p.created_at) FROM telegram_payments p
                        WHERE p.user_id = a.user_id AND p.amount > 0
                    ) BETWEEN a.started_at AND :end THEN 1 END) AS first_payments
                FROM ad_attribution a
                LEFT JOIN searches s ON s.id = a.first_search_id AND s.created_at <= :end
                WHERE a.started_at BETWEEN :since AND :end
                GROUP BY a.ad_tag ORDER BY a.ad_tag
            ''', {'since': since, 'end': end}).fetchall()
        return {'since_utc': since, 'until_utc': end, 'signup_cohort': dict(cohort),
                'active_users_by_event': activity,
                'ad_attribution': [dict(row) for row in ads],
                'sources': [dict(row, likes_in_period=liked.get(row['source'], 0)) for row in sources]}


def format_product_metrics(report: dict) -> str:
    c = report['signup_cohort']
    lines = [f"Olly: продукт за {report['since_utc']} — {report['until_utc']} UTC",
             'Воронка новых пользователей (одна группа, шаги в порядке времени):',
             f"Регистрация {c['registered']} → поиск {c['searched']} → карточка {c['received']} → оплата {c['paid']}",
             f"После первой карточки: добавили в избранное {c['interested']}, снова написали боту {c['returned']}.",
             'Карточка означает доставку; интерес и реальная пригодность квартиры этим не подтверждаются.',
             'Последние пользователи ещё могли не успеть пройти все шаги.', '',
             'Источники: отправки / получатели / точные и хорошие совпадения / без оценки / избранное за период']
    for row in report['sources']:
        lines.append(f"{row['source']}: {row['sends']} / {row['recipients']} / {row['strong_matches']} / {row['unclassified']} / {row['likes_in_period']}")
    lines.append('Избранное может относиться к более ранним отправкам; это не процент конверсии.')
    lines.extend(['', 'Реклама по меткам Telegram (запуски / первые сохранённые поиски / '
                     'первые доставленные карточки / первые оплаты):'])
    for row in report['ad_attribution']:
        lines.append(f"{row['ad_tag']}: {row['starts']} / {row['first_searches']} / "
                     f"{row['first_listings']} / {row['first_payments']}")
    if not report['ad_attribution']:
        lines.append('Запусков с рекламными метками за период нет.')
    return '\n'.join(lines)
