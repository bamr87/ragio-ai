"""Stage 2c — material heard in many episodes, and which of it was inserted into the files at download.

    python -m ragio repeats [--dry-run]

The feed's ad server puts spots into each file as it is fetched, so a 2008 episode can open with
a 2026 phone ad. Those spots are transcribed like the rest, so search used to find them and an
answer could cite one (docs/adr/0006). This step finds them, and the show's own recurring
material (credits, underwriting, its ident) beside them.

Every transcript is compared with every other by shingles: runs of SHINGLE_WORDS words, lowercased
and without punctuation, so the same spot transcribed slightly differently still matches. A
shingle is common when COMMON_EPISODES episodes or more say it, and a segment is repeated when
common shingles cover REPEATED_SHARE of its words. Consecutive repeated segments make a
run, and each run is judged by when the episodes that say it were published:

  everywhere   the oldest and the newest third of the archive each hold WIDE_SHARE or more of them,
               as only something added to every file can be: inserted, if it lasts SEED_SECONDS
  of an era    the oldest or the newest third holds under ERA_SHARE of them, as credits, an
               underwriter or an old ident do: as produced
  unclear      anything between, or everywhere but too short to say alone

The ad slot then settles what the years cannot. A run between two inserted ones is inside the
slot; an unclear run beside an inserted one is part of it; and an unrepeated stretch of at most
FILL_SECONDS between two inserted runs (a spot heard in only a few files, the pause between two
spots) joins them. Every span keeps the rule that made it and what it was measured on.

Spans are stored in `repeats`. `chunk` leaves the inserted ones out of the passages, so search by
meaning, exact-word search and answers never see them, while the transcript keeps and labels
them. Spans as produced are only recorded.

Each run reads the whole archive again, which takes seconds: a new episode can make material in
older ones common. An episode whose inserted spans changed goes back to `transcribed`, so the next
`chunk` and `index` rebuild its passages. Nothing here needs Qdrant or Ollama; only `find` needs
numpy, and it imports it itself, so a reader of the spans needs SQLite alone.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field

from . import db, jobs
from .context import transcript_key

VERSION = 1
SHINGLE_WORDS = 8
COMMON_EPISODES = 10   # the plan's "repeated across 10+ episodes"
REPEATED_SHARE = 0.5
GAP_SECONDS = 8.0      # a pause or an unrepeated line this short does not end a run
FILL_SECONDS = 60.0
SEED_SECONDS = 15.0    # the show's own ident is heard everywhere too, but lasts under ten seconds
WIDE_SHARE, ERA_SHARE = 0.15, 0.05  # of an archive third, against the third an even spread gives
MIN_SECONDS = 6.0
SLOT_SHARE = 0.8       # an unclear run joins the slot beside it if its words are mostly heard at one

INSERTED, PRODUCED = "inserted", "produced"
# Why a span is what it is, strongest first, as the transcript and `ragio repeats` say it.
RULES = {
    INSERTED: {
        "everywhere": "heard in old and new episodes alike, as only something added to every file is",
        "inside a slot": "between two spots inserted at download",
        "beside a slot": "beside a spot inserted at download, too widely heard for one era, and mostly heard beside one",
    },
    PRODUCED: {
        "of an era": "heard only in episodes of one era, as credits and underwriting are",
        "not in a slot": "heard widely but briefly, and not beside a spot inserted at download",
    },
}
LABELS = {INSERTED: "Inserted at download", PRODUCED: "Recurring in the show"}

_WORD = re.compile(r"[a-z0-9']+")


def words(text: str) -> list[str]:
    """A segment's words as shingles compare them: "AT&T.com/Samsung" is at, t, com, samsung."""
    return _WORD.findall(text.lower().replace("’", "'"))


def _hash(shingle: str) -> int:
    """Stable across runs and machines, unlike hash(); 64 bits keeps collisions out of millions."""
    return int.from_bytes(hashlib.blake2b(shingle.encode(), digest_size=8).digest(), "little", signed=True)


@dataclass
class _Run:
    first: int                      # positions in the episode's segment list
    last: int
    start: float
    end: float
    kind: str                       # everywhere | of an era | unclear
    at: list = field(default_factory=list)  # index arrays into the shingles: the common ones it holds...
    segs: list = field(default_factory=list)  # ...for each of these positions in the segment list
    origin: str | None = None
    rule: str | None = None


def find(episodes: list[dict]) -> dict[str, list[dict]]:
    """{episode id: [span]} for episodes {id, published, segments: [{idx, start, end, text}]}.

    A span is {start, end, first_segment, last_segment, origin, rule, episodes, first_year,
    last_year, filled}: `episodes` says how many episodes share its words, the years are those of
    the first and the last of them (medians over its shingles), and `filled` is the seconds of
    unrepeated material it took in between two inserted runs.
    """
    import numpy as np  # installed with faster-whisper

    n = len(episodes)
    dated = sorted((ep["published"], i) for i, ep in enumerate(episodes) if ep.get("published"))
    era = np.ones(n, dtype=np.int8)   # an undated episode counts in neither third
    for rank, (_, i) in enumerate(dated):
        era[i] = 0 if rank < len(dated) / 3 else 2 if rank >= 2 * len(dated) / 3 else 1
    year = [int(ep["published"][:4]) if (ep.get("published") or "")[:4].isdigit() else None for ep in episodes]
    year_lo = np.array([y if y is not None else 9999 for y in year], dtype=np.int32)
    year_hi = np.array([y if y is not None else 0 for y in year], dtype=np.int32)

    hashes, owners = [], []
    for ep in episodes:
        said: list[str] = []
        owner: list[int] = []
        for pos, seg in enumerate(ep["segments"]):
            found = words(seg["text"])
            said += found
            owner += [pos] * len(found)
        count = max(0, len(said) - SHINGLE_WORDS + 1)
        hashes.append(np.array([_hash(" ".join(said[p:p + SHINGLE_WORDS])) for p in range(count)], dtype=np.int64))
        owners.append(np.array(owner, dtype=np.int64))  # the segment of every word; shingle p starts at word p
    sizes = [len(h) for h in hashes]
    if not sum(sizes):
        return {}
    shingles = np.concatenate(hashes)
    of_episode = np.repeat(np.arange(n), sizes)
    offsets = np.concatenate([[0], np.cumsum(sizes)])

    # Per distinct shingle: how many episodes say it, how they spread over the archive, their years.
    pairs = np.unique(np.stack([shingles, of_episode]), axis=1)
    distinct, begins, counts = np.unique(pairs[0], return_index=True, return_counts=True)
    eps = pairs[1]
    old = np.add.reduceat((era[eps] == 0).astype(np.int64), begins) / counts
    new = np.add.reduceat((era[eps] == 2).astype(np.int64), begins) / counts
    lo = np.minimum.reduceat(year_lo[eps], begins)
    hi = np.maximum.reduceat(year_hi[eps], begins)
    where = np.searchsorted(distinct, shingles)
    heard_in, old, new, lo, hi = counts[where], old[where], new[where], lo[where], hi[where]
    common = heard_in >= COMMON_EPISODES

    # First every episode's runs, and the spots plain from the years alone: those heard everywhere
    # and what lies between two of them.
    all_runs: list[list[_Run]] = []
    at_slot = np.zeros(len(shingles), dtype=bool)
    for e, ep in enumerate(episodes):
        runs = _runs(ep["segments"], offsets[e], owners[e], sizes[e], common, old, new)
        _decide(runs)
        for i, run in enumerate(runs):
            if run.origin == INSERTED or _touches(runs, i):
                for at in run.at:
                    at_slot[at] = True
        all_runs.append(runs)
    # How often each shingle is heard at a slot: an ad's tail is beside its spot in nearly every file,
    # the show's ident only where the pre-roll happens to end right before it.
    slot_share = (np.bincount(where, weights=at_slot.astype(np.float64), minlength=len(distinct))
                  / np.bincount(where, minlength=len(distinct)))[where]

    out: dict[str, list[dict]] = {}
    for e, ep in enumerate(episodes):
        runs = _trim(all_runs[e], ep["segments"], lambda at: float(np.median(slot_share[at])) >= SLOT_SHARE)
        _decide(runs, lambda run: float(np.median(slot_share[np.concatenate(run.at)])) >= SLOT_SHARE)
        spans = _spans(runs, ep["segments"])
        for span, held in spans:
            at = np.concatenate(held)
            first, last = int(np.median(lo[at])), int(np.median(hi[at]))
            span |= {"episodes": int(np.median(heard_in[at])),
                     "first_year": first if first != 9999 else None, "last_year": last if last else None}
        if spans:
            out[ep["id"]] = [span for span, _ in spans]
    return out


def _runs(segs: list[dict], base: int, owner, count: int, common, old, new) -> list[_Run]:
    """An episode's repeated segments in runs of one kind: `base` is where its shingles start in the
    archive's, `owner` the segment of each of its words."""
    import numpy as np  # installed with faster-whisper

    if not count:
        return []
    mine = common[base:base + count]
    # A word is repeated when a common shingle covers it, so the last line of a spot counts too,
    # though every shingle that starts in it runs on into whatever each file has next.
    edges = np.zeros(len(owner) + 1, dtype=np.int64)
    starts = np.nonzero(mine)[0]
    np.add.at(edges, starts, 1)
    np.add.at(edges, starts + SHINGLE_WORDS, -1)
    covered = np.cumsum(edges[:-1]) > 0
    total = np.bincount(owner, minlength=len(segs))
    shared = np.bincount(owner, weights=covered.astype(np.float64), minlength=len(segs))
    runs: list[_Run] = []
    for pos in np.nonzero((total > 0) & (shared >= REPEATED_SHARE * total))[0]:
        first_word, last_word = np.searchsorted(owner, pos, "left"), np.searchsorted(owner, pos, "right") - 1
        # When the segment was heard is told by the common shingles that start in it: those that
        # only run into it belong as much to the line before, which may be another spot or the
        # show's own. A line too short to start one has only those to go by.
        a, b = first_word, min(last_word, count - 1) + 1
        at = base + a + np.nonzero(mine[a:b])[0] if a < b else np.zeros(0, dtype=np.int64)
        if not at.size:
            a = max(0, first_word - SHINGLE_WORDS + 1)
            at = base + a + np.nonzero(mine[a:b])[0]
        kind = _kind(float(np.median(old[at])), float(np.median(new[at])))
        seg = segs[pos]
        if runs and runs[-1].kind == kind and seg["start"] - runs[-1].end <= GAP_SECONDS:
            run = runs[-1]
            run.last, run.end = int(pos), max(run.end, seg["end"])
            run.at.append(at)
            run.segs.append(int(pos))
        else:
            runs.append(_Run(int(pos), int(pos), seg["start"], seg["end"], kind, [at], [int(pos)]))
    for run in runs:
        if run.kind == "everywhere" and run.end - run.start < SEED_SECONDS:
            run.kind = "unclear"  # too short to tell an inserted spot from the show's own ident
        if run.kind == "everywhere":
            run.origin, run.rule = INSERTED, "everywhere"
    return runs


def _trim(runs: list[_Run], segs: list[dict], at_slots) -> list[_Run]:
    """Take off each spot's first and last lines while what they say is mostly heard away from any
    slot: the show's ident, heard in files of every age, runs straight on from a pre-roll that ends
    right before it. What is taken off is decided again, as the unclear material it is."""
    out: list[_Run] = []
    for run in runs:
        if run.origin != INSERTED or len(run.segs) < 2:
            out.append(run)
            continue
        keep = [i for i, at in enumerate(run.at) if at_slots(at)]
        if not keep:
            out.append(run)
            continue
        a, b = keep[0], keep[-1] + 1
        pieces = [(run.segs[:a], run.at[:a], None), (run.segs[a:b], run.at[a:b], run.rule), (run.segs[b:], run.at[b:], None)]
        for positions, held, rule in pieces:
            if positions:
                out.append(_Run(positions[0], positions[-1], segs[positions[0]]["start"], max(segs[i]["end"] for i in positions),
                                run.kind if rule else "unclear", list(held), list(positions), INSERTED if rule else None, rule))
    return out


def _kind(old: float, new: float) -> str:
    if old >= WIDE_SHARE and new >= WIDE_SHARE:
        return "everywhere"
    return "of an era" if old < ERA_SHARE or new < ERA_SHARE else "unclear"


def _touches(runs: list[_Run], i: int) -> tuple[bool, ...]:
    """(an inserted run ends just before run i, one starts just after it), or () when neither."""
    run = runs[i]
    before = i > 0 and runs[i - 1].origin == INSERTED and run.start - runs[i - 1].end <= GAP_SECONDS
    after = i + 1 < len(runs) and runs[i + 1].origin == INSERTED and runs[i + 1].start - run.end <= GAP_SECONDS
    return (before, after) if before or after else ()


def _decide(runs: list[_Run], at_slots=None) -> None:
    """Put the undecided runs that the slot settles into it, until nothing changes: a run between two
    inserted ones, and (once `at_slots` can say which) an unclear one beside one, if what it says is
    mostly heard at a slot."""
    changed = True
    while changed:
        changed = False
        for i, run in enumerate(runs):
            if run.origin or not (near := _touches(runs, i)):
                continue
            if all(near):
                run.origin, run.rule, changed = INSERTED, "inside a slot", True
            elif at_slots and run.kind == "unclear" and at_slots(run):
                run.origin, run.rule, changed = INSERTED, "beside a slot", True


def _spans(runs: list[_Run], segs: list[dict]) -> list[tuple[dict, list]]:
    """Join neighbouring runs of one origin into spans: [(span, its shingles)]. Runs still undecided
    are the show's own."""
    order = {origin: list(rules) for origin, rules in RULES.items()}
    out: list[tuple[dict, list]] = []
    for run in runs:
        if not run.origin:
            run.origin, run.rule = PRODUCED, "of an era" if run.kind == "of an era" else "not in a slot"
        last = out[-1][0] if out else None
        gap = run.start - last["end"] if last else None
        if last and last["origin"] == run.origin and gap <= (FILL_SECONDS if run.origin == INSERTED else GAP_SECONDS):
            last["end"], last["last_segment"] = max(last["end"], run.end), segs[run.last]["idx"]
            last["filled"] = round(last["filled"] + (gap if gap > GAP_SECONDS else 0.0), 2)
            last["rule"] = "+".join(sorted({*last["rule"].split("+"), run.rule}, key=order[run.origin].index))
            out[-1][1].extend(run.at)
        else:
            out.append(({"start": run.start, "end": run.end, "first_segment": segs[run.first]["idx"],
                         "last_segment": segs[run.last]["idx"], "origin": run.origin, "rule": run.rule,
                         "filled": 0.0}, list(run.at)))
    return [(span, held) for span, held in out if span["end"] - span["start"] >= MIN_SECONDS]


# --- storage ------------------------------------------------------------------------------------------

def store(conn: sqlite3.Connection, episodes: list[dict], found: dict[str, list[dict]]) -> list[str]:
    """Replace every span with `found`, and send back to `transcribed` each chunked or indexed episode
    whose inserted spans changed, so its passages are rebuilt. Returns those episodes' ids."""
    def inserted(rows) -> dict[str, set]:
        out: dict[str, set] = {}
        for row in rows:
            out.setdefault(row["episode_id"], set()).add((row["first_segment"], row["last_segment"], row["transcript_key"]))
        return out

    before = inserted(conn.execute(
        "SELECT episode_id, first_segment, last_segment, transcript_key FROM repeats WHERE origin=?", (INSERTED,)))
    rows = []
    for ep in episodes:
        key = transcript_key(ep["segments"])
        rows += [{"episode_id": ep["id"], "transcript_key": key, **span} for span in found.get(ep["id"], ())]
    after = inserted(row for row in rows if row["origin"] == INSERTED)
    conn.execute("DELETE FROM repeats")
    conn.executemany(
        'INSERT INTO repeats (episode_id, start, "end", first_segment, last_segment, origin, rule, episodes, '
        "first_year, last_year, filled, transcript_key, version) "
        "VALUES (:episode_id, :start, :end, :first_segment, :last_segment, :origin, :rule, :episodes, "
        ":first_year, :last_year, :filled, :transcript_key, %d)" % VERSION, rows)
    changed = sorted(ep for ep in set(before) | set(after) if before.get(ep, set()) != after.get(ep, set()))
    reset = []
    for ep in changed:
        row = conn.execute("SELECT status FROM episodes WHERE id=?", (ep,)).fetchone()
        if row and row["status"] in ("chunked", "indexed"):
            db.set_status(conn, ep, "transcribed")
            reset.append(ep)
    return reset


def spans(conn: sqlite3.Connection, episode_id: str, segments: list) -> list[dict]:
    """The episode's spans, each with its `label` and the `why` of its rule; none when they were found
    in another transcript of it than `segments`."""
    key = transcript_key(segments)
    out = []
    for row in conn.execute(
            'SELECT start, "end", first_segment, last_segment, origin, rule, episodes, first_year, last_year, filled '
            "FROM repeats WHERE episode_id=? AND transcript_key=? ORDER BY start", (episode_id, key)):
        span = dict(row)
        span |= {"label": LABELS[span["origin"]],
                 "why": "; ".join(RULES[span["origin"]].get(rule, rule) for rule in span["rule"].split("+"))}
        out.append(span)
    return out


def inserted_segments(conn: sqlite3.Connection, episode_id: str, segments: list) -> set[int]:
    """The idx of every segment of `segments` inside material inserted at download."""
    return {seg["idx"] for span in spans(conn, episode_id, segments) if span["origin"] == INSERTED
            for seg in segments if span["first_segment"] <= seg["idx"] <= span["last_segment"]}


# --- the stage ----------------------------------------------------------------------------------------

def find_repeats(dry_run: bool = False) -> dict:
    """Find the spans across every transcribed episode and store them (unless `dry_run`)."""
    with db.tx() as conn:
        episodes = [dict(row) for row in conn.execute(
            "SELECT id, title, published FROM episodes e WHERE EXISTS (SELECT 1 FROM segments s WHERE s.episode_id = e.id) "
            "ORDER BY published, id")]
        for ep in episodes:
            ep["segments"] = [dict(row) for row in db.get_segments(conn, ep["id"])]
    print(f"repeats: {len(episodes)} transcribed episodes (spans by the rules they took in)")
    with jobs.track("repeats", len(episodes), {"dry_run": dry_run}) as job:
        job.item("archive", f"all {len(episodes)} transcripts")
        found = find(episodes)
        summary = summarise(found)
        for origin in (INSERTED, PRODUCED):
            part = summary[origin]
            rules = ", ".join(f"{rule} {n}" for rule, n in part["rules"].items())
            print(f"  {LABELS[origin].lower()}: {part['spans']} spans in {part['episodes']} episodes, "
                  f"{part['seconds'] / 3600:.1f} h ({rules or 'none'})")
        if dry_run:
            print("  dry run: nothing stored")
            summary["reset"] = []
        else:
            with db.tx() as conn:
                summary["reset"] = store(conn, episodes, found)
            if summary["reset"]:
                print(f"  {len(summary['reset'])} episodes back to transcribed, their inserted material changed: "
                      "`python -m ragio update` rebuilds their passages without it")
        job.advance(count=len(episodes), message=f"{summary[INSERTED]['spans']} inserted spans, "
                    f"{summary[INSERTED]['seconds'] / 3600:.1f} h; {len(summary['reset'])} episodes to split again")
    return summary


def summarise(found: dict[str, list[dict]]) -> dict:
    out = {}
    for origin in (INSERTED, PRODUCED):
        mine = [span for spans in found.values() for span in spans if span["origin"] == origin]
        rules = {rule: sum(rule in span["rule"].split("+") for span in mine) for rule in RULES[origin]}
        out[origin] = {"spans": len(mine), "episodes": sum(any(s["origin"] == origin for s in spans) for spans in found.values()),
                       "seconds": round(sum(s["end"] - s["start"] for s in mine), 1),
                       "rules": {rule: n for rule, n in rules.items() if n}}
    return out
