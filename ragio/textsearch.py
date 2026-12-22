"""Exact-word search over every transcript, straight from SQLite FTS5: no Qdrant, no Ollama.

`rag.search` finds passages by meaning and needs the vector stack. This finds the passages where
the words themselves were said, groups them by episode, and points each hit at the second it
starts, so it still works when nothing but the SQLite file is there (docs/adr/0002).

    python -m ragio find '"placebo effect" -sugar' [--sort oldest] [--limit 10] [--json]

Query syntax (`parse_query`):

    placebo effect      both words, anywhere in the same passage
    "placebo effect"    the exact phrase
    placeb*             any word starting with placeb
    crispr OR cas9      either
    memory -sleep       memory, in passages that do not mention sleep

Words match by stem and without accents: `placebos` finds "placebo", `cafe` finds "café".

The index holds the retrieval windows (~220 words), so words only have to share a passage, and a
phrase is found even when Whisper split it across two segments. A hit is then narrowed to the
segment its first match falls in, which is where its timestamp comes from. Windows overlap by a
segment, so a mention in the shared segment counts in both: `n` counts passages, not utterances.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter

from . import db
from .transcript import fmt_ts

SORTS = ("relevance", "newest", "oldest", "mentions")
MARK = ("\x02", "\x03")  # wrapped around each match by FTS5's highlight(); never in a transcript
SNIPPET_CHARS = 220


class QueryError(ValueError):
    """The query cannot be searched for as written (the API answers 400)."""


class Unavailable(RuntimeError):
    """This SQLite build has no FTS5, so there is no index to search (the API answers 501)."""


# A term is a quoted phrase or a run of non-blanks; either may be excluded with a leading "-".
_TERM = re.compile(r'(-?)"([^"]*)"?(\*?)|(-?)(\S+)')


def parse_query(query: str) -> str:
    """Turn what a person typed into an FTS5 MATCH expression.

    Every term is passed as a quoted string, so punctuation that FTS5 would read as syntax
    (`don't`, `AT&T`, `C++`, a stray quote) is only ever text to tokenize.
    """
    groups: list[list[str]] = [[]]  # groups are OR-ed; the terms inside one are AND-ed
    excluded: list[str] = []
    for m in _TERM.finditer(query):
        if m.group(2) is not None:
            negated, text, prefix = m.group(1), m.group(2), m.group(3)
        else:
            negated, text = m.group(4), m.group(5)
            if text == "OR" and not negated:
                if groups[-1]:
                    groups.append([])
                continue
            prefix = "*" if text.endswith("*") else ""
            text = text.rstrip("*")
        if not any(ch.isalnum() for ch in text):
            continue  # punctuation alone holds no word to look for
        term = '"' + text.replace('"', '""') + '"' + prefix
        (excluded if negated else groups[-1]).append(term)
    groups = [g for g in groups if g]
    if not groups:
        raise QueryError("nothing to search for: give at least one word that is not excluded with '-'")
    expr = " OR ".join("(" + " ".join(g) + ")" for g in groups)
    if excluded:
        expr = f"({expr}) NOT ({' OR '.join(excluded)})"
    return expr


_RANK_SQL = """
SELECT e.id AS episode_id, e.title, e.published, e.page_url,
       COUNT(*) AS n, MIN(windows_fts.rank) AS best
FROM windows_fts
JOIN windows w ON w.rowid = windows_fts.rowid
JOIN episodes e ON e.id = w.episode_id
WHERE windows_fts MATCH ? {episode}
GROUP BY e.id
"""

_HITS_SQL = """
SELECT w.episode_id, w.idx, w.start, w."end", windows_fts.rank AS rank,
       highlight(windows_fts, 0, char(2), char(3)) AS marked
FROM windows_fts
JOIN windows w ON w.rowid = windows_fts.rowid
WHERE windows_fts MATCH ? AND w.episode_id IN ({ids})
ORDER BY windows_fts.rank
"""


def find(query: str, *, sort: str = "relevance", year_from: int | None = None, year_to: int | None = None,
         episode: str | None = None, limit: int = 20, offset: int = 0, per_episode: int = 5) -> dict:
    """Episodes whose transcript matches `query`, each with its best hits in the order they are said.

    `limit` and `offset` page through episodes; `per_episode` caps the hits shown for each one
    (`n` is how many passages matched). `years` counts matching passages per year of publication
    before the year filter, so a timeline of the whole result stays available while one year is
    selected.
    """
    if sort not in SORTS:
        raise QueryError(f"sort must be one of {', '.join(SORTS)}")
    match = parse_query(query)
    with db.tx() as conn:
        if db.fts_error():
            raise Unavailable(db.fts_error())
        ranked = [dict(row) for row in conn.execute(
            _RANK_SQL.format(episode="AND w.episode_id = ?" if episode else ""),
            (match, episode) if episode else (match,))]
        years = Counter()
        for row in ranked:
            row["year"] = int(row["published"][:4]) if (row["published"] or "")[:4].isdigit() else None
            if row["year"] is not None:
                years[row["year"]] += row["n"]
        ranked = [row for row in ranked if _in_years(row["year"], year_from, year_to)]
        ranked.sort(key=_SORT_KEYS[sort])
        page = ranked[offset:offset + limit]
        hits = _hits(conn, match, [row["episode_id"] for row in page], per_episode)
    return {
        "query": query, "sort": sort, "limit": limit, "offset": offset,
        "total": sum(row["n"] for row in ranked), "episodes_total": len(ranked),
        "years": [{"year": year, "n": n} for year, n in sorted(years.items())],
        "episodes": [{"episode_id": row["episode_id"], "title": row["title"], "published": row["published"],
                      "page_url": row["page_url"], "n": row["n"], "hits": hits.get(row["episode_id"], [])}
                     for row in page],
    }


def _in_years(year: int | None, year_from: int | None, year_to: int | None) -> bool:
    if year_from is None and year_to is None:
        return True
    return year is not None and (year_from is None or year >= year_from) and (year_to is None or year <= year_to)


# FTS5's rank is bm25: more negative is a better match. Undated episodes sort last by date.
_SORT_KEYS = {
    "relevance": lambda row: (row["best"], -row["n"]),
    "mentions": lambda row: (-row["n"], row["best"]),
    "newest": lambda row: (row["published"] is None, _reverse(row["published"] or ""), row["best"]),
    "oldest": lambda row: (row["published"] is None, row["published"] or "", row["best"]),
}


def _reverse(text: str) -> tuple[int, ...]:
    """A sort key that orders strings descending inside an ascending sort."""
    return tuple(-ord(ch) for ch in text)


def _hits(conn, match: str, episode_ids: list[str], per_episode: int) -> dict[str, list[dict]]:
    """The best `per_episode` hits of each episode, in the order they are said."""
    if not episode_ids:
        return {}
    rows = conn.execute(_HITS_SQL.format(ids=",".join("?" * len(episode_ids))), (match, *episode_ids))
    hits: dict[str, list[dict]] = {ep: [] for ep in episode_ids}
    segments: dict[str, list] = {}  # each episode's segments, read once
    by_segment: dict[tuple[str, int], dict] = {}
    for row in rows.fetchall():  # best match first
        snippet, highlights, first = _snippet(row["marked"])
        if row["episode_id"] not in segments:
            segments[row["episode_id"]] = db.get_segments(conn, row["episode_id"])
        segment, inside = _segment_at(segments[row["episode_id"]], row, first)
        key = (row["episode_id"], segment["idx"] if segment else -1 - row["idx"])
        if key in by_segment:
            # Overlapping windows both hold the segment they share: one mention is one hit, and it
            # plays to the end of the later window, which is the one that carries on from it.
            by_segment[key]["end"] = max(by_segment[key]["end"], row["end"])
            continue
        found = hits[row["episode_id"]]
        if len(found) >= per_episode:
            continue
        start = segment["start"] if segment else row["start"]
        by_segment[key] = hit = {
            "start": start, "end": row["end"], "start_hms": fmt_ts(start),
            "window": row["idx"], "segment": segment["idx"] if segment else None,
            "snippet": snippet, "highlights": highlights,
            "speaker": _speaker_at(conn, row["episode_id"], segment, inside) if segment else None,
        }
        found.append(hit)
    for episode_id, found in hits.items():
        found.sort(key=lambda hit: hit["start"])
        for hit in found:
            hit["end_hms"] = fmt_ts(hit["end"])
            hit["clip_url"] = f"/api/clip?ep={episode_id}&start={hit['start']:.1f}&end={hit['end']:.1f}"
    return hits


def _snippet(marked: str) -> tuple[str, list[list[int]], int]:
    """A window's text with FTS5's match marks, cut to the words around its first match.

    Returns the snippet, the [start, end) character ranges to highlight in it, and where the
    first match starts in the whole window.
    """
    pieces = re.split(f"[{MARK[0]}{MARK[1]}]", marked)  # even pieces are plain, odd ones matched
    plain = "".join(pieces)
    ranges, pos = [], 0
    for i, piece in enumerate(pieces):
        if i % 2:
            ranges.append((pos, pos + len(piece)))
        pos += len(piece)
    first, first_end = ranges[0] if ranges else (0, 0)

    lo = max(0, first - SNIPPET_CHARS // 3)
    if lo:  # start on a whole word
        space = plain.find(" ", lo, first)
        lo = space + 1 if space != -1 else first
    hi = min(len(plain), lo + SNIPPET_CHARS)
    if hi < len(plain):  # end on a whole word, never inside the first match
        space = plain.rfind(" ", first_end, hi)
        hi = space if space != -1 else max(hi, first_end)
    lead, tail = ("…" if lo else ""), ("…" if hi < len(plain) else "")
    highlights = [[max(a, lo) - lo + len(lead), min(b, hi) - lo + len(lead)] for a, b in ranges if b > lo and a < hi]
    return lead + plain[lo:hi] + tail, highlights, first


def _speaker_at(conn, episode_id: str, segment, offset: int) -> str | None:
    """Who says character `offset` of a segment: their name, or None when nobody has been named."""
    row = conn.execute(
        "SELECT s.name, s.source FROM utterances u JOIN speakers s ON s.episode_id = u.episode_id AND s.idx = u.speaker "
        "WHERE u.episode_id = ? AND u.segment = ? AND u.from_char <= ? AND u.to_char > ?",
        (episode_id, segment["idx"], offset, offset)).fetchone()
    return f"{row['name']}{'?' if row['source'] == 'suggested' else ''}" if row and row["name"] else None


def _segment_at(segments: list, window, offset: int) -> tuple:
    """The Whisper segment that holds character `offset` of the window's text, and which of the
    segment's own characters that is; (None, 0) when there is none.

    chunk.py builds a window's text by joining its segments' texts with one space, so walking
    the segments inside the window's time range and adding up lengths finds the segment.
    `segments` is the whole episode's, in order.
    """
    found, begin, end = None, 0, 0
    for segment in segments[bisect_left(segments, window["start"], key=lambda seg: seg["start"]):]:
        if segment["end"] > window["end"]:
            break
        found, begin = segment, end
        end += len(segment["text"]) + 1
        if offset < end:
            break
    return found, max(0, offset - begin)
