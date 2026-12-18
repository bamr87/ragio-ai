"""Citation export (issue #26): ragio/cite.py, `cite` on POST /api/ask and `ragio ask --cite`.

Offline: the formatter is pure, and the API and CLI tests replace rag.ask with fixed sources, so
nothing reaches Qdrant or Ollama.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import cite, rag
from ragio.__main__ import main

SOURCE = {
    "label": "E1", "episode_id": "a1b2c3d4e5f6", "title": "Placebo", "published": "2007-05-18",
    "page_url": "https://radiolab.org/podcast/91539-placebo", "start": 754.2, "end": 842.9,
    "start_hms": "12:34", "end_hms": "14:02", "score": 0.91,
    "clip_url": "/api/clip?ep=a1b2c3d4e5f6&start=754.2&end=842.9",
    "excerpt": "THE EXCERPT: words from the transcript that a citation must not carry",
}
NO_URL = {**SOURCE, "label": "E2", "episode_id": "ffff00001111", "title": "Stress [live] & 100% #1_take",
          "published": "", "page_url": "", "start": 3723.0, "end": 3790.0, "start_hms": "1:02:03", "end_hms": "1:03:10"}
ANSWER = {"question": "q", "answer": "The answer [E1 @ 12:34].", "sources": [SOURCE, NO_URL],
          "episodes": [{"episode_id": "a1b2c3d4e5f6", "title": "Placebo", "score": 0.91}]}


class FormatTests(unittest.TestCase):
    def test_text(self) -> None:
        self.assertEqual(cite.format_citation(SOURCE, "text"),
                         'Radiolab, "Placebo" (2007-05-18), 12:34–14:02, https://radiolab.org/podcast/91539-placebo')
        self.assertEqual(cite.format_citation(SOURCE), cite.format_citation(SOURCE, "text"))

    def test_markdown_links_the_title_to_the_episode_page(self) -> None:
        self.assertEqual(cite.format_citation(SOURCE, "md"),
                         'Radiolab, "[Placebo](https://radiolab.org/podcast/91539-placebo)" (2007-05-18), 12:34–14:02')

    def test_a_missing_url_and_date_are_left_out(self) -> None:
        self.assertEqual(cite.format_citation(NO_URL, "text"),
                         'Radiolab, "Stress [live] & 100% #1_take", 1:02:03–1:03:10')
        self.assertEqual(cite.format_citation(NO_URL, "md"),
                         r'Radiolab, "Stress \[live\] & 100% #1_take", 1:02:03–1:03:10')

    def test_json_is_a_dict_of_the_citable_fields(self) -> None:
        self.assertEqual(cite.format_citation(SOURCE, "json"), {
            "label": "E1", "show": "Radiolab", "title": "Placebo", "published": "2007-05-18",
            "episode_id": "a1b2c3d4e5f6", "start": 754.2, "end": 842.9, "start_hms": "12:34",
            "end_hms": "14:02", "page_url": "https://radiolab.org/podcast/91539-placebo"})
        self.assertIsNone(cite.format_citation(NO_URL, "json")["page_url"])
        self.assertIsNone(cite.format_citation(NO_URL, "json")["published"])

    def test_bibtex_is_a_misc_entry(self) -> None:
        self.assertEqual(cite.format_citation(SOURCE, "bibtex"), "\n".join([
            "@misc{radiolab_a1b2c3d4e5f6_754,",
            "  author = {{Radiolab}},",
            "  title = {Placebo},",
            "  howpublished = {Podcast episode},",
            "  year = {2007},",
            "  month = {5},",
            "  note = {Cited passage: 12:34--14:02},",
            "  url = {https://radiolab.org/podcast/91539-placebo}",
            "}"]))

    def test_bibtex_escapes_the_title_and_omits_what_is_unknown(self) -> None:
        entry = cite.format_citation(NO_URL, "bibtex")
        self.assertIn(r"title = {Stress [live] \& 100\% \#1\_take}", entry)
        for field in ("year", "month", "url"):
            self.assertNotIn(f"  {field} = ", entry)
        self.assertEqual(entry.count("{"), entry.count("}"), "braces stay balanced")
        self.assertTrue(re.fullmatch(r"@misc\{[\w]+,\n(  \w+ = \{.*\},?\n)+\}", entry), entry)

    def test_no_style_carries_transcript_text(self) -> None:
        for style in cite.STYLES:
            with self.subTest(style=style):
                self.assertNotIn("THE EXCERPT", json.dumps(cite.format_citation(SOURCE, style)))
                self.assertNotIn("THE EXCERPT", json.dumps(cite.references([SOURCE, NO_URL], style)))

    def test_unknown_style(self) -> None:
        with self.assertRaises(ValueError):
            cite.format_citation(SOURCE, "apa")

    def test_references_has_one_entry_per_source(self) -> None:
        self.assertEqual(cite.references([SOURCE, NO_URL], "text").splitlines(), [
            '[E1] Radiolab, "Placebo" (2007-05-18), 12:34–14:02, https://radiolab.org/podcast/91539-placebo',
            '[E2] Radiolab, "Stress [live] & 100% #1_take", 1:02:03–1:03:10'])
        self.assertTrue(cite.references([SOURCE, NO_URL], "md").startswith('[E1] Radiolab, "[Placebo]('))
        self.assertEqual(cite.references([SOURCE, NO_URL], "bibtex").count("@misc{"), 2)
        self.assertEqual([ref["label"] for ref in cite.references([SOURCE, NO_URL], "json")], ["E1", "E2"])
        self.assertEqual(cite.references([], "text"), "")
        self.assertEqual(cite.references([], "json"), [])


class AskApiTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(rag, "ask", side_effect=lambda question: json.loads(json.dumps(ANSWER)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(ragio_app.app)

    def test_without_cite_the_answer_is_what_it_always_was(self) -> None:
        response = self.client.post("/api/ask", json={"question": "q"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), ANSWER)

    def test_cite_adds_references_built_from_the_sources(self) -> None:
        for style in cite.STYLES:
            with self.subTest(style=style):
                response = self.client.post("/api/ask", json={"question": "q", "cite": style})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["references"], cite.references(ANSWER["sources"], style))
                self.assertEqual({k: v for k, v in body.items() if k != "references"}, ANSWER)

    def test_an_unknown_style_is_a_validation_error(self) -> None:
        self.assertEqual(self.client.post("/api/ask", json={"question": "q", "cite": "apa"}).status_code, 422)


class AskCliTests(unittest.TestCase):
    def run_cli(self, *argv: str) -> str:
        out = io.StringIO()
        with mock.patch.object(rag, "ask", return_value=ANSWER), contextlib.redirect_stdout(out):
            main(["ask", "q", *argv])
        return out.getvalue()

    def test_plain_ask_still_lists_the_sources(self) -> None:
        text = self.run_cli()
        self.assertIn("The answer [E1 @ 12:34].", text)
        self.assertIn("[E1] Placebo @ 12:34–14:02  https://radiolab.org/podcast/91539-placebo", text)

    def test_cite_prints_the_references_after_the_answer(self) -> None:
        text = self.run_cli("--cite", "bibtex")
        self.assertLess(text.index("The answer"), text.index("@misc{radiolab_a1b2c3d4e5f6_754,"))
        self.assertEqual(text.count("@misc{"), 2)
        self.assertIn('[E1] Radiolab, "[Placebo](', self.run_cli("--cite", "md"))
        self.assertEqual(len(json.loads(self.run_cli("--cite", "json").split("\n\n", 1)[1])), 2)

    def test_an_unknown_style_is_refused_by_the_parser(self) -> None:
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_cli("--cite", "apa")


if __name__ == "__main__":
    unittest.main()
