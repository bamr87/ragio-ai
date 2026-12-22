"""The web UI (static/): that it is served whole, stays local, and that its logic is right.

The UI has no build step and no test framework of its own. Its pure logic lives in
static/js/core.js and is tested by tests/ui/core.test.mjs with Node's built-in runner; this module
runs that suite from pytest, so CI (which runs `pytest -q`) runs it too. The Node tests are
skipped, with a reason, on a machine without Node. Everything else here is plain Python.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import app as ragio_app
from ragio import cite

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "static"
NODE = shutil.which("node")
ASSETS = [STATIC / "index.html", STATIC / "app.css", STATIC / "app.js", *sorted((STATIC / "js").glob("*.js"))]


class ServedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(ragio_app.app)

    def test_the_page_links_its_stylesheet_and_script_and_they_are_served(self) -> None:
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        for asset in ("/static/app.css", "/static/app.js"):
            with self.subTest(asset=asset):
                self.assertIn(f'"{asset}"', page.text)
                response = self.client.get(asset)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-cache")
                self.assertTrue(response.headers.get("etag"), "so that revalidation is a 304, not a download")

    def test_every_module_a_script_imports_exists_and_is_served(self) -> None:
        scripts = [path for path in ASSETS if path.suffix == ".js"]
        imported = set()
        for script in scripts:
            for target in re.findall(r"""from\s+'(\.[^']+)'""", script.read_text(encoding="utf-8")):
                imported.add((script.parent / target).resolve())
        self.assertTrue(imported, "the entry script imports its views")
        for module in sorted(imported):
            with self.subTest(module=module.name):
                self.assertTrue(module.is_file(), f"{module} is imported but missing")
                response = self.client.get("/static/" + module.relative_to(STATIC).as_posix())
                self.assertEqual(response.status_code, 200)
                self.assertIn("javascript", response.headers["content-type"])

    def test_a_script_served_twice_is_revalidated_not_resent(self) -> None:
        first = self.client.get("/static/app.js")
        again = self.client.get("/static/app.js", headers={"If-None-Match": first.headers["etag"]})
        self.assertEqual(again.status_code, 304)

    def test_the_page_has_the_landmarks_the_script_and_a_keyboard_user_rely_on(self) -> None:
        page = self.client.get("/").text
        self.assertRegex(page, r'<a class="skip-link" href="#main-content">')
        self.assertEqual(page.count("<main "), 1)
        for element_id in ("main-content", "player", "player-toggle", "player-seek", "player-caption", "toast",
                           "stack-status", "theme-button", "shortcuts"):
            with self.subTest(id=element_id):
                self.assertIn(f'id="{element_id}"', page)


class LocalFirstTests(unittest.TestCase):
    """NFR1: the UI loads nothing from the network: no CDN, no web font, no analytics."""

    def test_no_asset_names_a_remote_url(self) -> None:
        allowed = ("http://www.w3.org/",)  # XML namespaces: identifiers, never fetched
        for asset in ASSETS:
            for url in re.findall(r"""https?://[^\s'"`)<>]+""", asset.read_text(encoding="utf-8")):
                with self.subTest(asset=asset.name, url=url):
                    self.assertTrue(url.startswith(allowed), f"{asset.name} references {url}")

    def test_the_page_loads_only_its_own_files(self) -> None:
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for target in re.findall(r"""(?:src|href)="([^"]+)\"""", page):
            with self.subTest(target=target):
                self.assertTrue(target.startswith(("/static/", "#", "data:")), target)


class TokenTests(unittest.TestCase):
    """Every colour is a token: literals live in the one :root block at the top of app.css."""

    def test_no_colour_literal_outside_the_token_block(self) -> None:
        css = (STATIC / "app.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        tokens_end = css.index("}", css.index(":root {")) + 1
        rest = css[tokens_end:]
        literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", rest)
        self.assertEqual(literals, [], "use a --color-* token instead")

    def test_every_colour_token_has_a_light_and_a_dark_value_or_is_shared_on_purpose(self) -> None:
        css = (STATIC / "app.css").read_text(encoding="utf-8")
        block = css[css.index(":root {"):css.index("}", css.index(":root {"))]
        tokens = dict(re.findall(r"(--color-[\w-]+):\s*([^;]+);", block))
        self.assertGreater(len(tokens), 20)
        shared = {"--color-accent", "--color-accent-ink", "--color-mark-ink", "--color-backdrop"}
        for name, value in tokens.items():
            with self.subTest(token=name):
                self.assertEqual(name in shared, not value.startswith("light-dark("), value)


@unittest.skipUnless(NODE, "Node.js is not installed: the UI's logic tests (tests/ui/) did not run")
class LogicTests(unittest.TestCase):
    def test_the_node_suite_passes(self) -> None:
        # The exit status is the verdict. The reporter is named because the default differs between
        # Node versions (CI printed "ℹ pass 14" where Node 22 here prints "# pass 14"), and the only
        # thing read from the output is a test's own name, which every reporter prints.
        result = subprocess.run(
            [NODE, "--test", "--test-reporter=tap", str(REPO / "tests" / "ui" / "core.test.mjs")],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout[-4000:] + result.stderr[-2000:])
        self.assertIn("segmentAt finds the line being spoken", result.stdout, "the suite ran its tests")

    def test_every_script_parses_as_a_module(self) -> None:
        """A syntax error in one module stops the whole page. `node --check x.js` does not catch every
        one here (it reads a .js file as CommonJS first), so each file is checked under a .mjs name."""
        with tempfile.TemporaryDirectory() as tmp:
            for script in (path for path in ASSETS if path.suffix == ".js"):
                with self.subTest(script=script.name):
                    copy = Path(tmp) / f"{script.stem}.mjs"
                    shutil.copyfile(script, copy)
                    result = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_the_browser_and_the_server_write_the_same_citation(self) -> None:
        """Copy citation and the notebook's BibTeX (static/js/core.js) and `--cite` (ragio/cite.py) must not drift apart."""
        sources = [
            {"label": "E1", "episode_id": "a1b2c3d4e5f6", "title": "Placebo", "published": "2007-05-18",
             "page_url": "https://radiolab.org/podcast/91539-placebo", "start": 754.2, "end": 842.9,
             "start_hms": "12:34", "end_hms": "14:02"},
            {"label": "E2", "episode_id": "ffff00001111", "title": 'Stress [live] & "quotes" — 100% {x}~^_#$\\', "published": "",
             "page_url": "", "start": 3723.0, "end": 3790.0, "start_hms": "1:02:03", "end_hms": "1:03:10"},
            {"label": "E3", "episode_id": "0000aaaa1111", "title": "Undated, with a page", "published": None,
             "page_url": "https://example.org/x_(y)", "start": 0.0, "end": 9.0, "start_hms": "0:00", "end_hms": "0:09"},
        ]
        script = (
            f"import {{ citeBibtex, citeText, citeMarkdown }} from {json.dumps((STATIC / 'js' / 'core.js').as_uri())};"
            "let input = ''; process.stdin.on('data', (chunk) => { input += chunk; });"
            "process.stdin.on('end', () => console.log(JSON.stringify(JSON.parse(input).map((s) => [citeText(s), citeMarkdown(s), citeBibtex(s)]))));"
        )
        result = subprocess.run([NODE, "--input-type=module", "-e", script], input=json.dumps(sources),
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        from_browser = json.loads(result.stdout)
        from_server = [[cite.format_citation(source, style) for style in ("text", "md", "bibtex")] for source in sources]
        self.assertEqual(from_browser, from_server)


if __name__ == "__main__":
    unittest.main()
