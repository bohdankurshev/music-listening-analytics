-- Purpose: merge duplicate tracks of one artist - the same Spotify URI, names that differ only in spaces/punctuation,
--          or a YouTube Music name without the (feat. ...) credit of the Spotify name (PostgreSQL)
-- Run after 009_apply_ytm_title_fixes.sql. Re-runnable: merged tracks are deleted, so a second run changes nothing.
-- Examples: 'California Love - Original Version' (Spotify) = 'California Love (Original Version)' (YouTube Music),
--           'Stayin'' Alive' = 'Stayin Alive', one Spotify URI logged as 'The Hanging Tree' and '... Soundtraclk',
--           'Chill Bill' (YouTube Music) = 'Chill Bill (feat. J. Davi$ & Spooks)' (Spotify).

BEGIN;

-- 1. Display names: no-break spaces and repeated spaces -> one space (the normalized name already ignores them)
UPDATE core.dim_track
SET track_name = trim(regexp_replace(replace(track_name, U&'\00A0', ' '), ' {2,}', ' ', 'g'))
WHERE track_name ~ ' {2,}'
   OR strpos(track_name, U&'\00A0') > 0;

-- 2. Pass 1: tracks of one artist that share a Spotify URI (the track was renamed on Spotify)
CREATE TEMP TABLE uri_stats ON COMMIT DROP AS
SELECT t.track_key,
       t.artist_key,
       t.album_name,
       MAX(f.played_at_utc) AS last_played
FROM core.dim_track AS t
JOIN core.fact_streams AS f
  ON f.track_key = t.track_key
GROUP BY t.track_key, t.artist_key, t.album_name;

CREATE TEMP TABLE uri_map ON COMMIT DROP AS
WITH uri_tracks AS (
    SELECT DISTINCT f.source_item_id AS spotify_uri, f.track_key
    FROM core.fact_streams AS f
    WHERE f.service_key = 1
),
ranked AS (
    -- keeper: known album first, then the name of the latest play (current Spotify metadata)
    SELECT u.track_key,
           FIRST_VALUE(u.track_key) OVER (
               PARTITION BY u.spotify_uri, s.artist_key
               ORDER BY (s.album_name <> 'Unknown') DESC, s.last_played DESC, u.track_key
           ) AS keeper_key
    FROM uri_tracks AS u
    JOIN uri_stats AS s
      ON s.track_key = u.track_key
)
SELECT DISTINCT ON (track_key) track_key, keeper_key
FROM ranked
WHERE track_key <> keeper_key
ORDER BY track_key, keeper_key;

-- a keeper that is itself merged elsewhere: follow the chain to the final keeper
UPDATE uri_map AS m
SET keeper_key = k.keeper_key
FROM uri_map AS k
WHERE m.keeper_key = k.track_key;

UPDATE core.fact_streams AS f
SET track_key = m.keeper_key
FROM uri_map AS m
WHERE f.track_key = m.track_key;

DELETE FROM core.dim_track AS t
USING uri_map AS m
WHERE t.track_key = m.track_key;

-- 3. Pass 2: same artist, same letters and digits in the name (spaces and punctuation ignored)
CREATE TEMP TABLE name_stats ON COMMIT DROP AS
SELECT t.track_key,
       t.artist_key,
       t.album_name,
       regexp_replace(t.track_name_normalized, '[[:space:][:punct:]’‘“”«»–—]+', '', 'g') AS letters_key,
       COUNT(f.stream_id) AS plays
FROM core.dim_track AS t
LEFT JOIN core.fact_streams AS f
  ON f.track_key = t.track_key
GROUP BY t.track_key, t.artist_key, t.album_name, t.track_name_normalized;

CREATE TEMP TABLE name_map ON COMMIT DROP AS
WITH ranked AS (
    -- keeper: known album first (Spotify), then the most played spelling
    SELECT track_key,
           FIRST_VALUE(track_key) OVER (
               PARTITION BY artist_key, letters_key
               ORDER BY (album_name <> 'Unknown') DESC, plays DESC, track_key
           ) AS keeper_key
    FROM name_stats
    WHERE letters_key <> ''
)
SELECT track_key, keeper_key
FROM ranked
WHERE track_key <> keeper_key;

UPDATE core.fact_streams AS f
SET track_key = m.keeper_key
FROM name_map AS m
WHERE f.track_key = m.track_key;

DELETE FROM core.dim_track AS t
USING name_map AS m
WHERE t.track_key = m.track_key;

-- 4. Pass 3: a track without Spotify plays and a Spotify track of the same artist whose names differ only in a credit -
--    (feat. ...), (with ...), (from ...), (prod. ...), ' - From "..."' - are one song. Merged only when exactly one
--    Spotify track has that name; version tags (remix, slowed + reverb, live) are not credits, so they stay apart.
CREATE TEMP TABLE credit_stats ON COMMIT DROP AS
SELECT t.track_key,
       t.artist_key,
       regexp_replace(
           regexp_replace(
               regexp_replace(t.track_name_normalized,
                              '\s*[([](feat\.|feat |ft\.|ft |featuring |with |from |prod\.|prod )[^])]*[])]', '', 'g'),
               '\s+-\s+(feat\.|ft\.|with|from)\s.*$', ''),
           '[[:space:][:punct:]’‘“”«»–—]+', '', 'g') AS base_key,
       bool_or(f.service_key = 1) AS on_spotify
FROM core.dim_track AS t
JOIN core.fact_streams AS f
  ON f.track_key = t.track_key
GROUP BY t.track_key, t.artist_key, t.track_name_normalized;

CREATE TEMP TABLE credit_map ON COMMIT DROP AS
WITH spotify_names AS (
    SELECT artist_key,
           base_key,
           MIN(track_key) AS keeper_key,
           COUNT(*)       AS n_tracks
    FROM credit_stats
    WHERE on_spotify
      AND base_key <> ''
    GROUP BY artist_key, base_key
)
SELECT c.track_key,
       s.keeper_key
FROM credit_stats AS c
JOIN spotify_names AS s
  ON s.artist_key = c.artist_key
 AND s.base_key   = c.base_key
WHERE NOT c.on_spotify
  AND s.n_tracks = 1;

UPDATE core.fact_streams AS f
SET track_key = m.keeper_key
FROM credit_map AS m
WHERE f.track_key = m.track_key;

DELETE FROM core.dim_track AS t
USING credit_map AS m
WHERE t.track_key = m.track_key;

-- 5. Tracks without any play: only left when 002 is re-run over merged data without TRUNCATE
DELETE FROM core.dim_track AS t
WHERE NOT EXISTS (SELECT 1
                  FROM core.fact_streams AS f
                  WHERE f.track_key = t.track_key);

COMMIT;
