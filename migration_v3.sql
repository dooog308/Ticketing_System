
ALTER TABLE ticket_events
    ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT '未命名活動',
    ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS location TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS event_date TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS sale_start TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS total_tickets INTEGER,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT NOW();

UPDATE ticket_events AS e
SET total_tickets = e.remaining + COALESCE(
    (
        SELECT SUM(o.quantity)
        FROM ticket_orders AS o
        WHERE o.event_id = e.event_id
          AND o.status = 'confirmed'
    ), 0
)
WHERE e.total_tickets IS NULL;

UPDATE ticket_events
SET name = '搶票系統測試活動'
WHERE event_id = '11111111-1111-4111-8111-111111111111'
  AND name = '未命名活動';
