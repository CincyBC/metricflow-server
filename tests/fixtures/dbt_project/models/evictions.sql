select * from (values
    ('E1', date '2024-01-05', 'FILED',     'Avondale', '39061000100'),
    ('E2', date '2024-02-11', 'DISMISSED', 'Westwood', '39061000200'),
    ('E3', date '2025-03-20', 'FILED',     'Avondale', '39061000100'),
    ('E4', date '2025-04-02', 'FILED',     null,       null)
) as t(case_number, filed_date, disposition, sna_name, tract_geoid)
