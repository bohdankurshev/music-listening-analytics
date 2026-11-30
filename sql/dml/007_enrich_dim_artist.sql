-- Purpose: fill dim_artist from MusicBrainz and manual overrides, flag excluded artists (PostgreSQL)
-- Run after 006_load_musicbrainz_artists.sql (cleaning in 004, 009 and 005 comes first). Re-runnable: every run starts from empty columns.
-- Priority: data/reference/artist_overrides.csv > MusicBrainz. Excluded artists are not deleted: the mart views hide them.
-- Excluded: artists from Russia or Belarus (country RU / BY); Russian-language non-Ukrainian artists and artists who
-- sided with Russia are set by hand (is_excluded = true in the override file, with the reason and source).

BEGIN;

-- 1. Start clean, so a changed MusicBrainz result or a removed override leaves nothing behind
UPDATE core.dim_artist
SET country = NULL, country_code = NULL, country_source = NULL, artist_type = NULL,
    begin_year = NULL, genre = NULL, mbid = NULL, mb_status = NULL,
    is_excluded = false, exclusion_reason = NULL;

-- 2. MusicBrainz, matched by the same normalized name as dim_artist
WITH mb AS (
    SELECT DISTINCT ON (core.normalize_name(artist_name))
           core.normalize_name(artist_name) AS artist_name_normalized,
           mb_status, mbid, artist_type, country_code, country, country_source, begin_year, genre
    FROM staging.stg_musicbrainz_artists
    ORDER BY core.normalize_name(artist_name), (mb_status = 'matched') DESC
)
UPDATE core.dim_artist AS a
SET mb_status      = mb.mb_status,
    mbid           = mb.mbid,
    artist_type    = mb.artist_type,
    country_code   = mb.country_code,
    country        = mb.country,
    country_source = mb.country_source,
    begin_year     = mb.begin_year,
    genre          = mb.genre
FROM mb
WHERE a.artist_name_normalized = mb.artist_name_normalized;

-- 3. Manual overrides win over MusicBrainz (empty fields keep the MusicBrainz value)
WITH ovr AS (
    SELECT DISTINCT ON (core.normalize_name(artist_name))
           core.normalize_name(artist_name) AS artist_name_normalized,
           NULLIF(trim(country_code), '')   AS country_code,
           NULLIF(trim(country), '')        AS country
    FROM staging.stg_artist_overrides
    ORDER BY core.normalize_name(artist_name), loaded_at DESC
)
UPDATE core.dim_artist AS a
SET country_code   = COALESCE(o.country_code, a.country_code),
    country        = COALESCE(o.country, a.country),
    country_source = CASE WHEN o.country_code IS NOT NULL OR o.country IS NOT NULL
                          THEN 'override' ELSE a.country_source END
FROM ovr AS o
WHERE a.artist_name_normalized = o.artist_name_normalized;

-- 4. Exclusion: explicit is_excluded in the overrides, otherwise country RU or BY
WITH flags AS (
    SELECT a.artist_key,
           COALESCE(o.is_excluded, a.country_code IN ('RU', 'BY'), false) AS is_excluded,
           CASE WHEN o.is_excluded IS NOT NULL THEN 'override: ' || COALESCE(o.note, '')
                ELSE 'country ' || COALESCE(a.country_code, '?') || ' (' || COALESCE(a.country_source, '?') || ')'
           END AS reason
    FROM core.dim_artist AS a
    LEFT JOIN staging.stg_artist_overrides AS o
      ON core.normalize_name(o.artist_name) = a.artist_name_normalized
)
UPDATE core.dim_artist AS a
SET is_excluded      = f.is_excluded,
    exclusion_reason = CASE WHEN f.is_excluded THEN f.reason END
FROM flags AS f
WHERE a.artist_key = f.artist_key;

COMMIT;
