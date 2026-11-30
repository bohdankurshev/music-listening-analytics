-- Purpose: apply the YouTube Music title fixes - plays move to the artist named in the video title, service tails go (PostgreSQL)
-- Run after 004_merge_artist_aliases.sql and 008_load_ytm_title_fixes.sql, before 005_merge_duplicate_tracks.sql
-- (005 then merges the cleaned titles with the Spotify spelling of the same song).
-- Re-runnable: moved plays already point to their new keys, and emptied tracks and artists are gone after the first run.

BEGIN;

-- 1. YouTube Music plays to fix, found by the natural key of the fact (played_at_utc, video_id)
CREATE TEMP TABLE fix_plays ON COMMIT DROP AS
SELECT f.stream_id,
       trim(x.new_artist_name)                AS new_artist_name,
       core.normalize_name(x.new_artist_name) AS new_artist_norm,
       trim(x.new_track_name)                 AS new_track_name,
       core.normalize_name(x.new_track_name)  AS new_track_norm
FROM staging.stg_ytm_title_fixes AS x
JOIN staging.stg_ytm_history AS y
  ON y.artist_name = x.artist_name
 AND y.track_name  = x.track_name
JOIN core.fact_streams AS f
  ON f.service_key    = 2
 AND f.played_at_utc  = y.played_at_utc
 AND f.source_item_id = COALESCE(y.video_id, 'no_id');

-- 2. Artists named in titles that dim_artist does not have yet (the most played spelling)
WITH spellings AS (
    SELECT new_artist_name, new_artist_norm, COUNT(*) AS plays
    FROM fix_plays
    GROUP BY new_artist_name, new_artist_norm
)
INSERT INTO core.dim_artist (artist_name, artist_name_normalized)
SELECT DISTINCT ON (new_artist_norm)
       new_artist_name,
       new_artist_norm
FROM spellings
ORDER BY new_artist_norm, plays DESC, new_artist_name
ON CONFLICT (artist_name_normalized) DO NOTHING;

-- 3. Tracks the target artist does not have yet (album unknown: YouTube Music has none)
WITH spellings AS (
    SELECT new_artist_norm, new_track_name, new_track_norm, COUNT(*) AS plays
    FROM fix_plays
    GROUP BY new_artist_norm, new_track_name, new_track_norm
)
INSERT INTO core.dim_track (artist_key, track_name, track_name_normalized)
SELECT DISTINCT ON (a.artist_key, s.new_track_norm)
       a.artist_key,
       s.new_track_name,
       s.new_track_norm
FROM spellings AS s
JOIN core.dim_artist AS a
  ON a.artist_name_normalized = s.new_artist_norm
ORDER BY a.artist_key, s.new_track_norm, s.plays DESC, s.new_track_name
ON CONFLICT (artist_key, track_name_normalized) DO NOTHING;

-- 4. Point the plays to the target artist and track
UPDATE core.fact_streams AS f
SET artist_key = a.artist_key,
    track_key  = t.track_key
FROM fix_plays AS p
JOIN core.dim_artist AS a
  ON a.artist_name_normalized = p.new_artist_norm
JOIN core.dim_track AS t
  ON t.artist_key = a.artist_key
 AND t.track_name_normalized = p.new_track_norm
WHERE f.stream_id = p.stream_id
  AND (f.artist_key, f.track_key) IS DISTINCT FROM (a.artist_key, t.track_key);

-- 5. Tracks and artists left without plays (re-upload channels such as "Rinzler's Reverbed") are removed
DELETE FROM core.dim_track AS t
WHERE NOT EXISTS (SELECT 1
                  FROM core.fact_streams AS f
                  WHERE f.track_key = t.track_key);

DELETE FROM core.dim_artist AS a
WHERE NOT EXISTS (SELECT 1
                  FROM core.fact_streams AS f
                  WHERE f.artist_key = a.artist_key);

COMMIT;
