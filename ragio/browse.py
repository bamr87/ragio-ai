"""The Episodes view's catalog: every episode with what it can be searched, filtered and grouped by.

SQLite only. An episode's summary (`index --summaries`) is three lines, "Summary:", "Themes:" and
"People:"; the themes and people are read from it here, as the model wrote them: near-duplicates
("memory", "human memory") and misspelt names are not joined yet (the explore plan's § 4.2.2).
Named voices and the sounds heard come from `ragio context`.
"""
from __future__ import annotations

import re
import sqlite3

_LINE = re.compile(r"^(Summary|Themes|People):\s*(.*)$", re.M)
_NOTE = re.compile(r"\s*\([^)]*\)\s*$")            # "Stuart Roosa (Smokey)" → "Stuart Roosa"
_NOBODY = re.compile(r"^(none\b|n/?a$|not named|unnamed)", re.I)
SOUND_LAYERS = ("sound", "line")                    # Laughter, Birdsong…; Phone-quality audio
MAX_ITEMS = 25                                      # a reply that lists more is not a list of themes


def parse_summary(text: str | None) -> dict:
    """{summary, themes, people} from a summary as `index --summaries` writes it. Text that is not
    in that form is all summary, with no themes or people."""
    text = (text or "").strip()
    found = {key: value.strip() for key, value in _LINE.findall(text)}
    if "Summary" not in found:
        return {"summary": text or None, "themes": [], "people": []}
    summary = text[text.index("Summary:") + len("Summary:"):]
    summary = re.split(r"^(?:Themes|People):", summary, flags=re.M)[0].strip()
    return {"summary": summary or None, "themes": _items(found.get("Themes", ""), lower=True),
            "people": [p for p in _items(found.get("People", "")) if not _NOBODY.match(p)]}


def _items(line: str, lower: bool = False) -> list[str]:
    out: dict[str, str] = {}
    for raw in re.split(r"[;,]", line):
        item = _NOTE.sub("", raw).strip(" .\"'")
        if lower:
            item = item.lower()
        if item and len(item) <= 80:
            out.setdefault(item.casefold(), item)
    return list(out.values())[:MAX_ITEMS]


def episodes(conn: sqlite3.Connection) -> list[dict]:
    """Every episode, newest first, with its summary's themes and people, its named voices and the
    sounds heard in it."""
    rows = conn.execute(
        "SELECT id, title, published, duration_sec, page_url, status, error, summary, "
        "EXISTS (SELECT 1 FROM context_runs c WHERE c.episode_id = episodes.id) AS has_context "
        "FROM episodes ORDER BY published DESC").fetchall()
    voices: dict[str, list[str]] = {}
    for row in conn.execute(
            "SELECT s.episode_id, s.name FROM speakers s JOIN context_runs c ON c.episode_id = s.episode_id "
            "WHERE s.name IS NOT NULL AND s.name != '' GROUP BY s.episode_id, s.name ORDER BY s.episode_id, MAX(s.seconds) DESC"):
        voices.setdefault(row["episode_id"], []).append(row["name"])
    sounds: dict[str, list[str]] = {}
    marks = ",".join("?" * len(SOUND_LAYERS))
    for row in conn.execute(
            f"SELECT s.episode_id, s.label FROM context_spans s JOIN context_runs c ON c.episode_id = s.episode_id "
            f"WHERE s.layer IN ({marks}) GROUP BY s.episode_id, s.label ORDER BY s.episode_id, s.label", SOUND_LAYERS):
        sounds.setdefault(row["episode_id"], []).append(row["label"])
    out = []
    for row in rows:
        ep = {k: row[k] for k in row.keys() if k != "summary"}
        out.append(ep | parse_summary(row["summary"]) | {
            "has_context": bool(row["has_context"]),
            "voices": voices.get(row["id"], []),
            "sounds": sounds.get(row["id"], []),
        })
    return out
