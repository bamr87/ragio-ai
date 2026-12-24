"""Where the archive stands: the overview behind the UI's Pipeline view (GET /api/pipeline).

Episodes per status, how many wait for each step, how fast transcription goes and when it
will be done, the runs in progress and the last few, and the settings the steps run with.
SQLite and the transcript files only: it answers with Qdrant and Ollama down, and must not
import LlamaIndex.
"""
from __future__ import annotations

import os
import time
from urllib.parse import urlsplit, urlunsplit

from . import config, context, db, jobs

RATE_WINDOW = 6 * 3600.0  # transcription speed is measured over the episodes finished in the last 6 hours

# (group, label, environment variable, attribute of ragio.config)
SETTINGS = (
    ("Source", "Feed", "RAGIO_FEED_URL", "FEED_URL"),
    ("Transcription", "Backend", "RAGIO_WHISPER_BACKEND", "WHISPER_BACKEND"),
    ("Transcription", "Whisper model", "RAGIO_WHISPER_MODEL", "WHISPER_MODEL"),
    ("Transcription", "Precision", "RAGIO_WHISPER_COMPUTE", "WHISPER_COMPUTE"),
    ("Transcription", "Apple Silicon model", "RAGIO_WHISPER_MLX_REPO", "WHISPER_MLX_REPO"),
    ("Transcription", "whisper.cpp program", "RAGIO_WHISPERCPP_BIN", "WHISPERCPP_BIN"),
    ("Transcription", "whisper.cpp model", "RAGIO_WHISPERCPP_MODEL", "WHISPERCPP_MODEL"),
    ("Transcription", "whisper.cpp voice detector", "RAGIO_WHISPERCPP_VAD_MODEL", "WHISPERCPP_VAD_MODEL"),
    ("Transcription", "whisper.cpp threads", "RAGIO_WHISPERCPP_THREADS", "WHISPERCPP_THREADS"),
    ("Transcription", "whisper.cpp word times moved earlier by (seconds)", "RAGIO_WHISPERCPP_SHIFT", "WHISPERCPP_SHIFT"),
    ("Speakers and sound", "Threads", "RAGIO_CONTEXT_THREADS", "CONTEXT_THREADS"),
    ("Speakers and sound", "Voice threshold", "RAGIO_VOICE_THRESHOLD", "VOICE_THRESHOLD"),
    ("Speakers and sound", "Known voices", "RAGIO_KNOWN_VOICES", "KNOWN_VOICES"),
    ("Passages", "Words per passage", "RAGIO_WINDOW_WORDS", "WINDOW_TARGET_WORDS"),
    ("Passages", "Longest passage (seconds)", "RAGIO_WINDOW_SECONDS", "WINDOW_MAX_SECONDS"),
    ("Passages", "Overlap (segments)", "RAGIO_WINDOW_OVERLAP", "WINDOW_OVERLAP_SEGMENTS"),
    ("Index", "Qdrant", "QDRANT_URL", "QDRANT_URL"),
    ("Index", "Passage collection", "RAGIO_SEGMENT_COLLECTION", "SEGMENT_COLLECTION"),
    ("Index", "Summary collection", "RAGIO_EPISODE_COLLECTION", "EPISODE_COLLECTION"),
    ("Index", "Embedding model", "RAGIO_EMBED_MODEL", "EMBED_MODEL"),
    ("Index", "Words and meaning (hybrid)", "RAGIO_HYBRID", "HYBRID"),
    ("Answers", "Ollama", "OLLAMA_URL", "OLLAMA_URL"),
    ("Answers", "Model", "RAGIO_LLM_MODEL", "LLM_MODEL"),
    ("Answers", "Context (tokens)", "RAGIO_LLM_CONTEXT", "LLM_CONTEXT"),
    ("Answers", "Passages by meaning", "RAGIO_TOP_K", "TOP_K"),
    ("Answers", "Passages by words", "RAGIO_SPARSE_TOP_K", "SPARSE_TOP_K"),
    ("Answers", "Neighbours added", "RAGIO_NEIGHBORS", "NEIGHBOR_WINDOWS"),
    ("Answers", "Episode routing", "RAGIO_ROUTING", "ROUTING"),
    ("Answers", "Episodes routed to", "RAGIO_ROUTE_EPISODES", "ROUTE_EPISODES"),
    ("Deep listen", "Backend", "RAGIO_AUDIO_BACKEND", "AUDIO_LLM_BACKEND"),
    ("Deep listen", "Endpoint", "RAGIO_AUDIO_URL", "AUDIO_LLM_URL"),
    ("Deep listen", "Model", "RAGIO_AUDIO_MODEL", "AUDIO_LLM_MODEL"),
    ("Runs", "Start steps from the page", "RAGIO_JOBS", "JOBS"),
)


def _shown(value: object) -> str:
    """A setting as the page shows it. A URL's user and password never leave the server."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    text = str(value)
    if "://" in text:
        parts = urlsplit(text)
        if parts.username or parts.password:
            host = parts.hostname or ""
            text = urlunsplit(parts._replace(netloc=f"•••@{host}{f':{parts.port}' if parts.port else ''}"))
    return text


def settings() -> list[dict]:
    return [{"group": group, "label": label, "env": env, "value": _shown(getattr(config, attr)), "set": env in os.environ}
            for group, label, env, attr in SETTINGS]


def transcription_rate(finished: list[tuple[float, float]], now: float) -> dict | None:
    """Speed from (finished at, seconds of audio) of recent transcripts, oldest first.

    Each episode is timed from the one before it finished; a gap longer than twice the episode
    (or 10 minutes more) means nothing was running then, and is left out rather than slowing the
    average. None until two episodes have finished inside the window."""
    recent = [item for item in finished if now - item[0] <= RATE_WINDOW]
    audio = wall = 0.0
    counted = 0
    for (before, _), (at, seconds) in zip(recent, recent[1:]):
        gap = at - before
        if seconds > 0 and 0 < gap <= seconds * 2 + 600:
            audio += seconds
            wall += gap
            counted += 1
    if not counted or wall <= 0:
        return None
    return {"speed": audio / wall, "episodes": counted, "per_hour": counted / wall * 3600, "since": recent[0][0]}


def _finished_transcripts(conn, now: float) -> list[tuple[float, float]]:
    """(modified at, the feed's length of the episode) of the transcripts written in the window."""
    found: list[tuple[float, str]] = []
    try:
        with os.scandir(config.TRANSCRIPT_DIR) as entries:
            for entry in entries:
                if entry.name.endswith(".json"):
                    mtime = entry.stat().st_mtime
                    if now - mtime <= RATE_WINDOW:
                        found.append((mtime, entry.name[:-5]))
    except FileNotFoundError:
        return []
    if not found:
        return []
    lengths = dict(conn.execute(
        f"SELECT id, duration_sec FROM episodes WHERE id IN ({','.join('?' * len(found))})", [i for _, i in found]).fetchall())
    return sorted((mtime, float(lengths.get(i) or 0)) for mtime, i in found)


def feed_scale(conn) -> float:
    """How much longer the audio files are than the feed says (the feed's lengths leave out the ads),
    measured on the episodes whose audio has been scanned; 1 until one has."""
    files, feed = conn.execute(
        "SELECT COALESCE(SUM(r.duration), 0), COALESCE(SUM(e.duration_sec), 0) FROM context_runs r "
        "JOIN episodes e ON e.id = r.episode_id WHERE e.duration_sec > 0").fetchone()
    return files / feed if files > 0 and feed > 0 else 1.0


def overview(control: str | None = None, now: float | None = None) -> dict:
    """Everything the Pipeline view shows. `control` says why this request may not start steps (None: it may)."""
    now = time.time() if now is None else now
    jobs.reap()
    with db.tx() as conn:
        by_status = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM episodes GROUP BY status")}
        scale = feed_scale(conn)
        left = conn.execute("SELECT COUNT(*), COALESCE(SUM(duration_sec), 0) FROM episodes WHERE status='downloaded'").fetchone()
        left = (left[0], left[1] * scale)
        with_context = conn.execute(
            "SELECT COUNT(*) FROM context_runs WHERE version=?", (context.DERIVE_VERSION,)).fetchone()[0]
        needs_context = {r[0] for r in conn.execute(
            "SELECT id FROM episodes e WHERE EXISTS (SELECT 1 FROM segments s WHERE s.episode_id = e.id) "
            "AND NOT EXISTS (SELECT 1 FROM context_runs r WHERE r.episode_id = e.id AND r.version = ?)",
            (context.DERIVE_VERSION,))}
        to_index = {r["id"] for r in db.episodes_to_index(conn)}
        to_chunk = {r["id"] for r in db.episodes_with_status(conn, "transcribed")}
        next_up = [dict(r) for r in conn.execute(
            "SELECT id, title, duration_sec FROM episodes WHERE status='downloaded' ORDER BY published LIMIT 3")]
        failed = [dict(r) for r in conn.execute(
            "SELECT id, title, error FROM episodes WHERE status='failed' ORDER BY updated_at DESC LIMIT 20")]
        busy = jobs.active(conn, now)
        away = jobs.elsewhere(conn, now, busy)
        recent = jobs.recent(conn, now)
        finished = [(at, seconds * scale) for at, seconds in _finished_transcripts(conn, now)]

    rate = None
    running = next((job for job in busy if job["stage"] == "transcribe" and job["busy"] > 0 and job["audio"] > 0), None)
    if running:  # a recorded run knows its own speed exactly
        rate = {"speed": running["audio"] / running["busy"], "episodes": running["done"],
                "per_hour": running["done"] / running["busy"] * 3600, "since": running["started"], "from": "run"}
    else:
        rate = transcription_rate(finished, now)
        if rate:
            rate["from"] = "files"
    if rate:
        rate["left_seconds"] = left[1]
        rate["eta"] = now + left[1] / rate["speed"] if rate["speed"] > 0 else None

    waiting = {"catalog": None, "download": by_status.get("catalogued", 0), "transcribe": left[0],
               "chunk": len(to_chunk), "context": len(needs_context), "index": len(to_index),
               "update": len(to_chunk | needs_context | to_index)}
    steps = []
    for step in jobs.steps():
        reason = control or jobs.blocked(step["name"], busy, away)
        steps.append({**step, "waiting": waiting.get(step["name"]), "blocked": reason})
    return {
        "now": now,
        "episodes": {"total": sum(by_status.values()), "by_status": by_status, "with_context": with_context,
                     "failed": failed},
        "transcription": {"left": left[0], "left_seconds": left[1], "next": next_up, "rate": rate},
        "running": busy,
        "elsewhere": away,
        "recent": recent,
        "steps": steps,
        "control": {"enabled": control is None, "reason": control},
        "settings": settings(),
    }
