REVOKE ALL ON DATABASE rowside_demo FROM PUBLIC;
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE ROLE rowside_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE SCHEMA demo;
REVOKE ALL ON SCHEMA demo FROM PUBLIC;

CREATE TABLE demo.customers (
    customer_id integer PRIMARY KEY,
    customer_name text NOT NULL,
    segment text NOT NULL
);

CREATE TABLE demo.orders (
    order_id bigint PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES demo.customers (customer_id),
    ordered_at timestamptz NOT NULL,
    region text NOT NULL,
    status text NOT NULL,
    amount_usd numeric(12, 2) NOT NULL,
    notes text,
    metadata jsonb NOT NULL,
    sales_channel text NOT NULL,
    quantity integer NOT NULL,
    shipping_cost numeric(12, 2) NOT NULL,
    priority boolean NOT NULL
);

CREATE TABLE demo.order_items (
    item_id bigint PRIMARY KEY,
    order_id bigint NOT NULL REFERENCES demo.orders (order_id),
    product_code text NOT NULL,
    quantity integer NOT NULL,
    unit_price_usd numeric(12, 2) NOT NULL
);

INSERT INTO demo.customers (customer_id, customer_name, segment)
SELECT n,
       CASE n
           WHEN 4 THEN 'Café North'
           WHEN 11 THEN '東京商事'
           WHEN 23 THEN 'Müller & Co.'
           ELSE 'Customer ' || lpad(n::text, 2, '0')
       END,
       CASE n % 3 WHEN 0 THEN 'Enterprise' WHEN 1 THEN 'Small Business' ELSE 'Consumer' END
FROM generate_series(1, 30) AS n;

INSERT INTO demo.orders (
    order_id, customer_id, ordered_at, region, status, amount_usd, notes, metadata,
    sales_channel, quantity, shipping_cost, priority
)
SELECT 10000 + n,
       1 + ((n - 1) % 30),
       timestamptz '2026-10-19 18:00:00+00' - (n || ' hours')::interval,
       CASE n % 4 WHEN 0 THEN 'North' WHEN 1 THEN 'South' WHEN 2 THEN 'East' ELSE 'West' END,
       CASE n % 5 WHEN 0 THEN 'Review' WHEN 1 THEN 'Pending' ELSE 'Fulfilled' END,
       round(((n * 157) % 20000)::numeric / 100, 2),
       CASE WHEN n % 7 = 0 THEN repeat('Long synthetic customer note. ', 22)
            WHEN n % 19 = 0 THEN '=SUM(A1:A2)'
            ELSE NULL END,
       jsonb_build_object('demo', true, 'priority', n % 3),
       CASE n % 3 WHEN 0 THEN 'Online' WHEN 1 THEN 'Retail' ELSE 'Partner' END,
       1 + (n % 5),
       round(((n * 23) % 1500)::numeric / 100, 2),
       n % 3 = 0
FROM generate_series(1, 400) AS n;

INSERT INTO demo.order_items (item_id, order_id, product_code, quantity, unit_price_usd)
SELECT 20000 + n,
       10000 + ((n + 1) / 2),
       'SKU-' || lpad(((n % 17) + 1)::text, 3, '0'),
       1 + (n % 4),
       round(((n * 37) % 2500)::numeric / 100 + 1, 2)
FROM generate_series(1, 800) AS n;

GRANT CONNECT ON DATABASE rowside_demo TO rowside_reader;
GRANT USAGE ON SCHEMA demo TO rowside_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA demo TO rowside_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA demo GRANT SELECT ON TABLES TO rowside_reader;
