-- Purpose: merge channel-style duplicate artists into the real artist (50CentVEVO -> 50 Cent) using staging.stg_artist_aliases (PostgreSQL)
-- Run after 002_load_core.sql. Re-runnable: a merged alias no longer exists in dim_artist, so a second run changes nothing.

BEGIN;

-- 1. Alias rows whose alias spelling exists in dim_artist
CREATE TEMP TABLE alias_pairs ON COMMIT DROP AS
SELECT a.artist_key                          AS alias_key,
       trim(s.canonical_name)                AS canonical_name,
       core.normalize_name(s.canonical_name) AS canonical_norm
FROM staging.stg_artist_aliases AS s
JOIN core.dim_artist AS a
  ON a.artist_name_normalized = core.normalize_name(s.alias_name)
WHERE core.normalize_name(s.alias_name) <> core.normalize_name(s.canonical_name);

-- 2. Only the channel spelling is in the data (no "Blackstreet" next to "BlackstreetVEVO"):
--    rename one alias per canonical name; any other alias merges into it below
WITH first_alias AS (
    SELECT DISTINCT ON (p.canonical_norm)
           p.alias_key,
           p.canonical_name,
           p.canonical_norm
    FROM alias_pairs AS p
    WHERE NOT EXISTS (SELECT 1
                      FROM core.dim_artist AS c
                      WHERE c.artist_name_normalized = p.canonical_norm)
    ORDER BY p.canonical_norm, p.alias_key
)
UPDATE core.dim_artist AS a
SET artist_name            = f.canonical_name,
    artist_name_normalized = f.canonical_norm
FROM first_alias AS f
WHERE a.artist_key = f.alias_key;

-- 3. Every alias that still has its own row -> key of the canonical artist
CREATE TEMP TABLE alias_map ON COMMIT DROP AS
SELECT p.alias_key,
       c.artist_key AS canonical_key
FROM alias_pairs AS p
JOIN core.dim_artist AS c
  ON c.artist_name_normalized = p.canonical_norm
WHERE c.artist_key <> p.alias_key;

-- 4. Tracks of the alias: the canonical artist's track with the same name, if there is one
CREATE TEMP TABLE track_map ON COMMIT DROP AS
SELECT t.track_key             AS alias_track_key,
       t.track_name_normalized,
       m.canonical_key,
       ct.track_key            AS canonical_track_key  -- NULL: canonical artist has no such track yet
FROM core.dim_track AS t
JOIN alias_map AS m
  ON m.alias_key = t.artist_key
LEFT JOIN core.dim_track AS ct
  ON ct.artist_key = m.canonical_key
 AND ct.track_name_normalized = t.track_name_normalized;

-- 5. Two aliases can bring the same new track: the first one moves, the others map to it
WITH new_tracks AS (
    SELECT alias_track_key,
           MIN(alias_track_key) OVER (PARTITION BY canonical_key, track_name_normalized) AS keeper_key
    FROM track_map
    WHERE canonical_track_key IS NULL
)
UPDATE track_map AS tm
SET canonical_track_key = n.keeper_key
FROM new_tracks AS n
WHERE tm.alias_track_key = n.alias_track_key
  AND n.alias_track_key <> n.keeper_key;

-- 6. Tracks the canonical artist does not have yet move to it
UPDATE core.dim_track AS t
SET artist_key = tm.canonical_key
FROM track_map AS tm
WHERE t.track_key = tm.alias_track_key
  AND tm.canonical_track_key IS NULL;

-- 7. Facts: point to the canonical track and the canonical artist
UPDATE core.fact_streams AS f
SET track_key = tm.canonical_track_key
FROM track_map AS tm
WHERE f.track_key = tm.alias_track_key
  AND tm.canonical_track_key IS NOT NULL;

UPDATE core.fact_streams AS f
SET artist_key = m.canonical_key
FROM alias_map AS m
WHERE f.artist_key = m.alias_key;

-- a canonical track without an album (YouTube Music) takes the album the alias track knows (Spotify)
UPDATE core.dim_track AS ct
SET album_name = alias_track.album_name
FROM track_map AS tm
JOIN core.dim_track AS alias_track
  ON alias_track.track_key = tm.alias_track_key
WHERE ct.track_key = tm.canonical_track_key
  AND ct.album_name = 'Unknown'
  AND alias_track.album_name <> 'Unknown';

-- 8. Merged alias tracks and artists have no facts left (the foreign keys would stop the delete otherwise)
DELETE FROM core.dim_track AS t
USING track_map AS tm
WHERE t.track_key = tm.alias_track_key
  AND tm.canonical_track_key IS NOT NULL;

DELETE FROM core.dim_artist AS a
USING alias_map AS m
WHERE a.artist_key = m.alias_key;

COMMIT;
