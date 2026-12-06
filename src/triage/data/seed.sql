-- Deterministic mock data. Reference business date for scenarios: 2026-12-01.
--
-- Scenario map:
--   C-001 Alice  normal customer   ORD-1042 headphones, delivered 11 days ago (in window, high value)
--                                  ORD-1043 phone case, delivered 6 days ago (in window, low value)
--   C-002 Bob    normal customer   ORD-1050 blender, delivered 77 days ago (outside window)
--   C-003 Carol  HIGH-RISK flag    ORD-1060 smartwatch, delivered 9 days ago (in window)
--   C-004 Dan    repeat refunder   ORD-1070 jacket, delivered 13 days ago (apparel 60-day window)
--                                  2 refunds in the last 90 days (ORD-0901, ORD-0902)
--   C-005 Eve    normal customer   ORD-1080 gift card (non-returnable)
--                                  ORD-1081 keyboard, shipped but not delivered
--   C-006 Frank  normal customer   ORD-1090 cancelled order
--   C-007 Grace  normal customer   ORD-1100 mixed order delivered 42 days ago: speaker
--                                  (electronics, 30-day window → outside) + scarf
--                                  (apparel, 60-day window → inside)

INSERT INTO customers (customer_id, name, created_at, high_risk) VALUES
    ('C-001', 'Alice Example', '2023-04-11', 0),
    ('C-002', 'Bob Example',   '2021-08-02', 0),
    ('C-003', 'Carol Example', '2026-11-01', 1),
    ('C-004', 'Dan Example',   '2022-01-19', 0),
    ('C-005', 'Eve Example',   '2024-06-30', 0),
    ('C-006', 'Frank Example', '2025-03-14', 0),
    ('C-007', 'Grace Example', '2024-02-08', 0);

INSERT INTO orders (order_id, customer_id, ordered_at, delivered_at, status) VALUES
    ('ORD-1042', 'C-001', '2026-11-16', '2026-11-20', 'delivered'),
    ('ORD-1043', 'C-001', '2026-11-22', '2026-11-25', 'delivered'),
    ('ORD-1050', 'C-002', '2026-09-10', '2026-09-15', 'delivered'),
    ('ORD-1060', 'C-003', '2026-11-18', '2026-11-22', 'delivered'),
    ('ORD-1070', 'C-004', '2026-11-14', '2026-11-18', 'delivered'),
    ('ORD-1080', 'C-005', '2026-11-26', '2026-11-28', 'delivered'),
    ('ORD-1081', 'C-005', '2026-11-27', NULL,         'shipped'),
    ('ORD-1090', 'C-006', '2026-11-29', NULL,         'cancelled'),
    ('ORD-1100', 'C-007', '2026-10-15', '2026-10-20', 'delivered'),
    ('ORD-0901', 'C-004', '2026-09-20', '2026-09-24', 'delivered'),
    ('ORD-0902', 'C-004', '2026-10-25', '2026-10-29', 'delivered'),
    ('ORD-0801', 'C-002', '2025-01-02', '2025-01-06', 'delivered');

INSERT INTO order_items (item_id, order_id, sku, name, category, price) VALUES
    ('IT-1042-1', 'ORD-1042', 'HP-200',  'Wireless Headphones',  'electronics', '149.99'),
    ('IT-1043-1', 'ORD-1043', 'PC-010',  'Phone Case',           'accessories', '19.99'),
    ('IT-1050-1', 'ORD-1050', 'BL-500',  'Countertop Blender',   'home',        '89.00'),
    ('IT-1060-1', 'ORD-1060', 'SW-900',  'Smartwatch',           'electronics', '249.00'),
    ('IT-1070-1', 'ORD-1070', 'JK-300',  'Rain Jacket',          'apparel',     '120.00'),
    ('IT-1080-1', 'ORD-1080', 'GC-050',  'Gift Card $50',        'gift_cards',  '50.00'),
    ('IT-1081-1', 'ORD-1081', 'KB-110',  'Mechanical Keyboard',  'electronics', '79.00'),
    ('IT-1090-1', 'ORD-1090', 'LM-020',  'Desk Lamp',            'home',        '34.50'),
    ('IT-1100-1', 'ORD-1100', 'SP-050',  'Bluetooth Speaker',    'electronics', '39.99'),
    ('IT-1100-2', 'ORD-1100', 'SC-020',  'Wool Scarf',           'apparel',     '25.00'),
    ('IT-0901-1', 'ORD-0901', 'SH-010',  'Running Shoes',        'apparel',     '95.00'),
    ('IT-0902-1', 'ORD-0902', 'SW-100',  'Wool Sweater',         'apparel',     '65.00'),
    ('IT-0801-1', 'ORD-0801', 'TS-001',  'Toaster',              'home',        '40.00');

INSERT INTO policy_clauses (clause_id, category, title, text, return_window_days, returnable) VALUES
    ('RET-30D', NULL, 'Standard return window',
     'Items may be returned for a full refund within 30 days of delivery.', 30, 1),
    ('APP-60D', 'apparel', 'Extended apparel window',
     'Apparel may be returned within 60 days of delivery.', 60, 1),
    ('DEF-01', NULL, 'Defective items',
     'Items that arrive defective or damaged are eligible for a full refund or a replacement within the return window.', NULL, 1),
    ('NR-GC', 'gift_cards', 'Non-returnable: gift cards',
     'Gift cards are non-returnable and non-refundable.', NULL, 0),
    ('EXC-01', NULL, 'Exceptions',
     'Requests outside the return window may be granted as an exception only with manager approval; store credit is the preferred exception remedy.', NULL, 1),
    ('NDL-01', NULL, 'Undelivered orders',
     'Orders that have not been delivered cannot be returned; customers may request a status update or cancellation.', NULL, 1);

INSERT INTO refunds (refund_id, idempotency_key, order_id, ticket_id, amount, approved_by, created_at) VALUES
    ('RF-0001', 'historic-0001', 'ORD-0901', 'TKT-HIST-1', '95.00', 'seed', '2026-10-01T10:00:00'),
    ('RF-0002', 'historic-0002', 'ORD-0902', 'TKT-HIST-2', '65.00', 'seed', '2026-11-05T10:00:00'),
    ('RF-0003', 'historic-0003', 'ORD-0801', 'TKT-HIST-3', '40.00', 'seed', '2025-01-20T10:00:00');
