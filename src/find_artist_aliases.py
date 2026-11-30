"""Step 2: artist aliases -> data/reference/artist_aliases.csv, data/review/artist_alias_candidates.csv

YouTube Music logs the channel, not the artist. Official channels are often
"<ArtistWithoutSpaces>VEVO" ("50CentVEVO" = "50 Cent"). This script strips
channel suffixes and compares the rest with the other artist names letter by
letter (case, spaces and punctuation ignored):
- obvious: a strong suffix (VEVO, Official, - Topic) and exactly one artist
  with the same letters -> added to the alias file;
- doubtful: weak suffixes (Music, TV, Channel, Records, band, tube), no pair
  or several pairs, and names that differ only in punctuation -> written to
  data/review/ for a manual check, never merged automatically.
Also obvious: two artist names on the same Spotify track URI (the artist was
renamed, "(G)I-DLE" -> "i-dle"); the name with more streams is kept.
Rows already in the alias file are kept, so manual edits survive a re-run.
The merge itself runs in PostgreSQL: sql/dml/004_merge_artist_aliases.sql.

Run from the project root:  python src/find_artist_aliases.py
"""
import pandas as pd

from artist_catalog import (ALIAS_COLUMNS, ALIASES_PATH, REVIEW_DIR, apply_aliases, artist_catalog,
                            normalize_name, read_aliases, read_plays)
from common import PROCESSED_DIR, check, print_table, stop_if_failed

REVIEW_PATH = REVIEW_DIR / "artist_alias_candidates.csv"
REVIEW_COLUMNS = ["alias_name", "suggested_canonical", "reason", "alias_streams",
                  "suggested_streams", "alias_source"]
STRONG_SUFFIX = r"(?i)(?:\s*-\s*topic|\s*vevo|\s*official(?:\s+(?:artist|music|youtube))?(?:\s*channel)?)$"
WEAK_SUFFIX = r"(?i)(?:\s*(?:music|tv|channel|records|band|tube))$"
WEAK_PREFIX = r"(?i)^official\s*"
RULE_STRONG = "channel suffix (VEVO / Official / - Topic), same letters as the artist"
RULE_SPOTIFY_URI = "same Spotify track URI under both names (artist renamed)"


def squash(names: pd.Series) -> pd.Series:
    """Letters and digits only, case-folded: '50 Cent' and '50CentVEVO' minus VEVO -> '50cent'."""
    return names.str.casefold().str.replace(r"[\W_]+", "", regex=True)


def split_camel(names: pd.Series) -> pd.Series:
    """'BluCantrell' -> 'Blu Cantrell': only a readable suggestion for the review file."""
    return names.str.replace(r"(?<=[a-zа-яґєіїé0-9])(?=[A-ZА-ЯҐЄІЇ])", " ", regex=True)


def add_stems(catalog: pd.DataFrame) -> pd.DataFrame:
    """Strip a strong suffix first, then a weak suffix or 'Official' prefix; keep both stages."""
    df = catalog.copy()
    df["strong_stem"] = df["artist_name"].str.replace(STRONG_SUFFIX, "", regex=True).str.strip()
    df["weak_stem"] = (df["strong_stem"].str.replace(WEAK_SUFFIX, "", regex=True)
                       .str.replace(WEAK_PREFIX, "", regex=True).str.strip())
    df["has_strong"] = df["strong_stem"] != df["artist_name"]
    df["has_weak"] = df["weak_stem"] != df["strong_stem"]
    df["source"] = "Spotify"
    df.loc[df["spotify_plays"] == 0, "source"] = "YouTube Music (Topic)"
    df.loc[(df["spotify_plays"] == 0) & (df["ytm_topic_plays"] < df["ytm_plays"]), "source"] = "YouTube Music (channel)"
    return df


def pair_counts(df: pd.DataFrame, stage: str) -> pd.DataFrame:
    """For each name, the other artists whose letters equal the stem at this stage."""
    names = df.loc[~df["has_strong"], ["artist_norm", "artist_name", "streams"]].rename(
        columns={"artist_norm": "pair_norm", "artist_name": "pair_name", "streams": "pair_streams"})
    names["key"] = squash(names["pair_name"])
    cand = df[["artist_norm", stage]].assign(key=squash(df[stage]))
    pairs = cand.merge(names, on="key")  # inner join: only stems that match a real name
    pairs = pairs[pairs["pair_norm"] != pairs["artist_norm"]]
    # one row per name: how many artists match, and the best one (most streams)
    best = pairs.sort_values("pair_streams", ascending=False).drop_duplicates("artist_norm")
    n = pairs.groupby("artist_norm")["pair_norm"].nunique().rename(f"n_{stage}")
    return best.set_index("artist_norm")[["pair_name", "pair_streams"]].add_suffix(f"_{stage}").join(n, how="outer")


def classify(df: pd.DataFrame) -> pd.DataFrame:
    """Label every channel-style name as obvious (alias) or doubtful (review)."""
    df = df.set_index("artist_norm").join(pair_counts(df.reset_index(drop=True), "strong_stem"))
    df = df.join(pair_counts(df.reset_index(), "weak_stem"))
    df[["n_strong_stem", "n_weak_stem"]] = df[["n_strong_stem", "n_weak_stem"]].fillna(0).astype(int)

    obvious_strong = df["has_strong"] & (df["n_strong_stem"] == 1)
    obvious_weak = df["has_strong"] & (df["n_strong_stem"] == 0) & (df["n_weak_stem"] == 1)
    df["decision"] = ""
    df.loc[obvious_strong | obvious_weak, "decision"] = "alias"
    df["canonical"] = df["pair_name_strong_stem"].where(obvious_strong, df["pair_name_weak_stem"])
    df["canonical_streams"] = df["pair_streams_strong_stem"].where(obvious_strong, df["pair_streams_weak_stem"])

    several = df["has_strong"] & ((df["n_strong_stem"] > 1) | ((df["n_strong_stem"] == 0) & (df["n_weak_stem"] > 1)))
    no_pair = df["has_strong"] & (df["n_strong_stem"] == 0) & (df["n_weak_stem"] == 0)
    weak_pair = ~df["has_strong"] & df["has_weak"] & (df["n_weak_stem"] > 0) & (df["source"] != "Spotify")
    weak_channel = (~df["has_strong"] & df["has_weak"] & (df["n_weak_stem"] == 0)
                    & (df["source"] == "YouTube Music (channel)"))
    df.loc[several, ["decision", "reason"]] = ["review", "channel suffix, several artists with the same letters"]
    df.loc[no_pair, ["decision", "reason"]] = ["review", "channel suffix, no other spelling in the data"]
    df.loc[weak_pair, ["decision", "reason"]] = ["review", "weak suffix (Music/TV/Records/band...), same letters as an artist"]
    df.loc[weak_channel, ["decision", "reason"]] = ["review", "channel-style name, no matching artist (label or cover channel?)"]
    df.loc[no_pair | weak_channel, "canonical"] = split_camel(df.loc[no_pair | weak_channel, "weak_stem"])
    return df.reset_index()


def punctuation_twins(df: pd.DataFrame) -> pd.DataFrame:
    """Names without any suffix that differ only in case, spaces or punctuation (ZMAJOR / Z-Major)."""
    plain = df[~df["has_strong"] & ~df["has_weak"]].assign(key=lambda d: squash(d["artist_name"]))
    twins = plain[plain.duplicated("key", keep=False)].sort_values(["key", "streams"], ascending=[True, False])
    top = twins.drop_duplicates("key")[["key", "artist_name", "streams"]].rename(
        columns={"artist_name": "suggested_canonical", "streams": "suggested_streams"})
    rest = twins.merge(top, on="key")
    rest = rest[rest["artist_name"] != rest["suggested_canonical"]]
    return pd.DataFrame({
        "alias_name": rest["artist_name"], "suggested_canonical": rest["suggested_canonical"],
        "reason": "same letters, different case/spaces/punctuation",
        "alias_streams": rest["streams"], "suggested_streams": rest["suggested_streams"],
        "alias_source": rest["source"],
    })


def renamed_on_spotify(catalog: pd.DataFrame) -> pd.DataFrame:
    """Artist names that share a Spotify track URI: one track, old and new artist name."""
    spotify = pd.read_csv(PROCESSED_DIR / "stg_spotify_streams.csv", dtype=str, keep_default_na=False,
                          usecols=["spotify_track_uri", "artist_name"])
    spotify["artist_norm"] = normalize_name(spotify["artist_name"])
    pairs = spotify.drop_duplicates(["spotify_track_uri", "artist_norm"])
    shared = pairs[pairs.duplicated("spotify_track_uri", keep=False)].copy()
    shared["streams"] = shared["artist_norm"].map(catalog.set_index("artist_norm")["streams"])
    # per URI the name with more streams (over all tracks of the artist) is the one to keep
    keep = (shared.sort_values("streams", ascending=False).drop_duplicates("spotify_track_uri")
            [["spotify_track_uri", "artist_norm"]].rename(columns={"artist_norm": "canonical_norm"}))
    found = shared.merge(keep, on="spotify_track_uri")
    found = found[found["artist_norm"] != found["canonical_norm"]].drop_duplicates(["artist_norm", "canonical_norm"])
    names = catalog.set_index("artist_norm")["artist_name"]
    return pd.DataFrame({"alias_name": found["artist_norm"].map(names),
                         "canonical_name": found["canonical_norm"].map(names), "rule": RULE_SPOTIFY_URI})


def merge_alias_file(existing: pd.DataFrame, found: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Keep every existing (possibly hand-edited) row; add new obvious pairs only."""
    known = set(normalize_name(existing["alias_name"]))
    new = found[~normalize_name(found["alias_name"]).isin(known)]
    merged = pd.concat([existing[ALIAS_COLUMNS], new[ALIAS_COLUMNS]], ignore_index=True)
    return merged.sort_values(["canonical_name", "alias_name"], key=lambda s: s.str.casefold()), len(new)


def build_checks(catalog, df, aliases, n_new, review, plays) -> list[tuple]:
    """Validation table for the alias step."""
    alias_norm = normalize_name(aliases["alias_name"])
    canon_norm = normalize_name(aliases["canonical_name"])
    n_chain = int(canon_norm.isin(set(alias_norm)).sum())   # alias -> alias would need two merges
    n_self = int((alias_norm == canon_norm).sum())
    n_dup = int(alias_norm.duplicated().sum())
    in_data = set(catalog["artist_norm"])
    resolved = artist_catalog(apply_aliases(plays, aliases))
    moved = int(catalog.loc[catalog["artist_norm"].isin(set(alias_norm)), "streams"].sum())
    return [
        check("Artists in staging CSVs (normalized)", f"{len(catalog):,}"),
        check("Names with a strong suffix (VEVO / Official / Topic)", f"{int(df['has_strong'].sum()):,}"),
        check("Names with a weak suffix only", f"{int((~df['has_strong'] & df['has_weak']).sum()):,}"),
        check("Obvious aliases found this run (channel suffix)", f"{int((df['decision'] == 'alias').sum()):,}"),
        check("Obvious aliases found this run (same Spotify URI)", f"{len(renamed_on_spotify(catalog)):,}"),
        check("  new rows added to the alias file", f"{n_new:,}"),
        check("Alias rows in file (total)", f"{len(aliases):,}"),
        check("  alias present in the data", f"{int(alias_norm.isin(in_data).sum()):,}"),
        check("  canonical artist present in the data", f"{int(canon_norm.isin(in_data).sum()):,}"),
        check("Alias pointing to another alias", f"{n_chain:,}", n_chain == 0),
        check("Alias equal to its canonical name", f"{n_self:,}", n_self == 0),
        check("Duplicate alias_name", f"{n_dup:,}", n_dup == 0),
        check("Doubtful candidates -> data/review/", f"{len(review):,}"),
        check("Artists after aliases (expected dim_artist)", f"{len(resolved):,}"),
        check("Streams moved to the canonical artist", f"{moved:,}"),
        check("Streams total (unchanged by aliases)", f"{int(plays['is_stream'].sum()):,}",
              int(resolved["streams"].sum()) == int(plays["is_stream"].sum())),
    ]


def main() -> None:
    title = "Validation: artist aliases"
    plays = read_plays()
    catalog = artist_catalog(plays)
    df = classify(add_stems(catalog))

    found = df[df["decision"] == "alias"].assign(alias_name=lambda d: d["artist_name"],
                                                 canonical_name=lambda d: d["canonical"], rule=RULE_STRONG)
    found = pd.concat([found[ALIAS_COLUMNS], renamed_on_spotify(catalog)], ignore_index=True)
    aliases, n_new = merge_alias_file(read_aliases(), found)

    doubtful = df[df["decision"] == "review"]
    review = pd.concat([
        pd.DataFrame({"alias_name": doubtful["artist_name"], "suggested_canonical": doubtful["canonical"],
                      "reason": doubtful["reason"], "alias_streams": doubtful["streams"],
                      "suggested_streams": doubtful["canonical_streams"], "alias_source": doubtful["source"]}),
        punctuation_twins(df),
    ], ignore_index=True)
    # names already decided by hand in the alias file are not doubtful any more
    review = review[~normalize_name(review["alias_name"]).isin(set(normalize_name(aliases["alias_name"])))]
    review = review.sort_values(["reason", "alias_streams"], ascending=[True, False])

    rows = build_checks(catalog, df, aliases, n_new, review, plays)
    stop_if_failed(title, rows)
    ALIASES_PATH.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    aliases.to_csv(ALIASES_PATH, index=False, encoding="utf-8", lineterminator="\n")
    review[REVIEW_COLUMNS].to_csv(REVIEW_PATH, index=False, encoding="utf-8", lineterminator="\n")
    print_table(title, rows)
    print(f"\nWritten: {ALIASES_PATH.relative_to(ALIASES_PATH.parents[2])}, "
          f"{REVIEW_PATH.relative_to(REVIEW_PATH.parents[2])}")


if __name__ == "__main__":
    main()
