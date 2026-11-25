-- Fridgie's items with notes of at most 500 bytes: a CHECK that ALTER TABLE cannot add, so a rebuild (a
-- hypothetical step 4, for std.db.migrate's tests).
CREATE TABLE items (
    id             INTEGER PRIMARY KEY,
    serial         TEXT NOT NULL UNIQUE DEFAULT (upper(hex(randomblob(3)))),
    product_id     INTEGER REFERENCES products (id) ON DELETE SET NULL,
    upc            TEXT,
    name           TEXT NOT NULL CHECK (length(trim(name)) > 0),
    brand          TEXT,
    category       TEXT,
    location       TEXT NOT NULL DEFAULT 'Fridge',
    quantity       REAL NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    initial_qty    REAL NOT NULL DEFAULT 1 CHECK (initial_qty > 0),
    unit           TEXT NOT NULL DEFAULT 'item',
    purchased_on   TEXT,
    opened_on      TEXT,
    expires_on     TEXT,
    open_days      INTEGER CHECK (open_days IS NULL OR open_days >= 0),
    price          REAL CHECK (price IS NULL OR price >= 0),
    image_url      TEXT,
    notes          TEXT CHECK (notes IS NULL OR length(notes) <= 500),
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'consumed', 'discarded')),
    finished_at    TEXT,
    waste_fraction REAL CHECK (waste_fraction IS NULL OR (waste_fraction >= 0 AND waste_fraction <= 1)),
    discard_reason TEXT,
    actor          TEXT,                       -- who made the last change (the Tailscale login)
    receipt_id     INTEGER REFERENCES receipts (id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
