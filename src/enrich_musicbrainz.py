"""Step 3: MusicBrainz artist enrichment -> data/processed/stg_musicbrainz_artists.csv

For every artist in the staging CSVs (after the YouTube Music title fixes and
data/reference/artist_aliases.csv) the script searches MusicBrainz for the
exact name and keeps a candidate only if its name or one of its aliases
equals ours (case-insensitive); everything
else is not_found. A match gives the country (ISO code + English name, for the
map), type, begin year and the main genre tag.

Country: the artist's `country`; if it is empty, the `area` when that area is
a country; if the area is a city or region, the country it is part of; only
then the begin area (birth or formation place). The source is recorded.
Several exact matches (by name or by alias, on equal terms) are settled by a
recording search with the artist's most played track; if that does not
decide, the most complete entry is taken and the artist is marked ambiguous
(no country if the candidates' countries differ).

Every response is cached in data/cache/musicbrainz/ under the normalized name
(not artist_key, which changes when core is reloaded), so a re-run sends no
requests for names it has seen. API rules: at most 1 request per second, a
User-Agent with a contact URL, pause and retry on 503.

Run from the project root:  python src/enrich_musicbrainz.py
Progress log: data/cache/musicbrainz/enrich.log
"""
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
from datetime import datetime, timezone

import pandas as pd
import requests
from dotenv import load_dotenv

from artist_catalog import (REVIEW_DIR, apply_aliases, apply_title_fixes, artist_catalog, normalize_name, read_aliases,
                            read_plays, read_title_fixes)
from common import PROCESSED_DIR, ROOT, check, print_table, stop_if_failed

API_URL = "https://musicbrainz.org/ws/2"
DEFAULT_USER_AGENT = "music-listening-analytics/0.1 ( https://github.com/bohdankurshev/music-listening-analytics )"
CACHE_DIR = ROOT / "data" / "cache" / "musicbrainz"
LOG_PATH = CACHE_DIR / "enrich.log"
OUTPUT_PATH = PROCESSED_DIR / "stg_musicbrainz_artists.csv"
SAME_MBID_PATH = REVIEW_DIR / "musicbrainz_same_mbid.csv"
AMBIGUOUS_PATH = REVIEW_DIR / "musicbrainz_ambiguous.csv"
NOT_FOUND_PATH = REVIEW_DIR / "musicbrainz_not_found.csv"

MIN_INTERVAL_S = 1.1    # MusicBrainz allows 1 request per second on average
MAX_RETRIES = 60
BACKOFF_S = 2           # pause before retry n: 2, 4, 4 ... seconds (503 sends Retry-After: 1)
MAX_BACKOFF_S = 4
COOL_DOWN_S = 300       # after an artist failed all retries, rest before the next one
SEARCH_LIMIT = 25
MAX_AREA_DEPTH = 6      # city -> region -> country is usually 1-3 steps
NOT_A_COUNTRY = {"XW", "XE"}  # MusicBrainz codes for [Worldwide] and Europe
LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
# typographic quotes and dashes count as the plain ones when names are compared
PUNCT = str.maketrans({"’": "'", "‘": "'", "`": "'", "´": "'", "“": '"', "”": '"',
                       "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-"})
OUTPUT_COLUMNS = [
    "artist_name", "mb_status", "mb_match_by", "mb_candidates", "mbid", "mb_name",
    "mb_disambiguation", "artist_type", "country_code", "country", "country_source",
    "begin_year", "genre", "area_name", "begin_area_name",
]
log = logging.getLogger("musicbrainz")


# ---------- names ----------

def cache_key(name: str) -> str:
    """Normalized name, same rule as core.normalize_name(): the cache key."""
    return re.sub(r"\s+", " ", name.strip().lower())


def match_key(name: str) -> str:
    """Name for the exact comparison: Unicode-normalized, case-folded, plain quotes and dashes."""
    text = unicodedata.normalize("NFKC", name or "").translate(PUNCT).casefold()
    return re.sub(r"\s+", " ", text).strip()


def phrase(text: str) -> str:
    """Exact Lucene phrase with special characters escaped: (G)I-DLE -> "\\(G\\)I\\-DLE"."""
    return '"' + LUCENE_SPECIAL.sub(r"\\\1", text.strip()) + '"'


def clean_title(title: str) -> str:
    """Track title without '(...)', '[...]' and ' - Remastered'-style tails, for the recording search."""
    text = re.sub(r"\s*[(\[].*?[)\]]", "", title or "")
    return re.split(r"\s+-\s+", text)[0].strip() or (title or "").strip()


# ---------- HTTP client with cache ----------

class MusicBrainz:
    """MusicBrainz client: one request per second, retries on 503, JSON cache on disk."""

    def __init__(self, user_agent: str):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept": "application/json"})
        self.last_request = 0.0
        self.requests = 0
        self.cache_hits = 0

    def get(self, kind: str, key: str, path: str, params: dict, as_text: bool = False):
        """Return the cached response for (kind, key), or fetch and cache it."""
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()  # safe file name for any artist name
        cache_file = CACHE_DIR / kind / f"{digest}.json"
        if cache_file.exists():
            self.cache_hits += 1
            return json.loads(cache_file.read_text(encoding="utf-8"))["response"]
        response = self._fetch(path, params, as_text)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        record = {"key": key, "path": path, "params": params,
                  "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "response": response}
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_file)  # write-then-rename: an interrupted run never leaves half a file
        return response

    def _fetch(self, path: str, params: dict, as_text: bool):
        """GET with the rate limit; pause and retry on 503 / 429 / 5xx and network errors."""
        query = {**params, "fmt": "txt" if as_text else "json"}
        for attempt in range(1, MAX_RETRIES + 1):
            wait = MIN_INTERVAL_S - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            self.last_request = time.monotonic()
            self.requests += 1
            backoff = min(BACKOFF_S * 2 ** (attempt - 1), MAX_BACKOFF_S)
            try:
                resp = self.session.get(f"{API_URL}/{path}", params=query, timeout=30)
            except requests.RequestException as exc:
                log.warning("network error (%s), retry %d in %ds", type(exc).__name__, attempt, backoff)
                time.sleep(backoff)
                continue
            if resp.status_code in (429, 503) or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After", "")
                # Retry-After is only a minimum: back off harder when 503s repeat
                pause = max(int(retry_after) if retry_after.isdigit() else 0, backoff)
                log.warning("HTTP %d, retry %d in %ds", resp.status_code, attempt, pause)
                time.sleep(pause)
                continue
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.text if as_text else resp.json()
        raise RuntimeError(f"MusicBrainz did not answer after {MAX_RETRIES} tries: {path}")


# ---------- lookups ----------

def genre_names(mb: MusicBrainz) -> set[str]:
    """All official MusicBrainz genre names (one request, cached)."""
    text = mb.get("genre", "all", "genre/all", {}, as_text=True)
    return {match_key(line) for line in (text or "").splitlines() if line.strip()}


def lookup_area(mb: MusicBrainz, area_id: str) -> dict:
    """Area with its 'part of' relations and ISO codes (cached by area id)."""
    return mb.get("area", area_id, f"area/{area_id}", {"inc": "area-rels"}) or {}


def country_of_area(mb: MusicBrainz, area: dict) -> tuple[str | None, str | None] | None:
    """Walk up 'part of' relations until an area of type Country: (ISO code, English name)."""
    for _ in range(MAX_AREA_DEPTH):
        info = lookup_area(mb, area["id"])
        if (info.get("type") or area.get("type")) == "Country":
            codes = info.get("iso-3166-1-codes") or []
            return (codes[0] if codes else None), info.get("name") or area.get("name")
        # direction 'backward' on a 'part of' relation points to the parent area
        parents = [r["area"] for r in info.get("relations", [])
                   if r.get("type") == "part of" and r.get("direction") == "backward" and r.get("area")]
        if not parents:
            return None
        area = parents[0]
    return None


def resolve_country(mb: MusicBrainz, artist: dict) -> tuple[str | None, str | None, str | None]:
    """(country_code, country, source) from country, area, the area's country, then begin area."""
    code, area = artist.get("country"), artist.get("area")
    if code and code not in NOT_A_COUNTRY and area and area.get("type") == "Country":
        return code, area.get("name"), "country"
    for field, same, parent in (("area", "area", "area_parent"), ("begin-area", "begin_area", "begin_area")):
        place = artist.get(field)
        if not place or not place.get("id"):
            continue
        found = country_of_area(mb, place)
        if found and found[1] and found[0] not in NOT_A_COUNTRY:
            return found[0], found[1], same if place.get("type") == "Country" else parent
    return None, None, None


def main_genre(artist: dict, genres: set[str]) -> str | None:
    """Tag with the most votes that is an official genre name."""
    tags = [t for t in artist.get("tags") or [] if match_key(t.get("name")) in genres and t.get("count", 0) > 0]
    if not tags:
        return None
    return sorted(tags, key=lambda t: (-t["count"], t["name"]))[0]["name"]


def exact_candidates(response: dict | None, name: str) -> list[tuple[dict, str]]:
    """Search results whose name ('name') or one of whose aliases ('alias') equals ours."""
    target, found = match_key(name), []
    for artist in (response or {}).get("artists", []):
        if match_key(artist.get("name")) == target:
            found.append((artist, "name"))
        elif any(match_key(a.get("name")) == target for a in artist.get("aliases") or []):
            found.append((artist, "alias"))
    return found


def settle_by_recording(mb: MusicBrainz, name: str, track: str, candidates: list[dict]) -> dict | None:
    """Pick the candidate that has a recording called like our most played track."""
    ids = " OR ".join(f"arid:{a['id']}" for a in candidates)
    title = clean_title(track)
    key = f"{cache_key(name)}|{cache_key(title)}"
    response = mb.get("recording_search", key, "recording",
                      {"query": f"recording:{phrase(title)} AND ({ids})", "limit": 10})
    by_id = {a["id"]: a for a in candidates}
    for recording in (response or {}).get("recordings", []):
        for credit in recording.get("artist-credit", []):
            artist_id = (credit.get("artist") or {}).get("id")
            if artist_id in by_id:
                return by_id[artist_id]
    return None


def enrich_one(mb: MusicBrainz, name: str, top_track: str, genres: set[str]) -> dict:
    """Search one artist and turn the response into one output row."""
    response = mb.get("artist_search", cache_key(name), "artist",
                      {"query": phrase(name), "limit": SEARCH_LIMIT})
    found = exact_candidates(response, name)
    row = {"artist_name": name, "mb_candidates": len(found), "mb_status": "not_found"}
    if not found:
        return row
    # name and alias matches compete on equal terms: an exact *name* can be a stray entry
    # ("Miley Cyrus", a pseudonym of someone else) while the real artist matches by alias
    how_by_id = {a["id"]: how for a, how in found}
    pool = list({a["id"]: a for a, _ in found}.values())
    if len(pool) == 1:
        chosen, status, how = pool[0], "matched", how_by_id[pool[0]["id"]]
    else:
        settled = settle_by_recording(mb, name, top_track, pool)
        if settled:
            chosen, status, how = settled, "matched", "recording"
        else:
            chosen = max(pool, key=lambda a: (bool(a.get("country") or a.get("area")), bool(a.get("type")),
                                              bool(a.get("tags")), how_by_id[a["id"]] == "name", a.get("score", 0)))
            status, how = "ambiguous", how_by_id[chosen["id"]]
    code, country, source = resolve_country(mb, chosen)
    if status == "ambiguous" and len({resolve_country(mb, a)[0] for a in pool} - {None}) > 1:
        code = country = source = None  # candidates disagree: a guessed country could exclude the wrong artist
    begin = ((chosen.get("life-span") or {}).get("begin") or "")[:4]
    row.update({
        "mb_status": status, "mb_match_by": how, "mbid": chosen["id"], "mb_name": chosen.get("name"),
        "mb_disambiguation": chosen.get("disambiguation"), "artist_type": chosen.get("type"),
        "country_code": code, "country": country, "country_source": source,
        "begin_year": int(begin) if begin.isdigit() else None, "genre": main_genre(chosen, genres),
        # place names as MusicBrainz gives them (city or country), for the review files
        "area_name": (chosen.get("area") or {}).get("name"),
        "begin_area_name": (chosen.get("begin-area") or {}).get("name"),
    })
    if status == "ambiguous":
        row["_others"] = "; ".join(f"{a['id']} | {a.get('name')} | {a.get('disambiguation', '')} | "
                                   f"{a.get('country', '')}" for a in pool)
    return row


# ---------- run ----------

def setup_logging() -> None:
    """Log to data/cache/musicbrainz/enrich.log and to the console."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    for handler in (logging.FileHandler(LOG_PATH, encoding="utf-8"), logging.StreamHandler()):
        handler.setFormatter(fmt)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def write_reviews(result: pd.DataFrame) -> None:
    """Merge candidates (same mbid), ambiguous matches and not_found, by streams."""
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    matched = result[result["mbid"].notna()]
    same = matched[matched.duplicated("mbid", keep=False)].sort_values(["mbid", "streams"], ascending=[True, False])
    same[["mbid", "mb_name", "artist_name", "streams", "country_code", "mb_status"]].to_csv(
        SAME_MBID_PATH, index=False, encoding="utf-8", lineterminator="\n")
    amb = result[result["mb_status"] == "ambiguous"].sort_values("streams", ascending=False)
    amb[["artist_name", "streams", "top_track", "mbid", "country_code", "_others"]].rename(
        columns={"mbid": "chosen_mbid", "_others": "candidates (mbid | name | disambiguation | country)"}).to_csv(
        AMBIGUOUS_PATH, index=False, encoding="utf-8", lineterminator="\n")
    nf = result[result["mb_status"] == "not_found"].sort_values("streams", ascending=False)
    nf[["artist_name", "streams", "plays", "top_track"]].to_csv(
        NOT_FOUND_PATH, index=False, encoding="utf-8", lineterminator="\n")


def build_checks(catalog, result, mb, started) -> list[tuple]:
    """Validation table for the enrichment step."""
    n = len(result)
    status = result["mb_status"].value_counts()
    has_country = result["country_code"].notna() | result["country"].notna()
    dup = int(normalize_name(result["artist_name"]).duplicated().sum())
    streams = result["streams"].sum()
    shared = result.loc[result["mbid"].notna(), "mbid"]
    n_error = int(status.get("error", 0))
    rows = [
        check("Artists to enrich (after aliases)", f"{len(catalog):,}"),
        check("Rows written", f"{n:,}", n == len(catalog)),
        check("Duplicate artist names in output", f"{dup:,}", dup == 0),
        check("Artists with request errors (re-run to retry)", f"{n_error:,}", n_error == 0),
    ]
    rows += [check(f"mb_status = {s}", f"{int(c):,} ({c / n:.1%})") for s, c in status.items()]
    rows += [
        check("Artists with a country", f"{int(has_country.sum()):,} of {n:,} ({has_country.mean():.1%})"),
        check("Streams covered by a country", f"{result.loc[has_country, 'streams'].sum() / streams:.1%}"),
        check("Country source: " + ", ".join(f"{k}={v}" for k, v in result["country_source"].value_counts().items()),
              ""),
        check("Artists with a genre tag", f"{int(result['genre'].notna().sum()):,}"),
        check("Artists with a begin year", f"{int(result['begin_year'].notna().sum()):,}"),
        check("mbid shared by 2+ artists (merge candidates)", f"{int(shared.duplicated(keep=False).sum()):,}"),
        check("Requests sent / cache hits", f"{mb.requests:,} / {mb.cache_hits:,}"),
        check("Run time", f"{(time.monotonic() - started) / 60:.1f} min"),
    ]
    return rows


def main() -> None:
    load_dotenv(ROOT / ".env")
    setup_logging()
    started = time.monotonic()
    user_agent = os.getenv("MUSICBRAINZ_USER_AGENT") or DEFAULT_USER_AGENT
    log.info("start, User-Agent: %s", user_agent)

    # artists as core has them: YouTube Music title fixes (src/clean_ytm_titles.py) first, then aliases
    plays = apply_title_fixes(read_plays(), read_title_fixes())
    catalog = artist_catalog(apply_aliases(plays, read_aliases())).reset_index(drop=True)
    mb = MusicBrainz(user_agent)
    genres = genre_names(mb)
    log.info("%d artists to enrich, %d genre names", len(catalog), len(genres))

    rows = []
    for i, (name, track) in enumerate(zip(catalog["artist_name"], catalog["top_track"]), start=1):
        try:
            rows.append(enrich_one(mb, name, track, genres))
        except requests.HTTPError as exc:  # e.g. 400 for a query MusicBrainz cannot parse: not cached
            log.error("artist %r: %s", name, exc)
            rows.append({"artist_name": name, "mb_status": "error"})
        except RuntimeError as exc:  # all retries failed: not cached, so a re-run asks again
            log.error("artist %r: %s; cooling down %ds", name, exc, COOL_DOWN_S)
            rows.append({"artist_name": name, "mb_status": "error"})
            time.sleep(COOL_DOWN_S)
        if i % 50 == 0 or i == len(catalog):
            done = pd.DataFrame(rows)["mb_status"].value_counts().to_dict()
            elapsed = time.monotonic() - started
            eta = elapsed / i * (len(catalog) - i) / 60
            log.info("PROGRESS %d/%d %s requests=%d cache_hits=%d eta=%.0f min",
                     i, len(catalog), done, mb.requests, mb.cache_hits, eta)

    result = catalog[["artist_name", "streams", "plays", "top_track"]].merge(
        pd.DataFrame(rows), on="artist_name", how="left")
    result["begin_year"] = result["begin_year"].astype("Int64")
    result["mb_candidates"] = result["mb_candidates"].astype("Int64")
    checks = build_checks(catalog, result, mb, started)
    stop_if_failed("Validation: stg_musicbrainz_artists.csv", checks)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    result[OUTPUT_COLUMNS].to_csv(OUTPUT_PATH, index=False, encoding="utf-8", lineterminator="\n")
    write_reviews(result)
    print_table("Validation: stg_musicbrainz_artists.csv", checks)
    log.info("DONE written %s", OUTPUT_PATH.name)


if __name__ == "__main__":
    main()
