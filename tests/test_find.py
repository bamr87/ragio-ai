"""Exact-word search over the transcripts (ragio/textsearch.py, GET /api/find, `ragio find`).

Offline by construction: the index is SQLite FTS5 inside the temp database each test seeds, and
the API test proves the route never touches Qdrant. The corpus is tests/corpus.py.
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import config, db, index, textsearch
from ragio.__main__ import main
from tests import corpus


class ParseQueryTests(unittest.TestCase):
    def test_what_a_person_types_becomes_a_safe_match_expression(self) -> None:
        cases = {
            "placebo": '("placebo")',
            "placebo effect": '("placebo" "effect")',
            '"placebo effect"': '("placebo effect")',
            "placeb*": '("placeb"*)',
            '"free wil"*': '("free wil"*)',
            "crispr OR cas9": '("crispr") OR ("cas9")',
            "memory -sleep": '(("memory")) NOT ("sleep")',
            'memory -"deep sleep" -dream': '(("memory")) NOT ("deep sleep" OR "dream")',
            # punctuation FTS5 would read as syntax is only ever text inside a string
            "don't": '("don\'t")',
            "AT&T C++ self-control": '("AT&T" "C++" "self-control")',
            'say "hello': '("say" "hello")',
            'a"b': '("a""b")',
            "NEAR(a b) AND col:x": '("NEAR(a" "b)" "AND" "col:x")',
            # an OR with nothing on one side, and punctuation alone, are dropped
            "OR placebo OR": '("placebo")',
            "placebo & - ?": '("placebo")',
        }
        for typed, expected in cases.items():
            with self.subTest(typed=typed):
                self.assertEqual(textsearch.parse_query(typed), expected)

    def test_a_query_with_nothing_to_look_for_is_refused(self) -> None:
        for typed in ("", "   ", "-sleep", '-"deep sleep"', "&&&", "OR", '""'):
            with self.subTest(typed=typed):
                with self.assertRaises(textsearch.QueryError):
                    textsearch.parse_query(typed)

    def test_every_parsed_query_is_valid_fts5(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(text)")
        for typed in ("don't", "AT&T C++", 'a"b', "NEAR(a b) AND col:x", "x -y", 'q OR "r s"*', "^start", "a:b", "(", "*"):
            with self.subTest(typed=typed):
                try:
                    match = textsearch.parse_query(typed)
                except textsearch.QueryError:
                    continue
                conn.execute("SELECT 1 FROM t WHERE t MATCH ?", (match,)).fetchall()  # raises on a syntax error


class FindTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(config, "DB_PATH", self.tmp / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        corpus.seed()

    def hits(self, query: str, **options) -> dict[str, list[float]]:
        """{episode_id: [hit start seconds]} for a query."""
        out = textsearch.find(query, **options)
        return {ep["episode_id"]: [hit["start"] for hit in ep["hits"]] for ep in out["episodes"]}


class FindTests(FindTestCase):
    def test_hits_are_grouped_by_episode_and_start_at_the_segment_that_says_the_word(self) -> None:
        out = textsearch.find("placebo", sort="oldest")
        self.assertEqual([ep["episode_id"] for ep in out["episodes"]], ["ep-placebo", "ep-will", "ep-undated"])
        first = out["episodes"][0]
        self.assertEqual((first["title"], first["published"], first["page_url"]),
                         ("Placebo", "2007-05-18", "https://example.org/placebo"))
        # "placebo" is said at 0:04 and, as "Placebos", at 0:34: the stem finds both.
        self.assertEqual([hit["start"] for hit in first["hits"]], [4.0, 34.0])
        self.assertEqual([hit["start_hms"] for hit in first["hits"]], ["0:04", "0:34"])
        self.assertEqual([hit["segment"] for hit in first["hits"]], [1, 7])

    def test_a_mention_in_the_segment_two_windows_share_is_one_hit(self) -> None:
        out = textsearch.find("placebo", episode="ep-will")
        (episode,) = out["episodes"]
        self.assertEqual(episode["n"], 2, "both overlapping windows match")
        self.assertEqual([hit["start"] for hit in episode["hits"]], [10.0])

    def test_totals_count_passages_and_episodes(self) -> None:
        out = textsearch.find("placebo")
        self.assertEqual((out["total"], out["episodes_total"]), (6, 3))
        self.assertEqual({ep["episode_id"]: ep["n"] for ep in out["episodes"]},
                         {"ep-placebo": 3, "ep-will": 2, "ep-undated": 1})

    def test_a_phrase_is_found_across_a_segment_boundary(self) -> None:
        # Whisper split "placebo | effect" and "free | will" over two segments each.
        self.assertEqual(self.hits('"placebo effect"'), {"ep-placebo": [4.0]})
        self.assertEqual(self.hits('"free will"'), {"ep-will": [0.0]})
        self.assertEqual(self.hits('"effect placebo"'), {})

    def test_words_only_have_to_share_a_passage(self) -> None:
        self.assertEqual(self.hits("doctor fake"), {"ep-placebo": [12.0]})
        self.assertEqual(self.hits("doctor dogs"), {}, "the two words are four windows apart")

    def test_prefix_or_and_exclusion(self) -> None:
        self.assertEqual(self.hits("neuro*"), {"ep-will": [15.0]})
        self.assertEqual(self.hits("dogs OR neurons", sort="oldest"), {"ep-placebo": [34.0], "ep-will": [15.0]})
        self.assertEqual(self.hits("memory"), {"ep-memory": [0.0, 15.0]})
        self.assertEqual(self.hits("memory -sleep"), {"ep-memory": [15.0]})

    def test_matching_ignores_case_accents_and_inflection(self) -> None:
        self.assertEqual(self.hits("CAFE"), {"ep-placebo": [30.0]})
        self.assertEqual(self.hits("trial"), {"ep-placebo": [12.0]})

    def test_sort_orders(self) -> None:
        def order(sort: str) -> list[str]:
            return [ep["episode_id"] for ep in textsearch.find("placebo", sort=sort)["episodes"]]

        self.assertEqual(order("oldest"), ["ep-placebo", "ep-will", "ep-undated"])
        self.assertEqual(order("newest"), ["ep-will", "ep-placebo", "ep-undated"])
        self.assertEqual(order("mentions"), ["ep-placebo", "ep-will", "ep-undated"])
        self.assertCountEqual(order("relevance"), ["ep-placebo", "ep-will", "ep-undated"])
        with self.assertRaises(textsearch.QueryError):
            textsearch.find("placebo", sort="random")

    def test_year_filter_narrows_the_list_but_not_the_timeline(self) -> None:
        everything = textsearch.find("placebo")
        only_2012 = textsearch.find("placebo", year_from=2012, year_to=2012)
        self.assertEqual([ep["episode_id"] for ep in only_2012["episodes"]], ["ep-will"])
        self.assertEqual((only_2012["total"], only_2012["episodes_total"]), (2, 1))
        timeline = [{"year": 2007, "n": 3}, {"year": 2012, "n": 2}]
        self.assertEqual(everything["years"], timeline)
        self.assertEqual(only_2012["years"], timeline, "the undated episode has no year to count under")
        self.assertEqual(self.hits("placebo", year_to=2007), {"ep-placebo": [4.0, 34.0]})
        self.assertEqual(self.hits("placebo", year_from=2030), {})

    def test_paging_and_per_episode_cap(self) -> None:
        page = textsearch.find("placebo", sort="oldest", limit=1, offset=1)
        self.assertEqual([ep["episode_id"] for ep in page["episodes"]], ["ep-will"])
        self.assertEqual((page["total"], page["episodes_total"]), (6, 3), "totals describe the whole result")
        capped = textsearch.find("placebo", episode="ep-placebo", per_episode=1)["episodes"][0]
        self.assertEqual((capped["n"], len(capped["hits"])), (3, 1))

    def test_snippet_highlights_cover_the_matched_words(self) -> None:
        out = textsearch.find('"placebo effect" OR dogs', episode="ep-placebo")
        marked = [hit["snippet"][a:b] for hit in out["episodes"][0]["hits"] for a, b in hit["highlights"]]
        self.assertEqual(marked, ["placebo effect", "dogs"])

    def test_hit_carries_a_playable_clip_and_no_more_text_than_a_snippet(self) -> None:
        hit = textsearch.find("doctor")["episodes"][0]["hits"][0]
        self.assertEqual(hit["clip_url"], "/api/clip?ep=ep-placebo&start=12.0&end=20.0")
        self.assertEqual((hit["start"], hit["end"], hit["end_hms"]), (12.0, 20.0, "0:20"))
        self.assertLessEqual(len(hit["snippet"]), textsearch.SNIPPET_CHARS + 2)


class LongWindowTests(unittest.TestCase):
    """At full size a window holds ~25 segments: the snippet is cut, the timestamp still exact."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(config, "DB_PATH", Path(tmp.name) / "ragio.sqlite")
        patcher.start()
        self.addCleanup(patcher.stop)
        segments = [(i * 5, i * 5 + 5, f"Filler sentence number {i} goes right here.") for i in range(30)]
        segments[17] = (85, 90, "Then the zeppelin drifted over the harbour.")
        corpus.seed([{"id": "ep-long", "title": "Long", "published": "2020-01-01", "page_url": "",
                      "segments": segments}], window_words=220)

    def test_snippet_is_cut_around_the_match_and_the_hit_starts_at_its_segment(self) -> None:
        out = textsearch.find("zeppelin")
        (hit,) = out["episodes"][0]["hits"]
        self.assertEqual((hit["start"], hit["segment"], hit["window"]), (85.0, 17, 0))
        self.assertTrue(hit["snippet"].startswith("…") and hit["snippet"].endswith("…"))
        self.assertLessEqual(len(hit["snippet"]), textsearch.SNIPPET_CHARS + 2)
        self.assertEqual([hit["snippet"][a:b] for a, b in hit["highlights"]], ["zeppelin"])
        self.assertNotIn("\x02", hit["snippet"])


class IndexSyncTests(FindTestCase):
    def test_the_index_follows_inserts_updates_and_deletes(self) -> None:
        with db.tx() as conn:
            conn.execute('INSERT INTO windows (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                         ("ep-undated", 1, 4.0, 8.0, "A xylophone appears."))
        self.assertEqual(self.hits("xylophone"), {"ep-undated": [4.0]})
        with db.tx() as conn:
            conn.execute("UPDATE windows SET text='A marimba appears.' WHERE episode_id='ep-undated' AND idx=1")
        self.assertEqual(self.hits("xylophone"), {})
        self.assertEqual(self.hits("marimba"), {"ep-undated": [4.0]})
        with db.tx() as conn:  # what `ragio chunk` does before it rewrites an episode's windows
            conn.execute("DELETE FROM windows WHERE episode_id='ep-undated'")
        self.assertEqual(self.hits("marimba"), {})
        self.assertEqual(self.hits("placebo", episode="ep-undated"), {})

    def test_a_database_chunked_before_the_index_existed_is_indexed_on_first_use(self) -> None:
        old = self.tmp / "old.sqlite"
        conn = sqlite3.connect(old)  # the schema as it was: windows, no index, user_version 0
        conn.executescript(db.SCHEMA)
        conn.execute("INSERT INTO episodes (id, title, published) VALUES ('old', 'Old', '1999-01-01')")
        conn.execute('INSERT INTO windows (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                     ("old", 0, 0.0, 9.0, "An heirloom tomato."))
        conn.commit()
        conn.close()
        with mock.patch.object(config, "DB_PATH", old):
            self.assertEqual(self.hits("heirloom"), {"old": [0.0]})
            with db.tx() as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.FTS_VERSION)

    def test_rebuild_restores_a_damaged_index(self) -> None:
        with db.tx() as conn:
            conn.execute("INSERT INTO windows_fts(windows_fts) VALUES ('delete-all')")
        self.assertEqual(self.hits("placebo"), {})
        with contextlib.redirect_stdout(io.StringIO()):
            main(["find", "--rebuild"])
        self.assertEqual(len(self.hits("placebo")), 3)

    def test_without_fts5_the_database_still_works_and_search_says_why(self) -> None:
        no_fts5 = "CREATE VIRTUAL TABLE IF NOT EXISTS windows_fts USING no_such_module(text);"
        fresh = self.tmp / "fresh.sqlite"
        with mock.patch.object(db, "FTS_SCHEMA", no_fts5), mock.patch.object(db, "_fts_error", None), \
                mock.patch.object(config, "DB_PATH", fresh), self.assertLogs("ragio.db", level="WARNING"):
            with db.tx() as conn:  # the pipeline's own tables are still there to use
                conn.execute("INSERT INTO episodes (id, title) VALUES ('e', 'E')")
            with self.assertRaises(textsearch.Unavailable):
                textsearch.find("placebo")
            response = TestClient(ragio_app.app).get("/api/find", params={"q": "placebo"})
            self.assertEqual(response.status_code, 501, response.text)
            self.assertIn("FTS5", response.json()["detail"])
        self.assertIsNone(db.fts_error())


class FindApiTests(FindTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = TestClient(ragio_app.app)

    def test_find_answers_from_sqlite_alone(self) -> None:
        touched = AssertionError("exact-word search must not touch Qdrant")
        with mock.patch.object(index, "qdrant", side_effect=touched), \
                mock.patch.object(index, "load_index", side_effect=touched):
            response = self.client.get("/api/find", params={"q": '"placebo effect"'})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["query"], '"placebo effect"')
        self.assertEqual([ep["episode_id"] for ep in body["episodes"]], ["ep-placebo"])
        self.assertEqual(body["episodes"][0]["hits"][0]["start_hms"], "0:04")

    def test_query_options_reach_the_search(self) -> None:
        response = self.client.get("/api/find", params={
            "q": "placebo", "sort": "newest", "year_from": 2012, "limit": 1, "per_episode": 1})
        body = response.json()
        self.assertEqual([ep["episode_id"] for ep in body["episodes"]], ["ep-will"])
        self.assertEqual((body["sort"], body["limit"], body["episodes_total"]), ("newest", 1, 1))

    def test_bad_requests(self) -> None:
        self.assertEqual(self.client.get("/api/find").status_code, 422)
        self.assertEqual(self.client.get("/api/find", params={"q": "x", "sort": "random"}).status_code, 422)
        self.assertEqual(self.client.get("/api/find", params={"q": "x", "limit": 0}).status_code, 422)
        only_excluded = self.client.get("/api/find", params={"q": "-sleep"})
        self.assertEqual(only_excluded.status_code, 400, only_excluded.text)
        self.assertIn("nothing to search for", only_excluded.json()["detail"])

    def test_no_match_is_an_empty_result_not_an_error(self) -> None:
        body = self.client.get("/api/find", params={"q": "zyzzyva"}).json()
        self.assertEqual((body["total"], body["episodes_total"], body["episodes"], body["years"]), (0, 0, [], []))


class FindCliTests(FindTestCase):
    def run_cli(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["find", *argv])
        return out.getvalue()

    def test_find_prints_episodes_and_timestamped_snippets(self) -> None:
        text = self.run_cli("placebo", "--sort", "oldest")
        self.assertIn("6 passages in 3 episodes", text)
        self.assertIn("Placebo (2007-05-18)  3 passages  [ep-placebo]", text)
        self.assertRegex(text, r"\n\s+0:04  .*placebo")

    def test_find_json_and_filters(self) -> None:
        out = json.loads(self.run_cli("placebo", "--json", "--from", "2012", "--to", "2012"))
        self.assertEqual([ep["episode_id"] for ep in out["episodes"]], ["ep-will"])

    def test_find_reports_a_bad_query_and_a_missing_one(self) -> None:
        with self.assertRaises(SystemExit) as bad:
            self.run_cli("--", "-sleep")  # "--" keeps argparse from reading the exclusion as an option
        self.assertIn("nothing to search for", str(bad.exception))
        self.assertIn("ep-memory", self.run_cli("--", "-sleep memory"))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_cli()


if __name__ == "__main__":
    unittest.main()
