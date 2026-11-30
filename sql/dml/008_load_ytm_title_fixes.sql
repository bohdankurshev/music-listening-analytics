-- Purpose: load data/processed/stg_ytm_title_fixes.csv (src/clean_ytm_titles.py) into staging (PostgreSQL)
-- The table comes from sql/ddl/009_create_ytm_title_fixes.sql; run before 009_apply_ytm_title_fixes.sql

BEGIN;

TRUNCATE staging.stg_ytm_title_fixes;

COPY staging.stg_ytm_title_fixes (artist_name, track_name, new_artist_name, new_track_name, rule)
FROM 'G:/music-listening-analytics/data/processed/stg_ytm_title_fixes.csv'
WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COMMIT;
