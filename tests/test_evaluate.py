"""How `ragio eval` scores the golden questions: a hit is any expected episode, the moment is the
first one's passage covering the answer's second, and the scores are given by kind. Offline: a fake
retrieve stands in for Qdrant and Ollama, and the shipped eval file is checked for its shape."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ragio import evaluate
from ragio.rag import EpisodeHit, Passage

EVAL_FILE = Path(__file__).resolve().parent.parent / "eval" / "questions.jsonl"
KINDS = {"fact", "person", "sound", "about"}


def hit(episode_id: str, *spans: tuple[float, float]) -> EpisodeHit:
    passages = [Passage(episode_id=episode_id, title=episode_id, published="2020-01-01", page_url="", start=a, end=b,
                        text="", score=1.0, lo_idx=0, hi_idx=0) for a, b in spans]
    return EpisodeHit(episode_id=episode_id, title=episode_id, published="2020-01-01", page_url="", score=1.0,
                      passages=passages)


class ScoreTests(unittest.TestCase):
    def run_eval(self, rows: list[dict], answers: dict[str, list[EpisodeHit]]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "questions.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            with mock.patch.object(evaluate, "retrieve", side_effect=lambda q: answers[q]), \
                    contextlib.redirect_stdout(io.StringIO()):
                return evaluate.run_eval(str(path))

    def test_any_expected_episode_is_a_hit_and_the_moment_needs_the_first(self) -> None:
        rows = [
            {"q": "first", "expect": ["a", "a-rerun"], "kind": "fact", "at": 100.0},
            {"q": "rerun", "expect": ["b", "b-rerun"], "kind": "fact", "at": 100.0},
            {"q": "missed", "expect": ["c"], "kind": "person", "at": 50.0},
            {"q": "about", "expect": ["d"], "kind": "about", "at": None, "checked": True},
        ]
        answers = {
            "first": [hit("x", (0, 60)), hit("a", (90, 160))],      # rank 2, its passage covers 100 s
            "rerun": [hit("b-rerun", (90, 160))],                    # rank 1, but not the timed episode
            "missed": [hit(f"y{i}") for i in range(8)],              # not in the results at all
            "about": [hit("d", (0, 60))],
        }
        result = self.run_eval(rows, answers)
        self.assertEqual(result["n"], 4)
        self.assertEqual((result["hit@1"], result["hit@3"], result["hit@5"]), (0.5, 0.75, 0.75))
        self.assertEqual((result["moment@5"], result["timed"]), (round(1 / 3, 4), 3))
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["by_kind"]["fact"], {"n": 2, "hit@1": 0.5, "hit@3": 1.0, "hit@5": 1.0,
                                                     "moment@5": 0.5, "timed": 2})
        self.assertEqual(result["by_kind"]["person"]["hit@5"], 0.0)
        self.assertNotIn("moment@5", result["by_kind"]["about"])

    def test_a_passage_starting_just_after_the_answer_still_counts(self) -> None:
        rows = [{"q": "q", "expect": ["a"], "kind": "fact", "at": 100.0}]
        late = self.run_eval(rows, {"q": [hit("a", (100 + evaluate.LEAD_SECONDS, 200))]})
        later = self.run_eval(rows, {"q": [hit("a", (100 + evaluate.LEAD_SECONDS + 1, 200))]})
        self.assertEqual((late["moment@5"], later["moment@5"]), (1.0, 0.0))

    def test_old_rows_without_kind_or_time_still_score(self) -> None:
        result = self.run_eval([{"q": "q", "expect": ["a"]}, {"q": "p", "expect": ["REPLACE_WITH_EPISODE_ID"]}],
                               {"q": [hit("a")]})
        self.assertEqual((result["n"], result["skipped"], result["hit@1"]), (1, 1, 1.0))
        self.assertNotIn("by_kind", result)
        self.assertNotIn("moment@5", result)


class ShippedSetTests(unittest.TestCase):
    """The golden set itself (explore plan § 4.0.3): its shape, not its answers."""

    def setUp(self) -> None:
        self.rows = [json.loads(line) for line in EVAL_FILE.read_text().splitlines() if line.strip()]

    def test_rows_have_every_field(self) -> None:
        for row in self.rows:
            with self.subTest(q=row["q"][:40]):
                self.assertEqual(set(row), {"q", "expect", "kind", "at", "answer", "checked"})
                self.assertIn(row["kind"], KINDS)
                self.assertTrue(row["expect"] and all(len(e) == 12 for e in row["expect"]))
                self.assertEqual(len(set(row["expect"])), len(row["expect"]))
                self.assertIsInstance(row["checked"], bool)
                self.assertLessEqual(len(row["answer"].split()), 25, "the answer is a note, not a quotation")
                if row["kind"] == "about":
                    self.assertIsNone(row["at"])
                else:
                    self.assertGreaterEqual(row["at"], 0)

    def test_every_kind_has_ten_and_questions_are_unique(self) -> None:
        counts = {k: sum(r["kind"] == k for r in self.rows) for k in KINDS}
        self.assertGreaterEqual(min(counts.values()), 10, counts)  # eval/README.md: "at least ten each"
        self.assertEqual(len({r["q"] for r in self.rows}), len(self.rows))


if __name__ == "__main__":
    unittest.main()
