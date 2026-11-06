BEGIN;

ALTER TABLE demo.orders
    ADD COLUMN IF NOT EXISTS sales_channel text,
    ADD COLUMN IF NOT EXISTS quantity integer,
    ADD COLUMN IF NOT EXISTS shipping_cost numeric(12, 2),
    ADD COLUMN IF NOT EXISTS priority boolean;

ALTER TABLE demo.orders
    ALTER COLUMN priority TYPE boolean USING CASE
        WHEN priority::text = 'High' THEN true
        WHEN priority::text IN ('Normal', 'Low') THEN false
        ELSE priority::boolean
    END;

UPDATE demo.orders
SET sales_channel = COALESCE(
        sales_channel,
        CASE (order_id - 10000) % 3 WHEN 0 THEN 'Online' WHEN 1 THEN 'Retail' ELSE 'Partner' END
    ),
    quantity = COALESCE(quantity, 1 + ((order_id - 10000) % 5)),
    shipping_cost = COALESCE(
        shipping_cost, round((((order_id - 10000) * 23) % 1500)::numeric / 100, 2)
    ),
    priority = COALESCE(priority, (order_id - 10000) % 3 = 0)
WHERE sales_channel IS NULL OR quantity IS NULL OR shipping_cost IS NULL OR priority IS NULL;

ALTER TABLE demo.orders
    ALTER COLUMN sales_channel SET NOT NULL,
    ALTER COLUMN quantity SET NOT NULL,
    ALTER COLUMN shipping_cost SET NOT NULL,
    ALTER COLUMN priority SET NOT NULL;

COMMIT;
