"""Shared artist helpers for the alias and MusicBrainz scripts.

Builds one row per artist from the staging CSVs with the same name rule as
core.normalize_name() in SQL, so Python and PostgreSQL agree on which
spellings are one artist. Play counts follow docs/data_model.md:
streams = Spotify ms_played >= 30 s + all YouTube Music rows.
"""
from pathlib import Path

import pandas as pd

from common import PROCESSED_DIR, ROOT

REFERENCE_DIR = ROOT / "data" / "reference"
REVIEW_DIR = ROOT / "data" / "review"
ALIASES_PATH = REFERENCE_DIR / "artist_aliases.csv"
ALIAS_COLUMNS = ["alias_name", "canonical_name", "rule"]
TITLE_FIXES_PATH = PROCESSED_DIR / "stg_ytm_title_fixes.csv"
TITLE_FIX_COLUMNS = ["artist_name", "track_name", "new_artist_name", "new_track_name", "rule"]
QUALIFIED_MS = 30_000


def normalize_name(names: pd.Series) -> pd.Series:
    """Python twin of core.normalize_name(): lowercase, trim, single spaces."""
    return names.str.strip().str.lower().str.replace(r"\s+", " ", regex=True)


def read_plays() -> pd.DataFrame:
    """One row per play from both staging CSVs: artist, track, service, flags."""
    spotify = pd.read_csv(PROCESSED_DIR / "stg_spotify_streams.csv", dtype=str, keep_default_na=False,
                          usecols=["artist_name", "track_name", "ms_played"])
    ytm = pd.read_csv(PROCESSED_DIR / "stg_ytm_history.csv", dtype=str, keep_default_na=False,
                      usecols=["artist_name", "track_name", "is_topic_channel"])
    ms = spotify["ms_played"].astype(int)
    spotify = spotify.assign(service="Spotify", is_stream=ms >= QUALIFIED_MS, is_topic=False)
    ytm = ytm.assign(service="YouTube Music", is_stream=True, is_topic=ytm["is_topic_channel"] == "true")
    cols = ["artist_name", "track_name", "service", "is_stream", "is_topic"]
    plays = pd.concat([spotify[cols], ytm[cols]], ignore_index=True)
    plays["artist_name"] = plays["artist_name"].str.strip()
    plays["artist_norm"] = normalize_name(plays["artist_name"])
    return plays


def read_aliases(path: Path = ALIASES_PATH) -> pd.DataFrame:
    """The curated alias file; an empty frame if it does not exist yet."""
    if not path.exists():
        return pd.DataFrame(columns=ALIAS_COLUMNS, dtype="str")
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def apply_aliases(plays: pd.DataFrame, aliases: pd.DataFrame) -> pd.DataFrame:
    """Replace alias spellings with the canonical artist name, as the SQL merge does."""
    mapping = dict(zip(normalize_name(aliases["alias_name"]), aliases["canonical_name"].str.strip()))
    plays = plays.copy()
    canonical = plays["artist_norm"].map(mapping)  # NaN where the name is not an alias
    plays["artist_name"] = canonical.fillna(plays["artist_name"])
    plays["artist_norm"] = normalize_name(plays["artist_name"])
    return plays


def read_title_fixes(path: Path = TITLE_FIXES_PATH) -> pd.DataFrame:
    """YouTube Music title fixes from src/clean_ytm_titles.py; an empty frame if not built yet."""
    if not path.exists():
        return pd.DataFrame(columns=TITLE_FIX_COLUMNS, dtype="str")
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def apply_title_fixes(plays: pd.DataFrame, fixes: pd.DataFrame) -> pd.DataFrame:
    """Give YouTube Music plays the artist and title found in the video title, as the SQL step does.

    Run before apply_aliases(): the fixes are keyed by the staging spelling (channel name, video title).
    """
    key = ["artist_name", "track_name"]
    fix = fixes.drop_duplicates(key).set_index(key)
    # a MultiIndex of (artist, title) per play, so isin() and reindex() match both columns at once
    pairs = pd.MultiIndex.from_frame(plays[key])
    hit = pairs.isin(fix.index) & (plays["service"] == "YouTube Music").to_numpy()
    new = fix.reindex(pairs[hit])
    plays = plays.copy()
    plays.loc[hit, "artist_name"] = new["new_artist_name"].to_numpy()
    plays.loc[hit, "track_name"] = new["new_track_name"].to_numpy()
    plays["artist_norm"] = normalize_name(plays["artist_name"])
    return plays


def artist_catalog(plays: pd.DataFrame) -> pd.DataFrame:
    """One row per normalized artist: display name (most frequent spelling) and play counts."""
    spelling = (plays.groupby(["artist_norm", "artist_name"]).size().rename("n").reset_index()
                .sort_values(["artist_norm", "n"], ascending=[True, False])
                .drop_duplicates("artist_norm"))
    counts = plays.groupby("artist_norm").agg(
        plays=("artist_name", "size"),
        streams=("is_stream", "sum"),
        spotify_plays=("service", lambda s: int((s == "Spotify").sum())),
        ytm_plays=("service", lambda s: int((s == "YouTube Music").sum())),
        ytm_topic_plays=("is_topic", "sum"),
    )
    top_track = (plays.groupby(["artist_norm", "track_name"]).size().rename("n").reset_index()
                 .sort_values(["artist_norm", "n"], ascending=[True, False])
                 .drop_duplicates("artist_norm").set_index("artist_norm")["track_name"]
                 .rename("top_track"))
    catalog = spelling.set_index("artist_norm")[["artist_name"]].join(counts).join(top_track)
    return catalog.reset_index().sort_values("streams", ascending=False, kind="stable")
