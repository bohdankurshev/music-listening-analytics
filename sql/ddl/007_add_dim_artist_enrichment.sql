-- Purpose: MusicBrainz enrichment and exclusion columns on core.dim_artist (PostgreSQL)
-- country (already in 003) holds the English country name for the map

ALTER TABLE core.dim_artist
    ADD COLUMN IF NOT EXISTS country_code      TEXT CHECK (country_code ~ '^[A-Z]{2}$'),
    ADD COLUMN IF NOT EXISTS country_source    TEXT,
    ADD COLUMN IF NOT EXISTS artist_type       TEXT,
    ADD COLUMN IF NOT EXISTS begin_year        SMALLINT,
    ADD COLUMN IF NOT EXISTS genre             TEXT,
    ADD COLUMN IF NOT EXISTS mbid              UUID,
    ADD COLUMN IF NOT EXISTS mb_status         TEXT,
    ADD COLUMN IF NOT EXISTS is_excluded       BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS exclusion_reason  TEXT;

COMMENT ON COLUMN core.dim_artist.country IS 'English country name (MusicBrainz or artist_overrides.csv); NULL if unknown';
COMMENT ON COLUMN core.dim_artist.country_code IS 'ISO 3166-1 alpha-2 code; NULL if unknown';
COMMENT ON COLUMN core.dim_artist.country_source IS 'country, area, area_parent, begin_area (MusicBrainz) or override';
COMMENT ON COLUMN core.dim_artist.is_excluded IS 'true = left out of the mart views: country RU or BY, Russian-language non-Ukrainian artist or sided with Russia (artist_overrides.csv)';
