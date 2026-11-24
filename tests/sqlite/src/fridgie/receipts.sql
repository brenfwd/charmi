-- Step 2 (fridgie c077cb8): receipts.  (Copied from fridgie for std.db.migrate's tests.)

-- A shopping trip: the receipt's photo (cleaned up: straightened, black and white), what was read off it, and the
-- items added from it (items.receipt_id).
CREATE TABLE IF NOT EXISTS receipts (
    id          INTEGER PRIMARY KEY,
    store       TEXT,
    purchased_on TEXT,
    total       REAL CHECK (total IS NULL OR total >= 0),
    currency    TEXT,
    ocr_text    TEXT,
    lines       TEXT CHECK (lines IS NULL OR json_valid(lines)),   -- [{name, quantity, price, ...}] as read
    source      TEXT NOT NULL DEFAULT 'manual',                    -- 'ocr', 'gemini' or 'manual'
    image       BLOB,
    image_type  TEXT,
    actor       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
