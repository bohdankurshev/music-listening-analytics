-- Purpose: staging table for the YouTube Music title fixes from src/clean_ytm_titles.py (PostgreSQL)
-- Source: data/processed/stg_ytm_title_fixes.csv; key = (artist_name, track_name) exactly as in staging.stg_ytm_history

CREATE TABLE IF NOT EXISTS staging.stg_ytm_title_fixes (
    artist_name      TEXT,     -- channel name as in stg_ytm_history
    track_name       TEXT,     -- video title as in stg_ytm_history
    new_artist_name  TEXT,     -- artist after the fix (canonical spelling, see artist_aliases.csv)
    new_track_name   TEXT,     -- title without service tails and artist prefix
    rule             TEXT,     -- which rule of clean_ytm_titles.py made the fix
    loaded_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
