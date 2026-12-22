"""Ragio-Lab — single-file FastAPI wrapper.

    uvicorn app:app --reload --port 8000

Endpoints
  GET  /                      the UI (static/index.html; its script and stylesheet under /static/)
  GET  /healthz               liveness: {"status":"ok"}; touches neither SQLite nor Qdrant
  GET  /readyz                readiness: SQLite + Qdrant checks → 200 "ok" or 503 "degraded"
  GET  /version               {"name","version","commit","built_at"}: release-please version, $GIT_SHA, $BUILT_AT
  GET  /api/capabilities      what this server is set up to do: deep listen, exact-word search
  GET  /api/episodes          catalog with pipeline status
  GET  /api/episodes/{id}     one episode + its windows (the retrieval units)
  GET  /api/episodes/{id}/transcript?format=json|txt|vtt|srt&words=true
                              the transcript as timestamped paragraphs (with word timings), or as a file
  GET  /api/episodes/{id}/audio
                              the downloaded episode audio; answers Range requests, so a player can seek
  GET  /api/find?q=           exact-word search (SQLite FTS5): works without Qdrant or Ollama
  GET  /api/search?q=         retrieval by meaning (grouped by episode, timestamps)
  POST /api/ask               {"question": ..., "cite": style?} → answer + sources (+ references)
  POST /api/ask/stream        same, as Server-Sent Events (sources first, then tokens)
  GET  /api/clip?ep&start&end MP3 clip cut from the episode (cached)
  POST /api/listen            {"episode_id","start","end","prompt"} → audio-native model answer
  GET  /api/pipeline          episodes per stage, speed and finish time, runs in progress and past, settings
  POST /api/jobs              {"stage", "options"} → start a pipeline step as a child process (202)
  POST /api/jobs/{id}/stop    stop a step the page started (202)
  GET  /api/jobs/{id}/log     the last lines of its output (text)

The two POSTs under /api/jobs are the only endpoints that change anything. They answer only a
page opened at localhost that sends X-Ragio-Control: 1 from its own origin, and only while
RAGIO_JOBS is on (docs/adr/0004-run-pipeline-steps-from-the-page.md).
"""
from __future__ import annotations

import json
import logging
import math
import mimetypes
import os
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from qdrant_client.http.exceptions import ApiException as QdrantApiError, UnexpectedResponse as QdrantResponseError

from ragio import __version__, cite, clips, config, db, index, jobs, pipeline, rag, textsearch, transcript

log = logging.getLogger("ragio.app")

# What "a dependency is down" looks like: refused or timed-out sockets (OSError covers
# ConnectionError and TimeoutError), httpx transport/status errors from Ollama and Qdrant's
# REST client, and Qdrant's own API errors (see _is_outage for its 4xx). Anything else is a
# bug and stays a 500.
DEPENDENCY_ERRORS: tuple[type[BaseException], ...] = (OSError, httpx.HTTPError, QdrantApiError)
try:  # llama-index-llms-ollama talks through the ollama client, which has its own error type
    from ollama import ResponseError as OllamaResponseError
    DEPENDENCY_ERRORS += (OllamaResponseError,)
except ImportError:  # pragma: no cover - ollama ships with llama-index-llms-ollama
    pass

STATIC = Path(__file__).resolve().parent / "static"  # beside this file: `uvicorn app:app` works from any directory


class RevalidatedStatic(StaticFiles):
    """The UI's script and stylesheet, revalidated on every load (a 304 when unchanged), so an
    upgrade never leaves yesterday's script running against today's API."""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(title="Ragio-Lab", version=__version__)
app.mount("/static", RevalidatedStatic(directory=STATIC), name="static")

# Probes (fleet standard UPS-BE-10, UPS-BE-11) are unauthenticated and never cached.
NO_STORE = {"Cache-Control": "no-store"}
QDRANT_PROBE_TIMEOUT = 1  # seconds: /readyz answers well inside 2 s when Qdrant is down


class AskRequest(BaseModel):
    question: str
    cite: Literal["text", "md", "bibtex", "json"] | None = None  # add `references` in this style


class ListenRequest(BaseModel):
    episode_id: str
    start: float
    end: float
    prompt: str = "Describe what you hear: who is speaking, the tone, and any music or sound design."


class JobRequest(BaseModel):
    stage: str
    options: dict[str, bool | int | str | None] = {}


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _probe_error(exc: Exception) -> str:
    """One short line saying why a readiness check failed."""
    lines = str(exc).strip().splitlines()
    reason = f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__
    return reason[:200]


def _check_db() -> str:
    try:
        with db.tx() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # any failure means not ready; the reason goes into the response
        return _probe_error(exc)
    return "ok"


def _check_qdrant() -> str:
    try:
        client = index.qdrant(timeout=QDRANT_PROBE_TIMEOUT)
        try:
            client.get_collections()
        finally:
            client.close()
    except Exception as exc:  # any failure means not ready; the reason goes into the response
        return _probe_error(exc)
    return "ok"


@app.get("/healthz")
def healthz() -> JSONResponse:
    """Liveness: the process answers. Touches no dependency."""
    return JSONResponse({"status": "ok"}, headers=NO_STORE)


@app.get("/readyz")
def readyz() -> JSONResponse:
    """Readiness: SQLite answers SELECT 1 and Qdrant lists its collections. Ollama is not checked."""
    checks = {"db": _check_db(), "qdrant": _check_qdrant()}
    ready = all(result == "ok" for result in checks.values())
    return JSONResponse({"status": "ok" if ready else "degraded", "checks": checks},
                        status_code=200 if ready else 503, headers=NO_STORE)


@app.get("/version")
def version() -> JSONResponse:
    """Build identity: the release-please version, plus the build's commit and time (null when unset)."""
    return JSONResponse({
        "name": "ragio-lab",
        "version": __version__,
        "commit": os.environ.get("GIT_SHA") or None,
        "built_at": os.environ.get("BUILT_AT") or None,
    }, headers=NO_STORE)


@app.get("/api/capabilities")
def capabilities() -> dict:
    """What this server is set up to do, for a client deciding which controls to offer.

    Read from configuration and the SQLite build, so it answers instantly and touches no service:
    `deep_listen` says an audio model is configured, not that it is running.
    """
    with db.tx():  # opening the database is what learns whether FTS5 is there
        pass
    return {
        "deep_listen": clips.listen_enabled(),
        "deep_listen_max_seconds": clips.MAX_LISTEN_SECONDS,
        "clip_max_seconds": clips.MAX_CLIP_SECONDS,
        "exact_word_search": db.fts_error() is None,
    }


@app.get("/api/episodes")
def episodes():
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT id, title, published, duration_sec, page_url, status, error, "
            "EXISTS (SELECT 1 FROM context_runs c WHERE c.episode_id = episodes.id) AS has_context "
            "FROM episodes ORDER BY published DESC"
        ).fetchall()
    return [{**dict(r), "has_context": bool(r["has_context"])} for r in rows]


@app.get("/api/episodes/{episode_id}")
def episode(episode_id: str):
    with db.tx() as conn:
        ep = db.get_episode(conn, episode_id)
        if not ep:
            raise HTTPException(404, "unknown episode")
        wins = db.get_windows(conn, episode_id, 0, 10**9)
    return {**{k: ep[k] for k in ep.keys() if k != "audio_path"},
            "windows": [{**dict(w), "start_hms": rag.fmt_ts(w["start"])} for w in wins]}


@app.get("/api/episodes/{episode_id}/transcript")
def episode_transcript(episode_id: str, format: Literal["json", "txt", "vtt", "srt"] = "json", words: bool = False):
    """The transcript as paragraphs of timestamped segments, or as a text or subtitle file.

    An episode that is not transcribed yet answers JSON with no paragraphs (its `status` says how
    far the pipeline got) and 404 for the file formats, which would otherwise be empty files.
    `words=true` adds Whisper's word timings to each segment that has them (JSON only). After
    `python -m ragio context`, segments and paragraphs name their `speaker` and `context` holds the
    speakers and what else is heard; before it, `context` is null.
    """
    doc = transcript.load(episode_id, words=words and format == "json")
    if doc is None:
        raise HTTPException(404, "unknown episode")
    if format == "json":
        return doc
    if not doc["paragraphs"]:
        raise HTTPException(404, f"episode {episode_id} has no transcript yet (status: {doc['episode']['status']})")
    return Response(transcript.render(doc, format), media_type=f"{transcript.MEDIA_TYPES[format]}; charset=utf-8")


@app.get("/api/episodes/{episode_id}/audio")
def episode_audio(episode_id: str) -> FileResponse:
    """The downloaded audio, the very file the transcript's timestamps were measured on.

    FileResponse answers Range requests, which is what lets a browser seek to a cited second
    without fetching the hour before it.
    """
    with db.tx() as conn:
        ep = db.get_episode(conn, episode_id)
    if ep is None:
        raise HTTPException(404, "unknown episode")
    path = Path(ep["audio_path"]) if ep["audio_path"] else None
    if path is None or not path.is_file():
        raise HTTPException(404, f"no audio on disk for episode {episode_id}: run `python -m ragio download`")
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "audio/mpeg")


@app.get("/api/find")
def find(q: str = Query(..., min_length=1, max_length=500),
         sort: Literal["relevance", "newest", "oldest", "mentions"] = "relevance",
         year_from: int | None = Query(None, ge=1900, le=2200),
         year_to: int | None = Query(None, ge=1900, le=2200),
         episode: str | None = None,
         limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0),
         per_episode: int = Query(5, ge=1, le=200)):
    """Exact-word search over the transcripts (see ragio/textsearch.py for the query syntax).

    Reads SQLite only, so it answers while Qdrant and Ollama are down. 400 for a query with
    nothing to look for; 501 when this SQLite build has no FTS5.
    """
    try:
        return textsearch.find(q, sort=sort, year_from=year_from, year_to=year_to, episode=episode,
                               limit=limit, offset=offset, per_episode=per_episode)
    except textsearch.QueryError as exc:
        raise HTTPException(400, str(exc)) from exc
    except textsearch.Unavailable as exc:
        raise HTTPException(501, str(exc)) from exc


def _is_outage(exc: Exception) -> bool:
    """Whether `exc` means a dependency is down. A Qdrant 4xx does not: Qdrant is up and refused
    the request (no such collection, malformed query), which is a setup mistake or a bug."""
    if isinstance(exc, QdrantResponseError) and exc.status_code is not None and exc.status_code < 500:
        return False
    return isinstance(exc, DEPENDENCY_ERRORS)


def _unavailable(exc: Exception) -> HTTPException:
    """A 503 whose detail names the dependency error, e.g. `ConnectionError: … refused`."""
    log.warning("dependency unavailable: %s", _probe_error(exc))
    return HTTPException(503, f"a dependency is unavailable: {_probe_error(exc)}")


@app.get("/api/search")
def search(q: str = Query(..., min_length=2)):
    try:
        return rag.search(q)
    except Exception as exc:
        if _is_outage(exc):
            raise _unavailable(exc) from exc
        raise


@app.post("/api/ask")
def ask(req: AskRequest):
    try:
        out = rag.ask(req.question)
    except Exception as exc:
        if _is_outage(exc):
            raise _unavailable(exc) from exc
        raise
    if req.cite:
        out["references"] = cite.references(out["sources"], req.cite)
    return out


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


@app.post("/api/ask/stream")
def ask_stream(req: AskRequest):
    # The 200 and headers are sent before rag.ask_stream runs, so a failure here cannot become
    # a status code: it becomes an `error` event, and the stream always ends with `done`.
    def gen():
        try:
            for event in rag.ask_stream(req.question):
                yield _sse(event)
                if event.get("type") == "done":
                    return
        except Exception as exc:  # the stream is already open: report every failure in-band
            log.warning("ask stream failed: %s", _probe_error(exc), exc_info=not _is_outage(exc))
            yield _sse({"type": "error", "message": _probe_error(exc)})
        yield _sse({"type": "done"})
    return StreamingResponse(gen(), media_type="text/event-stream")


def _check_window(start: float, end: float, max_seconds: int, what: str) -> None:
    """400 unless start and end are finite, start >= 0 and the window is 0–max_seconds long."""
    # NaN fails every comparison, so it would pass the length check below on its own.
    if not (math.isfinite(start) and math.isfinite(end)) or start < 0:
        raise HTTPException(400, "start and end must be finite numbers of seconds, start >= 0")
    if end <= start or end - start > max_seconds:
        raise HTTPException(400, f"{what} must be 0–{max_seconds} seconds long")


def _cut(episode_id: str, start: float, end: float, fmt: str = "mp3") -> Path:
    """clips.cut_clip, with its failures as HTTP errors: 404 no audio, 503 no ffmpeg, 502 ffmpeg failed."""
    try:
        return clips.cut_clip(episode_id, start, end, fmt=fmt)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except clips.FfmpegMissing as exc:
        raise HTTPException(503, str(exc)) from exc
    except clips.ClipError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/clip")
def clip(ep: str, start: float, end: float):
    _check_window(start, end, clips.MAX_CLIP_SECONDS, "clip")
    path = _cut(ep, start, end)
    return FileResponse(path, media_type="audio/mpeg", filename=path.name)


@app.post("/api/listen")
def listen(req: ListenRequest):
    """Ask the audio model about a clip: 501 when none is configured, 503 when it does not answer."""
    _check_window(req.start, req.end, clips.MAX_LISTEN_SECONDS, "deep-listen clips")
    wav = _cut(req.episode_id, req.start, req.end, fmt="wav")
    try:
        return {"answer": clips.listen(wav, req.prompt)}
    except NotImplementedError as exc:
        raise HTTPException(501, str(exc)) from exc
    except Exception as exc:
        if _is_outage(exc):
            raise _unavailable(exc) from exc
        raise


# --- the pipeline: watch it, and start and stop its steps ---------------------------------------------

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _control(request: Request) -> str | None:
    """Why this request may not start or stop steps, or None when it may.

    Only a page opened at a loopback name may: a server started with --host 0.0.0.0 still shows
    other machines the pipeline, but does not let them run it, and a DNS-rebinding page (whose Host
    is its own name) is refused too."""
    if not config.JOBS:
        return "Starting steps from the page is off (RAGIO_JOBS=0). Run them in a terminal."
    if request.url.hostname not in LOOPBACK:
        return "Steps can be started only from a page opened at localhost or 127.0.0.1 on this machine."
    return None


def _guard(request: Request) -> None:
    """403 unless the page may run steps and this request is the page's own: the custom header cannot be
    sent cross-site without a CORS preflight, which this server never grants, and the origin must match."""
    reason = _control(request)
    if reason:
        raise HTTPException(403, reason)
    if request.headers.get("x-ragio-control") != "1":
        raise HTTPException(403, "this request did not come from the Pipeline page (no X-Ragio-Control header)")
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "a page from another origin may not start or stop steps")


@app.get("/api/pipeline")
def pipeline_overview(request: Request) -> JSONResponse:
    """Where the archive stands. Reads SQLite and the transcript files only."""
    return JSONResponse(pipeline.overview(control=_control(request)), headers=NO_STORE)


@app.post("/api/jobs", status_code=202)
def start_job(req: JobRequest, request: Request) -> dict:
    """Start a step as `python -m ragio <stage> ...`: 422 for an unknown step or option, 409 when a run
    in progress is in the way. The job comes back `starting`; the step itself marks it `running`."""
    _guard(request)
    try:
        return jobs.launch(req.stage, req.options)
    except jobs.Refused as exc:
        raise HTTPException(422, str(exc)) from exc
    except jobs.Busy as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/jobs/{job_id}/stop", status_code=202)
def stop_job(job_id: int, request: Request) -> dict:
    """Ask a step the page started to stop. 404 for an unknown run, 409 for one that is not running or
    was started elsewhere (a terminal, a timer): stop that one where it runs."""
    _guard(request)
    try:
        return jobs.stop(job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except jobs.Busy as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/jobs/{job_id}/log")
def job_log(job_id: int, lines: int = Query(200, ge=1, le=2000)) -> PlainTextResponse:
    """The last lines of a run's output: only a run the page started keeps one."""
    with db.tx() as conn:
        row = jobs.get(conn, job_id)
    text = jobs.tail(row, lines) if row is not None else None
    if text is None:
        raise HTTPException(404, f"run {job_id} has no output here: only a step started from the page keeps one")
    return PlainTextResponse("\n".join(text) + "\n", headers=NO_STORE)
