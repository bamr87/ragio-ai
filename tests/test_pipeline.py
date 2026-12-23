"""Pipeline runs and the Pipeline view's API (ragio/jobs.py, ragio/pipeline.py, /api/pipeline, /api/jobs).

Offline: a temp SQLite seeded from tests/corpus.py, a temp transcript folder, and a fake child
process for the starts, except one test that starts a real `python -m ragio chunk` against the
temp database and waits for it to record itself.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import chunk, config, db, jobs, pipeline
from tests import corpus


class TempData(unittest.TestCase):
    """A temp data folder holding the database, the transcripts and the runs' output."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        (self.data / "transcripts").mkdir(parents=True)
        for name, value in (("DB_PATH", self.data / "ragio.sqlite"), ("TRANSCRIPT_DIR", self.data / "transcripts"),
                            ("JOB_LOG_DIR", self.data / "jobs"), ("JOBS", True)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("RAGIO_JOB_ID", "RAGIO_JOB_LOG", "RAGIO_JOB_ORIGIN"):
            os.environ.pop(name, None)
        self.addCleanup(jobs._children.clear)
        corpus.seed()

    def rows(self) -> list[sqlite3.Row]:
        with db.tx() as conn:
            return conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()

    def add_run(self, stage: str, state: str = "running", origin: str = "terminal", host: str = "another-machine",
                pid: int | None = 4242, beat_age: float = 0.0, log: str | None = None, **extra) -> int:
        now = time.time()
        with db.tx() as conn:
            cols = {"stage": stage, "origin": origin, "state": state, "host": host, "pid": pid, "started": now - 100,
                    "beat": now - beat_age, "log": log, **extra}
            return conn.execute(f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                                tuple(cols.values())).lastrowid


class TrackTests(TempData):
    def test_a_run_records_what_it_was_asked_its_progress_and_its_end(self) -> None:
        with jobs.track("transcribe", 2, {"limit": 2, "backend": None, "retry_failed": False}) as job:
            job.item("ep-will", "Free Will & Fate")
            (row,) = self.rows()
            self.assertEqual((row["state"], row["origin"], row["total"], row["item_title"]), ("running", "terminal", 2, "Free Will & Fate"))
            self.assertEqual(json.loads(row["options"]), {"limit": 2})  # what was not set is left out
            job.advance(audio=600.0)
            job.item("ep-memory", "Memory")
            job.advance(ok=False, message="Memory: boom")
        (row,) = self.rows()
        self.assertEqual((row["state"], row["done"], row["failed"], row["audio"], row["message"]), ("done", 1, 1, 600.0, "Memory: boom"))
        self.assertIsNone(row["item_id"])
        self.assertGreater(row["busy"], 0)
        self.assertGreaterEqual(row["ended"], row["started"])

    def test_how_a_run_ends_is_recorded(self) -> None:
        cases = [(RuntimeError("disk full\nmore"), "failed", "RuntimeError: disk full"),
                 (KeyboardInterrupt(), "stopped", "stopped with Ctrl-C"),
                 (SystemExit(jobs.STOPPED), "stopped", "stopped"),
                 (SystemExit("context: no models"), "failed", "context: no models")]
        for exc, state, message in cases:
            with self.subTest(exc=repr(exc)), self.assertRaises(type(exc)):
                with jobs.track("context", 1):
                    raise exc
            row = self.rows()[-1]
            self.assertEqual((row["state"], row["message"]), (state, message))

    def test_a_run_whose_every_episode_failed_failed(self) -> None:
        with jobs.track("download", 1) as job:
            job.item("ep-will", "Free Will & Fate")
            job.advance(ok=False, message="404")
        self.assertEqual(self.rows()[-1]["state"], "failed")

    def test_a_step_the_page_started_takes_the_row_the_page_made(self) -> None:
        ticket = self.add_run("chunk", state="starting", origin="page", pid=None, log=str(self.data / "jobs" / "x.log"))
        os.environ.update({"RAGIO_JOB_ID": str(ticket), "RAGIO_JOB_ORIGIN": "page"})
        with jobs.track("chunk", 3) as job:
            self.assertEqual(job.id, ticket)
        with jobs.track("index", 3) as job:  # a later step of the same process (update) adds its own row
            self.assertNotEqual(job.id, ticket)
        first, second = self.rows()
        self.assertEqual((first["state"], first["pid"], first["total"]), ("done", os.getpid(), 3))
        self.assertEqual((second["origin"], second["stage"]), ("page", "index"))

    def test_a_busy_database_never_stops_the_step(self) -> None:
        @contextlib.contextmanager
        def locked():
            raise sqlite3.OperationalError("database is locked")
            yield  # pragma: no cover

        with mock.patch.object(jobs.db, "tx", locked), self.assertLogs("ragio.jobs", "WARNING") as logged:
            with jobs.track("chunk", 1) as job:
                job.item("ep-will", "Free Will & Fate")
                job.advance()
        self.assertIn("could not record this run", logged.output[0])

    def test_the_heartbeat_keeps_beating_between_episodes(self) -> None:
        with mock.patch.object(jobs, "BEAT", 0.02), jobs.track("transcribe", 1):
            first = self.rows()[0]["beat"]
            time.sleep(0.15)
            self.assertGreater(self.rows()[0]["beat"], first)

    def test_the_cli_turns_sigterm_into_a_stop(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            jobs.stop_on_sigterm(signal.SIGTERM, None)
        self.assertEqual(raised.exception.code, jobs.STOPPED)

    def test_a_stage_records_itself(self) -> None:
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='transcribed' WHERE id='ep-will'")
        with contextlib.redirect_stdout(io.StringIO()):
            chunk.chunk_pending()
        (row,) = self.rows()
        self.assertEqual((row["stage"], row["state"], row["total"], row["done"]), ("chunk", "done", 1, 1))


class LivenessTests(TempData):
    def test_a_run_that_stopped_beating_is_lost_only_when_its_process_cannot_be_seen(self) -> None:
        now = time.time()
        with db.tx() as conn:
            quiet = self.add_run("transcribe", beat_age=jobs.LOST + 5)
            fresh = self.add_run("context", beat_age=5)
            self.assertEqual(jobs.as_dict(jobs.get(conn, quiet), now)["state"], "lost")
            self.assertEqual(jobs.as_dict(jobs.get(conn, fresh), now)["state"], "running")
            self.assertEqual([job["id"] for job in jobs.active(conn, now)], [fresh])

    def test_a_run_here_whose_process_is_gone_is_lost_at_once_and_one_still_running_is_not(self) -> None:
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        now = time.time()
        with db.tx() as conn:
            dead = self.add_run("chunk", host=jobs.where(), pid=gone.pid, beat_age=1)
            self.assertEqual(jobs.as_dict(jobs.get(conn, dead), now)["state"], "lost")
        if not Path("/proc/self/cmdline").exists():
            self.skipTest("no /proc here: a process is seen only through the heartbeat")
        # Silent for longer than LOST (a model call holding the GIL), but its process is there.
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", "ragio"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        live = self.add_run("context", host=jobs.where(), pid=sleeper.pid, beat_age=jobs.LOST + 5)
        with db.tx() as conn:
            self.assertEqual(jobs.as_dict(jobs.get(conn, live), now)["state"], "running")


class ElsewhereTests(TempData):
    def write_transcript(self, episode_id: str, age: float) -> None:
        path = config.TRANSCRIPT_DIR / f"{episode_id}.json"
        path.write_text("{}")
        os.utime(path, (time.time() - age, time.time() - age))

    def away(self) -> dict | None:
        now = time.time()
        with db.tx() as conn:
            return jobs.elsewhere(conn, now, jobs.active(conn, now))

    def test_fresh_transcripts_with_no_transcribe_run_recorded_are_a_run_the_page_cannot_see(self) -> None:
        self.write_transcript("ep-will", age=120)
        found = self.away()
        self.assertEqual((found["stage"], found["episode_id"], found["title"]), ("transcribe", "ep-will", "Free Will & Fate"))
        with db.tx() as conn:
            busy = jobs.active(conn, time.time())
        self.assertIn("cannot see", jobs.blocked("transcribe", busy, found))
        self.assertIsNone(jobs.blocked("chunk", busy, found))

    def test_not_when_a_recorded_run_wrote_them_or_they_are_old(self) -> None:
        self.write_transcript("ep-will", age=jobs.ELSEWHERE + 60)
        self.assertIsNone(self.away())
        self.write_transcript("ep-memory", age=60)
        self.add_run("transcribe", state="done", ended=time.time() - 10)
        self.assertIsNone(self.away())
        self.add_run("transcribe")  # running now
        self.assertIsNone(self.away())


class StepTests(unittest.TestCase):
    def test_options_become_the_steps_own_flags(self) -> None:
        self.assertEqual(jobs.argv("transcribe", {"limit": 5, "retry_failed": True, "backend": "mlx"}),
                         ["--limit", "5", "--retry-failed", "--backend", "mlx"])
        self.assertEqual(jobs.argv("transcribe", {"limit": None, "retry_failed": False, "backend": ""}), [])
        self.assertEqual(jobs.argv("update", {}), [])

    def test_anything_else_is_refused(self) -> None:
        bad = [("make-coffee", {}), ("chunk", {"limit": 3}), ("transcribe", {"limit": "5"}), ("transcribe", {"limit": True}),
               ("transcribe", {"limit": 0}), ("transcribe", {"backend": "whisper.cpp"}), ("context", {"redo": "yes"}),
               ("transcribe", {"limit": 10**9})]
        for step, options in bad:
            with self.subTest(step=step, options=options), self.assertRaises(jobs.Refused):
                jobs.argv(step, options)

    def test_one_run_of_a_step_at_a_time_and_index_waits_for_speakers_and_sound(self) -> None:
        def run(stage: str, origin: str = "terminal") -> dict:
            return {"stage": stage, "origin": origin, "pid": 7}
        self.assertIsNone(jobs.blocked("index", [run("transcribe")], None))
        self.assertIn("Transcribe", jobs.blocked("transcribe", [run("transcribe")], None))
        self.assertIn("started in a terminal, pid 7", jobs.blocked("transcribe", [run("transcribe")], None))
        self.assertIn("Speakers and sound", jobs.blocked("index", [run("context")], None))
        self.assertIn("Index", jobs.blocked("context", [run("index", "page")], None))
        self.assertIn("started here", jobs.blocked("context", [run("index", "page")], None))
        self.assertIsNotNone(jobs.blocked("update", [run("chunk")], None))
        self.assertIsNotNone(jobs.blocked("chunk", [run("update", "timer")], None))
        # finding inserted material sends episodes back to be split: neither may run beside it
        self.assertIsNotNone(jobs.blocked("chunk", [run("repeats")], None))
        self.assertIsNotNone(jobs.blocked("repeats", [run("index")], None))
        self.assertIsNone(jobs.blocked("repeats", [run("context")], None))
        self.assertEqual(jobs.argv("repeats", {"dry_run": True}), ["--dry-run"])

    def test_the_page_is_told_every_step_with_its_command(self) -> None:
        names = [step["name"] for step in jobs.steps()]
        self.assertEqual(names, ["catalog", "download", "transcribe", "update", "repeats", "chunk", "context", "index"])
        transcribe = next(step for step in jobs.steps() if step["name"] == "transcribe")
        self.assertEqual(transcribe["command"], "python -m ragio transcribe")
        self.assertEqual([o["flag"] for o in transcribe["options"]], ["--limit", "--retry-failed", "--backend"])


class RateTests(unittest.TestCase):
    def test_speed_is_audio_over_the_time_between_finishes_leaving_out_idle_gaps(self) -> None:
        now = 100_000.0
        finished = [(now - 5000, 1000.0), (now - 4000, 4000.0), (now - 3000, 4000.0),
                    (now - 1000, 300.0)]  # the last gap (2000 s for 300 s of audio) is idle time, not work
        rate = pipeline.transcription_rate(finished, now)
        self.assertEqual(rate["episodes"], 2)
        self.assertAlmostEqual(rate["speed"], 4.0)
        self.assertAlmostEqual(rate["per_hour"], 3.6)

    def test_none_until_two_have_finished_inside_the_window(self) -> None:
        now = 100_000.0
        self.assertIsNone(pipeline.transcription_rate([], now))
        self.assertIsNone(pipeline.transcription_rate([(now - 10, 600.0)], now))
        self.assertIsNone(pipeline.transcription_rate([(now - pipeline.RATE_WINDOW - 10, 600.0), (now - 10, 600.0)], now))


class OverviewTests(TempData):
    def test_counts_waiting_and_settings(self) -> None:
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='downloaded', duration_sec=3600 WHERE id='ep-undated'")
            conn.execute("UPDATE episodes SET status='transcribed' WHERE id='ep-memory'")
        with mock.patch.object(config, "OLLAMA_URL", "http://ada:secret@gpu.local:11434"):
            out = pipeline.overview()
        self.assertEqual(out["episodes"]["total"], 4)
        self.assertEqual(out["episodes"]["by_status"], {"indexed": 2, "transcribed": 1, "downloaded": 1})
        self.assertEqual((out["transcription"]["left"], out["transcription"]["left_seconds"]), (1, 3600))
        self.assertIsNone(out["transcription"]["rate"])
        waiting = {step["name"]: step["waiting"] for step in out["steps"]}
        self.assertEqual((waiting["transcribe"], waiting["chunk"]), (1, 1))
        self.assertEqual(waiting["context"], 4)  # every episode with segments, none scanned yet
        self.assertEqual(waiting["update"], 4)  # each episode once, whatever it waits for
        self.assertTrue(out["control"]["enabled"])
        ollama = next(s for s in out["settings"] if s["env"] == "OLLAMA_URL")
        self.assertEqual(ollama["value"], "http://•••@gpu.local:11434")
        self.assertNotIn("secret", json.dumps(out))

    def test_a_request_that_may_not_run_steps_sees_every_step_blocked_with_why(self) -> None:
        out = pipeline.overview(control="off for this test")
        self.assertFalse(out["control"]["enabled"])
        self.assertEqual({step["blocked"] for step in out["steps"]}, {"off for this test"})


class FakeChild:
    """What Popen returns, without a process: it runs until `exit` is set."""
    pid = 98765

    def __init__(self, *args, **kwargs) -> None:
        self.args, self.kwargs = args, kwargs
        self.exit: int | None = None

    def poll(self) -> int | None:
        return self.exit


class ApiTests(TempData):
    HEADERS = {"X-Ragio-Control": "1"}

    def setUp(self) -> None:
        super().setUp()
        self.client = TestClient(ragio_app.app, base_url="http://127.0.0.1:8000")
        self.started: list[FakeChild] = []

        def popen(*args, **kwargs):
            child = FakeChild(*args, **kwargs)
            self.started.append(child)
            return child
        patcher = mock.patch.object(jobs.subprocess, "Popen", side_effect=popen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, body: dict, **kwargs):
        return self.client.post("/api/jobs", json=body, headers={**self.HEADERS, **kwargs.pop("headers", {})}, **kwargs)

    def test_the_overview_answers_uncached_and_says_the_page_may_run_steps(self) -> None:
        response = self.client.get("/api/pipeline")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.json()["control"]["enabled"])

    def test_starting_runs_the_steps_command_as_a_child_in_its_own_session(self) -> None:
        response = self.start({"stage": "transcribe", "options": {"limit": 2, "retry_failed": True}})
        self.assertEqual(response.status_code, 202, response.text)
        job = response.json()
        self.assertEqual((job["stage"], job["state"], job["origin"], job["pid"], job["stoppable"]),
                         ("transcribe", "starting", "page", FakeChild.pid, True))
        (child,) = self.started
        self.assertEqual(child.args[0], [sys.executable, "-m", "ragio", "transcribe", "--limit", "2", "--retry-failed"])
        env = child.kwargs["env"]
        self.assertEqual((env["RAGIO_JOB_ID"], env["RAGIO_JOB_ORIGIN"]), (str(job["id"]), "page"))
        self.assertTrue(child.kwargs["start_new_session"])
        self.assertEqual(child.kwargs["cwd"], jobs.PROJECT)
        self.assertTrue(Path(env["RAGIO_JOB_LOG"]).is_relative_to(config.JOB_LOG_DIR))
        # A second start of the same step waits for this one.
        again = self.start({"stage": "transcribe"})
        self.assertEqual(again.status_code, 409, again.text)
        self.assertIn("started here", again.json()["detail"])

    def test_bad_steps_and_options_are_422(self) -> None:
        for body in ({"stage": "make-coffee"}, {"stage": "chunk", "options": {"limit": 3}}, {"stage": "download", "options": {"limit": -1}}):
            with self.subTest(body=body):
                self.assertEqual(self.start(body).status_code, 422)
        self.assertEqual(self.started, [])

    def test_only_the_pages_own_request_from_localhost_may_start_or_stop(self) -> None:
        refused = [
            self.client.post("/api/jobs", json={"stage": "chunk"}),  # no header: a plain form or another tool
            self.start({"stage": "chunk"}, headers={"Origin": "http://evil.example"}),
            TestClient(ragio_app.app, base_url="http://192.168.1.20:8000").post("/api/jobs", json={"stage": "chunk"}, headers=self.HEADERS),
            TestClient(ragio_app.app, base_url="http://rebound.example:8000").post("/api/jobs", json={"stage": "chunk"}, headers=self.HEADERS),
            self.client.post("/api/jobs/1/stop", headers={"Origin": "http://evil.example", **self.HEADERS}),
        ]
        for response in refused:
            self.assertEqual(response.status_code, 403, response.text)
        with mock.patch.object(config, "JOBS", False):
            off = self.start({"stage": "chunk"})
            self.assertEqual(off.status_code, 403)
            self.assertIn("RAGIO_JOBS", off.json()["detail"])
            self.assertFalse(self.client.get("/api/pipeline").json()["control"]["enabled"])
        self.assertEqual(self.started, [])
        ok = self.start({"stage": "chunk"}, headers={"Origin": "http://127.0.0.1:8000"})
        self.assertEqual(ok.status_code, 202, ok.text)

    def test_a_transcription_the_page_cannot_see_blocks_another(self) -> None:
        path = config.TRANSCRIPT_DIR / "ep-will.json"
        path.write_text("{}")
        response = self.start({"stage": "transcribe"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("cannot see", response.json()["detail"])

    def test_stop_signals_the_childs_process_group_and_kills_it_if_it_does_not_end(self) -> None:
        job = self.start({"stage": "context"}).json()
        with mock.patch.object(jobs.os, "killpg") as killpg, mock.patch.object(jobs.threading, "Timer") as timer:
            response = self.client.post(f"/api/jobs/{job['id']}/stop", headers=self.HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        killpg.assert_called_once_with(FakeChild.pid, signal.SIGTERM)
        self.assertEqual(response.json()["message"], "stopping…")
        grace, kill = timer.call_args.args[0], timer.call_args.args[1]
        self.assertEqual((grace, kill), (jobs.GRACE, jobs._kill))
        # The grace runs out with the child still there: it is killed and its runs recorded as stopped.
        with mock.patch.object(jobs.os, "killpg") as killpg:
            jobs._kill(*timer.call_args.kwargs["args"])
        killpg.assert_called_once_with(FakeChild.pid, signal.SIGKILL)
        self.assertEqual(self.rows()[-1]["state"], "stopped")

    def test_runs_started_elsewhere_are_stopped_where_they_run(self) -> None:
        terminal = self.add_run("transcribe", origin="terminal", pid=1234)
        response = self.client.post(f"/api/jobs/{terminal}/stop", headers=self.HEADERS)
        self.assertEqual(response.status_code, 409)
        self.assertIn("started in a terminal: stop it there (pid 1234)", response.json()["detail"])
        done = self.add_run("chunk", state="done")
        self.assertEqual(self.client.post(f"/api/jobs/{done}/stop", headers=self.HEADERS).status_code, 409)
        self.assertEqual(self.client.post("/api/jobs/999/stop", headers=self.HEADERS).status_code, 404)

    def test_a_child_that_died_before_recording_itself_is_failed_with_its_last_line(self) -> None:
        job = self.start({"stage": "index"}).json()
        log = config.JOB_LOG_DIR / f"{job['id']}-index.log"
        log.write_text("index: 3 episodes\nTraceback (most recent call last):\nConnectionError: Ollama refused\n")
        self.started[0].exit = 1
        self.client.get("/api/pipeline")
        row = self.rows()[-1]
        self.assertEqual((row["state"], row["message"]), ("failed", "ConnectionError: Ollama refused"))

    def test_the_output_of_a_run_the_page_started_and_no_other_file(self) -> None:
        config.JOB_LOG_DIR.mkdir(parents=True)
        log = config.JOB_LOG_DIR / "1-chunk.log"
        log.write_text("chunk: 2 episodes\r  ✓ one\n  ✓ two\n")
        own = self.add_run("chunk", state="done", origin="page", log=str(log))
        stray = self.add_run("chunk", state="done", origin="page", log=str(self.root / "elsewhere.log"))
        (self.root / "elsewhere.log").write_text("not served")
        bare = self.add_run("chunk", state="done")
        text = self.client.get(f"/api/jobs/{own}/log", params={"lines": 2})
        self.assertEqual(text.status_code, 200)
        self.assertEqual(text.text, "  ✓ one\n  ✓ two\n")
        for job_id in (stray, bare, 999):
            self.assertEqual(self.client.get(f"/api/jobs/{job_id}/log").status_code, 404)


class RealChildTests(TempData):
    def test_a_step_started_from_the_page_runs_records_itself_and_keeps_its_output(self) -> None:
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='transcribed' WHERE id IN ('ep-will', 'ep-memory')")
        os.environ["RAGIO_ROOT"] = str(self.root)  # the child finds this temp database from it
        client = TestClient(ragio_app.app, base_url="http://127.0.0.1:8000")
        job = client.post("/api/jobs", json={"stage": "chunk"}, headers={"X-Ragio-Control": "1"}).json()
        deadline = time.time() + 30
        while time.time() < deadline:
            states = {run["id"]: run["state"] for run in client.get("/api/pipeline").json()["recent"]}
            if states.get(job["id"]) not in ("starting", "running"):
                break
            time.sleep(0.2)
        row = self.rows()[-1]
        self.assertEqual((row["id"], row["state"], row["origin"], row["total"], row["done"]), (job["id"], "done", "page", 2, 2))
        out = client.get(f"/api/jobs/{job['id']}/log").text
        self.assertIn("chunk: 2 episodes", out)
        with db.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM episodes WHERE status='chunked'").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
