-- Fridgie's views and triggers today: the plan's objects, re-created after the steps.  (Copied from fridgie
-- for std.db.migrate's tests.)

-- An item as the client sees it: the expiry that actually applies (the earlier of the printed date and
-- opened_on + open_days) and how much of it is left.
CREATE VIEW item_view AS
SELECT i.*,
       CASE
           WHEN i.opened_on IS NOT NULL AND i.open_days IS NOT NULL THEN
               CASE
                   WHEN i.expires_on IS NULL THEN date(i.opened_on, '+' || i.open_days || ' days')
                   ELSE min(i.expires_on, date(i.opened_on, '+' || i.open_days || ' days'))
               END
           ELSE i.expires_on
       END AS use_by,
       round(i.quantity / i.initial_qty, 4) AS fraction_left
FROM items i;

-- Learn the product when an item is added: a known barcode or name updates its defaults, a new one is created.
CREATE TRIGGER items_learn AFTER INSERT ON items
BEGIN
    INSERT INTO products (upc, name, brand, category, location, unit, quantity, open_days, price, image_url,
                          shelf_days, times_bought, last_bought)
    SELECT NEW.upc, NEW.name, NEW.brand, NEW.category, NEW.location, NEW.unit, NEW.initial_qty, NEW.open_days,
           NEW.price, NEW.image_url,
           CASE WHEN NEW.expires_on IS NOT NULL AND NEW.purchased_on IS NOT NULL
                THEN max(0, CAST(julianday(NEW.expires_on) - julianday(NEW.purchased_on) AS INTEGER)) END,
           0, NULL
    WHERE NEW.product_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM products p
                      WHERE (NEW.upc IS NOT NULL AND p.upc = NEW.upc)
                         OR (NEW.upc IS NULL AND p.upc IS NULL AND p.name = NEW.name COLLATE NOCASE));

    UPDATE products SET
        name         = NEW.name,
        brand        = coalesce(NEW.brand, brand),
        category     = coalesce(NEW.category, category),
        location     = coalesce(NEW.location, location),
        unit         = NEW.unit,
        quantity     = NEW.initial_qty,
        open_days    = coalesce(NEW.open_days, open_days),
        price        = coalesce(NEW.price, price),
        image_url    = coalesce(NEW.image_url, image_url),
        shelf_days   = coalesce(CASE WHEN NEW.expires_on IS NOT NULL AND NEW.purchased_on IS NOT NULL
                            THEN max(0, CAST(julianday(NEW.expires_on) - julianday(NEW.purchased_on) AS INTEGER)) END,
                            shelf_days),
        times_bought = times_bought + 1,
        last_bought  = coalesce(NEW.purchased_on, date('now'))
    WHERE id = (SELECT p.id FROM products p
                WHERE p.id = NEW.product_id
                   OR (NEW.product_id IS NULL AND NEW.upc IS NOT NULL AND p.upc = NEW.upc)
                   OR (NEW.product_id IS NULL AND NEW.upc IS NULL AND p.upc IS NULL AND p.name = NEW.name COLLATE NOCASE)
                ORDER BY p.id = NEW.product_id DESC
                LIMIT 1);

    UPDATE items SET product_id = (SELECT p.id FROM products p
                                   WHERE (NEW.upc IS NOT NULL AND p.upc = NEW.upc)
                                      OR (NEW.upc IS NULL AND p.upc IS NULL AND p.name = NEW.name COLLATE NOCASE)
                                   LIMIT 1)
    WHERE id = NEW.id AND NEW.product_id IS NULL;

    INSERT INTO events (item_id, kind, amount, actor) VALUES (NEW.id, 'added', NEW.quantity, NEW.actor);
END;

CREATE TRIGGER items_touch AFTER UPDATE ON items
WHEN NEW.updated_at = OLD.updated_at
BEGIN
    UPDATE items SET updated_at = datetime('now') WHERE id = NEW.id;
END;

CREATE TRIGGER items_opened AFTER UPDATE OF opened_on ON items
WHEN OLD.opened_on IS NULL AND NEW.opened_on IS NOT NULL
BEGIN
    INSERT INTO events (item_id, kind, detail, actor) VALUES (NEW.id, 'opened', NEW.opened_on, NEW.actor);
END;

CREATE TRIGGER items_used AFTER UPDATE OF quantity ON items
WHEN NEW.quantity < OLD.quantity AND NEW.status = 'active'
BEGIN
    INSERT INTO events (item_id, kind, amount, actor) VALUES (NEW.id, 'used', OLD.quantity - NEW.quantity, NEW.actor);
END;

CREATE TRIGGER items_finished AFTER UPDATE OF status ON items
WHEN OLD.status = 'active' AND NEW.status <> 'active'
BEGIN
    INSERT INTO events (item_id, kind, amount, detail, actor)
    VALUES (NEW.id, NEW.status, coalesce(NEW.waste_fraction, round(NEW.quantity / NEW.initial_qty, 4)),
            NEW.discard_reason, NEW.actor);
END;

CREATE TRIGGER items_restored AFTER UPDATE OF status ON items
WHEN OLD.status <> 'active' AND NEW.status = 'active'
BEGIN
    INSERT INTO events (item_id, kind, actor) VALUES (NEW.id, 'restored', NEW.actor);
END;

-- The JSON the API returns for an item: `j`, beside the columns handlers filter on.
CREATE VIEW item_json AS
SELECT v.id, v.serial, v.status, v.finished_at,
       json_object(
           'id', v.id, 'serial', v.serial, 'product_id', v.product_id, 'upc', v.upc,
           'name', v.name, 'brand', v.brand, 'category', v.category, 'location', v.location,
           'quantity', v.quantity, 'initial_qty', v.initial_qty, 'unit', v.unit,
           'purchased_on', v.purchased_on, 'opened_on', v.opened_on, 'expires_on', v.expires_on,
           'open_days', v.open_days, 'use_by', v.use_by, 'fraction_left', v.fraction_left,
           'price', v.price, 'image_url', v.image_url, 'notes', v.notes, 'status', v.status,
           'finished_at', v.finished_at, 'waste_fraction', v.waste_fraction, 'discard_reason', v.discard_reason,
           'actor', v.actor, 'receipt_id', v.receipt_id, 'created_at', v.created_at, 'updated_at', v.updated_at
       ) AS j
FROM item_view v;

CREATE VIEW product_json AS
SELECT p.id, p.upc, p.name, p.times_bought,
       json_object(
           'id', p.id, 'upc', p.upc, 'name', p.name, 'brand', p.brand, 'category', p.category,
           'location', p.location, 'unit', p.unit, 'quantity', p.quantity, 'shelf_days', p.shelf_days,
           'open_days', p.open_days, 'price', p.price, 'image_url', p.image_url, 'source', p.source,
           'times_bought', p.times_bought, 'last_bought', p.last_bought,
           'in_fridge', (SELECT count(*) FROM items i WHERE i.product_id = p.id AND i.status = 'active')
       ) AS j
FROM products p;

CREATE VIEW shopping_json AS
SELECT s.id, s.done, s.created_at,
       json_object('id', s.id, 'name', s.name, 'product_id', s.product_id, 'quantity', s.quantity,
                   'note', s.note, 'done', json(CASE s.done WHEN 1 THEN 'true' ELSE 'false' END),
                   'created_at', s.created_at, 'done_at', s.done_at,
                   'image_url', (SELECT p.image_url FROM products p WHERE p.id = s.product_id),
                   'category', (SELECT p.category FROM products p WHERE p.id = s.product_id)) AS j
FROM shopping s;

CREATE VIEW receipt_json AS
SELECT r.id, r.purchased_on, r.created_at,
       json_object('id', r.id, 'store', r.store, 'purchased_on', r.purchased_on, 'total', r.total,
                   'currency', r.currency, 'ocr_text', r.ocr_text, 'lines', json(coalesce(r.lines, '[]')),
                   'source', r.source, 'has_image', json(CASE WHEN r.image IS NULL THEN 'false' ELSE 'true' END),
                   'actor', r.actor, 'created_at', r.created_at,
                   'items', (SELECT count(*) FROM items i WHERE i.receipt_id = r.id)) AS j
FROM receipts r;
