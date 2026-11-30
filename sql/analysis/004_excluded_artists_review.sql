-- Purpose: excluded artists, plus RU/BY artists kept by an override, for manual review, sorted by streams (PostgreSQL)
-- Streams = Spotify plays >= 30 s + all YouTube Music plays (same rule as the Power BI measure [Streams])
WITH plays AS (
    SELECT f.artist_key,
           COUNT(*) FILTER (WHERE f.ms_played >= 30000 OR f.ms_played IS NULL) AS streams,
           COUNT(*)                                                         AS plays,
           COUNT(*) FILTER (WHERE f.service_key = 1)                        AS spotify_plays,
           COUNT(*) FILTER (WHERE f.service_key = 2)                        AS ytm_plays,
           MIN((f.played_at_utc AT TIME ZONE 'Europe/Kyiv')::date)          AS first_played_kyiv,
           MAX((f.played_at_utc AT TIME ZONE 'Europe/Kyiv')::date)          AS last_played_kyiv
    FROM core.fact_streams AS f
    GROUP BY f.artist_key
),
mb AS (
    SELECT DISTINCT ON (core.normalize_name(artist_name))
           core.normalize_name(artist_name) AS artist_name_normalized,
           country_code AS mb_country_code, mb_name, mb_disambiguation, area_name, begin_area_name
    FROM staging.stg_musicbrainz_artists
    ORDER BY core.normalize_name(artist_name), (mb_status = 'matched') DESC
)
SELECT CASE WHEN a.is_excluded THEN 'excluded' ELSE 'kept (override)' END AS decision,
       a.artist_name,
       p.streams,
       p.plays,
       p.spotify_plays,
       p.ytm_plays,
       p.first_played_kyiv,
       p.last_played_kyiv,
       a.country_code,
       a.country_source,
       m.mb_country_code,
       a.mb_status,
       m.mb_name,
       m.mb_disambiguation,
       m.area_name,
       m.begin_area_name,
       a.genre,
       a.exclusion_reason,
       'https://musicbrainz.org/artist/' || a.mbid::text AS musicbrainz_url
FROM core.dim_artist AS a
JOIN plays AS p
  ON p.artist_key = a.artist_key
LEFT JOIN mb AS m
  ON m.artist_name_normalized = a.artist_name_normalized
WHERE a.is_excluded
   OR m.mb_country_code IN ('RU', 'BY')
ORDER BY a.is_excluded DESC, p.streams DESC, p.plays DESC, a.artist_name;
