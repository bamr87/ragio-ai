"""A tiny invented corpus for the offline tests: four episodes with segments and windows.

The sentences are made up for the tests (no Radiolab text). Windows are built by the real
`chunk.build_windows`, 12 words each, so a window holds two segments and overlaps the next by
one, the same shape the pipeline produces at full size:

    ep-placebo  windows [0,1] [1,2] [2,3] [3,4] [4,5] [5,6] [6,7]   (segment indexes)
    ep-will     windows [0,1] [1,2] [2,3]
    ep-memory   windows [0,1] [1,2] [2,3]
    ep-undated  window  [0]
"""
from __future__ import annotations

from ragio import chunk, db

EPISODES = [
    {"id": "ep-placebo", "title": "Placebo", "published": "2007-05-18",
     "page_url": "https://example.org/placebo", "duration_sec": 38, "segments": [
         (0, 4, "Welcome back to the lab today."),
         (4, 8, "We are asking about the placebo"),
         (8, 12, "effect and why sugar pills work."),
         (12, 16, "A doctor in Boston ran trials."),
         (16, 20, "Patients knew the pills were fake."),
         (20, 24, "They still felt better, he said."),
         (30, 34, "After the break, the café study."),  # a six-second pause before this one
         (34, 38, "Placebos even work on dogs."),
     ]},
    {"id": "ep-will", "title": "Free Will & Fate", "published": "2012-03-02",
     "page_url": "https://example.org/will", "duration_sec": 20, "segments": [
         (0, 5, "Do we really have free"),
         (5, 10, "will, or is it decided?"),
         (10, 15, "The placebo of choice, some say."),
         (15, 20, "Neurons fire before we know it."),
     ]},
    {"id": "ep-memory", "title": "Memory", "published": "2012-11-20", "page_url": "", "duration_sec": 20, "segments": [
        (0, 5, "Memory is a river, they said."),
        (5, 10, "Sleep helps it settle down."),
        (10, 15, "Without it, recall gets worse."),
        (15, 20, "Memory champions train for years."),
    ]},
    {"id": "ep-undated", "title": "Undated", "published": None, "page_url": None, "duration_sec": 4, "segments": [
        (0, 4, "A placebo with no date."),
    ]},
]


def seed(episodes: list[dict] = EPISODES, window_words: int = 12) -> None:
    """Write the episodes, their segments and their windows into the SQLite at config.DB_PATH."""
    with db.tx() as conn:
        for ep in episodes:
            conn.execute(
                "INSERT INTO episodes (id, title, published, page_url, duration_sec, audio_path, status) "
                "VALUES (?,?,?,?,?,?,?)",
                (ep["id"], ep["title"], ep["published"], ep["page_url"], ep.get("duration_sec"),
                 ep.get("audio_path"), ep.get("status", "indexed")))
            segments = [{"start": float(s), "end": float(e), "text": text} for s, e, text in ep["segments"]]
            conn.executemany(
                'INSERT INTO segments (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                [(ep["id"], i, seg["start"], seg["end"], seg["text"]) for i, seg in enumerate(segments)])
            conn.executemany(
                'INSERT INTO windows (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                [(ep["id"], w["idx"], w["start"], w["end"], w["text"])
                 for w in chunk.build_windows(segments, target_words=window_words)])
