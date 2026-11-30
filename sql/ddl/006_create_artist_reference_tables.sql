-- Purpose: staging tables for the artist reference CSVs and MusicBrainz results (PostgreSQL)
-- Sources: data/reference/artist_aliases.csv, data/reference/artist_overrides.csv,
--          data/processed/stg_musicbrainz_artists.csv (src/enrich_musicbrainz.py)

CREATE TABLE IF NOT EXISTS staging.stg_artist_aliases (
    alias_name      TEXT,
    canonical_name  TEXT,
    rule            TEXT,
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS staging.stg_artist_overrides (
    artist_name     TEXT,
    country_code    TEXT,
    country         TEXT,
    is_excluded     BOOLEAN,  -- NULL: decided by country_code = 'RU'
    note            TEXT,
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS staging.stg_musicbrainz_artists (
    artist_name        TEXT,
    mb_status          TEXT,     -- matched, ambiguous, not_found, error
    mb_match_by        TEXT,     -- name, alias, recording
    mb_candidates      INTEGER,
    mbid               UUID,
    mb_name            TEXT,
    mb_disambiguation  TEXT,
    artist_type        TEXT,
    country_code       TEXT,
    country            TEXT,
    country_source     TEXT,     -- country, area, area_parent, begin_area
    begin_year         INTEGER,
    genre              TEXT,
    area_name          TEXT,     -- MusicBrainz area as given (city or country)
    begin_area_name    TEXT,     -- birth / formation place
    loaded_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
