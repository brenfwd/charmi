-- Fridgie's tables as first released (fridgie 30c8b54), the plan's step 1: CREATE ... IF NOT EXISTS, so a
-- database made before migrations is adopted as it is.  (Copied from fridgie for std.db.migrate's tests.)

-- What the user buys, learned from what they add.  A barcode (UPC/EAN) is optional: hand-typed products have none.
CREATE TABLE IF NOT EXISTS products (
    id            INTEGER PRIMARY KEY,
    upc           TEXT UNIQUE,
    name          TEXT NOT NULL CHECK (length(trim(name)) > 0),
    brand         TEXT,
    category      TEXT,
    location      TEXT,
    unit          TEXT NOT NULL DEFAULT 'item',
    quantity      REAL NOT NULL DEFAULT 1 CHECK (quantity > 0),
    shelf_days    INTEGER CHECK (shelf_days IS NULL OR shelf_days >= 0),  -- unopened: purchase -> expiry
    open_days     INTEGER CHECK (open_days IS NULL OR open_days >= 0),    -- good this long once opened
    price         REAL CHECK (price IS NULL OR price >= 0),
    image_url     TEXT,
    source        TEXT NOT NULL DEFAULT 'user',                          -- 'user' or 'openfoodfacts'
    times_bought  INTEGER NOT NULL DEFAULT 0,
    last_bought   TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS products_name ON products (name COLLATE NOCASE);

-- One physical thing in the fridge, with its own label.
CREATE TABLE IF NOT EXISTS items (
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
    notes          TEXT,
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'consumed', 'discarded')),
    finished_at    TEXT,
    waste_fraction REAL CHECK (waste_fraction IS NULL OR (waste_fraction >= 0 AND waste_fraction <= 1)),
    discard_reason TEXT,
    actor          TEXT,                       -- who made the last change (the Tailscale login)
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS items_status ON items (status);
CREATE INDEX IF NOT EXISTS items_finished ON items (finished_at);

-- Everything that happened, for the activity feed and the reports.  Written by the triggers below.
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY,
    item_id  INTEGER REFERENCES items (id) ON DELETE CASCADE,
    kind     TEXT NOT NULL,           -- added, opened, used, consumed, discarded, restored, edited
    amount   REAL,
    detail   TEXT,
    actor    TEXT,
    at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS events_at ON events (at);

CREATE TABLE IF NOT EXISTS shopping (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL CHECK (length(trim(name)) > 0),
    product_id  INTEGER REFERENCES products (id) ON DELETE SET NULL,
    quantity    TEXT,
    note        TEXT,
    done        INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    done_at     TEXT
);

-- Client preferences (label size, "expiring soon" window, ...): one JSON object per key.
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL CHECK (json_valid(value))
);

