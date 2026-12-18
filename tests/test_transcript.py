"""Transcripts to read and audio to seek (ragio/transcript.py and the two episode endpoints).

GET /api/episodes/{id}/transcript serves the segments as paragraphs or as a txt, vtt or srt file;
GET /api/episodes/{id}/audio serves the downloaded file and answers Range requests, which is what
lets the player jump to a cited second. Offline: a temp SQLite seeded from tests/corpus.py and a
few bytes standing in for an MP3.
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import config, db, index, transcript
from ragio.__main__ import main
from tests import corpus

AUDIO = bytes(range(64))  # stands in for an MP3: the endpoint serves bytes, it does not decode


def seg(start: float, end: float, text: str) -> dict:
    return {"idx": 0, "start": start, "end": end, "text": text}


class ParagraphTests(unittest.TestCase):
    def test_a_pause_starts_a_new_paragraph(self) -> None:
        paras = transcript.paragraphs([seg(0, 4, "One."), seg(4, 8, "Two."), seg(10, 14, "Three.")])
        self.assertEqual([[s["text"] for s in p["segments"]] for p in paras], [["One.", "Two."], ["Three."]])
        self.assertEqual([(p["start"], p["end"], p["start_hms"]) for p in paras], [(0, 8, "0:00"), (10, 14, "0:10")])

    def test_a_long_paragraph_ends_at_the_next_sentence_end(self) -> None:
        ten_words = "one two three four five six seven eight nine ten"
        segments = [seg(i * 4, i * 4 + 4, ten_words + ("." if i % 2 else ",")) for i in range(14)]
        paras = transcript.paragraphs(segments)
        sizes = [len(p["segments"]) for p in paras]
        self.assertEqual(sizes, [6, 6, 2], "60 words are reached after six segments, which end on a full stop")
        for p in paras[:-1]:
            self.assertTrue(p["segments"][-1]["text"].endswith("."))

    def test_unpunctuated_speech_is_still_broken_up(self) -> None:
        segments = [seg(i * 4, i * 4 + 4, "word " * 20) for i in range(20)]
        paras = transcript.paragraphs(segments)
        self.assertEqual([len(p["segments"]) for p in paras], [8, 8, 4])

    def test_every_segment_appears_exactly_once_in_order(self) -> None:
        segments = [dict(seg(i * 3, i * 3 + (2 if i % 5 else 0.5), f"s{i}."), idx=i) for i in range(57)]
        paras = transcript.paragraphs(segments)
        self.assertEqual([s["idx"] for p in paras for s in p["segments"]], list(range(57)))
        self.assertEqual(transcript.paragraphs([]), [])


class TimestampTests(unittest.TestCase):
    def test_fmt_ts(self) -> None:
        self.assertEqual([transcript.fmt_ts(t) for t in (0, 59.9, 60, 754.2, 3600, 3723)],
                         ["0:00", "0:59", "1:00", "12:34", "1:00:00", "1:02:03"])

    def test_cue_ts(self) -> None:
        self.assertEqual(transcript.cue_ts(0), "00:00:00.000")
        self.assertEqual(transcript.cue_ts(754.25), "00:12:34.250")
        self.assertEqual(transcript.cue_ts(3723.5, decimal=","), "01:02:03,500")
        self.assertEqual(transcript.cue_ts(59.9996), "00:01:00.000", "rounding carries into the minute")


class TranscriptTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(config, "DB_PATH", self.tmp / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.audio = self.tmp / "ep-placebo.mp3"
        self.audio.write_bytes(AUDIO)
        episodes = [dict(ep) for ep in corpus.EPISODES]
        episodes[0]["audio_path"] = str(self.audio)                    # downloaded and on disk
        episodes[1]["audio_path"] = str(self.tmp / "deleted.mp3")      # downloaded, then removed
        corpus.seed(episodes)
        with db.tx() as conn:
            conn.execute("INSERT INTO episodes (id, title, published, status) "
                         "VALUES ('ep-new', 'Not transcribed yet', '2026-01-01', 'downloaded')")
            conn.execute("UPDATE episodes SET description='About sugar pills.', summary='A summary.' "
                         "WHERE id='ep-placebo'")
        self.client = TestClient(ragio_app.app)


class TranscriptApiTests(TranscriptTestCase):
    def test_json_is_the_episode_and_its_paragraphs_of_segments(self) -> None:
        response = self.client.get("/api/episodes/ep-placebo/transcript")
        self.assertEqual(response.status_code, 200, response.text)
        doc = response.json()
        self.assertEqual(doc["episode"], {
            "id": "ep-placebo", "title": "Placebo", "published": "2007-05-18", "duration_sec": 38,
            "page_url": "https://example.org/placebo", "status": "indexed", "error": None,
            "description": "About sugar pills.", "summary": "A summary.", "has_audio": True})
        self.assertEqual((doc["segments"], doc["words"]), (8, 47))
        # the six-second pause before 0:30 splits the episode in two paragraphs
        self.assertEqual([(p["start"], p["end"], p["start_hms"]) for p in doc["paragraphs"]],
                         [(0.0, 24.0, "0:00"), (30.0, 38.0, "0:30")])
        self.assertEqual(doc["paragraphs"][1]["segments"], [
            {"idx": 6, "start": 30.0, "end": 34.0, "text": "After the break, the café study."},
            {"idx": 7, "start": 34.0, "end": 38.0, "text": "Placebos even work on dogs."}])

    def test_the_transcript_never_leaks_the_audio_path_and_needs_no_qdrant(self) -> None:
        touched = AssertionError("reading a transcript must not touch Qdrant")
        with mock.patch.object(index, "qdrant", side_effect=touched):
            response = self.client.get("/api/episodes/ep-placebo/transcript")
        self.assertNotIn(str(self.tmp), response.text)
        self.assertNotIn("audio_path", response.text)

    def test_has_audio_is_false_when_the_file_is_gone_or_was_never_downloaded(self) -> None:
        for episode_id in ("ep-will", "ep-memory"):
            with self.subTest(episode=episode_id):
                doc = self.client.get(f"/api/episodes/{episode_id}/transcript").json()
                self.assertIs(doc["episode"]["has_audio"], False)

    def test_plain_text(self) -> None:
        response = self.client.get("/api/episodes/ep-placebo/transcript", params={"format": "txt"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(response.text.splitlines(), [
            "Placebo",
            "Radiolab · 2007-05-18 · https://example.org/placebo",
            "",
            "[0:00] Welcome back to the lab today. We are asking about the placebo effect and why sugar pills "
            "work. A doctor in Boston ran trials. Patients knew the pills were fake. They still felt better, he said.",
            "",
            "[0:30] After the break, the café study. Placebos even work on dogs.",
        ])

    def test_webvtt_and_srt_have_one_cue_per_segment(self) -> None:
        vtt = self.client.get("/api/episodes/ep-will/transcript", params={"format": "vtt"})
        self.assertEqual(vtt.headers["content-type"], "text/vtt; charset=utf-8")
        self.assertEqual(vtt.text.split("\n\n")[:3], [
            "WEBVTT",
            "00:00:00.000 --> 00:00:05.000\nDo we really have free",
            "00:00:05.000 --> 00:00:10.000\nwill, or is it decided?"])
        self.assertEqual(vtt.text.count(" --> "), 4)

        srt = self.client.get("/api/episodes/ep-will/transcript", params={"format": "srt"})
        self.assertEqual(srt.headers["content-type"], "application/x-subrip; charset=utf-8")
        self.assertEqual(srt.text.split("\n\n")[0], "1\n00:00:00,000 --> 00:00:05,000\nDo we really have free")
        self.assertTrue(srt.text.rstrip().split("\n\n")[-1].startswith("4\n00:00:15,000 --> 00:00:20,000\n"))

    def test_cue_text_cannot_break_out_of_its_cue(self) -> None:
        doc = {"episode": {}, "paragraphs": [{"segments": [seg(1, 2, "a --> b <i>R&D</i>\n\nnext")]}]}
        self.assertEqual(transcript.render(doc, "vtt"),
                         "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\na --&gt; b &lt;i&gt;R&amp;D&lt;/i&gt; next\n")
        self.assertEqual(transcript.render(doc, "srt"),
                         "1\n00:00:01,000 --> 00:00:02,000\na -> b <i>R&D</i> next\n")
        with self.assertRaises(ValueError):
            transcript.render(doc, "docx")

    def test_an_untranscribed_episode_says_so(self) -> None:
        doc = self.client.get("/api/episodes/ep-new/transcript").json()
        self.assertEqual((doc["paragraphs"], doc["segments"], doc["episode"]["status"]), ([], 0, "downloaded"))
        for fmt in ("txt", "vtt", "srt"):
            with self.subTest(format=fmt):
                response = self.client.get("/api/episodes/ep-new/transcript", params={"format": fmt})
                self.assertEqual(response.status_code, 404, response.text)
                self.assertIn("no transcript yet (status: downloaded)", response.json()["detail"])

    def test_unknown_episode_and_unknown_format(self) -> None:
        self.assertEqual(self.client.get("/api/episodes/nope/transcript").status_code, 404)
        self.assertEqual(self.client.get("/api/episodes/ep-will/transcript", params={"format": "docx"}).status_code, 422)

    def test_the_episode_list_names_why_an_episode_failed(self) -> None:
        with db.tx() as conn:
            db.set_status(conn, "ep-new", "failed", "transcribe: out of memory")
        listed = {ep["id"]: ep for ep in self.client.get("/api/episodes").json()}
        self.assertEqual((listed["ep-new"]["status"], listed["ep-new"]["error"]), ("failed", "transcribe: out of memory"))
        self.assertIsNone(listed["ep-placebo"]["error"])
        self.assertNotIn("audio_path", listed["ep-placebo"])


class AudioTests(TranscriptTestCase):
    def test_the_whole_file(self) -> None:
        response = self.client.get("/api/episodes/ep-placebo/audio")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "audio/mpeg")
        self.assertEqual(response.headers["accept-ranges"], "bytes")
        self.assertEqual(response.content, AUDIO)

    def test_a_range_request_gets_just_those_bytes(self) -> None:
        """A browser seeks by asking for a byte range; without 206 it would restart from zero."""
        response = self.client.get("/api/episodes/ep-placebo/audio", headers={"Range": "bytes=10-19"})
        self.assertEqual(response.status_code, 206, response.text)
        self.assertEqual(response.headers["content-range"], f"bytes 10-19/{len(AUDIO)}")
        self.assertEqual(response.content, AUDIO[10:20])

        tail = self.client.get("/api/episodes/ep-placebo/audio", headers={"Range": "bytes=60-"})
        self.assertEqual((tail.status_code, tail.content), (206, AUDIO[60:]))

    def test_no_audio_is_404_with_what_to_run(self) -> None:
        for episode_id, why in (("ep-will", "the file was deleted"), ("ep-memory", "never downloaded")):
            with self.subTest(episode=episode_id, why=why):
                response = self.client.get(f"/api/episodes/{episode_id}/audio")
                self.assertEqual(response.status_code, 404, response.text)
                self.assertIn("python -m ragio download", response.json()["detail"])
        unknown = self.client.get("/api/episodes/nope/audio")
        self.assertEqual((unknown.status_code, unknown.json()["detail"]), (404, "unknown episode"))


class TranscriptCliTests(TranscriptTestCase):
    def run_cli(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["transcript", *argv])
        return out.getvalue()

    def test_transcript_prints_text_by_default_and_the_other_formats_on_request(self) -> None:
        self.assertTrue(self.run_cli("ep-will").startswith("Free Will & Fate\nRadiolab · 2012-03-02"))
        self.assertTrue(self.run_cli("ep-will", "--format", "vtt").startswith("WEBVTT\n\n00:00:00.000 --> "))
        self.assertTrue(self.run_cli("ep-will", "--format", "srt").startswith("1\n00:00:00,000 --> "))
        self.assertEqual(json.loads(self.run_cli("ep-will", "--format", "json"))["segments"], 4)

    def test_transcript_says_when_there_is_nothing_to_print(self) -> None:
        for episode_id, message in (("nope", "unknown episode nope"), ("ep-new", "not transcribed yet")):
            with self.subTest(episode=episode_id):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_cli(episode_id)
                self.assertIn(message, str(stopped.exception))


if __name__ == "__main__":
    unittest.main()
