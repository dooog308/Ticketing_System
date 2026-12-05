CREATE TABLE IF NOT EXISTS ticket_events (
    event_id UUID PRIMARY KEY,
    remaining INTEGER NOT NULL CHECK (remaining >= 0)
);
CREATE TABLE IF NOT EXISTS ticket_orders (
    user_id UUID NOT NULL,
    request_id UUID NOT NULL,
    event_id UUID NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10),
    status TEXT NOT NULL CHECK (status IN ('processing', 'confirmed', 'rejected')),
    PRIMARY KEY (user_id, request_id)
);
