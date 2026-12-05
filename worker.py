"""Private Aurora PostgreSQL worker for the Learner Lab deployment."""
import json
import logging
import os
import ssl
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from uuid import UUID

import boto3
from botocore.config import Config
from pg8000 import dbapi

log = logging.getLogger(__name__)


@lru_cache
def secret_client():
    return boto3.client('secretsmanager', config=Config(connect_timeout=3, read_timeout=3, retries={'total_max_attempts': 2}))


@contextmanager
def database():
    # Fetch current credentials without storing plaintext in Lambda configuration.
    secret = json.loads(secret_client().get_secret_value(
        SecretId=os.environ['DB_SECRET_ARN'])['SecretString'])
    tls = ssl.create_default_context(cafile=str(Path(__file__).with_name('global-bundle.pem')))
    conn = dbapi.connect(user=secret['username'], password=secret['password'],
                         host=os.environ['DB_HOST'], port=5432,
                         database=os.environ['DB_NAME'], ssl_context=tls, timeout=8)
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            log.warning('Database rollback failed')
        raise
    finally:
        conn.close()


def process_order(order, sent_ms):
    user_id = str(UUID(order['user_id']))
    request_id = str(UUID(order['request_id']))
    event_id = str(UUID(order['event_id']))
    quantity = order['quantity']
    if type(quantity) is not int or not 1 <= quantity <= 10:
        raise ValueError('Invalid ticket quantity')
    with database() as conn:
        cur = conn.cursor()
        try:
            cur.execute('''INSERT INTO ticket_orders (user_id, request_id, event_id, quantity, status)
                VALUES (CAST(%s AS uuid), CAST(%s AS uuid), CAST(%s AS uuid), %s, 'processing')
                ON CONFLICT (user_id, request_id) DO NOTHING RETURNING request_id''',
                        (user_id, request_id, event_id, quantity))
            if cur.fetchone() is None:
                return  # duplicate message; no second inventory deduction
            cur.execute('''UPDATE ticket_events SET remaining = remaining - %s
                WHERE event_id = CAST(%s AS uuid) AND remaining >= %s
                  AND (sale_start IS NULL OR sale_start <= to_timestamp(CAST(%s AS double precision) / 1000.0))
                RETURNING remaining''',
                        (quantity, event_id, quantity, sent_ms))
            status = 'confirmed' if cur.fetchone() is not None else 'rejected'
            cur.execute('''UPDATE ticket_orders SET status = %s
                WHERE user_id = CAST(%s AS uuid) AND request_id = CAST(%s AS uuid)''',
                        (status, user_id, request_id))
        finally:
            cur.close()


def get_order(event):
    request_id = str(UUID(event['request_id']))
    user_id = str(UUID(event['user_id']))
    with database() as conn:
        cur = conn.cursor()
        try:
            cur.execute('''SELECT event_id::text, quantity, status FROM ticket_orders
                WHERE user_id = CAST(%s AS uuid) AND request_id = CAST(%s AS uuid)''',
                        (user_id, request_id))
            row = cur.fetchone()
        finally:
            cur.close()
    if row is None:
        return None
    return dict(request_id=request_id, event_id=row[0], quantity=row[1], status=row[2])



def list_events():
    with database() as conn:
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT event_id::text, name, description,
                       location, event_date::text,
                       total_tickets, remaining, sale_start::text
                FROM ticket_events
                ORDER BY created_at DESC
            """)

            return [
                {
                    "event_id": row[0],
                    "name": row[1],
                    "description": row[2],
                    "location": row[3],
                    "event_date": row[4],
                    "total_tickets": row[5],
                    "remaining": row[6],
                    "sale_start": row[7]
                }
                for row in cur.fetchall()
            ]
        finally:
            cur.close()


def create_event(event):
    from datetime import datetime

    event_id = str(UUID(event["event_id"]))
    name = event["name"].strip()
    description = event.get("description", "").strip()
    location = event.get("location", "").strip()
    total = event["total_tickets"]
    event_date = event.get("event_date")
    sale_start = event.get("sale_start")

    if not 1 <= len(name) <= 200:
        raise ValueError("Invalid event name")

    if len(description) > 5000 or len(location) > 200:
        raise ValueError("Invalid event details")

    if type(total) is not int or not 1 <= total <= 100000:
        raise ValueError("Invalid total tickets")

    if event_date is not None:
        dt = datetime.fromisoformat(event_date)
        if dt.utcoffset() is None:
            raise ValueError("Event date requires timezone")

    if sale_start is not None:
        start = datetime.fromisoformat(sale_start)
        if start.utcoffset() is None:
            raise ValueError("Sale start requires timezone")
        if event_date is not None and start > datetime.fromisoformat(event_date):
            raise ValueError("Sale start cannot be after event date")

    with database() as conn:
        cur = conn.cursor()
        try:
            cur.execute("""
                INSERT INTO ticket_events (
                    event_id, name, description,
                    location, event_date, sale_start,
                    total_tickets, remaining
                )
                VALUES (
                    CAST(%s AS uuid),
                    %s, %s, %s,
                    CAST(%s AS timestamptz), CAST(%s AS timestamptz),
                    %s, %s
                )
                ON CONFLICT (event_id) DO NOTHING
                RETURNING event_id::text
            """, (
                event_id, name, description,
                location, event_date, sale_start, total, total
            ))

            created = cur.fetchone() is not None
        finally:
            cur.close()

    return {
        "status": "created" if created else "already_exists",
        "event_id": event_id
    }


def list_my_orders(event):
    user_id = str(UUID(event['user_id']))
    with database() as conn:
        cur = conn.cursor()
        try:
            cur.execute("""SELECT o.request_id::text, o.event_id::text,
                       e.name, e.event_date::text, o.quantity, o.status
                FROM ticket_orders o LEFT JOIN ticket_events e ON o.event_id = e.event_id
                WHERE o.user_id = CAST(%s AS uuid)
                ORDER BY e.event_date DESC NULLS LAST, o.request_id
                LIMIT 201""", (user_id,))
            rows = cur.fetchall()
        finally:
            cur.close()
    return {'orders': [dict(request_id=r[0], event_id=r[1], name=r[2],
                            event_date=r[3], quantity=r[4], status=r[5])
                       for r in rows[:200]], 'truncated': len(rows) > 200}


def handler(event, context):
    if 'Records' not in event:
        action = event.get('action')

        if action == 'my_orders':
            return list_my_orders(event)

        if action == 'list_events':
            return list_events()

        if action == 'create_event':
            return create_event(event)

        return get_order(event)
    failures = []
    for record in event['Records']:
        try:
            process_order(json.loads(record['body']), int(record['attributes']['SentTimestamp']))
        except Exception:
            log.exception('Failed to process SQS message %s', record['messageId'])
            failures.append({'itemIdentifier': record['messageId']})
    return {'batchItemFailures': failures}


def init_handler(event, context):
    """Separate, IAM-invoked initializer; never exposed as an HTTP API."""

    if event.get('action') == 'migrate_v3':
        with database() as conn:
            cur = conn.cursor()
            try:
                for statement in Path(__file__).with_name(
                    'migration_v3.sql'
                ).read_text(encoding='utf-8').split(';'):
                    if statement.strip():
                        cur.execute(statement)

                cur.execute("""
                    SELECT event_id::text, name,
                           total_tickets, remaining
                    FROM ticket_events
                    ORDER BY event_id
                """)

                events = [
                    dict(
                        event_id=row[0],
                        name=row[1],
                        total_tickets=row[2],
                        remaining=row[3]
                    )
                    for row in cur.fetchall()
                ]
            finally:
                cur.close()

        return {
            'status': 'migrated',
            'events': events
        }

    if event.get('action') == 'inventory':
        with database() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT remaining FROM ticket_events WHERE event_id = CAST(%s AS uuid)",
                    (event['event_id'],)
                )
                row = cur.fetchone()

                cur.execute(
                    "SELECT COUNT(*) FROM ticket_orders WHERE event_id = CAST(%s AS uuid)",
                    (event['event_id'],)
                )
                count = cur.fetchone()[0]

                return {
                    "remaining": row[0] if row else None,
                    "order_count": count
                }
            finally:
                cur.close()

    if event != {'action': 'initialize'}:
        raise ValueError('Expected explicit initialize action')
    with database() as conn:
        cur = conn.cursor()
        try:
            # These bundled SQL files contain fixed, trusted statements only.
            for name in ('schema.sql', 'seed.sql'):
                for statement in Path(__file__).with_name(name).read_text().split(';'):
                    if statement.strip():
                        cur.execute(statement)
        finally:
            cur.close()
    return {'status': 'initialized', 'demo_event_id': '11111111-1111-4111-8111-111111111111'}
