"""Step 2b: YouTube Music video titles -> data/processed/stg_ytm_title_fixes.csv, data/review/ytm_title_review.csv

Topic channels ("<Artist> - Topic") log clean track names. Other channels log the
video title: "50 Cent - In Da Club (Official Music Video)" on 50CentVEVO, or
"Blu Cantrell - Breathe (slowed + Reverbed)" on a re-upload channel. For these
non-Topic rows the script:
1. drops service tails: (Official Video), [Official Music Video], (Lyrics),
   (Visualizer), (HD), (Официальное видео), (Премьера клипа, 2019), a lone
   (1986), (Dir. ...). Version tags stay (remix, slowed + reverb, sped up,
   live, clean version): that is another recording;
2. "Artist - Title": when the left part is a known artist (Spotify or a Topic
   channel, after artist_aliases.csv, or researched by hand in
   artist_overrides.csv) or the channel itself, the track moves to that artist
   and the title is the right part without "ft. ..." ("A & B - Title" -> A);
3. an unknown left part (also 'Artist「Title」' and '"Title" by Artist') becomes
   an artist only if MusicBrainz confirms it: an artist with exactly that name
   who has a recording with that title. If that MusicBrainz artist is already
   in the data under another spelling, the track goes there;
4. covers, "Title - Artist" order, unconfirmed artists and titles that still
   name a known artist only lose their tails and are listed in data/review/.
The changes run in PostgreSQL: sql/dml/009_apply_ytm_title_fixes.sql.

Run from the project root:  python src/clean_ytm_titles.py
While the MusicBrainz API is down:  python src/clean_ytm_titles.py --cache-only
(names without a cached answer stay with the channel and are listed for review)
"""
import argparse
import logging
import os
import re
import unicodedata

import pandas as pd
from dotenv import load_dotenv

from artist_catalog import (REFERENCE_DIR, REVIEW_DIR, TITLE_FIX_COLUMNS, TITLE_FIXES_PATH, apply_aliases,
                            artist_catalog, normalize_name, read_aliases, read_plays)
from common import PROCESSED_DIR, ROOT, check, print_table, stop_if_failed
from enrich_musicbrainz import (DEFAULT_USER_AGENT, SEARCH_LIMIT, MusicBrainz, cache_key, exact_candidates,
                                match_key, phrase, settle_by_recording)

REVIEW_PATH = REVIEW_DIR / "ytm_title_review.csv"
REVIEW_COLUMNS = ["artist_name", "track_name", "plays", "suggested_artist", "suggested_track", "reason"]
MB_ARTISTS_PATH = PROCESSED_DIR / "stg_musicbrainz_artists.csv"
OVERRIDES_PATH = REFERENCE_DIR / "artist_overrides.csv"

RULE_TAIL = "service tail removed"
RULE_OWN = "own channel: artist prefix removed"
RULE_KNOWN = "artist named in the title (known artist)"
RULE_MB = "artist named in the title (MusicBrainz: artist + recording)"

# A bracket group or ' - ' segment is a service tail when every word is one of these
# and at least one is a CORE word: "(Official Music Video)", "(Премьера клипа, 2019)"
CORE_WORDS = {
    "video", "videoclip", "clip", "audio", "lyric", "lyrics", "visualizer", "visualiser", "mv", "hd", "hq",
    "4k", "1080p", "720p", "explicit", "dirty", "upgrade", "remaster", "remastered",
    "видео", "відео", "клип", "клипа", "кліп", "кліпу", "премьера", "прем'єра", "текст", "перезалив",
}
FILLER_WORDS = {
    "official", "unofficial", "officiel", "music", "animated", "original", "full", "new", "version",
    "digital", "digitally", "with", "and", "in", "the",
    "официальное", "официальный", "офіційне", "офіційний", "музыкальное", "песни", "пісні", "с", "з",
}
# a right part made only of these (at least one from the first set) is a version tag, not a title:
# "Miss Me - Slowed"; "Cardi B - Up" stays a title
VERSION_WORDS = {
    "slowed", "reverb", "reverbed", "sped", "nightcore", "boosted", "remix", "edit", "extended",
    "instrumental", "acapella", "live", "8d",
}
VERSION_FILLER = {"slow", "speed", "up", "bass", "boost", "version", "perfect", "ultra", "super", "mix",
                  "and", "to", "perfection"}
YEAR = re.compile(r"\d{4}")
CREDIT = re.compile(r"(?i)^(?:dir\.?|directed by|shot by|video by)\s|^@\w+$")
GROUP = re.compile(r"\s*([(\[{【])([^()\[\]{}【】]*)([)\]}】])")
PART = re.compile(r"\s+[-–—|/]\s+|\s*[,|]\s*")
SEGMENT = re.compile(r"\s+[-–—|]\s+")
SEPARATOR = re.compile(r"\s+[-–—]\s+|(?<=\S)[-–—]\s+|\s+[-–—](?=\S)|\s+::\s+")
TRAILING = re.compile(r"(?i)\s+((?:un)?official(?:\s+[\w/']+){0,3}|hd|hq|4k|1080p|720p|m/?v)\s*$")
FEAT_SPAN = re.compile(r"(?i)\s+(?:ft|feat|featuring)\.?\s+(?=[^\W\d_])[^\x00]*")  # stops at a bracket
FEAT_TAIL = re.compile(r"(?i)\s+(?:ft|feat|featuring)\.?\s+.*$")
QUOTED = re.compile(r"^[\"“”‘’'«]([^\"“”‘’'«»]+)[\"“”‘’'»](?=\s|$)")
JOINER = re.compile(r"(?i)\s*,\s*|\s+(?:&|x|×|и|та|and|vs\.?|\+|with)\s+")
JAPANESE = re.compile(r"^(?P<artist>[^「」『』]+?)\s*[「『](?P<title>[^」』]+)[」』]")
BY_ARTIST = re.compile(r"(?i)^(?P<title>.+?)\s+by\s+(?P<artist>[^()\[\]|]+?)\s*$")
SPACED = re.compile(r"\b(?:\w ){3,}\w\b")
CREDIT_GROUP = re.compile(r"(?i)[(\[](?:feat|ft|featuring|with|prod)\b[^)\]]*[)\]]")
COVER = re.compile(r"(?i)\b(?:cover|кавер|fingerstyle|guitar|гітара|гитара|piano|пианино|фортепиано|tabs?|karaoke|"
                   r"караоке|parody|пародия|пародія)\b|українська версія|ukrainian version")
CONTEXT = re.compile(r"(?i)\b(?:ost|soundtrack|opening|ending|theme|season|episode|anime|trailer|ranked|"
                     r"eurovision|mashup|remix|edit|cover)\b|#")
log = logging.getLogger("musicbrainz")


# ---------- text helpers ----------

def squash(text: str) -> str:
    """Letters and digits only, case-folded: '50 cent' and '50 Cent' -> '50cent'."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def words(text: str) -> list[str]:
    """Lowercase words of a tail candidate; 'M/V' counts as one word."""
    text = text.lower().replace("m/v", "mv").replace("’", "'")
    return [w for w in re.split(r"[^\w']+", text) if w]


def is_service(text: str) -> bool:
    """True for '(Official Music Video)'-style tails: only service words and years, at least one core word."""
    ws = words(text)
    allowed = all(w in CORE_WORDS or w in FILLER_WORDS or YEAR.fullmatch(w) for w in ws)
    return bool(ws) and allowed and any(w in CORE_WORDS for w in ws)


def is_version_only(text: str) -> bool:
    """True for 'Slowed', 'sped up + reverb': a version tag without a title."""
    ws = words(text)
    return any(w in VERSION_WORDS for w in ws) and all(w in VERSION_WORDS or w in VERSION_FILLER for w in ws)


def top_level(text: str) -> str:
    """Same text with bracketed parts masked by \\x00, so separators inside brackets are ignored."""
    out, depth = [], 0
    for ch in text:
        if ch in "([{【":
            depth += 1
        out.append(ch if depth == 0 else "\x00")
        if ch in ")]}】" and depth > 0:
            depth -= 1
    return "".join(out)


def split_first(text: str) -> tuple[str, str] | None:
    """'Artist - Title' -> ('Artist', 'Title') at the first separator outside brackets."""
    m = SEPARATOR.search(top_level(text))
    return (text[:m.start()], text[m.end():]) if m else None


def clean_group(m: re.Match) -> str:
    """One bracket group: drop it if it is all tail (or a lone year), else drop only its tail parts."""
    opening, content, closing = m.groups()
    if CREDIT.search(content.strip()):
        return ""
    parts = [p for p in PART.split(content) if p.strip()]
    keep = [p.strip() for p in parts if not is_service(p)]
    if not keep or all(YEAR.fullmatch(p) for p in keep):
        return ""
    if len(keep) == len(parts):
        return m.group(0)
    return f" {opening}{' - '.join(keep)}{closing}"


def drop_service_segments(text: str) -> str:
    """Drop ' - Lyric Video' / ' | Official Audio' segments, keeping the original separators."""
    masked = top_level(text)
    pieces, seps, start = [], [], 0
    for m in SEGMENT.finditer(masked):
        pieces.append(text[start:m.start()])
        seps.append(text[m.start():m.end()])
        start = m.end()
    pieces.append(text[start:])
    out = pieces[0]
    for sep, piece in zip(seps, pieces[1:]):
        if not is_service(piece):
            out += sep + piece
    return out


def tidy(text: str) -> str:
    """Space before a bracket ('Song(Remix)' -> 'Song (Remix)'), single spaces, no stray separators."""
    text = re.sub(r"(?<=[^\s(\[{【])([(\[{【])", r" \1", text)
    return re.sub(r"\s+", " ", text).strip(" -–—|/~")


def clean_tails(title: str) -> str:
    """Whole title without service tails; Unicode look-alikes (𝐭𝐢𝐦𝐞, full-width －) become plain letters."""
    text = unicodedata.normalize("NFKC", title)
    text = SPACED.sub(lambda m: m.group(0).replace(" ", ""), text)  # "s l o w e d" -> "slowed"
    previous = None
    while previous != text:  # a removed group can uncover the next one
        previous = text
        text = GROUP.sub(clean_group, text)
    text = drop_service_segments(text)
    previous = None
    while previous != text:  # "... Official Audio Visualizer", "... [HQ] 1080p"
        previous = text
        m = TRAILING.search(text)
        if m and m.start() > 0 and is_service(m.group(1)):
            text = text[:m.start()]
    return tidy(text)


def finalize_title(text: str, drop_feat: bool = True) -> str:
    """Title part: 'ft. ...' credits outside brackets and wrapping quotes removed."""
    if drop_feat:
        m = FEAT_SPAN.search(top_level(text))
        if m and m.start() > 0:
            text = text[:m.start()] + " " + text[m.end():]
    text = QUOTED.sub(r"\1", text.strip())
    return tidy(text) or text.strip()


def artist_part(text: str) -> str:
    """Left part as an artist name: no brackets, no 'ft. ...', no wrapping quotes."""
    text = re.sub(r"\s*[(\[{【][^()\[\]{}【】]*[)\]}】]", "", text)
    text = FEAT_TAIL.sub("", text)
    return QUOTED.sub(r"\1", text.strip()).strip(" -–—|")


# ---------- artists ----------

def known_artists(catalog: pd.DataFrame, aliases: pd.DataFrame, researched: pd.Series) -> dict:
    """Lookups for 'is this a known artist?': real artists (Spotify or Topic), alias spellings
    and artists researched by hand (artist_overrides.csv rows with a country and a source)."""
    real = catalog[(catalog["spotify_plays"] > 0) | (catalog["ytm_topic_plays"] > 0)]
    spellings = pd.concat([
        pd.DataFrame({"spelling": real["artist_name"], "canonical": real["artist_name"]}),
        pd.DataFrame({"spelling": aliases["alias_name"].str.strip(), "canonical": aliases["canonical_name"].str.strip()}),
        pd.DataFrame({"spelling": researched, "canonical": researched}),
    ], ignore_index=True).drop_duplicates("spelling")
    spellings["norm"] = normalize_name(spellings["spelling"])
    spellings["key"] = spellings["spelling"].map(squash)
    by_key = spellings.groupby("key")["canonical"].agg(lambda s: set(s))
    names = sorted({n for n in real["artist_name"] if len(squash(n)) >= 5}, key=len, reverse=True)
    mention = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(n.casefold()) for n in names) + r")(?!\w)")
    return {"exact": dict(zip(spellings["norm"], spellings["canonical"])), "squash": by_key.to_dict(),
            "alias": dict(zip(normalize_name(aliases["alias_name"]), aliases["canonical_name"].str.strip())),
            "real": set(real["artist_name"]), "mention": mention}


def find_known(name: str, known: dict) -> str | None:
    """Canonical artist for a spelling: same normalized name first, then the same letters if only one artist has them."""
    if not name:
        return None
    hit = known["exact"].get(cache_key(name))
    if hit:
        return hit
    found = known["squash"].get(squash(name), set())
    return next(iter(found)) if len(found) == 1 else None


def resolve_left(left: str, channel: str, known: dict) -> tuple[str | None, str, list[str]]:
    """(artist, how, names to ask MusicBrainz) for the left part of 'Artist - Title'."""
    name = artist_part(left)
    parts = [p.strip() for p in JOINER.split(name) if p and p.strip()] or [name]
    if squash(channel) and squash(channel) in {squash(name), squash(parts[0])}:
        return channel, RULE_OWN, []
    for candidate in (name, parts[0]):
        hit = find_known(candidate, known)
        if hit:
            return hit, (RULE_OWN if hit == channel else RULE_KNOWN), []
    if squash(channel) in {squash(p) for p in parts[1:]}:
        return channel, RULE_OWN, []
    return None, "", list(dict.fromkeys([name, parts[0]]))


def reversed_artist(right: str, channel: str, known: dict) -> str | None:
    """Artist if the title reads 'Title - Artist' (the right part is a known artist or the channel)."""
    pieces = [p for p in re.split(r"\s+[-–—|]\s+", top_level(right)) if p]
    first = right[:len(pieces[0])] if pieces else right
    name = artist_part(first)
    parts = [p.strip() for p in JOINER.split(name) if p and p.strip()] or [name]
    if squash(channel) and squash(channel) in {squash(name), squash(parts[0])}:
        return channel
    return find_known(name, known) or find_known(parts[0], known)


# ---------- MusicBrainz ----------

class CacheOnly(MusicBrainz):
    """MusicBrainz client that answers only from the disk cache (--cache-only, while the API is down)."""

    def _fetch(self, path, params, as_text):
        raise LookupError(f"not in the cache: {path}")


def researched_artists() -> pd.Series:
    """Artist names researched by hand: artist_overrides.csv rows that give a country."""
    overrides = pd.read_csv(OVERRIDES_PATH, dtype=str, keep_default_na=False)
    return overrides.loc[overrides["country_code"].str.strip() != "", "artist_name"].str.strip()


def confirm(mb: MusicBrainz, name: str, title: str) -> dict | None:
    """MusicBrainz artist with exactly this name who has a recording called like the title, or None."""
    response = mb.get("artist_search", cache_key(name), "artist", {"query": phrase(name), "limit": SEARCH_LIMIT})
    pool = list({a["id"]: a for a, _ in exact_candidates(response, name)}.values())
    return settle_by_recording(mb, name, title, pool) if pool else None


def existing_by_mbid(catalog: pd.DataFrame) -> dict:
    """mbid -> artist already in the data (from the last src/enrich_musicbrainz.py run, if any)."""
    if not MB_ARTISTS_PATH.exists():
        return {}
    mb = pd.read_csv(MB_ARTISTS_PATH, dtype=str, keep_default_na=False, usecols=["artist_name", "mbid"])
    mb = mb[(mb["mbid"] != "") & normalize_name(mb["artist_name"]).isin(set(catalog["artist_norm"]))]
    return dict(zip(mb["mbid"], mb["artist_name"]))


# ---------- decisions ----------

def parse(row: pd.Series, known: dict) -> dict:
    """First pass without MusicBrainz: split the title and decide what is already certain."""
    channel, title = row["channel"], row["track_name"]
    cleaned = clean_tails(title)
    own = channel in known["real"]  # the channel is itself an artist: its titles are track titles
    out = {"cleaned": finalize_title(cleaned, drop_feat=own), "artist": None, "title": None, "rule": "",
           "review": "", "suggested_artist": "", "suggested_track": "", "ask": []}
    split = split_first(cleaned)
    if split and is_version_only(split[1]):
        split = None  # "Miss Me - Slowed": the right part is a version tag, not a title
    fmt_artist = fmt_title = None
    if split:
        fmt_artist, fmt_title = split
    else:
        last = re.split(r"\s+\|\s+", cleaned)[-1]
        jp, by = JAPANESE.match(cleaned), BY_ARTIST.match(last)
        if jp:
            fmt_artist, fmt_title = jp.group("artist"), jp.group("title")
        elif by:
            fmt_artist, fmt_title = by.group("artist"), by.group("title")
    if fmt_artist is None:
        # names in (feat. ...) / ft. ... credits are guests, not the artist of the track
        bare = CREDIT_GROUP.sub("", finalize_title(cleaned)).casefold()
        others = [m for m in known["mention"].findall(bare) if squash(m) != squash(channel)]
        if others:
            out["review"] = f"title names a known artist ({others[0]}): check by hand"
        return out

    new_title = finalize_title(fmt_title)
    artist, how, ask = resolve_left(fmt_artist, channel, known)
    # "... - Live in Berlin - Luca Stricagnoli", "... by clomoeek": the channel's own recording
    in_right = len(squash(channel)) >= 4 and squash(channel) in squash(CREDIT_GROUP.sub("", fmt_title))
    if not artist and in_right:
        out["review"] = "the channel's own version (channel named in the title): kept with the channel"
        return out
    if artist and artist != channel and (COVER.search(cleaned) or in_right):
        out.update(review="cover or the channel's own version: kept with the channel",
                   suggested_artist=artist, suggested_track=new_title)
        return out
    if artist:
        out.update(artist=artist, title=new_title, rule=how)
        return out
    flipped = reversed_artist(fmt_title, channel, known)
    if flipped:
        out.update(review="'Title - Artist' order: check by hand", suggested_artist=flipped,
                   suggested_track=finalize_title(fmt_artist))
        return out
    name = artist_part(fmt_artist)
    if COVER.search(cleaned):
        out["review"] = "cover: kept with the channel"
    elif CONTEXT.search(name) or squash(channel) in squash(name) or len(name.split()) > 6:
        out["review"] = "left part is not an artist (OST, game, show, channel): kept with the channel"
    else:
        out.update(ask=ask, suggested_artist=name, suggested_track=new_title, title=new_title)
    return out


def decide(parsed: dict, confirmed: dict, by_mbid: dict, unchecked: set) -> dict:
    """Second pass: unknown artists confirmed by MusicBrainz move; the rest go to review."""
    if not parsed["ask"]:
        return parsed
    for name in parsed["ask"]:
        hit = confirmed.get((name, parsed["title"]))
        if hit:
            mbid, spelling = hit
            return {**parsed, "artist": by_mbid.get(mbid, spelling), "rule": RULE_MB}
    if any(name in unchecked for name in parsed["ask"]):
        reason = "artist in the title not checked in MusicBrainz yet (--cache-only run): kept with the channel"
    else:
        reason = "artist in the title not confirmed by MusicBrainz: kept with the channel"
    return {**parsed, "title": None, "review": reason}


def build_checks(tracks, fixes, review, catalog, alias_norms, mb) -> list[tuple]:
    """Validation table for the title step."""
    moved = fixes[normalize_name(fixes["new_artist_name"]) != normalize_name(fixes["channel_canonical"])]
    new_artists = set(normalize_name(fixes["new_artist_name"])) - set(catalog["artist_norm"])
    n_dup = int(fixes.duplicated(["artist_name", "track_name"]).sum())
    n_empty = int(((fixes["new_artist_name"].str.strip() == "") | (fixes["new_track_name"].str.strip() == "")).sum())
    alias_targets = int(normalize_name(fixes["new_artist_name"]).isin(set(alias_norms)).sum())
    rows = [
        check("Non-Topic YouTube Music tracks (channel + title)", f"{len(tracks):,} ({int(tracks['plays'].sum()):,} plays)"),
        check("Fixes written", f"{len(fixes):,} ({int(fixes['plays'].sum()):,} plays)"),
    ]
    rows += [check(f"  {rule}", f"{n:,}") for rule, n in fixes["rule"].value_counts().items()]
    rows += [
        check("  moved to another artist", f"{len(moved):,} tracks, {int(moved['plays'].sum()):,} plays"),
        check("  new artists (not in the data yet)", f"{len(new_artists):,}"),
        check("Review rows -> data/review/", f"{len(review):,}"),
        check("Duplicate (channel, title) in fixes", f"{n_dup:,}", n_dup == 0),
        check("Empty new artist or title", f"{n_empty:,}", n_empty == 0),
        check("New artist is an alias spelling (must be canonical)", f"{alias_targets:,}", alias_targets == 0),
        check("MusicBrainz requests sent / cache hits", f"{mb.requests:,} / {mb.cache_hits:,}"),
    ]
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean YouTube Music video titles")
    parser.add_argument("--cache-only", action="store_true",
                        help="use only cached MusicBrainz answers (while the API is down)")
    args = parser.parse_args()
    title = "Validation: stg_ytm_title_fixes.csv"
    load_dotenv(ROOT / ".env")
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    aliases = read_aliases()
    catalog = artist_catalog(apply_aliases(read_plays(), aliases))
    known = known_artists(catalog, aliases, researched_artists())

    ytm = pd.read_csv(PROCESSED_DIR / "stg_ytm_history.csv", dtype=str, keep_default_na=False,
                      usecols=["artist_name", "track_name", "is_topic_channel"])
    tracks = (ytm[ytm["is_topic_channel"] == "false"].groupby(["artist_name", "track_name"]).size()
              .rename("plays").reset_index())
    # the channel as core knows it after the alias merge: 50CentVEVO -> 50 Cent
    tracks["channel"] = normalize_name(tracks["artist_name"]).map(known["alias"]).fillna(tracks["artist_name"])

    parsed = [parse(row, known) for _, row in tracks.iterrows()]  # string rules per title: no vectorized form

    user_agent = os.getenv("MUSICBRAINZ_USER_AGENT") or DEFAULT_USER_AGENT
    mb = CacheOnly(user_agent) if args.cache_only else MusicBrainz(user_agent)
    asks = {(name, p["title"]) for p in parsed for name in p["ask"]}
    confirmed, failed, unchecked = {}, [], set()
    for name, track in sorted(asks):  # one MusicBrainz check per unknown artist name (cached on disk)
        try:
            hit = confirm(mb, name, track)
        except LookupError:  # --cache-only and no cached answer: decided on a later normal run
            unchecked.add(name)
            continue
        except RuntimeError as exc:  # all retries failed: nothing cached, a re-run asks again
            log.error("artist %r: %s", name, exc)
            failed.append(name)
            continue
        if hit:
            spelling = hit["name"] if match_key(hit["name"]) == match_key(name) else name
            confirmed[(name, track)] = (hit["id"], spelling)
    by_mbid = existing_by_mbid(catalog)
    # one spelling per new MusicBrainz artist: the one in the most played title
    plays_by_mbid = {}
    for p, plays in zip(parsed, tracks["plays"]):
        for name in p["ask"]:
            if (name, p["title"]) in confirmed:
                mbid, spelling = confirmed[(name, p["title"])]
                plays_by_mbid.setdefault(mbid, {}).setdefault(spelling, 0)
                plays_by_mbid[mbid][spelling] += plays
                break
    for mbid, spellings in plays_by_mbid.items():
        by_mbid.setdefault(mbid, max(sorted(spellings), key=spellings.get))
    result = pd.DataFrame([decide(p, confirmed, by_mbid, unchecked) for p in parsed])
    tracks = pd.concat([tracks, result], axis=1)

    # fixes: the artist and title found, or only the cleaned title (tails removed) with the channel kept
    tracks["new_artist_name"] = tracks["artist"].fillna(tracks["channel"])
    tracks["new_track_name"] = tracks["title"].where(tracks["artist"].notna(), tracks["cleaned"])
    tracks["rule"] = tracks["rule"].where(tracks["artist"].notna(), RULE_TAIL)
    # a change of artist or title; repeated spaces alone do not count (005 tidies display names)
    single_spaced = tracks["track_name"].str.replace(r"\s+", " ", regex=True).str.strip()
    changed = ((normalize_name(tracks["new_artist_name"]) != normalize_name(tracks["channel"]))
               | (tracks["new_track_name"] != single_spaced))
    fixes = tracks[changed].rename(columns={"channel": "channel_canonical"})
    review = tracks[tracks["review"] != ""].rename(columns={"review": "reason"})
    review = review.sort_values(["reason", "plays"], ascending=[True, False])

    rows = build_checks(tracks, fixes, review, catalog, list(known["alias"]), mb)
    rows.append(check("Names MusicBrainz did not answer for (re-run to retry)", f"{len(failed):,}", not failed))
    if args.cache_only:
        rows.append(check("Names not checked in MusicBrainz (--cache-only)", f"{len(unchecked):,}"))
    stop_if_failed(title, rows)  # an unanswered check would look like 'not confirmed': write nothing
    TITLE_FIXES_PATH.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    fixes.sort_values(["new_artist_name", "new_track_name"])[TITLE_FIX_COLUMNS].to_csv(
        TITLE_FIXES_PATH, index=False, encoding="utf-8", lineterminator="\n")
    review[REVIEW_COLUMNS].to_csv(REVIEW_PATH, index=False, encoding="utf-8", lineterminator="\n")
    print_table(title, rows)
    print(f"\nWritten: {TITLE_FIXES_PATH.relative_to(ROOT)}, {REVIEW_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
