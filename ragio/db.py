"""SQLite catalog: the pipeline's source of truth and the 'parent' docstore.

Qdrant only holds vectors + light metadata. The full text of every window and
segment lives here, so parent/neighbor expansion never depends on the vector DB.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from typing import Iterator

from . import config

log = logging.getLogger("ragio.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
    id            TEXT PRIMARY KEY,      -- stable short id derived from the feed GUID
    guid          TEXT UNIQUE,
    title         TEXT NOT NULL,
    published     TEXT,                  -- ISO date
    description   TEXT,
    page_url      TEXT,
    audio_url     TEXT,
    duration_sec  INTEGER,
    audio_path    TEXT,
    status        TEXT NOT NULL DEFAULT 'catalogued',  -- catalogued|downloaded|transcribed|chunked|indexed|failed
    error         TEXT,
    summary       TEXT,                  -- LLM-generated (phase 2)
    updated_at    TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS segments (   -- raw Whisper segments (fine-grained timestamps)
    episode_id TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    start      REAL NOT NULL,
    "end"      REAL NOT NULL,
    text       TEXT NOT NULL,
    PRIMARY KEY (episode_id, idx)
);
CREATE TABLE IF NOT EXISTS windows (    -- child nodes: merged ~200-word timestamp windows
    episode_id TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    start      REAL NOT NULL,
    "end"      REAL NOT NULL,
    text       TEXT NOT NULL,
    PRIMARY KEY (episode_id, idx)
);
CREATE INDEX IF NOT EXISTS windows_ep ON windows(episode_id, idx);
"""

# Exact-word search (ragio/textsearch.py, docs/adr/0002): an FTS5 index over the windows' text.
# It is an external-content table, so the text is stored once, in `windows`, and the triggers
# keep the index in step with every insert, delete and update, whichever stage or tool made it.
# `porter` lets "placebos" find "placebo"; `remove_diacritics` lets "cafe" find "café".
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS windows_fts USING fts5(
    text, content='windows', content_rowid='rowid', tokenize='porter unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS windows_fts_insert AFTER INSERT ON windows BEGIN
    INSERT INTO windows_fts(rowid, text) VALUES (new.rowid, new.text);
END;
CREATE TRIGGER IF NOT EXISTS windows_fts_delete AFTER DELETE ON windows BEGIN
    INSERT INTO windows_fts(windows_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
END;
CREATE TRIGGER IF NOT EXISTS windows_fts_update AFTER UPDATE ON windows BEGIN
    INSERT INTO windows_fts(windows_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
    INSERT INTO windows_fts(rowid, text) VALUES (new.rowid, new.text);
END;
"""
FTS_VERSION = 1  # PRAGMA user_version once the index exists and holds every window

_fts_error: str | None = None  # why this SQLite build cannot index, once that is known


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _ensure_fts(conn)
    return conn


def _ensure_fts(conn: sqlite3.Connection) -> None:
    """Create the search index once per database and fill it from the windows already there.

    A database chunked before the index existed has windows and no index rows, so the first
    connection after the upgrade rebuilds it; `user_version` records that this is done. A SQLite
    built without FTS5 keeps working without the index: search says why (`fts_error`).
    """
    global _fts_error
    if _fts_error or conn.execute("PRAGMA user_version").fetchone()[0] >= FTS_VERSION:
        return
    try:
        conn.executescript(f"BEGIN IMMEDIATE;{FTS_SCHEMA}"
                           "INSERT INTO windows_fts(windows_fts) VALUES ('rebuild');"
                           f"PRAGMA user_version = {FTS_VERSION}; COMMIT;")
    except sqlite3.OperationalError as exc:
        conn.rollback()
        if "no such module" not in str(exc):
            raise
        _fts_error = f"this SQLite build has no FTS5 ({exc})"
        log.warning("exact-word search is off: %s", _fts_error)


def fts_error() -> str | None:
    """Why exact-word search is unavailable in this process, or None when the index is usable."""
    return _fts_error


def rebuild_fts(conn: sqlite3.Connection) -> None:
    """Re-read every window into the search index (`python -m ragio find --rebuild`)."""
    conn.execute("INSERT INTO windows_fts(windows_fts) VALUES ('rebuild')")


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def set_status(conn: sqlite3.Connection, episode_id: str, status: str, error: str | None = None) -> None:
    conn.execute(
        "UPDATE episodes SET status=?, error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (status, error, episode_id),
    )


def episodes_with_status(conn: sqlite3.Connection, status: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM episodes WHERE status=? ORDER BY published", (status,)
    ).fetchall()


def get_episode(conn: sqlite3.Connection, episode_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM episodes WHERE id=?", (episode_id,)).fetchone()


def get_windows(conn: sqlite3.Connection, episode_id: str, lo: int, hi: int) -> list[sqlite3.Row]:
    """Inclusive index range [lo, hi] — used for neighbor expansion around a hit."""
    return conn.execute(
        'SELECT episode_id, idx, start, "end", text FROM windows '
        "WHERE episode_id=? AND idx BETWEEN ? AND ? ORDER BY idx",
        (episode_id, lo, hi),
    ).fetchall()


def get_segments(conn: sqlite3.Connection, episode_id: str, start: float = 0.0,
                 end: float = float("inf")) -> list[sqlite3.Row]:
    """The episode's Whisper segments that lie inside [start, end] seconds, in order."""
    return conn.execute(
        'SELECT idx, start, "end", text FROM segments '
        'WHERE episode_id=? AND start >= ? AND "end" <= ? ORDER BY idx',
        (episode_id, start, end),
    ).fetchall()


def episode_text(conn: sqlite3.Connection, episode_id: str) -> str:
    rows = conn.execute(
        "SELECT text FROM windows WHERE episode_id=? ORDER BY idx", (episode_id,)
    ).fetchall()
    return "\n".join(r["text"] for r in rows)
