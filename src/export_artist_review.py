"""Step 4: excluded artists for review -> data/review/ru_artists_for_review.csv

Runs sql/analysis/004_excluded_artists_review.sql against PostgreSQL
(credentials from .env) and writes the excluded artists (RU/BY, Russian-language
non-Ukrainian, sided with Russia), plus RU/BY artists kept by an override,
sorted by streams. To change a decision, edit data/reference/artist_overrides.csv
and re-run sql/dml/006 and 007.

Run from the project root:  python src/export_artist_review.py
"""
import os

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import URL, create_engine, text

from artist_catalog import REVIEW_DIR
from common import ROOT, check, print_table, stop_if_failed

QUERY_PATH = ROOT / "sql" / "analysis" / "004_excluded_artists_review.sql"
OUTPUT_PATH = REVIEW_DIR / "ru_artists_for_review.csv"
TOTALS_SQL = """
SELECT COUNT(*) FILTER (WHERE f.ms_played >= 30000 OR f.ms_played IS NULL)                  AS streams,
       COUNT(*) FILTER (WHERE a.is_excluded AND (f.ms_played >= 30000 OR f.ms_played IS NULL)) AS excluded_streams,
       COUNT(DISTINCT a.artist_key) FILTER (WHERE a.is_excluded)                          AS excluded_artists
FROM core.fact_streams AS f
JOIN core.dim_artist AS a ON a.artist_key = f.artist_key
"""


def get_engine():
    """SQLAlchemy engine from the PG* settings in .env (the password is never printed)."""
    load_dotenv(ROOT / ".env")
    url = URL.create("postgresql+psycopg", username=os.getenv("PGUSER"), password=os.getenv("PGPASSWORD"),
                     host=os.getenv("PGHOST"), port=int(os.getenv("PGPORT", "5432")),
                     database=os.getenv("PGDATABASE"))
    return create_engine(url)


def main() -> None:
    title = f"Validation: {OUTPUT_PATH.name}"
    with get_engine().connect() as conn:
        review = pd.read_sql(text(QUERY_PATH.read_text(encoding="utf-8")), conn)
        totals = pd.read_sql(text(TOTALS_SQL), conn).iloc[0]
    excluded = review[review["decision"] == "excluded"]
    rows = [
        check("Rows written", f"{len(review):,}"),
        check("  excluded", f"{len(excluded):,}"),
        check("  kept by an override although MusicBrainz says RU/BY", f"{len(review) - len(excluded):,}"),
        check("Excluded artists in dim_artist = excluded rows", f"{int(totals['excluded_artists']):,}",
              int(totals["excluded_artists"]) == len(excluded)),
        check("Streams of excluded artists", f"{int(excluded['streams'].sum()):,} of {int(totals['streams']):,} "
                                             f"({excluded['streams'].sum() / totals['streams']:.1%})"),
        check("Duplicate artist names", f"{int(review['artist_name'].duplicated().sum()):,}",
              not review["artist_name"].duplicated().any()),
    ]
    stop_if_failed(title, rows)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    review.to_csv(OUTPUT_PATH, index=False, encoding="utf-8", lineterminator="\n")
    print_table(title, rows)
    print(f"\nWritten: {OUTPUT_PATH.relative_to(OUTPUT_PATH.parents[2])}")


if __name__ == "__main__":
    main()
