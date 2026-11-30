# Music Listening Analytics — Project Context

**Purpose:** handoff for an external AI assistant helping build the Power BI layer (DAX, report pages, and visual design).  
**Verified:** 2026-11-30 against the live local PostgreSQL database `music_analytics` using read-only queries. No credentials are included here.  
**Scope:** describe the current project and report state; raw exports are private and are not reproduced here.

## Project goal and questions

Analyze the owner's Spotify and YouTube Music listening history end to end: source exports → Python extraction/validation → PostgreSQL staging, core star schema and Power BI mart → report.

The project asks:
1. Which tracks are skipped, and how do skip patterns vary by time, platform, shuffle and `reason_end`?
2. Is listening focused on new artists or returning artists (cohorts and retention)?
3. How has the share of Ukrainian artists changed from 2022 onward? Spotify history starts in May 2022, so there is no pre-2022-invasion baseline.
4. How did listening change around the Spotify-to-YouTube Music switch in July 2026?

## Data sources and technology

- **Spotify Extended streaming history:** `Streaming_History_Audio_*.json` (five files, per repository documentation). Spotify's `ts` is the playback **end** in UTC; `played_at_utc = ts - ms_played` is its start. The `platform` field describes a device, not the service. Music rows have a Spotify URI. Podcasts/audiobooks and privacy-sensitive fields are excluded before staging.
- **YouTube Music:** Ukrainian-localized Google Takeout watch history `історія переглядів.json`. Keep YouTube Music (`header = "YouTube Музика"` or `music.youtube.com` URL); discard regular YouTube. The timestamp is the **start** of a play in UTC. Channel names commonly end in ` - Topic`. Removed videos without subtitles are dropped. There is no duration, skip, shuffle, album or device information.
- **MusicBrainz API:** artist identity, country, type, begin year and genre-tag enrichment; cached locally and rate-limited. Requests use a User-Agent.
- **Stack:** Python (pandas, SQLAlchemy, psycopg, python-dotenv, requests), PostgreSQL, Power BI, Git. Dependencies: `requirements.txt`; configuration is in ignored `.env` (never request, display or document its values).
- **Privacy:** raw exports and credentials are private/ignored. Do not query or expose raw listening records when aggregate checks suffice. No IP, username or user-agent fields are loaded.

## Repository map

- [README.md](../README.md): project overview, questions, privacy, basic commands.
- [.claude/](../.claude/): project instructions and data-quality rules.
- [docs/data_model.md](data_model.md): staging/core model, null policy and metric definitions.
- [docs/artist_enrichment.md](artist_enrichment.md): aliasing, title repair, MusicBrainz and exclusions.
- [sql/ddl/](../sql/ddl/): schemas, tables, functions, reference structures, mart views.
- [sql/dml/](../sql/dml/): staging loads and core/reference transforms.
- [sql/analysis/](../sql/analysis/): validation and analysis queries.
- [src/](../src/): source extractors, artist/title cleanup and enrichment scripts.
- [reports/](../reports/): Power BI report, theme and design assets. `.pbix` is ignored by Git; the theme is `music_listening_theme.json`.
- `data/`: raw/private exports, processed files, reference CSVs, cache and review outputs (not to publish).

## Pipeline execution order

### One-time database setup

Apply the DDL in dependency order: `001_create_schemas.sql` → `002_create_staging_tables.sql` → `003_create_core_dimensions.sql` → `004_create_core_fact.sql` → `005_create_functions.sql` → `006_create_artist_reference_tables.sql` → `007_add_dim_artist_enrichment.sql` → `008_create_mart_views.sql` → `009_create_ytm_title_fixes.sql`. These establish `staging`, `core`, `mart`, dimensions/fact, normalization function, enrichment/reference structures, views and title-fix staging.

### Full refresh / enrichment run

1. Build source staging CSVs: `python src/extract_spotify.py`; `python src/extract_ytm.py`.
2. Load them using `sql/dml/001_load_staging.sql`.
3. Rebuild the base star schema: `TRUNCATE core.fact_streams, core.dim_track, core.dim_artist RESTART IDENTITY CASCADE;`, then `sql/dml/002_load_core.sql`. The load is `ON CONFLICT DO NOTHING`; truncating first is necessary for a true refresh.
4. Find alias candidates with `python src/find_artist_aliases.py`; load curated aliases with `sql/dml/003_load_artist_aliases.sql`; merge using `sql/dml/004_merge_artist_aliases.sql`.
5. Repair YouTube Music video titles with `python src/clean_ytm_titles.py`; load fixes using `sql/dml/008_load_ytm_title_fixes.sql`; apply using `sql/dml/009_apply_ytm_title_fixes.sql`.
6. Merge duplicate/renamed tracks using `sql/dml/005_merge_duplicate_tracks.sql`. Although its filename is `005`, it runs after title-fix step `009`.
7. Enrich the cleaned artist catalog using `python src/enrich_musicbrainz.py`; load results and manual overrides with `sql/dml/006_load_musicbrainz_artists.sql`; apply enrichment and exclusion flags with `sql/dml/007_enrich_dim_artist.sql`.
8. Validate with `sql/analysis/003_check_artist_enrichment.sql`; export the excluded-artist review with `python src/export_artist_review.py` (uses `sql/analysis/004_excluded_artists_review.sql`). Other checks are in `000_check_staging.sql`, `001_plays_by_device.sql`, and `002_check_core.sql`.

The order is intentional: alias/title cleanup precedes MusicBrainz lookups so enrichment uses canonical artist and track context. Numbered SQL filenames reflect when they were added, not always run order. Staging loads truncate/reload their staging tables.

## Data model and live PostgreSQL snapshot

**Live database snapshot (2026-11-30):** `staging` contains current source/lookup loads; `core` retains excluded artists; `mart` views hide excluded artists and their tracks/plays. Current source-to-fact counts reconcile: 25,417 Spotify + 1,665 YouTube Music = 27,082 core fact rows. Staging dedup checks and the core fact uniqueness check returned zero duplicates.

| Schema / table | Rows | Grain / purpose |
|---|---:|---|
| `staging.stg_spotify_streams` | 25,417 | One deduplicated Spotify music play |
| `staging.stg_ytm_history` | 1,665 | One retained YouTube Music play |
| `staging.stg_artist_aliases` | 38 | Curated alias-to-canonical mappings |
| `staging.stg_artist_overrides` | 78 | Manual country/exclusion overrides |
| `staging.stg_musicbrainz_artists` | 1,671 | MusicBrainz lookup result rows |
| `staging.stg_ytm_title_fixes` | 167 | YouTube Music title-repair mappings |
| `core.fact_streams` | 27,082 | One play; 25,417 Spotify + 1,665 YouTube Music |
| `core.dim_artist` | 1,622 | One normalized artist |
| `core.dim_track` | 3,647 | One normalized track per artist |
| `core.dim_date` | 1,779 | One Kyiv calendar date |
| `core.dim_device` | 4 | One normalized device |
| `core.dim_service` | 2 | One streaming service |
| `core.dim_time` | 24 | One Kyiv hour |
| `mart.fact_streams` | 25,813 | One included play |
| `mart.dim_artist` | 1,488 | One included normalized artist |
| `mart.dim_track` | 3,337 | One included normalized track per artist |
| `mart.dim_date` | 1,779 | One Kyiv calendar date |
| `mart.dim_device` | 4 | One normalized device |
| `mart.dim_service` | 2 | One streaming service |
| `mart.dim_time` | 24 | One Kyiv hour |

### Exact `mart` schema

Column names and types below are the live PostgreSQL view output in ordinal order. Mart views do not declare physical primary/foreign-key constraints; “key” means the logical key/relationship inherited from the core model.

| Mart view | Rows | Grain; logical key and relationships | Columns in exact order (`name type`) |
|---|---:|---|---|
| `mart.fact_streams` | 25,813 | One play; PK `stream_id`; FKs `service_key`, `track_key`, `artist_key`, `device_key`, `date_key`, `hour_key` to matching dimensions. Core unique key: (`service_key`, `played_at_utc`, `source_item_id`). | `stream_id bigint`; `service_key smallint`; `track_key integer`; `artist_key integer`; `device_key smallint`; `date_key integer`; `hour_key smallint`; `played_at_utc timestamp with time zone`; `ms_played integer`; `is_skipped boolean`; `is_shuffle boolean`; `reason_start text`; `reason_end text`; `source_item_id text` |
| `mart.dim_artist` | 1,488 | One normalized artist; logical PK `artist_key`; `artist_name_normalized` unique in core. | `artist_key integer`; `artist_name text`; `artist_name_normalized text`; `country text`; `country_code text`; `country_source text`; `artist_type text`; `begin_year smallint`; `genre text`; `mbid uuid`; `mb_status text`; `is_excluded boolean`; `exclusion_reason text` |
| `mart.dim_track` | 3,337 | One normalized track per artist; logical PK `track_key`; FK `artist_key` → `mart.dim_artist`; core unique (`artist_key`, `track_name_normalized`). | `track_key integer`; `artist_key integer`; `track_name text`; `track_name_normalized text`; `album_name text` |
| `mart.dim_date` | 1,779 | One Kyiv calendar date; logical PK `date_key`; `full_date` unique in core. | `date_key integer`; `full_date date`; `year smallint`; `quarter smallint`; `month smallint`; `month_name text`; `iso_week smallint`; `day_of_week smallint`; `day_name text`; `is_weekend boolean` |
| `mart.dim_device` | 4 | One normalized device; logical PK `device_key`; `device_name` unique in core. | `device_key smallint`; `device_name text` |
| `mart.dim_service` | 2 | One service; logical PK `service_key`; `service_name` unique in core. | `service_key smallint`; `service_name text` |
| `mart.dim_time` | 24 | One hour of day; logical PK `hour_key` (0–23). | `hour_key smallint`; `part_of_day text` |

Core foreign keys additionally enforce `dim_track.artist_key → dim_artist.artist_key` and each fact FK. `mart` view columns appear nullable in `information_schema` because views do not carry the base-table `NOT NULL` metadata; do not infer nullable facts from that view metadata. Actual nullable facts include YouTube Music duration/skip/shuffle.

## Data and business rules

### Dates, timestamps, and platform semantics

- UTC timestamps are stored as `timestamptz`; `played_at_utc` means **start** for both platforms. Spotify's source timestamp is its end, so Python subtracts `ms_played`; YouTube Music Takeout time is already start time.
- Convert to `Europe/Kyiv` when assigning `date_key` and `hour_key`; PostgreSQL timezone conversion accounts for Kyiv daylight-saving changes. `dim_date` and `dim_time` therefore represent Kyiv local calendar/hour. `played_at_utc` remains UTC in the mart.
- Live core/mart fact range is 2022-01-01 through 2026-11-14 by Kyiv date. Spotify range is 2022-05-30 through 2026-11-14. YouTube Music range is 2022-01-01 through 2026-10-30. **The 2022 YouTube Music date and a small set of pre-July-2026 YTM plays are present in PostgreSQL**, despite the narrative that YTM use began in July 2026; verify whether these historical rows are valid before making causal comparisons.
- The saved report's locked date filter is 2022-10-01 through 2026-10-31 (complete months); matching mart facts span 2022-10-02 through 2026-10-30 and have 18,161 qualified streams (16,561 Spotify + 1,600 YouTube Music).

### Qualification and metric semantics

- **Qualified Spotify play / stream:** `ms_played >= 30000` (30 seconds inclusive). The 30-second cutoff is not observable for YouTube Music, so every retained YTM play counts as a stream. In DAX/SQL: Spotify rows with `ms_played >= 30000` plus YTM rows where `ms_played IS NULL`.
- Cross-platform play/stream count uses Spotify >=30 seconds plus all YTM. Spotify under-threshold plays remain in `fact_streams`; they are not deleted.
- **Current mart counts:** 18,189 streams = 16,586 Spotify qualified + 1,603 YTM. There are 24,210 Spotify rows with skip/shuffle status, 7,624 Spotify plays under 30 seconds, and 407 Spotify plays at 0 ms. All-play Spotify skip rate is 10,657 / 24,210 = 44.02%; all-play shuffle rate is 9,154 / 24,210 = 37.81%.
- **Rule/DAX mismatch to resolve:** `docs/data_model.md` says Spotify skip and minutes metrics use qualified plays. The handoff's current skip/shuffle measures use all Spotify rows with known flags: qualified-only skip rate is 3,990 / 16,586 = 24.06%, and qualified-only shuffle rate is 6,795 / 16,586 = 40.97%. Decide which definitions the report should publish; label the denominator clearly. `Hours Listened (Spotify)` in the captured DAX sums all non-NULL `ms_played`, including sub-30-second plays; the text rule says qualified plays. Resolve this definition rather than silently changing the existing measure.
- Text attributes with no value use the dimension member `'Unknown'` where the model needs one (notably YouTube Music album and device). `country`, `country_code`, and unavailable artist-enrichment fields remain SQL `NULL`. For YouTube Music, `ms_played`, `is_skipped`, `is_shuffle`, and Spotify-specific reasons are `NULL`; it has `Unknown` device. Do not store `"N/A"`; a presentation-only `N/A` label is acceptable.

### Identity cleanup and enrichment

- **Name normalization:** SQL `core.normalize_name` lowercases, trims and collapses whitespace. It does not remove all punctuation. Python mirrors this normalization.
- **Artist aliases:** detect channel spellings such as VEVO/Official/` - Topic` and compare normalized letters. Only clear one-to-one mappings are automated; doubtful label, cover, band-suffix or ambiguous names go to review. Manual merges require evidence (shared MusicBrainz identity or track-title evidence). Current alias staging count: 38. Merge facts/tracks before enrichment.
- **YouTube Music titles:** remove service-only tails such as Official Video, Lyrics, Visualizer, HD, Explicit, localized equivalents, a lone year, and director credits; preserve version tags (`remix`, `slowed + reverb`, `sped up`, `live`, clean versions). For `Artist - Title`, reassign to the known artist when supported; remove featuring text from the title. Re-upload-channel artists are created only when MusicBrainz confirms the exact artist and recording title. Doubtful cases retain the channel artist and are reviewed. Current title-fix staging count: 167. Duplicate tracks are then consolidated using Spotify URI, punctuation/spacing normalization, and unique matching of credit-only suffix differences; distinct recordings/version tags remain separate.
- **MusicBrainz:** exact-phrase search; accept only exact artist-name or alias matches (case-insensitive, typographic quote/dash normalized). Multiple candidates may be resolved against the artist's most-played track via recording search; unresolved candidates are marked ambiguous, and country is withheld if candidates disagree. Country preference: MusicBrainz country, area if country, parent country for area/city, then begin area. `country_source` records `country`, `area`, `area_parent`, `begin_area`, or `override`. Genre is the most-voted tag that is an official MusicBrainz genre. Requests are cached, rate-limited to about one per second, use a User-Agent, and retry transient failures.
- **Live enrichment coverage:** `staging.stg_musicbrainz_artists` has 1,671 rows: 1,345 matched (80.5%), 63 ambiguous (3.8%), 263 not found (15.7%), and no `error`/NULL-status rows. Core has country codes for 1,124 / 1,622 artists (69.3%). Among artists with qualified streams in mart, 723 / 1,060 (68.2%) have a country; those artists account for 17,246 / 18,189 qualified streams (94.82%). These are different denominators; state which coverage measure is used.

### Exclusions and exact impact

No fact or dimension row is deleted solely for an exclusion. Manual overrides take precedence; otherwise country code RU or BY excludes an artist. Manual exclusions also cover Russian-language music by non-Ukrainian artists regardless of country (including unknown-country cases), and non-Russian artists who supported Russia. Ukrainian artists are retained even if they sing in Russian. The rest of world music is unaffected. Reasons and evidence are recorded in the private override CSV and `exclusion_reason`.

Live impact (core compared with mart):

| Rule group | Excluded artists | Excluded play rows | Qualified streams removed |
|---|---:|---:|---:|
| Country code RU/BY (including overrides with those codes) | 115 | 1,215 | 704 |
| Other explicit/manual exclusions | 19 | 54 | 19 |
| **Total** | **134** | **1,269** | **723** |
| Tracks removed from mart | **310** | — | — |

Core has 1,622 artists, 3,647 tracks and 27,082 fact rows; mart has 1,488 artists, 3,337 tracks and 25,813 fact rows. No RU/BY-coded artists are currently kept in core.

## Power BI handoff (full working context)

The sections below preserve the existing Power BI, design, plan, and working-style handoff, with current database facts and the schema audit reconciled above.

### Schema cross-check and corrections

- Cross-checked every physical Power BI source table and column named below against the live `mart` schema. **No table/column name mismatches were found.**
- `month_start`, `hour_label`, `first_played_date`, and `last_played_date` are derived in Power Query or Power BI; they are not columns in PostgreSQL `mart`.
- Updated stale “first findings” and enrichment/backlog counts against the live snapshot below. The old 14-not-found MusicBrainz count is no longer current: there are 263 `not_found` and 63 `ambiguous` staging rows.
- Existing report DAX and the written qualified-play policy disagree for skip/shuffle and listening-hours measures; see the explicit definition conflict above. Do not present an unqualified skip rate as the qualified-only rate.

### Power BI report state (2026-11-30)

**File:** `reports/music_listening_dashboard.pbix` (ignored by Git through `*.pbix`). Theme: `reports/music_listening_theme.json`. Canvas: 1920 × 1080.

#### Settings

- Auto date/time: off. Relationship autodetect and import: off.
- Locale: English (US); dates are formatted explicitly.
- PostgreSQL source is local database `music_analytics`; do not store credentials in this document.

#### Power Query

- Parameters (Text): `ServerName` = `localhost`, `DatabaseName` = `music_analytics`, `SchemaName` = `mart`. Setting `SchemaName` to `core` shows all artists/plays, including exclusions.
- `Src_Postgres` (load disabled):

```m
let
    Source = PostgreSQL.Database(ServerName, DatabaseName, [CreateNavigationProperties = false])
in
    Source
```

- Every table query follows: `Source = Src_Postgres` → `#"Navigate to table" = Source{[Schema = SchemaName, Item = "<table>"]}[Data]` → `#"Keep report columns"` → `#"Set data types"`. Steps carry descriptions. Query groups: `00 Parameters`, `01 Source`, `02 Dimensions`, `03 Facts`. Query folding is verified.
- Columns kept:
  - `fact_streams`: `service_key`, `track_key`, `artist_key`, `device_key`, `date_key`, `hour_key`, `ms_played`, `is_skipped`, `is_shuffle`, `reason_start`, `reason_end`.
  - `dim_date`: all live columns plus `month_start = Date.StartOfMonth([full_date])`.
  - `dim_time`: all live columns plus `hour_label = Text.PadStart(Text.From([hour_key]), 2, "0") & ":00"`.
  - `dim_artist`: `artist_key`, `artist_name`, `country`, `country_code`, `artist_type`, `begin_year`, `genre`.
  - `dim_track`: `track_key`, `track_name`, `album_name`.
  - `dim_service`, `dim_device`: key and name.

#### Model

- Star schema: `fact_streams` → six dimensions, all many-to-one, single direction.
- No `dim_track` → `dim_artist` relationship on purpose: `artist_key` is already in the fact, and a second path would be ambiguous.
- `dim_date` is marked as the date table on `full_date`. The relationship uses integer `date_key`; marking the date table enables time intelligence such as `DATEADD`.
- Sort by column: `month_name` → `month`, `day_name` → `day_of_week`, `hour_label` → `hour_key`.
- Hide keys; set numeric attributes to Don't summarize. Set `dim_artist[country]` data category to Country/Region.
- Calculated columns in `dim_artist` (context transition):

```dax
first_played_date =
VAR FirstDateKey = CALCULATE ( MIN ( fact_streams[date_key] ) )
RETURN LOOKUPVALUE ( dim_date[full_date], dim_date[date_key], FirstDateKey )

last_played_date =
VAR LastDateKey = CALCULATE ( MAX ( fact_streams[date_key] ) )
RETURN LOOKUPVALUE ( dim_date[full_date], dim_date[date_key], LastDateKey )
```

#### Measures (`_Measures`, display folders)

```dax
-- 01 Core
Total Plays = COUNTROWS ( fact_streams )
Streams =
-- Spotify rule: a stream counts from 30 seconds; YouTube Music has no duration, all its plays count
CALCULATE ( [Total Plays], fact_streams[ms_played] >= 30000 || ISBLANK ( fact_streams[ms_played] ) )
Hours Listened (Spotify) = DIVIDE ( SUM ( fact_streams[ms_played] ), 3600000 )
Unique Artists = DISTINCTCOUNT ( fact_streams[artist_key] )
Unique Tracks = DISTINCTCOUNT ( fact_streams[track_key] )
Active Days = DISTINCTCOUNT ( fact_streams[date_key] )
Streams per Active Day = DIVIDE ( [Streams], [Active Days] )

-- 02 Skips
Skipped Plays = CALCULATE ( [Total Plays], fact_streams[is_skipped] = TRUE () )
Plays with Skip Data = CALCULATE ( [Total Plays], NOT ISBLANK ( fact_streams[is_skipped] ) )
Skip Rate % = DIVIDE ( [Skipped Plays], [Plays with Skip Data] )
Shuffle Rate % =
DIVIDE (
    CALCULATE ( [Total Plays], fact_streams[is_shuffle] = TRUE () ),
    CALCULATE ( [Total Plays], NOT ISBLANK ( fact_streams[is_shuffle] ) )
)

-- 03 Artists & Tracks
New Artists =
VAR PeriodStart = MIN ( dim_date[full_date] )
VAR PeriodEnd = MAX ( dim_date[full_date] )
RETURN CALCULATE ( COUNTROWS ( dim_artist ), dim_artist[first_played_date] >= PeriodStart, dim_artist[first_played_date] <= PeriodEnd )
Artist Rank = IF ( HASONEVALUE ( dim_artist[artist_name] ), RANKX ( ALLSELECTED ( dim_artist[artist_name] ), [Streams], , DESC, DENSE ) )
Top 10 Artists Share % =
VAR Top10Streams = SUMX ( TOPN ( 10, ALL ( dim_artist[artist_name] ), [Streams] ), [Streams] )
VAR AllStreams = CALCULATE ( [Streams], ALL ( dim_artist ) )
RETURN DIVIDE ( Top10Streams, AllStreams )
Top Artist =
VAR TopArtist = TOPN ( 1, ALL ( dim_artist[artist_name] ), [Streams] )
RETURN CONCATENATEX ( TopArtist, dim_artist[artist_name], ", " )
Top Track =
VAR TopTrack = TOPN ( 1, ALL ( dim_track[track_name] ), [Streams] )
RETURN CONCATENATEX ( TopTrack, dim_track[track_name], ", " )

-- 04 Comparison
Streams Previous Month = CALCULATE ( [Streams], DATEADD ( dim_date[full_date], -1, MONTH ) )
Streams MoM % = DIVIDE ( [Streams] - [Streams Previous Month], [Streams Previous Month] )
Avg Monthly Streams = AVERAGEX ( VALUES ( dim_date[month_start] ), [Streams] )
Streams vs Avg Month % = DIVIDE ( [Streams], CALCULATE ( [Avg Monthly Streams], ALLSELECTED ( dim_date ) ) ) - 1
Avg Month (Selected Period) = CALCULATE ( [Avg Monthly Streams], ALLSELECTED ( dim_date ) )

-- 05 Formatting & Text
Skip Rate Color =
VAR CurrentRate = [Skip Rate %]
VAR AverageRate = CALCULATE ( [Skip Rate %], ALLSELECTED () )
RETURN IF ( CurrentRate > AverageRate, "#F59E0B", "#1E1E26" )
Peak Month Label =
VAR PeakMonth = TOPN ( 1, VALUES ( dim_date[month_start] ), [Streams] )
RETURN FORMAT ( MAXX ( PeakMonth, dim_date[month_start] ), "mmm yyyy" ) & " · " & FORMAT ( MAXX ( PeakMonth, [Streams] ), "#,0" ) & " streams"
Overview Summary =
VAR PeriodLabel = FORMAT ( MIN ( dim_date[full_date] ), "mmm yyyy" ) & " – " & FORMAT ( MAX ( dim_date[full_date] ), "mmm yyyy" )
RETURN PeriodLabel & ": " & FORMAT ( [Streams], "#,0" ) & " streams from " & FORMAT ( [Unique Artists], "#,0" ) & " artists. Top artist: " & [Top Artist] & ". Skip rate: " & FORMAT ( [Skip Rate %], "0.0%" ) & "."
```

Notes:

- The Overview average line uses `ALLSELECTED`, not `REMOVEFILTERS`, so it respects the report-level period filter.
- `Top Artist`, `Top Track` and `Top 10 Artists Share %` use `ALL` intentionally for whole-period cards. Excluded artists are absent from `mart`, so `ALL` cannot bring them back.
- Smart Narrative is not used; dynamic text is built in DAX.
- Current `Unique Artists`/`Unique Tracks` count all plays, not just qualified streams. **Recommended correction:** apply the same qualification filter as `[Streams]`; live mart has 428 artists with only sub-30-second Spotify plays and no YTM/qualified play.
- Current captured skip/shuffle and hours definitions have the inconsistency documented above. For skip/shuffle, YTM blanks already exclude YTM from their denominators; add `ms_played >= 30000` to numerator and denominator only if the qualified-only rule is selected.

#### Report

- Report-level filter: `dim_date[full_date]` between 2022-10-01 and 2026-10-31, locked (complete months only).
- Pages: Overview (built), Listening Habits and Artists & Tracks (created, empty), Platform Switch (planned).
- Sidebar group, copied to every page:
  - Rectangle at 0,0, 270 × 1080, `#1E1E26`.
  - Title: “Music Listening / Analytics / Spotify · YouTube Music”.
  - Vertical Page navigator with Default / Hover / Selected states (selected `#2E2E3A`).
  - Period label.
  - In Power BI Desktop, buttons work with Ctrl+click.
- Overview contents:
  - Summary text card (`Overview Summary`).
  - Card (new) with five KPIs.
  - “Streams by month” line and stacked column chart: Spotify green, YouTube Music red, dashed `Avg Month (Selected Period)` line.
  - Top 10 artists bar chart (Top N filter).
  - Cards: Peak Month, Top Artist, Top Track.
- Open polish: thousands separator on Streams, Unique Artists, Unique Tracks.

### Design system

| Token | Value | Use |
|---|---|---|
| Background | `#F6F6F8` | Page |
| Graphite | `#1E1E26` | Main text, sidebar, neutral bars |
| Spotify | `#1DB954` | Spotify data only |
| YouTube Music | `#FF0033` | YouTube Music data only |
| Amber | `#F59E0B` | Above average, attention |
| Quiet | `#8A8A99` | Muted icons, large secondary text |
| Secondary text | `#5A5A66` | Labels |
| Gridlines | `#EDEDF2` | Charts |
| Card border | `#E6E6EC`, radius 10 | White visual background, no shadow |
| Selected nav | `#2E2E3A` | Sidebar |

- Font: Segoe UI. Theme text classes, scaled for 1920 × 1080: callout Semibold 38, title 16, header 15, label 13 in `#5A5A66`.
- Icons/logos: `reports/assets/`. Line icons are Lucide, duotone icons are Phosphor, and three logos are original. Filenames follow `area_purpose_shape_style.svg`; see `reports/assets/README.md`. Use one icon style throughout. SVG colors are fixed; `recolor_icons.py` creates recolored files.
- Page mockups exist on a private claude.ai design canvas; layouts are described in the plan below.

### Plan: four pages

Mentor feedback:

- Four pages are enough for a pet project.
- Heatmap belongs inside a page, not on its own page.
- Report needs interactivity (filters, switching views) and visual polish (logo, icons).
- Page-switch bookmarks are a bad idea; a slide-out filter panel via bookmarks is useful.

Shared frame on every page:

- Sidebar with logo and page icons.
- Top bar with page title and Period, Service, Artist and Track slicers, synced through View → Sync slicers.
- Filters and Reset buttons.

1. **Overview** — how listening changed (built). Still to add: KPI icons and top filter bar.
2. **Listening Habits** — when, where and how:
   - KPIs: Skip rate, Shuffle rate, Short plays (<30 s), Peak hour, Busiest weekday.
   - Hour × weekday heatmap: Matrix with background conditional formatting `#F1F1F5` → `#1E1E26`, part-of-day bands, and Streams / Skip rate / Hours field parameter.
   - Spotify engagement funnel: all plays → streams ≥30 s → not skipped → finished track (`reason_end = trackdone`).
   - Skip rate by part of day (amber above average) and streams by device.
   - Hypothesis cards with DAX verdicts: H1 skip more at night; H2 shuffle increases skips; H3 weekends mean longer listening.
3. **Artists & Tracks** — listening catalog and artist origins:
   - KPIs: Unique artists, New artists, Top-10 share, Countries, Returning artists.
   - “Top by streams” bar chart with Artist / Track / Album / Genre / Country field parameter.
   - Map of artist countries (Azure Maps or Filled map on `dim_artist[country]`).
   - Explorer/loyal-listener view: new artists per month and share of streams from returning artists.
   - Love-vs-skip scatter: streams vs skip rate per artist, median lines, four quadrants.
4. **Platform Switch** — Spotify → YouTube Music, switch in July 2026:
   - Before/after era cards: average streams per month, artists per month, new-artist share, top artist.
   - Monthly streams by service with switch marker and era averages.
   - Artist overlap (only Spotify / both / only YTM) and title version types (remix, slowed, sped up, live).
   - “Read before comparing” caveats: YTM has no duration, skips or device; every YTM play counts as a stream.

Interactivity:

- Field parameters for metric and dimension switches.
- Slide-out filter panel:
  - Build as a group in the Selection pane.
  - Bookmarks “Panel open” and “Panel closed” with **Data unchecked**, so selections survive.
  - Contents: Country, Genre, Artist type, Device, Part of day, Weekday/Weekend, Shuffle, Clear all.
- Reset filters: bookmark with Data checked.
- Optional report-page tooltip for artists.

Next measure work:

- Make Unique Artists and Unique Tracks follow the Streams rule (the report handoff previously said 484 artists had only <30-second plays; the live mart comparison is **428**):

```dax
CALCULATE (
    DISTINCTCOUNT ( fact_streams[artist_key] ),
    fact_streams[ms_played] >= 30000 || ISBLANK ( fact_streams[ms_played] )
)
```

- Add Ukrainian Share %, Country Coverage %, Countries; drafts are in `docs/artist_enrichment.md`.
- Settle the qualified-vs-all-play definitions for skip rate, shuffle rate and listening hours before treating these as final business KPIs.

Backlog:

- README with screenshots/findings; decide whether to version the report as `.pbip`.
- Review remaining doubtful YouTube Music titles; refresh review counts before quoting them.
- Inspect the current 263 MusicBrainz `not_found` and 63 `ambiguous` rows; the handoff's older “14 artists” count is stale.
- Change the weak local PostgreSQL password. Never put it in this document or chat.

### Refreshed first findings (live mart; 2026-11-30)

- Peak qualified-stream month is August 2023: 1,181; January 2023 has 1,014.
- Current qualified-stream leaders: BLACKPINK 851, Doja Cat 644, XXXTENTACION 615, Travis Scott 549, (G)I-DLE 534. Top track: Chief Keef — “Love Sosa” (308).
- All-play known-status Spotify skip rate is 44.02%; all-play shuffle rate is 37.81%. Qualified-only alternatives are 24.06% and 40.97%, respectively; metric definitions are not interchangeable.
- Source Spotify has 25,417 staged plays, including 8,170 under 30 s and 442 at 0 ms. Mart filtering leaves 24,210 Spotify plays, including 7,624 under 30 s and 407 at 0 ms.
- Platform date coverage is not cleanly “Spotify before / YTM after”: Spotify runs 2022-05-30–2026-11-14; YTM rows range 2022-01-01–2026-10-30. July 2026 remains the dominant YTM adoption point, but historical YTM rows need validation.

## Known limitations and open questions

- YTM has no duration, skip, shuffle, album or device attributes; a YTM row is a started play, not a confirmed completed play.
- Spotify history starts 2022-05-30, so Ukrainization is a 2022-onward trend with no pre-invasion baseline.
- YTM timestamp/period evidence includes historical rows before the reported July 2026 switch; validate their provenance and whether the “switch” means first use or primary use.
- MusicBrainz country and genre are community-maintained, incomplete and sometimes debatable. `begin_area` may be a birthplace/formation location rather than an artist's country. Genre is not always available.
- Non-Topic YouTube Music channels can be labels, re-upload channels or covers. Title parsing only reassigns a real artist when supported; unresolved cases remain review items.
- Current written metric policy and captured DAX conflict for skip/shuffle/minutes. Decide whether all Spotify event rows or only >=30-second rows define each KPI; do not compare metrics without their denominators.
- Dataset supports comparisons across service eras, but duration/skip/device differences make direct service-quality comparisons inherently limited.
- The `.pbix` is locally ignored, not versioned. Decide whether a Power BI Project (`.pbip`) is appropriate for source control.

## Working style for the owner

- Explain in Ukrainian; keep code, DAX, SQL, M and object names in English.
- Mentor mode: one block at a time, only the current step; move on once it is done. Explain why, and add a short learning note after each measure.
- The owner types code: provide code without comments unless a rule or exception needs one.
- Validate numbers by comparing DAX with SQL on `mart`, and keep names honest, for example “Hours Listened (Spotify)”.
- Never ask for or handle passwords. The owner runs Git.
- Goal: a clean, documented portfolio project for a Middle Data Analyst role, with decisions that can be defended in an interview.
