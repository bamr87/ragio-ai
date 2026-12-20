"""build_prompt keeps the evidence a ranked prefix and its labels contiguous (issue #20, now #40).

The budget used to break only the inner loop, so a lower-ranked episode could still add evidence
after a better passage was dropped, and the label counter moved before the budget check, so the
sources skipped numbers ([E1] [E3]). Offline: build_prompt is called directly on fake hits.
"""
from __future__ import annotations

import re
import unittest

from ragio import rag


def passage(episode: str, chars: int, idx: int = 0, start: float = 0.0) -> rag.Passage:
    return rag.Passage(episode_id=episode, title=f"Title {episode}", published="2010-01-01", page_url="",
                       start=start, end=start + 60.0, text="x" * chars, score=1.0, lo_idx=idx, hi_idx=idx)


def hit(episode: str, *passages: rag.Passage) -> rag.EpisodeHit:
    return rag.EpisodeHit(episode_id=episode, title=f"Title {episode}", published="2010-01-01", page_url="",
                          score=1.0, passages=list(passages))


def evidence(prompt: str) -> str:
    return prompt.split("# EVIDENCE\n", 1)[1].split("\n# QUESTION\n", 1)[0]


class BuildPromptTests(unittest.TestCase):
    def test_the_issue_fixture_keeps_only_what_fits_before_the_first_overflow(self) -> None:
        # Budget 300; e1 has a 100- and a 500-character passage; e2, ranked lower, has 50.
        hits = [hit("e1", passage("e1", 100), passage("e1", 500, idx=1)), hit("e2", passage("e2", 50))]
        _, sources = rag.build_prompt("q", hits, max_chars=300)
        self.assertEqual([s["label"] for s in sources], ["E1"])
        self.assertEqual({s["episode_id"] for s in sources}, {"e1"})

    def test_labels_are_contiguous_when_a_middle_passage_overflows(self) -> None:
        hits = [hit("a", passage("a", 80), passage("a", 80, idx=1)), hit("b", passage("b", 900)),
                hit("c", passage("c", 20)), hit("d", passage("d", 20))]
        prompt, sources = rag.build_prompt("q", hits, max_chars=400)
        labels = [s["label"] for s in sources]
        self.assertEqual(labels, [f"E{i}" for i in range(1, len(sources) + 1)])
        self.assertEqual([s["episode_id"] for s in sources], ["a", "a"], "nothing ranked after b's passage is added")

    def test_every_tag_in_the_prompt_is_a_source_and_the_other_way_round(self) -> None:
        hits = [hit("a", passage("a", 150), passage("a", 150, idx=1)), hit("b", passage("b", 150))]
        for budget in (100, 250, 500, 24_000):
            with self.subTest(budget=budget):
                prompt, sources = rag.build_prompt("q", hits, max_chars=budget)
                tags = re.findall(r"^\[(E\d+)\]", evidence(prompt), re.M)
                self.assertEqual(tags, [s["label"] for s in sources])

    def test_the_evidence_stays_within_the_budget(self) -> None:
        hits = [hit(f"e{n}", *(passage(f"e{n}", 40 + 17 * k, idx=k) for k in range(4))) for n in range(6)]
        for budget in (0, 1, 120, 333, 1000, 2500):
            with self.subTest(budget=budget):
                prompt, sources = rag.build_prompt("q", hits, max_chars=budget)
                blocks = [b for b in re.split(r"(?m)^(?=\[E\d+\] )", evidence(prompt)) if b.strip()]
                self.assertEqual(len(blocks), len(sources))
                # each block is the text build_prompt measured, plus the "\n" that joins them
                self.assertLessEqual(sum(len(b) for b in blocks) - max(len(blocks) - 1, 0), budget)

    def test_when_everything_fits_every_passage_is_kept_in_ranking_order(self) -> None:
        hits = [hit("a", passage("a", 10), passage("a", 10, idx=1)), hit("b", passage("b", 10))]
        _, sources = rag.build_prompt("q", hits)
        self.assertEqual([(s["label"], s["episode_id"]) for s in sources], [("E1", "a"), ("E2", "a"), ("E3", "b")])

    def test_a_first_passage_larger_than_the_budget_leaves_no_evidence(self) -> None:
        prompt, sources = rag.build_prompt("q", [hit("a", passage("a", 5000)), hit("b", passage("b", 5))], max_chars=100)
        self.assertEqual(sources, [])
        self.assertNotIn("[E", evidence(prompt))


if __name__ == "__main__":
    unittest.main()
