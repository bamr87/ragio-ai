"""The Episodes view's catalog (ragio/browse.py): a summary read into its text, themes and people,
and every episode with its named voices and the sounds heard in it. Offline: a temp SQLite seeded
from tests/corpus.py, with a hand-written context for one episode.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import browse, config, db
from tests import corpus

SUMMARY = """Summary: An invented hour about sugar pills
and the doctors who prescribe them.

Themes: Placebo, belief, Belief; medicine.

People: Ann Example (a doctor), Bo Sample, none mentioned"""


class ParseSummaryTests(unittest.TestCase):
    def test_the_three_lines(self) -> None:
        self.assertEqual(browse.parse_summary(SUMMARY), {
            "summary": "An invented hour about sugar pills\nand the doctors who prescribe them.",
            "themes": ["placebo", "belief", "medicine"],
            "people": ["Ann Example", "Bo Sample"],
        })

    def test_a_reply_in_another_form_is_all_summary(self) -> None:
        self.assertEqual(browse.parse_summary("Just a paragraph."), {"summary": "Just a paragraph.", "themes": [], "people": []})
        self.assertEqual(browse.parse_summary(None), {"summary": None, "themes": [], "people": []})
        self.assertEqual(browse.parse_summary("Summary: x\nPeople: None"), {"summary": "x", "themes": [], "people": []})

    def test_a_list_is_capped(self) -> None:
        many = "Summary: x\nThemes: " + ", ".join(f"t{i}" for i in range(40))
        self.assertEqual(len(browse.parse_summary(many)["themes"]), browse.MAX_ITEMS)


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        corpus.seed()
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET summary=? WHERE id='ep-placebo'", (SUMMARY,))
            conn.execute("UPDATE episodes SET summary='A summary in no form.' WHERE id='ep-will'")
            conn.execute("INSERT INTO context_runs (episode_id, version, transcript_key, scanned_at, duration) "
                         "VALUES ('ep-placebo', 1, 'k', '2026-12-01', 38)")
            conn.executemany("INSERT INTO speakers (episode_id, idx, name, source, seconds) VALUES (?,?,?,?,?)", [
                ("ep-placebo", 0, "Host Person", "introduced", 5.0),
                ("ep-placebo", 1, "Ann Example", "introduced", 20.0),
                ("ep-placebo", 2, None, None, 9.0),
                ("ep-placebo", 3, "Host Person", "introduced", 1.0),   # the same name twice: listed once
                ("ep-will", 0, "Not Current", "introduced", 4.0),      # no context run: not shown
            ])
            conn.executemany('INSERT INTO context_spans (episode_id, layer, start, "end", label) VALUES (?,?,?,?,?)', [
                ("ep-placebo", "sound", 1, 2, "Laughter"),
                ("ep-placebo", "sound", 5, 6, "Laughter"),
                ("ep-placebo", "line", 8, 9, "Phone-quality audio"),
                ("ep-placebo", "music", 0, 30, "Music"),
                ("ep-placebo", "section", 30, 38, "Credits"),
            ])

    def test_each_episode_with_what_it_can_be_found_by(self) -> None:
        with db.tx() as conn:
            listed = {ep["id"]: ep for ep in browse.episodes(conn)}
        placebo = listed["ep-placebo"]
        self.assertEqual(placebo["themes"], ["placebo", "belief", "medicine"])
        self.assertEqual(placebo["people"], ["Ann Example", "Bo Sample"])
        self.assertEqual(placebo["voices"], ["Ann Example", "Host Person"])          # the most heard first
        self.assertEqual(placebo["sounds"], ["Laughter", "Phone-quality audio"])     # not music or sections
        self.assertTrue(placebo["has_context"])
        self.assertNotIn("audio_path", placebo)
        self.assertEqual((listed["ep-will"]["summary"], listed["ep-will"]["themes"], listed["ep-will"]["voices"]),
                         ("A summary in no form.", [], []))
        self.assertEqual((listed["ep-memory"]["summary"], listed["ep-memory"]["sounds"]), (None, []))

    def test_the_endpoints(self) -> None:
        client = TestClient(ragio_app.app)
        listed = client.get("/api/episodes").json()
        self.assertEqual([ep["id"] for ep in listed], ["ep-memory", "ep-will", "ep-placebo", "ep-undated"])
        self.assertEqual(listed[2]["voices"], ["Ann Example", "Host Person"])
        about = client.get("/api/episodes/ep-placebo/transcript").json()["episode"]["about"]
        self.assertEqual(about["themes"], ["placebo", "belief", "medicine"])
        self.assertTrue(about["summary"].startswith("An invented hour"))


if __name__ == "__main__":
    unittest.main()
