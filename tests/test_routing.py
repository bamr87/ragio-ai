"""Episode routing (FR15): summaries name candidate episodes, whose passages are searched too
("fuse") or alone ("filter"), and episodes are ranked by both rankings fused. Also what a summary
is written from. Offline: a temp SQLite holds the windows, and fakes stand in for Qdrant."""
from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from ragio import config, context, db, index, rag

EPISODES = ("A", "B", "C", "D")


def node(episode_id: str, idx: int, score: float) -> types.SimpleNamespace:
    return types.SimpleNamespace(node=types.SimpleNamespace(node_id=f"{episode_id}:{idx}"), score=score, metadata={
        "episode_id": episode_id, "idx": idx, "title": episode_id, "published": "2020-01-01", "page_url": ""})


class TempDB(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DB_PATH", Path(tmp.name) / "ragio.sqlite"), ("TOP_K", 8)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class RouteTests(TempDB):
    def setUp(self) -> None:
        super().setUp()
        with db.tx() as conn:
            for ep in EPISODES:
                conn.execute("INSERT INTO episodes (id, title, published, page_url) VALUES (?, ?, '2020-01-01', '')", (ep, ep))
                conn.executemany('INSERT INTO windows (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                                 [(ep, i, i * 60.0, i * 60.0 + 65, f"{ep}{i}") for i in range(10)])
        self.by_passages = [node("A", 2, 0.9), node("B", 5, 0.8)]        # the passage search alone
        self.by_route = [node("C", 1, 0.95), node("A", 2, 0.7)]          # within the routed episodes

    def retrieve(self, routing: str, routed: list[str]) -> tuple[list[str], mock.Mock, mock.Mock]:
        plain = mock.Mock(return_value=types.SimpleNamespace(retrieve=lambda q: list(self.by_passages)))
        within = mock.Mock(side_effect=lambda q, ids: [n for n in self.by_route if n.metadata["episode_id"] in ids])
        with mock.patch.object(config, "ROUTING", routing), mock.patch.object(rag, "route", return_value=routed), \
                mock.patch.object(rag, "retriever", plain), mock.patch.object(rag, "routed_nodes", within):
            hits = rag.retrieve("q")
        return [h.episode_id for h in hits], plain, within

    def test_off_is_the_passage_search_alone(self) -> None:
        order, _, within = self.retrieve("off", ["C", "A"])
        self.assertEqual(order, ["A", "B"])
        within.assert_not_called()

    def test_fuse_ranks_by_both_and_adds_routed_episodes(self) -> None:
        order, _, within = self.retrieve("fuse", ["C", "A"])
        # A: 2nd by summary and 1st by passages; C: 1st by summary only; B: 2nd by passages only
        self.assertEqual(order, ["A", "C", "B"])
        within.assert_called_once_with("q", ["C", "A"])

    def test_one_window_found_twice_is_one_passage(self) -> None:
        with mock.patch.object(config, "ROUTING", "fuse"), mock.patch.object(rag, "route", return_value=["C", "A"]), \
                mock.patch.object(rag, "retriever", return_value=types.SimpleNamespace(retrieve=lambda q: list(self.by_passages))), \
                mock.patch.object(rag, "routed_nodes", return_value=list(self.by_route)):
            hits = {h.episode_id: h for h in rag.retrieve("q")}
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in hits["A"].passages], [(1, 3)])

    def test_fuse_keeps_as_many_episodes_as_the_passage_search(self) -> None:
        with mock.patch.object(config, "TOP_K", 2):
            order, _, _ = self.retrieve("fuse", ["C", "A"])
        self.assertEqual(order, ["A", "C"])

    def test_filter_searches_only_the_routed_episodes(self) -> None:
        order, plain, _ = self.retrieve("filter", ["C", "A"])
        self.assertEqual(order, ["C", "A"])
        plain.assert_not_called()

    def test_without_summaries_routing_falls_back_to_passages(self) -> None:
        order, plain, within = self.retrieve("filter", [])
        self.assertEqual(order, ["A", "B"])
        within.assert_not_called()

    def test_no_summary_collection_is_looked_for_once_and_routes_nothing(self) -> None:
        client = mock.Mock()
        client.collection_exists.return_value = False
        with mock.patch.object(rag, "qdrant", return_value=client), mock.patch.dict(rag._indexes, clear=True), \
                self.assertLogs("ragio.rag", "WARNING"):
            self.assertEqual(rag.route("q"), [])
            self.assertEqual(rag.route("q"), [])
        client.collection_exists.assert_called_once()

    def test_route_lists_each_episode_once_best_first(self) -> None:
        summaries = types.SimpleNamespace(retrieve=lambda q: [node("D", 0, 0.9), node("B", 0, 0.8), node("D", 0, 0.7)])
        with mock.patch.dict(rag._indexes, {"summaries": summaries}):
            self.assertEqual(rag.route("q"), ["D", "B"])


class SummarySourceTests(TempDB):
    def seed(self, n: int, words: int = 30) -> list[dict]:
        segments = [{"idx": i, "start": i * 10.0, "end": i * 10.0 + 10, "text": f"line{i} " + "word " * words}
                    for i in range(n)]
        with db.tx() as conn:
            conn.execute("INSERT INTO episodes (id, title) VALUES ('ep', 'Ep')")
            conn.executemany('INSERT INTO segments (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                             [("ep", s["idx"], s["start"], s["end"], s["text"]) for s in segments])
        return segments

    def test_inserted_material_is_left_out(self) -> None:
        segments = self.seed(10)
        with db.tx() as conn:
            conn.execute('INSERT INTO repeats (episode_id, start, "end", first_segment, last_segment, origin, rule, '
                         "episodes, filled, transcript_key, version) VALUES ('ep', 20, 50, 2, 4, 'inserted', "
                         "'everywhere', 400, 0, ?, 1)", (context.transcript_key(segments),))
            text, excerpts = index.summary_source(conn, "ep")
        self.assertFalse(excerpts)
        self.assertNotIn("line3 ", text)
        self.assertIn("line1 ", text)
        self.assertIn("line5 ", text)

    def test_a_long_transcript_keeps_blocks_from_its_whole_length(self) -> None:
        self.seed(400, words=60)  # about 120,000 characters
        with mock.patch.object(config, "LLM_CONTEXT", 8192), db.tx() as conn:
            text, excerpts = index.summary_source(conn, "ep")
        budget = int((8192 - index.SUMMARY_ANSWER_TOKENS) * index.CHARS_PER_TOKEN) - len(index.SUMMARY_PROMPT)
        self.assertTrue(excerpts)
        self.assertLessEqual(len(text), budget)
        self.assertIn(" [...] ", text)
        self.assertIn("line0 ", text, "the start is kept")
        self.assertIn("line399 ", text, "and so is the end")

    def test_the_instructions_come_after_the_transcript(self) -> None:
        prompt = index.SUMMARY_PROMPT.format(title="T", text="TRANSCRIPT", excerpts="")
        self.assertLess(prompt.index("TRANSCRIPT"), prompt.index("write exactly three lines"))


if __name__ == "__main__":
    unittest.main()
