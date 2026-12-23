"""Material heard in many episodes, what of it was inserted at download, and what is left out because of it.

Offline: an invented archive of fifteen episodes, 2006–2026, built here. Every sentence is made up
for the tests. Each episode has words of its own, and some of the material below:

    spot A    a kettle ad, in 12 episodes of every age                        inserted: everywhere
    tail      a line after spot A in the ten oldest episodes only             inserted: inside a slot
    spot B    a fern ad, in 12 episodes of every age                          inserted: everywhere
    promo     a line after spot B, in episodes 4–13: neither every age nor one era   beside a slot
    rare      a spot in one episode only, between spot A and spot B           taken in: filled
    ident     a short sting in every episode, far from any spot               as produced: not in a slot
    underwriter  in the ten oldest episodes                                   as produced: of an era
"""
from __future__ import annotations

import random
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import qdrant_client
from qdrant_client import models

from ragio import chunk, config, db, index, rag, repeats, textsearch, transcript

SPOT_A = ["Brewing tonight? Lumen kettles sing the moment your water is ready.", "Every Lumen kettle is hand spun from copper in a small town workshop.",
          "It keeps your tea warm for hours without a single plug or wire.", "Families everywhere trust Lumen to start their quiet mornings well.",
          "Order a Lumen kettle this month and the second one ships free.", "Lumen kettles, because the best part of waking up is the whistle."]
TAIL = ["Ask for the copper model at the corner store near you today friends.", "Offer ends soon and limits apply in some regions of the country."]
SPOT_B = ["Your houseplants deserve better soil than the bag from the garage shelf.", "Fernly delivers living soil to your door every month in a paper box.",
          "Ferns grow greener and orchids bloom longer with Fernly in the pot.", "Visit fernly dot example slash lab and dig in for half price right now.",
          "Fernly, the soil your roots have been dreaming about all along."]
PROMO = ["And stay tuned for the winter puzzle hour on this very station next week.", "Puzzles, riddles and one very confused host every Thursday night at nine."]
RARE = ["Harbor bank keeps your savings dry when the tide of the market turns.", "Open a Harbor account by Friday and we will match your first deposit.",
        "Harbor bank, solid ground for every season of your life ahead."]
IDENT = ["Hold on, you are listening to the Lab of Sound, from the river station."]
UNDERWRITER = ["Support for this program comes from the Fennimore Trust, advancing the study of tides.",
               "Additional support comes from the Corvid Society for public knowledge of birds and weather.",
               "And from listeners like you who keep this program on the air every single week."]

VOCAB = ("lantern river copper meadow signal harbor orchid thunder pebble violin compass glacier ember willow "
         "falcon prism canyon quartz saddle tundra velvet walnut zephyr basalt cobalt dune ferry garnet hollow "
         "island jasper kelp lagoon marble nectar opal").split()
YEARS = [2006, 2007, 2009, 2010, 2012, 2013, 2015, 2016, 2017, 2019, 2020, 2022, 2023, 2024, 2026]
HAS_A = [i for i in range(15) if i not in (3, 8, 13)]
HAS_B = [i for i in range(15) if i not in (2, 6, 11)]
RARE_IN = 12


def own(rng: random.Random, i: int, n: int) -> list[str]:
    return [f"episode {i} line {k} " + " ".join(rng.choice(VOCAB) for _ in range(9)) for k in range(n)]


def archive() -> list[dict]:
    """The episodes, each {id, title, published, segments: [{idx, start, end, text}]}, and its parts' times."""
    rng = random.Random(42)
    episodes = []
    for i, year in enumerate(YEARS):
        lines: list[tuple[str, str]] = []
        lines += [("A", t) for t in (SPOT_A if i in HAS_A else [])]
        lines += [("tail", t) for t in (TAIL if i < 10 else [])]
        lines += [("rare", t) for t in (RARE if i == RARE_IN else [])]
        lines += [("B", t) for t in (SPOT_B if i in HAS_B else [])]
        lines += [("promo", t) for t in (PROMO if 4 <= i <= 13 else [])]
        lines += [("own", t) for t in own(rng, i, 20)]
        lines += [("ident", t) for t in IDENT]
        lines += [("own", t) for t in own(rng, i + 100, 10)]
        lines += [("underwriter", t) for t in (UNDERWRITER if i < 10 else [])]
        lines += [("own", t) for t in own(rng, i + 200, 5)]
        segments, kinds = [], []
        for k, (kind, text) in enumerate(lines):
            segments.append({"idx": k, "start": 4.0 * k, "end": 4.0 * k + 3.8, "text": text})
            kinds.append(kind)
        episodes.append({"id": f"ep{i:02d}", "title": f"Episode {i}", "published": f"{year}-06-01",
                         "segments": segments, "kinds": kinds})
    return episodes


def where(ep: dict, kind: str) -> tuple[float, float]:
    times = [seg for seg, k in zip(ep["segments"], ep["kinds"]) if k == kind]
    return times[0]["start"], times[-1]["end"]


class FindTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.episodes = archive()
        cls.by_id = {ep["id"]: ep for ep in cls.episodes}
        cls.found = repeats.find(cls.episodes)

    def span_at(self, ep_id: str, at: float) -> dict | None:
        return next((s for s in self.found.get(ep_id, []) if s["start"] <= at < s["end"]), None)

    def test_a_spot_in_files_of_every_age_is_inserted_with_its_slot(self) -> None:
        ep = self.by_id["ep05"]  # spot A, the old files' tail, spot B, the promo
        span = self.span_at("ep05", 0.0)
        self.assertEqual(span["origin"], repeats.INSERTED)
        self.assertEqual(span["start"], 0.0)
        self.assertEqual(span["end"], where(ep, "promo")[1], "the slot runs to the end of the promo")
        self.assertEqual(span["rule"], "everywhere+inside a slot+beside a slot")
        self.assertEqual((span["first_year"], span["last_year"]), (2006, 2026))
        self.assertGreaterEqual(span["episodes"], repeats.COMMON_EPISODES)
        self.assertIsNone(self.span_at("ep05", where(ep, "promo")[1] + 1), "the episode's own words are not in it")

    def test_a_spot_heard_in_one_file_between_two_inserted_ones_is_taken_in(self) -> None:
        ep = self.by_id[f"ep{RARE_IN:02d}"]
        span = self.span_at(ep["id"], 0.0)
        rare = where(ep, "rare")
        self.assertEqual(span["origin"], repeats.INSERTED)
        self.assertLessEqual(span["start"], rare[0])
        self.assertGreaterEqual(span["end"], rare[1])
        self.assertGreater(span["filled"], repeats.GAP_SECONDS)

    def test_the_show_s_own_material_is_as_produced(self) -> None:
        ep = self.by_id["ep05"]
        underwriter = self.span_at("ep05", where(ep, "underwriter")[0])
        self.assertEqual((underwriter["origin"], underwriter["rule"]), (repeats.PRODUCED, "of an era"))
        ident = self.span_at("ep05", where(ep, "ident")[0] + 0.1)
        if ident is not None:  # a single short line may be under MIN_SECONDS: then it is no span at all
            self.assertEqual((ident["origin"], ident["rule"]), (repeats.PRODUCED, "not in a slot"))

    def test_a_short_sting_heard_everywhere_is_not_taken_for_an_inserted_spot(self) -> None:
        for ep in self.episodes:
            span = self.span_at(ep["id"], where(ep, "ident")[0] + 0.1)
            self.assertTrue(span is None or span["origin"] == repeats.PRODUCED, ep["id"])

    def test_words_of_one_episode_are_never_repeated(self) -> None:
        for ep in self.episodes:
            for seg, kind in zip(ep["segments"], ep["kinds"]):
                if kind == "own":
                    self.assertIsNone(self.span_at(ep["id"], seg["start"] + 0.1), (ep["id"], seg["text"]))

    def test_an_archive_too_small_to_repeat_anything_finds_nothing(self) -> None:
        self.assertEqual(repeats.find(self.episodes[:repeats.COMMON_EPISODES - 1]), {})
        self.assertEqual(repeats.find([]), {})


class StoredTests(unittest.TestCase):
    """The spans in SQLite: what chunk leaves out, what the transcript shows, what goes back in the queue."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("DB_PATH", Path(tmp.name) / "ragio.sqlite"), ("TRANSCRIPT_DIR", Path(tmp.name))):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.episodes = archive()
        with db.tx() as conn:
            for ep in self.episodes:
                conn.execute("INSERT INTO episodes (id, title, published, status) VALUES (?,?,?,'indexed')",
                             (ep["id"], ep["title"], ep["published"]))
                conn.executemany('INSERT INTO segments (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                                 [(ep["id"], s["idx"], s["start"], s["end"], s["text"]) for s in ep["segments"]])

    def statuses(self) -> dict[str, str]:
        with db.tx() as conn:
            return dict(conn.execute("SELECT id, status FROM episodes").fetchall())

    def test_a_dry_run_stores_nothing(self) -> None:
        summary = repeats.find_repeats(dry_run=True)
        self.assertGreater(summary[repeats.INSERTED]["spans"], 0)
        with db.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM repeats").fetchone()[0], 0)
        self.assertEqual(set(self.statuses().values()), {"indexed"})

    def test_episodes_whose_inserted_material_changed_go_back_to_be_split_and_only_they(self) -> None:
        first = repeats.find_repeats()
        with_spots = set(HAS_A) | set(HAS_B)
        self.assertEqual(set(first["reset"]), {f"ep{i:02d}" for i in with_spots})
        self.assertEqual({ep for ep, status in self.statuses().items() if status == "transcribed"}, set(first["reset"]))
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='indexed'")
        self.assertEqual(repeats.find_repeats()["reset"], [], "the same spans again change nothing")

    def test_chunk_leaves_inserted_material_out_and_never_joins_across_it(self) -> None:
        repeats.find_repeats()
        chunk.chunk_pending()
        with db.tx() as conn:
            rows = conn.execute('SELECT episode_id, idx, start, "end", text, part FROM windows ORDER BY episode_id, idx').fetchall()
        text = " ".join(r["text"] for r in rows)
        for line in (*SPOT_A, *SPOT_B, *RARE):
            self.assertNotIn(line, text)
        for line in (*IDENT, *UNDERWRITER):
            self.assertIn(line, text, "the show's own recurring material is kept")
        # The tail and the promo are part of the slot where they sit between spots or beside one. In
        # ep06 they follow spot A with no spot B after them, and one era's line beside a single spot
        # is kept, as an underwriter read just before an inserted spot must be.
        for ep_id, kept in (("ep05", False), ("ep06", True)):
            said = " ".join(r["text"] for r in rows if r["episode_id"] == ep_id)
            self.assertEqual(TAIL[0] in said, kept, ep_id)
        ep = next(e for e in self.episodes if e["id"] == "ep05")
        slot_end = where(ep, "promo")[1]
        mine = [r for r in rows if r["episode_id"] == "ep05"]
        self.assertEqual([r["idx"] for r in mine], list(range(len(mine))))
        self.assertTrue(all(r["start"] > slot_end for r in mine), "the slot opens the episode, so every window is after it")
        self.assertEqual(textsearch.find("Lumen kettle")["total"], 0, "exact-word search does not find an inserted spot")
        self.assertGreater(textsearch.find("Fennimore Trust")["total"], 0)

    def test_the_transcript_keeps_inserted_material_and_says_so(self) -> None:
        repeats.find_repeats()
        chunk.chunk_pending()
        doc = transcript.load("ep05")
        said = " ".join(seg["text"] for para in doc["paragraphs"] for seg in para["segments"])
        self.assertIn(SPOT_A[0], said)
        inserted = [s for s in doc["repeats"] if s["origin"] == repeats.INSERTED]
        self.assertEqual(len(inserted), 1)
        self.assertEqual(inserted[0]["label"], "Inserted at download")
        self.assertIn("between two spots", inserted[0]["why"])
        self.assertIn(inserted[0]["end"], [para["end"] for para in doc["paragraphs"]], "a paragraph ends where the slot does")
        self.assertIn("[0:00–", transcript.render(doc, "txt"))
        self.assertIn("left out of search and answers", transcript.render(doc, "txt"))

    def test_spans_found_in_another_transcript_are_not_used(self) -> None:
        repeats.find_repeats()
        with db.tx() as conn:
            conn.execute("UPDATE segments SET text = text || ' (again)' WHERE episode_id='ep05' AND idx=40")
            segs = [dict(r) for r in db.get_segments(conn, "ep05")]
            self.assertEqual(repeats.inserted_segments(conn, "ep05", segs), set())
            self.assertEqual(repeats.spans(conn, "ep05", segs), [])


class PartTests(unittest.TestCase):
    """Windows on either side of inserted material are separate parts, and retrieval keeps to one."""

    def test_windows_never_span_a_cut(self) -> None:
        segs = [{"idx": i, "start": 10.0 * i, "end": 10.0 * i + 9, "text": f"own words number {i}"} for i in range(12)]
        wins = chunk.windows_for(segs, cut={4, 5, 6})
        self.assertEqual([w["idx"] for w in wins], list(range(len(wins))))
        self.assertEqual({w["part"] for w in wins}, {0, 1})
        for w in wins:
            self.assertFalse(w["start"] < 40.0 and w["end"] > 69.0, w)
            self.assertNotIn("number 5", w["text"])
        self.assertEqual(chunk.windows_for(segs), chunk.windows_for(segs, set()))
        self.assertEqual(chunk.own_parts(segs, {0, 11}), [segs[1:11]])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        with db.tx() as conn:
            conn.execute("INSERT INTO episodes (id, title, published, page_url) VALUES ('ep', 'Tides', '2010-01-01', '')")
            # windows 0-4 are part 0; an ad from 500 s to 620 s; windows 5-9 are part 1
            conn.executemany('INSERT INTO windows (episode_id, idx, start, "end", text, part) VALUES (?,?,?,?,?,?)',
                             [("ep", i, i * 100 + (120 if i >= 5 else 0), i * 100 + (120 if i >= 5 else 0) + 105, f"w{i}", int(i >= 5))
                              for i in range(10)])

    def retrieve(self, hits: list[int]) -> list[rag.Passage]:
        nodes = [types.SimpleNamespace(score=1.0 - n / 100, metadata={"episode_id": "ep", "idx": idx, "title": "Tides",
                                                                      "published": "2010-01-01", "page_url": ""})
                 for n, idx in enumerate(hits)]
        with mock.patch.object(rag, "retriever", return_value=types.SimpleNamespace(retrieve=lambda q: nodes)):
            return rag.retrieve("tides", neighbors=1)[0].passages

    def test_a_hit_beside_inserted_material_gets_no_neighbour_across_it(self) -> None:
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in self.retrieve([4])], [(3, 4)])
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in self.retrieve([5])], [(5, 6)])

    def test_hits_on_either_side_of_it_stay_two_passages(self) -> None:
        passages = self.retrieve([4, 5])
        self.assertEqual([(p.lo_idx, p.hi_idx) for p in passages], [(3, 4), (5, 6)])
        self.assertTrue(all(p.end <= 505 or p.start >= 620 for p in passages), "no clip plays the ad")


class StaleTests(unittest.TestCase):
    """Re-indexing an episode cut into fewer windows deletes its old last ones (Qdrant in memory)."""

    def test_only_the_episodes_points_that_were_not_written_again_go(self) -> None:
        client = qdrant_client.QdrantClient(":memory:")
        client.create_collection("c", vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE))
        ids = {ep: [index.node_id(ep, i) for i in range(5)] for ep in ("a", "b")}
        client.upsert("c", [models.PointStruct(id=pid, vector=[1.0, 0.0], payload={"episode_id": ep})
                            for ep, pids in ids.items() for pid in pids])
        index.drop_stale(client, "c", ["a"], ids["a"][:3])
        left = {str(p.id) for p in client.scroll("c", limit=100)[0]}
        self.assertEqual(left, {*ids["a"][:3], *ids["b"]})
        index.drop_stale(client, "c", ["b"], [])
        self.assertEqual({str(p.id) for p in client.scroll("c", limit=100)[0]}, set(ids["a"][:3]))
        index.drop_stale(client, "missing", ["a"], [])  # nothing written yet: no collection, nothing to do


if __name__ == "__main__":
    unittest.main()
