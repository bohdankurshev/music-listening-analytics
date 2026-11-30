# Artist cleaning, enrichment and exclusion

How artists and YouTube Music titles are cleaned (aliases, video titles, duplicate tracks), enriched from MusicBrainz (country, type, begin year, genre), and how Russian, Belarusian, Russian-language non-Ukrainian and pro-Russian artists are left out of the report without deleting any rows.

## Run order

Full rebuild, from the project root:

| # | Step | Command / file |
|---|---|---|
| 1 | Staging CSVs | `python src/extract_spotify.py`, `python src/extract_ytm.py` |
| 2 | Staging tables | `sql/dml/001_load_staging.sql` |
| 3 | Structure (once) | `sql/ddl/006_create_artist_reference_tables.sql`, `007_add_dim_artist_enrichment.sql`, `008_create_mart_views.sql`, `009_create_ytm_title_fixes.sql` |
| 4 | Core | `TRUNCATE core.fact_streams, core.dim_track, core.dim_artist RESTART IDENTITY CASCADE;` then `sql/dml/002_load_core.sql` |
| 5 | Alias candidates (when new data arrives) | `python src/find_artist_aliases.py` |
| 6 | Aliases into staging | `sql/dml/003_load_artist_aliases.sql` |
| 7 | Merge aliases in core | `sql/dml/004_merge_artist_aliases.sql` |
| 8 | YouTube Music title fixes (MusicBrainz checks are cached) | `python src/clean_ytm_titles.py` |
| 9 | Title fixes into staging | `sql/dml/008_load_ytm_title_fixes.sql` |
| 10 | Apply title fixes in core | `sql/dml/009_apply_ytm_title_fixes.sql` |
| 11 | Merge duplicate tracks in core | `sql/dml/005_merge_duplicate_tracks.sql` |
| 12 | MusicBrainz (cached, only new names are requested) | `python src/enrich_musicbrainz.py` |
| 13 | MusicBrainz + overrides into staging | `sql/dml/006_load_musicbrainz_artists.sql` |
| 14 | Enrich dim_artist, flag exclusions | `sql/dml/007_enrich_dim_artist.sql` |
| 15 | Checks | `sql/analysis/003_check_artist_enrichment.sql` |
| 16 | RU artists for review | `python src/export_artist_review.py` (runs `sql/analysis/004_excluded_artists_review.sql`) |

Cleaning (steps 6-11) comes before enrichment (steps 12-14), so MusicBrainz is asked about the real artist names. File numbers follow the order the steps were added, not the run order: `008` and `009` run between `004` and `005`.

`002_load_core.sql` uses `ON CONFLICT DO NOTHING`, so a reload over existing rows keeps old values; truncate core first (step 4).

## 1. Aliases: channel names -> real artist

YouTube Music logs the channel, not the artist: `50CentVEVO`, `ArianaGrandeVevo`. `src/find_artist_aliases.py` strips channel suffixes and compares the rest with other artist names letter by letter (case, spaces and punctuation ignored).

- **Obvious** (VEVO / Official / ` - Topic` + exactly one artist with the same letters) -> `data/reference/artist_aliases.csv`.
- **Doubtful** (Music / TV / Records / band suffixes, label and cover channels, names that differ only in punctuation) -> `data/review/artist_alias_candidates.csv`, never merged automatically.
- Rows in the alias file are kept on a re-run, so manual rows (`rule` starts with `manual:`) survive.

`data/reference/artist_aliases.csv`: `alias_name, canonical_name, rule`.

`004_merge_artist_aliases.sql` moves facts and tracks of the alias to the canonical artist (a track with the same name is merged into the existing one), then deletes the empty alias rows. If only the channel spelling exists in the data, the alias row is renamed instead.

A second rule finds renamed artists: two artist names on the same Spotify track URI (`(G)I-DLE` and `i-dle`).

Manual rows (`rule` starts with `manual:`) are added only with evidence: two of our names with one MusicBrainz id (`Pharrell` → `Pharrell Williams`, `Ye` and `DONDA` → `Kanye West`, `Black Eyed Peas` → `The Black Eyed Peas`; the most played spelling is kept), or names confirmed by the track titles. Pairs from `artist_alias_candidates.csv` without such evidence stay apart: `ZMAJOR` and `Z-Major` are two MusicBrainz artists with different tracks.

## 1b. YouTube Music titles

Topic channels (`<Artist> - Topic`) log clean track names. Other channels log the video title, and re-upload channels log someone else's song: `Blu Cantrell - Breathe (slowed + Reverbed)` on `Rinzler's Reverbed`. `src/clean_ytm_titles.py` writes `data/processed/stg_ytm_title_fixes.csv` (staging key → new artist and title) and `data/review/ytm_title_review.csv`:

- **Service tails go**: `(Official Video)`, `[Official Music Video]`, `(Lyrics)`, `(Visualizer)`, `(HD)`, `(Explicit)`, `(Официальное видео)`, `(Премьера клипа, 2019)`, a lone `(1986)`, `(Dir. ...)`. **Version tags stay** (`remix`, `slowed + reverb`, `sped up`, `live`, `Clean Version`): that is another recording, so it stays another track.
- **`Artist - Title`**: if the left part is a known artist (Spotify or a Topic channel, after the aliases) or the channel itself, the play moves to that artist and the title is the right part without `ft. ...`. With several artists (`A & B - Title`) the first one is taken, as on Spotify.
- **Re-upload channels**: an artist who is not in the data yet (also `Artist「Title」` and `"Title" by Artist`) is created only if MusicBrainz knows an artist with exactly that name who has a recording with that title.
- **Doubtful cases go to `data/review/`**: covers and the channel's own versions, the `Title - Artist` order, artists MusicBrainz does not confirm, titles that name a known artist. They keep the channel as the artist; only the tails go.

`009_apply_ytm_title_fixes.sql` finds the plays by their natural key (`played_at_utc`, `video_id`), creates missing artists and tracks, moves the plays and deletes tracks and channel "artists" left without plays. `005` then merges the cleaned titles with the Spotify spelling of the same song.

## 1c. Duplicate tracks

`005_merge_duplicate_tracks.sql` merges tracks of the same artist that are one song: the same Spotify URI under several names (`The Hanging Tree` / `... Soundtraclk`), or names that differ only in spaces and punctuation (`California Love - Original Version` on Spotify = `California Love (Original Version)` on YouTube Music, `Stayin' Alive` = `Stayin Alive`). The kept row is the one with a known album, then the most played (for a shared URI: the latest name). Repeated and no-break spaces in display names become one space.

A track without Spotify plays is also merged into the Spotify track of the same artist whose name differs only in a credit, `(feat. ...)`, `(with ...)`, `(from ...)`, `(prod. ...)`, when exactly one Spotify track matches: `Chill Bill` = `Chill Bill (feat. J. Davi$ & Spooks)`. The service stays in `fact_streams`, so one song is one `dim_track` row with plays from both services.

## 2. MusicBrainz

`src/enrich_musicbrainz.py` -> `data/processed/stg_musicbrainz_artists.csv`.

- Search `https://musicbrainz.org/ws/2/artist/?query="<name>"&fmt=json`, the name as an exact phrase with Lucene special characters escaped (`(G)I-DLE`, `AC/DC`).
- A candidate is kept only if its name or one of its aliases equals ours (case-insensitive, typographic quotes and dashes count as plain ones). Everything else is `not_found`.
- Several exact candidates (`Nirvana`) are settled by a recording search for the artist's most played track; if that fails the artist is `ambiguous`, and the country is left empty when the candidates disagree.
- Country: `country` -> `area` if it is a country -> the country the area is part of (city -> country) -> begin area. `country_source` records which one.
- Genre: the tag with the most votes that is an official MusicBrainz genre (`/ws/2/genre/all`).
- At most 1 request per second, User-Agent from `MUSICBRAINZ_USER_AGENT`, exponential pause and retry on 503.
- Cache: `data/cache/musicbrainz/` (git-ignored), one JSON per request, keyed by the normalized artist name (same rule as `core.normalize_name`), not by `artist_key`. A re-run sends no requests for names already cached.

Review files (git-ignored): `data/review/musicbrainz_same_mbid.csv` (two of our artists with one MusicBrainz id: merge candidates), `musicbrainz_ambiguous.csv`, `musicbrainz_not_found.csv`.

## 3. Overrides and exclusion

**Rule. Excluded: (1) artists from Russia and Belarus; (2) Russian-language music of non-Ukrainian artists from any country, whatever their position on the war (Max Korzh, Скриптонит, kizaru), including artists with an unknown country and Russian-language titles; (3) non-Russian artists who took Russia's side in the war (Ani Lorak). Ukrainian artists stay, even if they sang in Russian (Время и Стекло, Потап и Настя, DOROFEEVA). The rest of world music is not affected.**

`data/reference/artist_overrides.csv`: `artist_name, country_code, country, is_excluded, note`. Overrides win over MusicBrainz; an empty field keeps the MusicBrainz value.

- Rule 1: `country_code` RU or BY (MusicBrainz or the override file) sets `is_excluded = true` in `007_enrich_dim_artist.sql`, unless the override sets `is_excluded` explicitly.
- Rule 2: `is_excluded = true` in the override file. The language comes from the track titles (Cyrillic with ы, э, ъ, ё and Russian words, not Ukrainian і, ї, є, ґ), MusicBrainz tags (`russian rap`) and sources: kizaru (Spain), Скриптонит and Ицык Цыпер (Kazakhstan), and artists without a country whose titles are Russian (`unknown country; Russian-language title (...)` in `note`).
- Rule 3: `is_excluded = true` in the override file whatever the country (Ani Lorak, ANIKV, Baby Melo, Бьянка).
- Every manual decision has its reason and a source in `note`. Нервы are excluded on the owner's explicit decision (the note records that the band was formed in Ukraine).
- Ukrainian artists who sang in Russian (Потап и Настя, Время и Стекло) are pinned in the override file with `is_excluded = false`; so is Анатолій Матвійчук, whom MusicBrainz places in Russia. Wrong MusicBrainz namesakes are corrected there too (Ruslana: Spain -> Ukraine).
- `data/review/ru_artists_for_review.csv` (git-ignored) lists the excluded artists by streams, plus RU artists kept by an override, with the MusicBrainz area and birth place for a quick check.

No rows are deleted. `core` keeps everything; the `mart` schema has views with the same names and columns as `core` (`fact_streams`, `dim_artist`, `dim_track`, `dim_date`, `dim_time`, `dim_device`, `dim_service`) without the excluded artists, their tracks and their plays.

## 4. Power BI

The report reads `Source{[Schema = SchemaName, Item = "..."]}`. Set the parameter `SchemaName` to `mart` (or back to `core` to see everything). The mart views have the same columns and types as the core tables, so every existing query, relationship and measure keeps working.

To show countries, the `dim_artist` query needs the new columns in its `Keep report columns` step:

```powerquery
let
    Source = Src_Postgres,
    #"Navigate to table" = Source{[Schema = SchemaName, Item = "dim_artist"]}[Data],
    // Normalized name is a matching key for SQL only; country, type, begin year and genre come from MusicBrainz
    #"Keep report columns" = Table.SelectColumns(#"Navigate to table", {
        "artist_key", "artist_name", "country", "country_code", "artist_type", "begin_year", "genre"}),
    #"Set data types" = Table.TransformColumnTypes(#"Keep report columns", {
        {"artist_key", Int64.Type}, {"artist_name", type text}, {"country", type text},
        {"country_code", type text}, {"artist_type", type text}, {"begin_year", Int64.Type},
        {"genre", type text}})
in
    #"Set data types"
```

Set the data category of `dim_artist[country]` to Country/Region for map visuals. Measures for the Ukrainization question:

```dax
Ukrainian Streams = CALCULATE ( [Streams], dim_artist[country_code] = "UA" )
Ukrainian Share % = DIVIDE ( [Ukrainian Streams], [Streams] )
Streams with Country = CALCULATE ( [Streams], NOT ISBLANK ( dim_artist[country_code] ) )
Country Coverage % = DIVIDE ( [Streams with Country], [Streams] )
Ukrainian Share % (Known Country) = DIVIDE ( [Ukrainian Streams], [Streams with Country] )
Countries = CALCULATE ( DISTINCTCOUNTNOBLANK ( dim_artist[country_code] ), fact_streams )
```

`Countries` uses `fact_streams` as a filter so that only artists played in the current period are counted (the relationship filters from dim_artist to fact_streams, not back).

## Known limitations

- MusicBrainz is community data: country and genre can be missing or debatable.
- YouTube Music non-Topic channels can be labels, re-upload or cover channels. Their real artist is taken from the video title when it is a known artist or MusicBrainz confirms it; the rest keep the channel as the artist (`data/review/ytm_title_review.csv`).
- `country_source = begin_area` means the birth or formation place, which is not always the artist's country.
