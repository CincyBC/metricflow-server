select * from (values
    ('Avondale-2024', 'Avondale', date '2024-01-01', 500),
    ('Westwood-2024', 'Westwood', date '2024-01-01', 900),
    ('Avondale-2025', 'Avondale', date '2025-01-01', 510),
    ('Westwood-2025', 'Westwood', date '2025-01-01', 910)
) as t(sna_period_key, sna_name, period_start, renter_units)
