-- Purpose: validate the alias merge, MusicBrainz enrichment, RU exclusion and mart views (PostgreSQL)

-- Check 1: rows per service - staging vs core facts vs mart facts (mart = core minus excluded artists)
SELECT 'Spotify' AS service,
       (SELECT COUNT(*) FROM staging.stg_spotify_streams)            AS staging_rows,
       (SELECT COUNT(*) FROM core.fact_streams WHERE service_key = 1) AS core_rows,
       (SELECT COUNT(*) FROM mart.fact_streams WHERE service_key = 1) AS mart_rows
UNION ALL
SELECT 'YouTube Music',
       (SELECT COUNT(*) FROM staging.stg_ytm_history),
       (SELECT COUNT(*) FROM core.fact_streams WHERE service_key = 2),
       (SELECT COUNT(*) FROM mart.fact_streams WHERE service_key = 2);


-- Check 2: dedup key (played_at_utc, track name, artist name, service) must be unique in the facts
WITH keyed AS (
    SELECT f.service_key, f.played_at_utc, t.track_name_normalized, a.artist_name_normalized
    FROM core.fact_streams AS f
    JOIN core.dim_track  AS t ON t.track_key  = f.track_key
    JOIN core.dim_artist AS a ON a.artist_key = f.artist_key
)
SELECT COUNT(*) - COUNT(DISTINCT (service_key, played_at_utc, track_name_normalized, artist_name_normalized))
       AS duplicate_plays
FROM keyed;


-- Check 3: integrity - fact artist = artist of its track; dimensions without facts; leftover aliases
SELECT 'fact artist <> track artist' AS issue, COUNT(*) AS row_count
FROM core.fact_streams AS f
JOIN core.dim_track AS t ON t.track_key = f.track_key
WHERE f.artist_key <> t.artist_key
UNION ALL
SELECT 'artists without facts', COUNT(*)
FROM core.dim_artist AS a
WHERE NOT EXISTS (SELECT 1 FROM core.fact_streams AS f WHERE f.artist_key = a.artist_key)
UNION ALL
SELECT 'tracks without facts', COUNT(*)
FROM core.dim_track AS t
WHERE NOT EXISTS (SELECT 1 FROM core.fact_streams AS f WHERE f.track_key = t.track_key)
UNION ALL
SELECT 'alias spellings still in dim_artist', COUNT(*)
FROM core.dim_artist AS a
JOIN staging.stg_artist_aliases AS s
  ON core.normalize_name(s.alias_name) = a.artist_name_normalized
UNION ALL
SELECT 'track names starting with "відео "', COUNT(*)
FROM core.dim_track
WHERE track_name LIKE 'відео %';


-- Check 4: country coverage - artists and streams (Streams = Spotify >= 30 s + all YouTube Music)
WITH artist_streams AS (
    SELECT a.artist_key, a.country_code, a.country_source, a.mb_status,
           COUNT(*) FILTER (WHERE f.ms_played >= 30000 OR f.ms_played IS NULL) AS streams
    FROM core.dim_artist AS a
    JOIN core.fact_streams AS f ON f.artist_key = a.artist_key
    GROUP BY a.artist_key, a.country_code, a.country_source, a.mb_status
)
SELECT COUNT(*)                                                         AS artists,
       COUNT(*) FILTER (WHERE country_code IS NOT NULL)                 AS artists_with_country,
       ROUND(100.0 * COUNT(*) FILTER (WHERE country_code IS NOT NULL) / COUNT(*), 1) AS pct_artists,
       ROUND(100.0 * SUM(streams) FILTER (WHERE country_code IS NOT NULL) / SUM(streams), 1) AS pct_streams
FROM artist_streams;


-- Check 5: where the country came from, and MusicBrainz match status
SELECT COALESCE(mb_status, '(no MusicBrainz row)') AS mb_status,
       COALESCE(country_source, '(no country)')    AS country_source,
       COUNT(*)                                    AS artists
FROM core.dim_artist
GROUP BY 1, 2
ORDER BY 1, 2;


-- Check 6: excluded artists and their plays; mart must have exactly the rest
SELECT (SELECT COUNT(*) FROM core.dim_artist WHERE is_excluded)        AS excluded_artists,
       (SELECT COUNT(*) FROM core.fact_streams AS f
          JOIN core.dim_artist AS a ON a.artist_key = f.artist_key
         WHERE a.is_excluded)                                          AS excluded_plays,
       (SELECT COUNT(*) FROM core.dim_artist) - (SELECT COUNT(*) FROM mart.dim_artist)     AS artists_core_minus_mart,
       (SELECT COUNT(*) FROM core.fact_streams) - (SELECT COUNT(*) FROM mart.fact_streams) AS plays_core_minus_mart,
       (SELECT COUNT(*) FROM core.dim_track) - (SELECT COUNT(*) FROM mart.dim_track)       AS tracks_core_minus_mart;


-- Check 7: top countries by streams in mart (what Power BI will show)
SELECT COALESCE(a.country, '(unknown)') AS country,
       COUNT(DISTINCT a.artist_key)     AS artists,
       COUNT(*) FILTER (WHERE f.ms_played >= 30000 OR f.ms_played IS NULL) AS streams
FROM mart.fact_streams AS f
JOIN mart.dim_artist AS a ON a.artist_key = f.artist_key
GROUP BY 1
ORDER BY streams DESC
LIMIT 15;
