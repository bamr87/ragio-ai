"""Stage 3 — turn fine-grained Whisper segments into retrieval windows (child nodes).

Whisper emits 2–10 s segments: too small to embed meaningfully on their own.
We merge consecutive segments into ~220-word / ≤120 s windows, overlapping by
one segment so a thought split across a boundary is still retrievable.

Parent → child:  episode  →  window[idx] (start, end)  →  segments (exact words)

Material the ad server inserted into the file at download (`ragio repeats`, docs/adr/0006) is in
no window, so search and answers never meet it. The episode's own material on either side of it
is a separate `part`: no window spans the cut, and retrieval never joins windows across it.

    python -m ragio chunk
"""
from __future__ import annotations

from . import config, db, jobs, repeats


def build_windows(segments: list[dict], target_words: int = config.WINDOW_TARGET_WORDS,
                  max_seconds: float = config.WINDOW_MAX_SECONDS,
                  overlap: int = config.WINDOW_OVERLAP_SEGMENTS) -> list[dict]:
    windows: list[dict] = []
    i = 0
    n = len(segments)
    while i < n:
        j = i
        words = 0
        start = segments[i]["start"]
        while j < n:
            seg_words = len(segments[j]["text"].split())
            too_long = segments[j]["end"] - start > max_seconds
            if j > i and (words + seg_words > target_words or too_long):
                break
            words += seg_words
            j += 1
        chunk = segments[i:j]
        windows.append({
            "idx": len(windows),
            "start": chunk[0]["start"],
            "end": chunk[-1]["end"],
            "text": " ".join(s["text"] for s in chunk).strip(),
        })
        if j >= n:
            break
        i = max(j - overlap, i + 1)  # step back `overlap` segments, always make progress
    return windows


def own_parts(segments: list[dict], cut: set[int]) -> list[list[dict]]:
    """The segments that are the episode's own, in runs: a segment whose idx is in `cut` ends one."""
    parts: list[list[dict]] = [[]]
    for seg in segments:
        if seg["idx"] in cut:
            if parts[-1]:
                parts.append([])
        else:
            parts[-1].append(seg)
    return [part for part in parts if part]


def windows_for(segments: list[dict], cut: set[int] = frozenset()) -> list[dict]:
    """The windows of an episode, numbered through, each with the `part` it belongs to."""
    out: list[dict] = []
    for part, run in enumerate(own_parts(segments, cut)):
        for w in build_windows(run):
            out.append(w | {"idx": len(out), "part": part})
    return out


def chunk_pending() -> None:
    with db.tx() as conn:
        todo = db.episodes_with_status(conn, "transcribed")
    print(f"chunk: {len(todo)} episodes")
    with jobs.track("chunk", len(todo)) as job:
        for ep in todo:
            job.item(ep["id"], ep["title"])
            with db.tx() as conn:
                segs = [dict(r) for r in conn.execute(
                    'SELECT idx, start, "end", text FROM segments WHERE episode_id=? ORDER BY idx', (ep["id"],))]
                cut = repeats.inserted_segments(conn, ep["id"], segs)
                wins = windows_for(segs, cut)
                conn.execute("DELETE FROM windows WHERE episode_id=?", (ep["id"],))
                conn.executemany(
                    'INSERT INTO windows (episode_id, idx, start, "end", text, part) VALUES (?,?,?,?,?,?)',
                    [(ep["id"], w["idx"], w["start"], w["end"], w["text"], w["part"]) for w in wins],
                )
                db.set_status(conn, ep["id"], "chunked")
            left_out = sum(s["end"] - s["start"] for s in segs if s["idx"] in cut)
            print(f"  ✓ {ep['title'][:60]}  {len(segs)} segments → {len(wins)} windows"
                  + (f", {left_out:.0f} s inserted at download left out" if cut else ""))
            job.advance()
