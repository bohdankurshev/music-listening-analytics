-- Purpose: load data/reference/artist_aliases.csv into staging for the alias merge (PostgreSQL)
-- The table comes from sql/ddl/006_create_artist_reference_tables.sql; run before 004_merge_artist_aliases.sql

BEGIN;

TRUNCATE staging.stg_artist_aliases;

COPY staging.stg_artist_aliases (alias_name, canonical_name, rule)
FROM 'G:/music-listening-analytics/data/reference/artist_aliases.csv'
WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COMMIT;
