"""Every cited passage fits one clip, so every source's play button works.

Neighbor expansion used to merge every touching hit in an episode into one passage, which could
run 12–14 minutes, and /api/clip refuses more than clips.MAX_CLIP_SECONDS (10 min): the top
source of an answer often had a clip URL that answered 400. Offline: a temp SQLite holds the
windows and a fake retriever stands in for Qdrant.
"""
from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException

import app as ragio_app
from ragio import clips, config, db, rag

WINDOW = 100.0  # seconds each test window lasts; consecutive windows overlap by 5 s, like real ones


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        with db.tx() as conn:
            conn.execute("INSERT INTO episodes (id, title, published, page_url) VALUES ('ep', 'Stress', '2007-04-09', '')")
            conn.executemany(
                'INSERT INTO windows (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                [("ep", i, i * WINDOW, i * WINDOW + WINDOW + 5, f"w{i}") for i in range(40)],
            )

    def retrieve(self, hits: list[int], neighbors: int = 1) -> list[rag.Passage]:
        """rag.retrieve over a fake retriever that returns these window indexes, best first."""
        nodes = [types.SimpleNamespace(score=1.0 - n / 100, metadata={
            "episode_id": "ep", "idx": idx, "title": "Stress", "published": "2007-04-09", "page_url": ""})
            for n, idx in enumerate(hits)]
        fake = types.SimpleNamespace(retrieve=lambda question: nodes)
        with mock.patch.object(rag, "retriever", return_value=fake):
            episodes = rag.retrieve("stress", neighbors=neighbors)
        self.assertEqual(len(episodes), 1)
        return episodes[0].passages

    def assert_every_clip_plays(self, passages: list[rag.Passage]) -> None:
        """Each source's clip_url passes /api/clip's own window check."""
        hit = rag.EpisodeHit(episode_id="ep", title="Stress", published="2007-04-09", page_url="",
                             score=1.0, passages=passages)
        _, sources = rag.build_prompt("q", [hit])
        self.assertEqual(len(sources), len(passages))
        for source in sources:
            query = parse_qs(urlparse(source["clip_url"]).query)
            start, end = float(query["start"][0]), float(query["end"][0])
            ragio_app._check_window(start, end, clips.MAX_CLIP_SECONDS, "clip")  # raises 400 if not

    def test_touching_hits_still_merge_while_they_fit_one_clip(self) -> None:
        passages = self.retrieve([3, 4])
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in passages], [(2, 5)])
        self.assertEqual(passages[0].text, "w2 w3 w4 w5")
        self.assertEqual(passages[0].score, 1.0)

    def test_a_long_run_of_hits_is_split_into_playable_passages(self) -> None:
        passages = self.retrieve(list(range(10, 22)))  # merged, 11 windows: 20 minutes
        ranges = [(p.lo_idx, p.hi_idx) for p in passages]
        self.assertGreater(len(passages), 1)
        self.assertEqual(ranges[0][0], 9)
        self.assertEqual(ranges[-1][1], 22)
        for (_, hi), (lo, _) in zip(ranges, ranges[1:]):
            self.assertEqual(lo, hi + 1, "passages follow each other without repeating a window")
        for p in passages:
            self.assertLessEqual(p.end - p.start, clips.MAX_CLIP_SECONDS)
            self.assertEqual(p.text, " ".join(f"w{i}" for i in range(p.lo_idx, p.hi_idx + 1)))
        self.assert_every_clip_plays(passages)

    def test_a_hit_inside_the_last_passage_only_raises_its_score(self) -> None:
        p = rag.Passage("ep", "Stress", "2007-04-09", "", 200.0, 605.0, "w2 w3 w4 w5", 0.5, 2, 5)
        inner = rag.Passage("ep", "Stress", "2007-04-09", "", 300.0, 505.0, "w3 w4", 0.9, 3, 4)
        merged = rag._merge_overlaps([p, inner])
        self.assertEqual([(m.lo_idx, m.hi_idx, m.score) for m in merged], [(2, 5, 0.9)])

    def test_neighbors_are_dropped_when_they_alone_would_not_play(self) -> None:
        passages = self.retrieve([20], neighbors=3)  # 7 windows: 705 s
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in passages], [(20, 20)])
        self.assert_every_clip_plays(passages)

    def test_playable_agrees_with_the_clip_endpoint_at_the_boundary(self) -> None:
        # 1516.4 - 916.4 is 600.0000000000001 in floating point, so /api/clip refuses it.
        for start, end in ((916.4, 1516.4), (0.0, 600.0), (10.0, 609.9)):
            with self.subTest(start=start, end=end):
                try:
                    ragio_app._check_window(start, end, clips.MAX_CLIP_SECONDS, "clip")
                    accepted = True
                except HTTPException:
                    accepted = False
                self.assertEqual(rag._playable(start, end), accepted)


if __name__ == "__main__":
    unittest.main()
