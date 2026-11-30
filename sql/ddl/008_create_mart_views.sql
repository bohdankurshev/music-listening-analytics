-- Purpose: mart schema for Power BI - the core tables as views with the same names and columns, without excluded artists (PostgreSQL)
-- Power BI switches with one parameter: SchemaName = "mart" (filtered) or "core" (everything)

CREATE SCHEMA IF NOT EXISTS mart;
COMMENT ON SCHEMA mart IS 'Views for Power BI: core without artists flagged dim_artist.is_excluded';

CREATE OR REPLACE VIEW mart.dim_artist AS
SELECT artist_key,
       artist_name,
       artist_name_normalized,
       country,
       country_code,
       country_source,
       artist_type,
       begin_year,
       genre,
       mbid,
       mb_status,
       is_excluded,
       exclusion_reason
FROM core.dim_artist
WHERE NOT is_excluded;

CREATE OR REPLACE VIEW mart.dim_track AS
SELECT t.track_key,
       t.artist_key,
       t.track_name,
       t.track_name_normalized,
       t.album_name
FROM core.dim_track AS t
JOIN core.dim_artist AS a
  ON a.artist_key = t.artist_key
WHERE NOT a.is_excluded;

CREATE OR REPLACE VIEW mart.fact_streams AS
SELECT f.stream_id,
       f.service_key,
       f.track_key,
       f.artist_key,
       f.device_key,
       f.date_key,
       f.hour_key,
       f.played_at_utc,
       f.ms_played,
       f.is_skipped,
       f.is_shuffle,
       f.reason_start,
       f.reason_end,
       f.source_item_id
FROM core.fact_streams AS f
JOIN core.dim_artist AS a
  ON a.artist_key = f.artist_key
WHERE NOT a.is_excluded;

-- Dimensions without artists: same rows as core
CREATE OR REPLACE VIEW mart.dim_service AS
SELECT service_key, service_name
FROM core.dim_service;

CREATE OR REPLACE VIEW mart.dim_device AS
SELECT device_key, device_name
FROM core.dim_device;

CREATE OR REPLACE VIEW mart.dim_time AS
SELECT hour_key, part_of_day
FROM core.dim_time;

CREATE OR REPLACE VIEW mart.dim_date AS
SELECT date_key, full_date, year, quarter, month, month_name,
       iso_week, day_of_week, day_name, is_weekend
FROM core.dim_date;
