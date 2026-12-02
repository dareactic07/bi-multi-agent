-- Small, deterministic integration fixture. The full Olist dataset is not needed in CI.
INSERT INTO customers (customer_id, customer_unique_id, zip_code_prefix, city, state)
SELECT 'customer-' || lpad(n::text, 2, '0'),
       'person-' || lpad(CASE WHEN n = 12 THEN 1 ELSE n END::text, 2, '0'),
       '01000', 'sao paulo', 'SP'
FROM generate_series(1, 12) AS n;

INSERT INTO sellers (seller_id, zip_code_prefix, city, state)
SELECT 'seller-' || n, '01000', 'sao paulo', 'SP'
FROM generate_series(1, 5) AS n;

INSERT INTO products (product_id, category_name, name_length, description_length, photos_qty, weight_g)
SELECT 'product-' || n, 'category-' || n, 10, 20, 1, 500
FROM generate_series(1, 5) AS n;

INSERT INTO orders (order_id, customer_id, order_status, purchase_timestamp, approved_at,
                    delivered_carrier_date, delivered_customer_date, estimated_delivery_date)
SELECT 'order-' || lpad(n::text, 2, '0'), 'customer-' || lpad(n::text, 2, '0'),
       CASE WHEN n % 3 = 0 THEN 'shipped' ELSE 'delivered' END,
       make_timestamp(2017, n, 10, 12, 0, 0), make_timestamp(2017, n, 10, 12, 1, 0),
       make_timestamp(2017, n, 11, 12, 0, 0), make_timestamp(2017, n, 12, 12, 0, 0),
       make_timestamp(2017, n, 13, 12, 0, 0)
FROM generate_series(1, 12) AS n;

INSERT INTO order_items (order_id, order_item_id, product_id, seller_id, shipping_limit_date, price, freight_value)
SELECT 'order-' || lpad(n::text, 2, '0'), 1, 'product-' || ((n - 1) % 5 + 1),
       'seller-' || ((n - 1) % 5 + 1), make_timestamp(2017, n, 10, 12, 0, 0), 100 + n, 10
FROM generate_series(1, 12) AS n;

INSERT INTO order_payments (order_id, payment_sequential, payment_type, payment_installments, payment_value)
SELECT 'order-' || lpad(n::text, 2, '0'), 1,
       (ARRAY['credit_card', 'boleto', 'voucher', 'debit_card'])[(n - 1) % 4 + 1], 1, 110 + n
FROM generate_series(1, 12) AS n;

INSERT INTO order_reviews (review_id, order_id, review_score, review_comment_title,
                           review_comment_message, review_creation_date, review_answer_timestamp)
SELECT 'review-' || lpad(n::text, 2, '0'), 'order-' || lpad(n::text, 2, '0'),
       (n % 5) + 1, NULL, NULL, make_timestamp(2017, n, 14, 12, 0, 0), NULL
FROM generate_series(1, 12) AS n;
