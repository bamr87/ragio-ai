<!-- kit: sdlc v0.2.0 · AGENTS.md is the CANONICAL agent instructions file (decision D4, UPS-AGENT-07/08). CLAUDE.md is a pointer to this file and carries no rules of its own. -->

# ragio-ai

> Ragio-Lab's direction is to become the ultimate open home for all things grounded audio knowledge: data, tools, resources and transparency, with a local Radiolab archive, second-accurate citations, playable clips, and cited AI for everyone ([constitution](docs/constitution.md) §1).

**Read [docs/constitution.md](docs/constitution.md) first.** It wins over this file when they disagree.

## What this repo is

Ragio-Lab turns the Radiolab archive into grounded, second-accurate context for a local LLM: it catalogs the RSS feed, downloads audio, transcribes it locally with Whisper, chunks segments into retrieval windows, indexes them in Qdrant (hybrid dense + BM25), and answers questions with cited, playable clips through a FastAPI app. It serves one researcher running everything on one machine. Product requirements are in [PRD.md](PRD.md), the architecture in [DESIGN.md](DESIGN.md), and the feature catalog in [features/features.yml](features/features.yml). A change is done when `python -m compileall -q ragio app.py` passes, the affected pipeline stage or endpoint has been exercised locally, retrieval changes have been re-run against `python -m ragio eval`, and README/DESIGN/PRD/features reflect it.

## Stack & commands

Python 3.11+, FastAPI, LlamaIndex, Qdrant (Docker), Ollama, faster-whisper / mlx-whisper / whisper.cpp (`whisper-cli`, built outside pip, for a GPU), ffmpeg, SQLite.

```bash
# install
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # read by ragio/config.py; a variable already set wins
make up                                   # Qdrant on :6333
ollama pull nomic-embed-text && ollama pull qwen2.5:14b

# run
make pipeline                             # 3 episodes end-to-end
python -m ragio status
python -m ragio find '"exact phrase"'     # exact-word search: SQLite only, no Qdrant or Ollama
python -m ragio transcript <episode_id>   # one transcript as text (--format vtt|srt|json)
python -m ragio context --limit 1         # speakers, music, sounds (fetches models on first use)
python -m ragio speakers <episode_id>     # its voices; --name 3="Full Name" to correct one
python -m ragio repeats                   # what the ad server inserted at download: left out of search (seconds, SQLite only)
python -m ragio update                    # repeats, chunk, context, index in turn: make new transcripts searchable
make serve                                # http://localhost:8000

# test (a first offline suite; the UPS-QA-10 waiver stands — see Standard deviations)
python -m pytest -q                       # tests/ (pip install pytest); offline: no Qdrant, Ollama or corpus (CI runs it)
node --test tests/ui/core.test.mjs        # the UI's logic alone; pytest runs it too (tests/test_ui.py) when Node is installed
python -m compileall -q ragio app.py
python -m ragio eval                      # hit@1/3/5 and moment@5 on the 60 golden questions, by kind (needs an indexed corpus; eval/README.md)

# docs index (UPS-DOC-02/03): regenerate after adding a document or changing a summary line
python3 tools/docs_index.py --write
python3 tools/docs_index.py --lint && python3 tools/docs_index.py --check

# lint / build: none configured yet; the app is run from source
```

## Layout

| Path | What lives there |
| --- | --- |
| `app.py` | FastAPI app — every HTTP endpoint |
| `ragio/` | The pipeline: `catalog`, `transcribe`, `repeats`, `chunk`, `index`, `rag`, `clips`, `evaluate`, `db`, `config`, CLI in `__main__.py`. Beside it, the read side that needs only SQLite and must not import LlamaIndex: `textsearch` (FTS5), `browse` (the Episodes view's catalog), `jobs` (every run of a step, and starting and stopping them), `pipeline` (the Pipeline view's overview), `transcript`, `cite`, `context` (speakers and sound; `audioscan` holds its models, loaded by the stage only) |
| `static/` | The single-page UI, no build step: `index.html` (shell), `app.css` (every colour is a token in its one `:root` block), `app.js` (router), `js/` (a module per view, `player.js`, and `core.js`: pure logic, no DOM). The notebook and the reader's tags on episodes are the reader's only stored state, in `localStorage`; the only endpoints that change anything start and stop pipeline steps, for a page at localhost (ADR 0004). Build nodes with `h()` from `js/ui.js`, never from HTML strings; load nothing from the network |
| `eval/` | The golden retrieval questions (`questions.jsonl`) and how they were made and are checked (`README.md`): never reword a question to fit retrieval |
| `tests/` | Offline tests (`unittest` style, collected by `pytest`); patch `ragio.config` attributes per test, never the environment at import. `tests/corpus.py` seeds a small invented corpus; `tests/ui/` holds the UI's `node --test` suite |
| `data/` | **Gitignored.** Audio, transcripts, SQLite, clips, context scans, model weights — never commit |
| `docs/` | Constitution, amendments, ADRs, `docs/assets/ui/` (screenshots of the UI on an invented corpus), and `docs/README.md`, the generated index of every document (never edit its `AUTO:docs-index` span by hand) |
| `features/` | The feature catalog (`features/v1`) |
| `tools/` | Fleet tools vendored byte-identical from the hub, such as `docs_index.py`; change them upstream in bamr87/bamr87 first, then re-vendor |

## Conventions

- **Backlog of record:** GitHub Issues with the fleet labels. Pick up issues labelled `agent:ready`; never touch `agent:hold` or `human-review`.
- **Definition of Done:** the fleet default pull request template (inherited). Every box is ticked before merge.
- **Decisions:** ADRs in `docs/adr/NNNN-slug.md`; DESIGN.md § 12 holds the pre-ADR decision log.
- **Commits:** Conventional Commits (`feat fix docs style refactor test chore perf ci build`). The PR title is the squash subject.
- **Branches:** `feature/`, `fix/`, `docs/`, `refactor/`, `test/` or `chore/` off `main`.
- **Changelog:** `CHANGELOG.md` is written by release-please from the PR titles. Never edit it, or a version number, by hand.
- **Features:** a user-facing change updates `features/features.yml` (`RAGIO-NNN`, `prd:` refs) and the PRD in the same PR.
- **Never:** push to `main` directly; commit audio, transcripts, clips, the SQLite DB, `.env` or any secret; redistribute Radiolab content; suppress type errors or leave empty exception handlers.

## Fleet context

Member of the bamr87 fleet. The standards live in the hub: <https://github.com/bamr87/bamr87/tree/main/specs> (the Universal Project Standard). The repo's SDLC declaration is `.github/sdlc.yml`.

Continuous evolution: the hub's weekly repo-evolution loop and backlog fan-out open PRs here (never merge); the local `evolve` lane (`.github/workflows/evolve.yml`, role `.claude/agents/builder.md`) builds the next `status: planned` feature only when the `EVOLVE_ENABLED` repo variable is `true`.

## Standard deviations

- UPS-QA-10 waived until 2027-03-01: `tests/` is a first offline suite, run in CI: the HTTP probes, pipeline runs and the endpoints that start and stop them (with a fake child, and one real `chunk`), clip errors and dependency outages, transcription's ffmpeg decoding, failed-episode retry, the queue two runs share, and the whisper.cpp backend's command and word times (with a stub ffmpeg, a stub whisper-cli and a fake faster-whisper), how retrieval merges hits into passages (with a fake retriever) and how the prompt keeps its evidence budget, how episode routing ranks and filters episodes (with fake retrievers) and what an episode summary is written from, exact-word search and its index, transcripts with word timings and audio serving, citations, speakers and sound (from a hand-written scan, no model), material inserted at download and how chunking, retrieval and the transcript treat it (an invented archive), stale points left by re-indexing (Qdrant in memory), how `eval` scores the golden questions (with a fake retriever) and the golden set's shape, deep listen's capability and outage answers (with the audio model stubbed), the episode catalog (summaries read into themes and people, named voices and sounds), and the UI's logic and static rules, including the episode list's filters, sorting, groups and tags and that every script parses as a module (the UI's behaviour in a browser is checked by hand, not in CI). Catalog, index and answering have no tests of their own yet, and chunking only around inserted material: index and answering depend on Ollama and Qdrant, while catalog and chunk need neither and can be tested offline. Issue #3 tracks offline chunking and retrieval tests.
