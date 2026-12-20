"""Deep listen from the UI's side: GET /api/capabilities, and /api/listen when the model is down.

/api/listen's clip errors (400, 404, 502, 503 for ffmpeg) are covered by tests/test_clip_errors.py.
Here: what the UI asks before it offers deep listen, and that a configured audio model which does
not answer is a 503 with the reason, like Qdrant and Ollama, not a 500. Offline: the cut and the
model are replaced, so no ffmpeg, vLLM or transformers is needed.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

import app as ragio_app
from ragio import clips, config, db, index


class CapabilitiesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(ragio_app.app)

    def test_deep_listen_follows_the_configured_backend(self) -> None:
        for backend, enabled in (("none", False), ("openai-compatible", True), ("transformers", True), ("bogus", False)):
            with self.subTest(backend=backend), mock.patch.object(config, "AUDIO_LLM_BACKEND", backend):
                body = self.client.get("/api/capabilities").json()
                self.assertIs(body["deep_listen"], enabled)
                self.assertEqual(body["deep_listen_max_seconds"], clips.MAX_LISTEN_SECONDS)
                self.assertEqual(body["clip_max_seconds"], clips.MAX_CLIP_SECONDS)

    def test_exact_word_search_is_reported_and_no_service_is_touched(self) -> None:
        touched = AssertionError("capabilities must not touch Qdrant")
        with mock.patch.object(index, "qdrant", side_effect=touched):
            self.assertIs(self.client.get("/api/capabilities").json()["exact_word_search"], True)
        with mock.patch.object(db, "_fts_error", "this SQLite build has no FTS5"):
            self.assertIs(self.client.get("/api/capabilities").json()["exact_word_search"], False)


class ListenOutageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(ragio_app.app)
        patchers = [
            mock.patch.object(clips, "cut_clip", return_value=Path("clip.wav")),
            mock.patch.object(config, "AUDIO_LLM_BACKEND", "openai-compatible"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def listen(self, **body):
        return self.client.post("/api/listen", json={"episode_id": "ep1", "start": 10, "end": 20, **body})

    def test_an_answer_comes_back_with_the_prompt_passed_through(self) -> None:
        with mock.patch.object(clips, "listen", return_value="A piano, and someone laughing.") as model:
            response = self.listen(prompt="What can you hear?")
        self.assertEqual((response.status_code, response.json()), (200, {"answer": "A piano, and someone laughing."}))
        model.assert_called_once_with(Path("clip.wav"), "What can you hear?")

    def test_a_model_that_does_not_answer_is_503_with_the_reason(self) -> None:
        refused = httpx.ConnectError("[Errno 111] Connection refused")
        with mock.patch.object(clips, "listen", side_effect=refused):
            response = self.listen()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("Connection refused", response.json()["detail"])

    def test_no_backend_is_501(self) -> None:
        with mock.patch.object(config, "AUDIO_LLM_BACKEND", "none"):
            response = self.listen()
        self.assertEqual(response.status_code, 501)
        self.assertIn("RAGIO_AUDIO_BACKEND", response.json()["detail"])

    def test_the_length_limit_is_the_published_one(self) -> None:
        self.assertEqual(self.client.post("/api/listen", json={"episode_id": "ep1", "start": 0, "end": clips.MAX_LISTEN_SECONDS + 1}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
