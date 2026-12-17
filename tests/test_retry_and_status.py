"""`download --retry-failed` requeues failed downloads, and `status` lists the failed episodes.

Offline: a temporary `DB_PATH`, and an HTTP client that refuses to be built, so nothing is fetched.
"""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ragio import catalog, config, db
from ragio.__main__ import main

ROWS = [
    ("dfail", "Download failed", "2006-01-01", None, "failed", "download: timeout"),
    ("tfail", "Transcription failed", "2006-01-02", "/x/tfail.mp3", "failed", "transcribe: bad audio"),
    ("other", "Some other failure", "2006-01-03", None, "failed", "chunk: boom"),
    ("done", "Already indexed", "2006-01-04", "/x/done.mp3", "indexed", None),
]


class NoNetwork(Exception):
    """Raised in place of building the HTTP client: the tests stop before any download."""


class DbTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        with db.tx() as conn:
            conn.executemany(
                "INSERT INTO episodes (id, title, published, audio_path, status, error) VALUES (?,?,?,?,?,?)",
                ROWS,
            )

    def statuses(self) -> dict[str, tuple[str, str | None]]:
        with db.tx() as conn:
            return {r["id"]: (r["status"], r["error"]) for r in conn.execute("SELECT id, status, error FROM episodes")}


class DownloadRetryFailedTests(DbTestCase):
    def test_requeue_touches_only_download_failures(self) -> None:
        with db.tx() as conn:
            self.assertEqual(catalog.requeue_failed(conn), 1)
        self.assertEqual(self.statuses(), {
            "dfail": ("catalogued", None),
            "tfail": ("failed", "transcribe: bad audio"),
            "other": ("failed", "chunk: boom"),
            "done": ("indexed", None),
        })

    def test_the_cli_flag_requeues_before_downloading(self) -> None:
        with mock.patch.object(catalog.httpx, "Client", side_effect=NoNetwork), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(NoNetwork):
            main(["download", "--retry-failed"])
        self.assertIn("download: 1 failed episodes back in the queue", out.getvalue())
        self.assertIn("download: 1 episodes to fetch", out.getvalue())
        self.assertEqual(self.statuses()["dfail"], ("catalogued", None))
        self.assertEqual(self.statuses()["tfail"], ("failed", "transcribe: bad audio"))

    def test_a_plain_download_leaves_failures_alone(self) -> None:
        with mock.patch.object(catalog.httpx, "Client", side_effect=NoNetwork), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(NoNetwork):
            main(["download"])
        self.assertIn("download: 0 episodes to fetch", out.getvalue())
        self.assertEqual(self.statuses()["dfail"], ("failed", "download: timeout"))

    def test_help_lists_the_flag(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            main(["download", "--help"])
        self.assertIn("--retry-failed", out.getvalue())


class StatusTests(DbTestCase):
    def run_status(self, *extra: str) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            main(["status", *extra])
        return out.getvalue()

    def test_status_lists_failed_episodes_with_their_error(self) -> None:
        text = self.run_status()
        self.assertIn("failed: 3", text)
        for ep_id, title, *_rest, error in ROWS[:3]:
            line = next((ln for ln in text.splitlines() if ln.strip().startswith(ep_id + " ")), "")
            self.assertIn(title, line)
            self.assertIn(error, line)
        self.assertNotIn("Already indexed", text)

    def test_status_caps_the_failed_rows(self) -> None:
        text = self.run_status("--failed", "1")
        self.assertIn("failed (1 of 3 shown)", text)
        self.assertEqual(sum(1 for ln in text.splitlines() if "  — " in ln), 1)

    def test_status_without_failures_prints_no_failed_list(self) -> None:
        with db.tx() as conn:
            conn.execute("DELETE FROM episodes WHERE status='failed'")
        self.assertNotIn("failed (", self.run_status())


if __name__ == "__main__":
    unittest.main()
