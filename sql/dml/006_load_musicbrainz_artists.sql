-- Purpose: load MusicBrainz results and manual artist overrides from CSV into staging (PostgreSQL)
-- Run after src/enrich_musicbrainz.py; the tables come from sql/ddl/006_create_artist_reference_tables.sql

BEGIN;

TRUNCATE staging.stg_musicbrainz_artists, staging.stg_artist_overrides;

COPY staging.stg_musicbrainz_artists (
    artist_name, mb_status, mb_match_by, mb_candidates, mbid, mb_name, mb_disambiguation,
    artist_type, country_code, country, country_source, begin_year, genre, area_name, begin_area_name
)
FROM 'G:/music-listening-analytics/data/processed/stg_musicbrainz_artists.csv'
WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COPY staging.stg_artist_overrides (artist_name, country_code, country, is_excluded, note)
FROM 'G:/music-listening-analytics/data/reference/artist_overrides.csv'
WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');

COMMIT;
