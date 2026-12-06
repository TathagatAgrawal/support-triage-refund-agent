-- Schema for mock backend data, refund ledger, tickets, and audit log (spec §12).
-- Money is stored as TEXT decimal strings to avoid float rounding.

CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL,           -- ISO date
    high_risk   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orders (
    order_id     TEXT PRIMARY KEY,
    customer_id  TEXT NOT NULL REFERENCES customers(customer_id),
    ordered_at   TEXT NOT NULL,          -- ISO date
    delivered_at TEXT,                   -- ISO date, NULL if not delivered
    status       TEXT NOT NULL CHECK (status IN ('processing', 'shipped', 'delivered', 'cancelled'))
);

CREATE TABLE IF NOT EXISTS order_items (
    item_id  TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    sku      TEXT NOT NULL,
    name     TEXT NOT NULL,
    category TEXT NOT NULL,
    price    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policy_clauses (
    clause_id          TEXT PRIMARY KEY,
    category           TEXT,             -- NULL = applies to all categories
    title              TEXT NOT NULL,
    text               TEXT NOT NULL,
    return_window_days INTEGER,          -- NULL = clause does not set a window
    returnable         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id      TEXT PRIMARY KEY,
    customer_id    TEXT NOT NULL REFERENCES customers(customer_id),
    order_id       TEXT REFERENCES orders(order_id),
    message        TEXT NOT NULL,
    status         TEXT NOT NULL,
    final_decision TEXT,                 -- JSON
    created_at     TEXT                  -- ISO datetime
);

CREATE TABLE IF NOT EXISTS refunds (
    refund_id       TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    order_id        TEXT NOT NULL REFERENCES orders(order_id),
    ticket_id       TEXT NOT NULL,
    amount          TEXT NOT NULL,
    approved_by     TEXT NOT NULL,
    created_at      TEXT NOT NULL        -- ISO datetime
);

-- At most one refund per ticket; with UNIQUE(idempotency_key) this makes refunds exactly-once.
CREATE UNIQUE INDEX IF NOT EXISTS refunds_one_per_ticket ON refunds (ticket_id);

CREATE TABLE IF NOT EXISTS offers (
    offer_id   TEXT PRIMARY KEY,
    ticket_id  TEXT NOT NULL UNIQUE,      -- at most one offer per ticket (idempotent)
    order_id   TEXT REFERENCES orders(order_id),
    offer_type TEXT NOT NULL CHECK (offer_type IN ('replacement', 'store_credit')),
    created_at TEXT NOT NULL             -- ISO datetime
);

CREATE TABLE IF NOT EXISTS audit_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL,
    node      TEXT NOT NULL,
    payload   TEXT NOT NULL,             -- JSON
    at        TEXT NOT NULL              -- ISO datetime
);
