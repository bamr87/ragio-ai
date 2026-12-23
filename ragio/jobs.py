"""Pipeline runs: what each step is doing, wherever it was started.

Every step records itself in the `jobs` table while it works (`track`): what it was asked to do,
how many episodes it took on, the one it is on, and a heartbeat every few seconds. A run started
in a terminal, by a timer or from the page is recorded the same way, so the UI's Pipeline view
(GET /api/pipeline) shows them all.

The server can also start a step itself (`launch`): it runs the command a person would type,
`python -m ragio <step> [options]`, as a child process in a session of its own, so the step
outlives a server restart. It can stop only a run that the page started (`stop`); a run started
in a terminal is stopped there (docs/adr/0004-run-pipeline-steps-from-the-page.md).

Recording never stops the work: a write that fails (the database stays busy past its timeout)
is logged and skipped, and the next one tries again.

SQLite only, like the rest of the read side: this module must not import LlamaIndex.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

from . import config, db

log = logging.getLogger("ragio.jobs")

BEAT = 10.0          # seconds between a running step's heartbeats
LOST = 600.0         # a running step silent this long, whose process this server cannot see, died without
                     # saying so. Long: a model call that holds the GIL (an audio scan) stalls the heartbeat too
STOPPED = 143        # the exit status of a step stopped by SIGTERM (128 + 15)
GRACE = 15.0         # seconds a stopped step has to unwind before it is killed: Python answers a signal
                     # only between bytecodes, and an audio scan can sit in one model call for minutes
ORIGINS = ("terminal", "timer", "page")
ACTIVE = ("starting", "running")
PROJECT = Path(__file__).resolve().parent.parent  # where `python -m ragio` resolves
ELSEWHERE = 3600.0   # how recent an unrecorded transcript must be to count as a run in progress


# --- recording ----------------------------------------------------------------------------------------

def where() -> str:
    """Where a pid means something: the host name and, on Linux, the pid namespace (a container on host
    networking shares the host's name but not its pids)."""
    try:
        return f"{socket.gethostname()} {os.readlink('/proc/self/ns/pid')}"
    except OSError:
        return socket.gethostname()


def alive(job: dict) -> bool | None:
    """Whether a run's process still runs, when this process can see it (same host and pid namespace,
    with /proc); None when it cannot tell, and the heartbeat has to decide. A child of this server is
    known without /proc."""
    if not job.get("pid"):
        return None
    if any(proc.pid == job["pid"] and proc.poll() is None for proc in list(_children.values())):
        return True
    if job.get("host") != where():
        return None
    try:
        cmdline = Path(f"/proc/{job['pid']}/cmdline").read_bytes().split(b"\0")
    except FileNotFoundError:
        return False
    except OSError:
        return None
    return b"-m" in cmdline and b"ragio" in cmdline


def _unset(value: object) -> bool:
    """None, an empty string and an unticked box mean "not given". Not 0: 0 == False in Python."""
    return value is None or value is False or value == ""


def _given(options: dict) -> dict:
    return {key: value for key, value in options.items() if not _unset(value)}


def _origin() -> str:
    origin = os.environ.get("RAGIO_JOB_ORIGIN", "terminal")
    return origin if origin in ORIGINS else "terminal"


class Job:
    """One step's run, as its row in `jobs` holds it. Made by `track`."""

    def __init__(self, stage: str, total: int | None, options: dict) -> None:
        self.stage = stage
        self.total = total
        self.done = 0
        self.failed = 0
        self.audio = 0.0
        self.busy = 0.0
        self.item_started: float | None = None
        self._stop = threading.Event()
        self.id = self._open(options)
        self._beat = threading.Thread(target=self._beating, name=f"ragio-job-{stage}", daemon=True)
        self._beat.start()

    def _open(self, options: dict) -> int | None:
        """Take the row the server made for this run (RAGIO_JOB_ID), or add one."""
        now = time.time()
        values = (self.total, json.dumps(options, sort_keys=True), where(), os.getpid(), now, now)
        try:
            with db.tx() as conn:
                ticket = os.environ.get("RAGIO_JOB_ID", "")
                if ticket.isdigit():
                    cur = conn.execute(
                        "UPDATE jobs SET state='running', total=?, options=?, host=?, pid=?, started=?, beat=? "
                        "WHERE id=? AND stage=? AND state='starting'", (*values, int(ticket), self.stage))
                    if cur.rowcount == 1:
                        return int(ticket)
                cur = conn.execute(
                    "INSERT INTO jobs (stage, origin, state, total, options, host, pid, started, beat, log) "
                    "VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?)",
                    (self.stage, _origin(), *values, os.environ.get("RAGIO_JOB_LOG") or None))
                return cur.lastrowid
        except sqlite3.OperationalError as exc:
            log.warning("%s: could not record this run: %s", self.stage, exc)
            return None

    def _write(self, sql: str = "", params: tuple = ()) -> None:
        """Set the columns in `sql` (`a=?, b=?`) and the heartbeat. A busy database skips one write."""
        if self.id is None:
            return
        try:
            with db.tx() as conn:
                conn.execute(f"UPDATE jobs SET {sql + ', ' if sql else ''}beat=? WHERE id=?", (*params, time.time(), self.id))
        except sqlite3.OperationalError as exc:
            log.warning("%s: could not record progress: %s", self.stage, exc)

    def _beating(self) -> None:
        while not self._stop.wait(BEAT):
            self._write()

    def item(self, item_id: str, title: str) -> None:
        """Start on one episode (or one batch, or one step of `update`)."""
        self.item_started = time.time()
        self._write("item_id=?, item_title=?, item_started=?", (item_id, title, self.item_started))

    def advance(self, ok: bool = True, audio: float = 0.0, count: int = 1, message: str | None = None) -> None:
        """Finish the current item: `count` episodes done (or failed), `audio` seconds of it heard."""
        if ok:
            self.done += count
        else:
            self.failed += count
        if self.item_started is not None:
            self.busy += time.time() - self.item_started
        self.audio += audio or 0.0
        self.item_started = None
        sql = "done=?, failed=?, audio=?, busy=?, item_id=NULL, item_title=NULL, item_started=NULL"
        params: tuple = (self.done, self.failed, self.audio, self.busy)
        if message is not None:
            sql, params = sql + ", message=?", (*params, message)
        self._write(sql, params)

    def note(self, message: str) -> None:
        self._write("message=?", (message,))

    def close(self, state: str, message: str | None = None) -> None:
        self._stop.set()
        sql = "state=?, ended=?, item_id=NULL, item_title=NULL, item_started=NULL"
        params: tuple = (state, time.time())
        if message is not None:
            sql, params = sql + ", message=?", (*params, message[:500])
        self._write(sql, params)


@contextmanager
def track(stage: str, total: int | None = None, options: dict | None = None) -> Iterator[Job]:
    """Record a step's run from start to end: done, failed (with why) or stopped."""
    job = Job(stage, total, _given(options or {}))
    try:
        yield job
    except KeyboardInterrupt:
        job.close("stopped", "stopped with Ctrl-C")
        raise
    except SystemExit as exc:
        if exc.code == STOPPED:
            job.close("stopped", "stopped")
        elif exc.code in (None, 0):
            job.close("done")
        else:
            job.close("failed", str(exc.code))
        raise
    except BaseException as exc:
        job.close("failed", _reason(exc))
        raise
    else:
        # A run that finished every episode it took on by failing it did not do its work.
        job.close("failed" if job.failed and not job.done else "done")


def _reason(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__


def stop_on_sigterm(signum: int, frame: object) -> None:
    """SIGTERM handler for the CLI: unwind like Ctrl-C, so `track` records the run as stopped."""
    raise SystemExit(STOPPED)


# --- reading -------------------------------------------------------------------------------------------

def as_dict(row: sqlite3.Row, now: float) -> dict:
    """A row for the page. A run that stopped beating is `lost`: it died without saying so."""
    out = dict(row)
    out["options"] = json.loads(out["options"] or "{}")
    out["quiet"] = max(0.0, now - out["beat"])  # seconds since it last wrote
    if out["state"] in ACTIVE:
        running = alive(out)
        if running is False or (running is None and out["quiet"] > LOST):
            out["state"] = "lost"
    out["stoppable"] = out["state"] in ACTIVE and _ours(out) is not None
    out.pop("log", None)
    out["has_log"] = bool(row["log"])
    return out


def recent(conn: sqlite3.Connection, now: float, limit: int = 12) -> list[dict]:
    rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [as_dict(r, now) for r in rows]


def active(conn: sqlite3.Connection, now: float) -> list[dict]:
    rows = conn.execute(f"SELECT * FROM jobs WHERE state IN {ACTIVE} ORDER BY id").fetchall()
    return [job for job in (as_dict(r, now) for r in rows) if job["state"] in ACTIVE]


def get(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


def elsewhere(conn: sqlite3.Connection, now: float, busy: list[dict]) -> dict | None:
    """Transcripts still appearing with no transcribe run recorded: a run started before runs were
    recorded, or with an older copy of the code. The page cannot see or stop it, only say so."""
    if any(job["stage"] == "transcribe" for job in busy):
        return None
    last_run = conn.execute(
        "SELECT MAX(COALESCE(ended, beat)) FROM jobs WHERE stage='transcribe'").fetchone()[0] or 0.0
    newest = None
    try:
        with os.scandir(config.TRANSCRIPT_DIR) as entries:
            for entry in entries:
                if entry.name.endswith(".json"):
                    mtime = entry.stat().st_mtime
                    if newest is None or mtime > newest[0]:
                        newest = (mtime, entry.name[:-5])
    except FileNotFoundError:
        return None
    if newest is None or newest[0] <= last_run or now - newest[0] > ELSEWHERE:
        return None
    row = conn.execute("SELECT title FROM episodes WHERE id=?", (newest[1],)).fetchone()
    return {"stage": "transcribe", "last": newest[0], "episode_id": newest[1], "title": row["title"] if row else None}


# --- the steps the page may start -------------------------------------------------------------------------

@dataclass(frozen=True)
class Option:
    name: str                  # the key the page sends
    flag: str                  # the command-line flag it becomes
    kind: str                  # int | bool | choice
    label: str
    help: str = ""
    choices: tuple[str, ...] = ()
    minimum: int = 1
    maximum: int = 100_000


@dataclass(frozen=True)
class Step:
    name: str                  # python -m ragio <name>
    label: str
    what: str
    options: tuple[Option, ...] = field(default=())
    clashes: tuple[str, ...] = field(default=())  # steps that may not run beside it


LIMIT = Option("limit", "--limit", "int", "At most", "episodes, oldest first; empty for all")
STEPS: dict[str, Step] = {step.name: step for step in (
    Step("catalog", "Read the feed", "Fetch the RSS feed and add any new episodes to the catalog."),
    Step("download", "Download audio", "Fetch the MP3 of each catalogued episode, one a second.", (LIMIT,)),
    Step("transcribe", "Transcribe", "Run Whisper over each downloaded episode, oldest first. The long step: "
         "on a CPU, about a quarter of each episode's length; with whisper.cpp on a GPU, a few minutes.",
         (LIMIT, Option("retry_failed", "--retry-failed", "bool", "Retry failed episodes",
                        "put the episodes whose transcription failed back in the queue first"),
          Option("backend", "--backend", "choice", "Backend",
                 "mlx needs Apple Silicon; whispercpp needs whisper.cpp's whisper-cli and its model files",
                 ("faster-whisper", "mlx", "whispercpp")))),
    Step("update", "Make new transcripts searchable", "Find inserted ads, split, then speakers and sound, then index: "
         "the next four steps in order. What a timer runs.", clashes=("repeats", "chunk", "context", "index")),
    Step("repeats", "Find inserted ads", "Compare every transcript with every other for material heard in many episodes, "
         "and mark what the ad server inserted into the files at download, so search and answers leave it out. Episodes "
         "whose inserted material changed are split and indexed again. Seconds for the whole archive.",
         (Option("dry_run", "--dry-run", "bool", "Dry run", "report what it finds without storing it"),),
         clashes=("update", "chunk", "index")),
    Step("chunk", "Split into passages", "Cut new transcripts into the passages that search and answers use, leaving "
         "out what was inserted at download. Seconds per episode.", clashes=("update", "repeats")),
    Step("context", "Speakers and sound", "Find who speaks when, and the music and sounds under the words. "
         "About a twentieth of each episode's length.",
         (LIMIT, Option("suggest_names", "--suggest-names", "bool", "Suggest names",
                        "ask the local model to name voices the episode never names (needs Ollama)"),
          Option("redo", "--redo", "bool", "Listen again", "redo episodes already done instead of only new ones")),
         clashes=("update", "index")),
    Step("index", "Index for search by meaning", "Embed new passages, with their speakers and sounds, into Qdrant "
         "(needs Ollama).",
         (Option("summaries", "--summaries", "bool", "Write episode summaries",
                 "also ask the local model for a summary of each episode: minutes each"),),
         clashes=("update", "context", "summaries", "repeats")),
)}


class Refused(Exception):
    """The request cannot be done as asked (an unknown step, a bad option): 422."""


class Busy(Exception):
    """A run in progress is in the way: 409."""


def argv(step: str, options: dict) -> list[str]:
    """The command-line arguments for `step` with the page's options, checked against the step's own."""
    spec = STEPS.get(step)
    if spec is None:
        raise Refused(f"unknown step {step!r}: one of {', '.join(STEPS)}")
    known = {option.name: option for option in spec.options}
    unknown = sorted(set(options) - set(known))
    if unknown:
        raise Refused(f"{spec.label} takes no option {', '.join(unknown)}")
    args: list[str] = []
    for option in spec.options:
        value = options.get(option.name)
        if _unset(value):
            continue
        if option.kind == "bool":
            if value is not True:
                raise Refused(f"“{option.label}” is on or off, not {value!r}")
            args.append(option.flag)
        elif option.kind == "int":
            if isinstance(value, bool) or not isinstance(value, int) or not option.minimum <= value <= option.maximum:
                raise Refused(f"“{option.label}” takes a whole number from {option.minimum} to {option.maximum}, or nothing for all")
            args += [option.flag, str(value)]
        elif value not in option.choices:
            raise Refused(f"“{option.label}” is one of {', '.join(option.choices)}")
        else:
            args += [option.flag, str(value)]
    return args


def blocked(step: str, busy: list[dict], away: dict | None) -> str | None:
    """Why `step` may not start now, or None. One run of a step at a time; `index` and `context` wait for
    each other, so the index never takes an episode whose speakers are being written."""
    spec = STEPS[step]
    for job in busy:
        if job["stage"] == step or job["stage"] in spec.clashes:
            what = STEPS[job["stage"]].label if job["stage"] in STEPS else job["stage"]
            return f"Waiting for {what} to finish ({origin_label(job)})."
    if step == "transcribe" and away:
        return ("Transcripts are still being written by a run this page cannot see. Stop it in its terminal "
                "first, or let it finish.")
    return None


def origin_label(job: dict) -> str:
    where = {"page": "started here", "timer": "started by a timer", "terminal": "started in a terminal"}[job["origin"]]
    return f"{where}, pid {job['pid']}" if job.get("pid") and job["origin"] != "page" else where


def steps() -> list[dict]:
    return [{**asdict(spec), "command": f"python -m ragio {spec.name}"} for spec in STEPS.values()]


# --- starting and stopping ---------------------------------------------------------------------------------

_children: dict[int, subprocess.Popen] = {}  # job id → the process this server started
_lock = threading.RLock()  # launch, stop, reap and the killer touch _children


def launch(step: str, options: dict) -> dict:
    """Start `python -m ragio <step> ...` as a child of this server and return its job, `starting`."""
    args = argv(step, options)
    with _lock:
        reap()
        now = time.time()
        with db.tx() as conn:
            busy = active(conn, now)
            reason = blocked(step, busy, elsewhere(conn, now, busy))
            if reason:
                raise Busy(reason)
            job_id = conn.execute(
                "INSERT INTO jobs (stage, origin, state, options, host, started, beat) VALUES (?, 'page', 'starting', ?, ?, ?, ?)",
                (step, json.dumps(_given(options), sort_keys=True),
                 where(), now, now)).lastrowid
            path = config.JOB_LOG_DIR / f"{job_id}-{step}.log"
            conn.execute("UPDATE jobs SET log=? WHERE id=?", (str(path), job_id))
        env = {**os.environ, "RAGIO_JOB_ORIGIN": "page", "RAGIO_JOB_ID": str(job_id), "RAGIO_JOB_LOG": str(path),
               "PYTHONUNBUFFERED": "1", "TQDM_DISABLE": "1"}
        try:
            config.JOB_LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(path, "ab") as out:
                proc = subprocess.Popen([sys.executable, "-m", "ragio", step, *args], cwd=PROJECT, env=env,
                                        stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                        start_new_session=True)
        except OSError as exc:
            with db.tx() as conn:
                conn.execute("UPDATE jobs SET state='failed', ended=?, message=? WHERE id=?",
                             (time.time(), f"could not start: {_reason(exc)}", job_id))
            raise
        _children[job_id] = proc
        with db.tx() as conn:
            conn.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (proc.pid, job_id))
            return as_dict(get(conn, job_id), time.time())


def reap() -> None:
    """Close the rows of children that exited without closing them (a crash before `track`, a kill)."""
    with _lock:
        _reap()


def _reap() -> None:
    for job_id, proc in list(_children.items()):
        code = proc.poll()
        if code is None:
            continue
        del _children[job_id]
        state = "stopped" if code in (STOPPED, -signal.SIGTERM) else "failed" if code else "done"
        with db.tx() as conn:
            row = get(conn, job_id)
            if row is None:
                continue
            message = {"stopped": "stopped", "failed": last_line(row) or f"exited with status {code}"}.get(state)
            conn.execute(f"UPDATE jobs SET state=?, ended=?, message=COALESCE(?, message) WHERE pid=? AND state IN {ACTIVE}",
                         (state, time.time(), message, proc.pid))


def _ours(job: dict) -> int | None:
    """The process group to signal for a run the page started, or None when this server may not stop it.

    Its own children it knows; a child of an earlier server process (the server restarted while the
    step ran on) is recognised by its pid on this host running `-m ragio <its step>`, so a reused pid
    is never signalled."""
    if job["origin"] != "page":
        return None
    return job["pid"] if alive(job) else None


def stop(job_id: int) -> dict:
    """Ask a run the page started to stop (SIGTERM to its process group): it records itself as stopped."""
    with _lock:
        reap()
        with db.tx() as conn:
            row = get(conn, job_id)
            if row is None:
                raise LookupError(f"no run {job_id}")
            job = as_dict(row, time.time())
            if job["state"] not in ACTIVE:
                raise Busy(f"run {job_id} is not running ({job['state']})")
            group = _ours(job)
            if group is None:
                pid = f" (pid {job['pid']})" if job.get("pid") else ""
                if job["origin"] == "page":
                    raise Busy(f"This run was started by another copy of the server{pid}: stop it where that runs.")
                raise Busy(f"This run was {origin_label(job).split(',')[0]}: stop it there{pid}.")
            try:
                os.killpg(group, signal.SIGTERM)
            except ProcessLookupError as exc:  # it ended between the check and the signal
                raise Busy(f"run {job_id} has just ended") from exc
            conn.execute("UPDATE jobs SET message='stopping…' WHERE id=?", (job_id,))
            killer = threading.Timer(GRACE, _kill, args=(job, group))
            killer.daemon = True
            killer.start()
            return as_dict(get(conn, job_id), time.time())


def _kill(job: dict, group: int) -> None:
    """Kill a stopped step that did not unwind within GRACE, and record its runs as stopped.

    Everything it finished is already committed, and its caches are written to a temporary name and
    renamed, so a kill loses only the episode it was on."""
    with _lock:
        if _ours(job) != group:
            return  # it ended (or its pid is no longer that step)
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            return
        with db.tx() as conn:
            conn.execute(f"UPDATE jobs SET state='stopped', ended=?, message=? WHERE pid=? AND state IN {ACTIVE}",
                         (time.time(), f"stopped (killed: it had not ended {GRACE:.0f} s after it was asked)", job["pid"]))


def last_line(row: sqlite3.Row) -> str | None:
    lines = tail(row, 20)
    return next((line.strip()[:300] for line in reversed(lines) if line.strip()), None) if lines else None


def tail(row: sqlite3.Row, lines: int = 200) -> list[str] | None:
    """The last lines of a run's output, or None when it has none here. Only files in JOB_LOG_DIR are read."""
    if not row["log"]:
        return None
    path = Path(row["log"]).resolve()
    if path.parent != config.JOB_LOG_DIR.resolve() or not path.is_file():
        return None
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 65536))
        text = f.read().decode("utf-8", errors="replace").replace("\r", "\n")
    return text.splitlines()[-lines:]
