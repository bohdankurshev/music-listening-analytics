# Music Listening Analytics

End-to-end analysis of my own music listening history across Spotify and YouTube Music: from raw data exports to a PostgreSQL star schema and a Power BI dashboard.

> Status: in progress

## Questions
1. Which tracks do I skip, and why?
2. Do I discover new artists or return to familiar ones? (artist cohorts and retention)
3. How has the share of Ukrainian artists in my listening changed since 2022?
4. Did my listening change after switching from Spotify to YouTube Music?

## Architecture
Raw JSON exports -> Python (extract, validate) -> PostgreSQL (`staging` -> `core` star schema -> views) -> Power BI

## Excluded artists
Left out of the report:
1. Artists from Russia and Belarus.
2. Russian-language music of non-Ukrainian artists from any country, whatever their position on the war (Max Korzh, Скриптонит, kizaru). Artists with an unknown country and Russian-language titles are left out too.
3. Non-Russian artists who took Russia's side in the war (Ani Lorak).

Ukrainian artists stay, even if they sang in Russian (Время и Стекло, Потап и Настя, DOROFEEVA). The rest of world music (K-pop, US rap, etc.) is not affected. No rows are deleted: `core` keeps everything, the `mart` views that Power BI reads hide the excluded artists. Every decision that does not come from the MusicBrainz country is in `data/reference/artist_overrides.csv` with its reason and source; details in [docs/artist_enrichment.md](docs/artist_enrichment.md).

## Stack
Python (Pandas, SQLAlchemy), PostgreSQL, Power BI, Git

## Data and privacy
Raw exports contain personal data and are not published. The repository contains code, SQL, synthetic sample data and aggregated results only.
