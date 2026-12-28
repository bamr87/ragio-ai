# Product Requirements Document (PRD): Ragio-Lab

> What Ragio-Lab must do, derived from [README.md](README.md) and [DESIGN.md](DESIGN.md). Architecture detail lives in DESIGN.md; open work is tracked in [GitHub Issues](https://github.com/bamr87/ragio-ai/issues).

## 1. Overview

Ragio-Lab makes the entire Radiolab archive (~700+ episodes, ~500–600 hours of audio) available as grounded context for a local LLM, so analytical, review and creative questions are answered with citations down to the second and a playable clip.

| Area | Status |
| --- | --- |
| In scope (shipped) | RSS catalog, MP3 download, local Whisper transcription, windowing, hybrid Qdrant index, episode summaries, cited RAG answers (CLI + API + SSE), clips, deep listen, retrieval eval, a web UI to ask, search, browse and read along with the audio, an episode list to filter, group and tag, exact-word transcript search, speakers and sound beside the words, citation export, health/readiness/version probes |
| Planned | Episode routing on by default (built behind `RAGIO_ROUTING`, off until it scores as well as without), creative propagation modes, knowledge graph (DESIGN.md § 8–9) |
| Out of scope | Multi-user auth, cloud deployment, redistributing audio, clips or transcripts |


## 1.1 Missions

Ragio-Lab's direction is to become the ultimate open home for all things grounded audio knowledge — data, tools, resources and transparency, gathered in one place that anyone can inspect and reuse.

1. **Provide data, tools, resources and transparency for all stakeholders, researchers, audio and journalism professionals, and the general public.** Researchers, listeners, journalists, builders, and the general public are first-class audiences. The aim is a shared, open commons: the same sources, the same tools, and the same trail of evidence for everyone.
2. **Make every episode queryable, reproducible and auditable, and let AI explain it only with citations.** The path starts with the Radiolab archive — local transcripts with second-accurate timestamps, retrieval over the catalog, and answers that can be heard as a clip — and widens from there. Optional AI stays grounded in retrieved audio and transcript rather than replacing them. A fully local runtime remains the default.
3. **Put that archive in every listener's, researcher's and builder's hands.** Serve it through the local RAG engine, the API and the clip tools, so anyone can search, cite and hear the evidence — an open toolkit for working with all things grounded audio knowledge.

These missions set the course; they do not claim the work is finished. They serve the PRD purpose: a fully local, citation-first archive, starting with Radiolab. The earlier mission — serving a researcher who wants the Radiolab archive as grounded, second-accurate context — is absorbed into these three. Provenance, citation and local-first principles are kept. Every feature must trace to them.

## 2. Users

One researcher running the whole stack on a single machine (Apple Silicon Mac or a Linux/NVIDIA box).

## 3. Goals

- Every answer is grounded in retrieved evidence and cites episode + timestamp.
- Every pipeline stage is local, idempotent and resumable.
- Retrieval quality is measured, not guessed (hit@k against golden questions).

## 4. Requirements

### Functional

- FR1: Parse the Radiolab RSS feed into a SQLite catalog of episodes with per-episode pipeline status (`catalogued → downloaded → transcribed → chunked → indexed | failed`).
- FR2: Download episode audio locally, resumably, with an optional `--limit`.
- FR3: Transcribe audio locally with Whisper (`faster-whisper`, `mlx-whisper`, or whisper.cpp's `whisper-cli` on a GPU through Vulkan, CUDA or Metal), producing segments with start/end and word timestamps, cached as JSON with the model that made them, with VAD to skip music beds. Two runs can share the queue without repeating an episode.
- FR4: Merge Whisper segments into retrieval windows (~220 words, ≤120 s, 1-segment overlap) stored in SQLite, leaving out material inserted into the file at download (FR28); no window spans it.
- FR5: Embed windows into Qdrant with deterministic point ids (`uuid5(episode_id:idx)`) and a payload sufficient to jump to the moment; re-indexing upserts, and deletes the points of an episode that are no longer among its windows.
- FR6: Build an optional episode-summary collection (summary, themes, people) for "which episodes are about X?" questions.
- FR7: Answer questions by hybrid (dense + BM25) retrieval, ±1 neighbor expansion, grouping by episode, and an Ollama LLM prompt that cites evidence labels; available from the CLI, as JSON and as an SSE stream. When Qdrant or Ollama is down, the JSON answer is a `503` that names the reason; a failure in the stream arrives as an `error` event followed by `done`.
- FR8: Provide retrieval-only search grouped by episode, with the same `503` when a dependency is down.
- FR9: Serve audio clips for a cited range (ffmpeg cut, cached, ≤10 min).
- FR10: Answer audio-native questions about a clip (≤3 min) through an optional audio model (Qwen2-Audio via OpenAI-compatible endpoint or transformers), from the API and, when one is configured (`GET /api/capabilities`), from words selected in a transcript in the UI.
- FR11: Measure retrieval against the golden questions in `eval/questions.jsonl` ([eval/README.md](eval/README.md)): hit@1/3/5, moment@5 (a passage of the expected episode covers the second the answer is said), and both for each kind of question (fact, person, sound, about), with how many questions the maintainer has checked.
- FR12: Offer a browser UI to browse episodes and timestamped transcripts, ask questions, see sources and play clips. A failed question shows its error in the answer box and can be asked again.
- FR13: Report pipeline progress (episodes per stage).
- FR20: Export a timestamped citation for any cited moment as plain text, Markdown, BibTeX or JSON, built only from the show, the episode's title and date, the time range and the public episode page, never from transcript text. `POST /api/ask` returns them as `references` when `cite` names a style and is otherwise unchanged; `python -m ragio ask --cite` prints them; the UI copies a citation, a Markdown citation, or a link that opens the transcript at that second (`#/episode/{id}?t=<seconds>`) ([#26](https://github.com/bamr87/ragio-ai/issues/26)).
- FR22: Serve every transcribed episode to read and to hear together. `GET /api/episodes/{id}/transcript` returns the transcript as timestamped paragraphs of Whisper segments, or as plain text, WebVTT or SRT (also `python -m ragio transcript`); `GET /api/episodes/{id}/audio` serves the downloaded file and answers HTTP Range requests. In the UI the line being spoken is marked and kept in view, any line starts playback from its second, and one player carries on across views with the words being spoken. Where the transcribe stage cached Whisper's word timings, `?words=true` adds them and the UI goes down to the word: the word being spoken is lit, a click plays from the word under it, and a selected quotation is cited from its first word's second to its last.
- FR23: Search the transcripts by exact words without Qdrant or Ollama. An SQLite FTS5 index over the retrieval windows, kept in step by triggers, answers words that share a passage, quoted phrases, prefixes, `OR` and exclusions; results are grouped by episode, each hit starts at the segment that says it, and passages are counted per year of publication (`GET /api/find`, `python -m ragio find`, and the UI's Search view beside search by meaning).
- FR24: Keep a notebook of saved moments in the browser, saved from an answer's sources, a search hit, a transcript selection or the player, each with the reader's note, reorderable, and exported as Markdown (quotation or excerpt, note, citation and a link back), BibTeX or JSON, and imported from JSON. Nothing is sent to a server.
- FR18: Attach a speaker to every part of the transcript (diarization on the CPU, no gated model), cutting a segment where the voice changes. A voice has a name only from words in the episode, from the reader, or from a local model's suggestion that is marked as one, with its evidence; it is never recognised across episodes (`python -m ragio context`, `python -m ragio speakers`).
- FR25: Record what overlays the words at each second: music and its instruments, sounds, phone-quality audio, sponsor messages and credits. Show speakers and overlays in the transcript, on an overview of the whole episode and in the player; include them in the transcript downloads, the embedded text, the index payload, the prompt and the sources. An episode without them works as before.
- FR26: Show the pipeline in the UI: episodes per stage, how many wait for each step, the transcription speed and when the downloaded episodes will be transcribed, the runs in progress wherever they were started (a terminal, a timer or the page) with episodes done of total, the episode being worked on, speed, time left and output, the recent runs with how they ended, and the settings the steps run with. Every step records its runs in SQLite as it goes (`GET /api/pipeline`; `python -m ragio status` lists the runs in progress).
- FR27: Start any pipeline step from the UI with the options its command takes, showing the command it runs, and stop a step the page started. One run of a step at a time; `index` and `context` wait for each other; a transcription the page cannot see blocks another. Only a page opened at localhost may start or stop a step, and `RAGIO_JOBS=0` turns it off (`POST /api/jobs`, `POST /api/jobs/{id}/stop`, `GET /api/jobs/{id}/log`; `python -m ragio update` runs repeats, chunk, context and index in turn).
- FR29: Let the reader search, filter, sort, group and tag the episode list. Search covers titles, summaries, themes, people, sounds and the reader's tags; filters are pipeline stage, years, length, series (the title before its colon), a summary or speakers and sound, and any number of themes, people (named in the summary, or a voice named in the episode), sounds heard and tags, each choice counting the episodes it leaves; groups are by year, series, length, stage, theme, person, sound or tag. Themes and people link from an episode's page to the episodes that share them. Tags are added to one episode or to every episode shown, renamed and deleted, kept in the browser only and exported and imported as JSON. The whole state is in the URL (`GET /api/episodes`).
- FR28: Find the material heard in many episodes, and tell what the feed's ad server inserted into the files at download from what recurs in the show as produced (credits, underwriting, its ident): by when the episodes that share it were published, and by the ad slot around it. Each span keeps the rule that decided it, how many episodes share it and their years (`python -m ragio repeats`, `--dry-run` to only report). Inserted material is left out of the retrieval windows, so search by meaning, exact-word search and answers never return it, and neither a passage nor its clip spans it; the transcript keeps it, set apart and labelled, and its JSON lists every span. An episode whose inserted material changes goes back to be split and indexed again ([ADR 0006](docs/adr/0006-leave-inserted-material-out-of-search.md)).

### Roadmap (planned)

- FR14: Phase 1: index the full archive and reach eval hit@5 ≥ 0.85 on eval/questions.jsonl
- FR15: Phase 2: route questions to candidate episodes via the summary collection before chunk retrieval. Built behind `RAGIO_ROUTING` (`fuse` or `filter`), off by default until the eval scores at least as well with it as without ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md)).
- FR16: Phase 3: GPU deep-listen mode re-transcribing cited ranges with a larger Whisper model
- FR17: Phase 4: creative modes and an episode/people/themes knowledge graph
- FR19: Export pipeline metrics and traces over OTLP to bamr87/fleet-observe
- FR21: Catalog, index and filter episodes from more than one podcast feed, with a source id on every episode and index payload and Radiolab as the default source ([#27](https://github.com/bamr87/ragio-ai/issues/27))

### Non-functional

- NFR1: Fully local — the only network calls are the RSS feed and MP3 downloads.
- NFR2: Every stage is idempotent and resumable.
- NFR3: Configuration is environment variables with defaults in `ragio/config.py`; no secrets in the repo.
- NFR4: Generated answers never go beyond the evidence and always show sources; creative output never reproduces transcript text at length.
- NFR5: Personal research use only: audio, transcripts and clips are never committed or redistributed.
- NFR6: The LLM prompt caps evidence size to avoid context overflow.
- NFR7: The web app exposes unauthenticated, uncached operational probes: `GET /healthz` (liveness; touches no dependency), `GET /readyz` (SQLite and Qdrant readiness; `200 ok`, or `503 degraded` with each failing check's error, within 2 s when a dependency is down; Ollama is not checked) and `GET /version` (name, the release-please version, `$GIT_SHA` and `$BUILT_AT`). Source: the fleet standard's UPS-BE-10 and UPS-BE-11 (bamr87/bamr87 `specs/BACKEND.md`).

## 5. Roadmap

DESIGN.md § 8: phase 1 full archive indexed with eval hit@5 ≥ 0.85; phase 2 episode routing; phase 3 GPU deep listen; phase 4 creative modes + knowledge graph; phase 5 diarization (shipped) and per-speaker questions.

## Feature catalog

<!-- features:start v1 · generated by bamr87/bamr87 tools/governance_lint.py prd-sync from features/features.yml — edit the catalog, then re-run; do not edit this table by hand -->
Every user-facing capability has a stable id in the feature catalog [`features/features.yml`](features/features.yml). Each entry names the PRD requirements it serves (`prd:`); the trace below is the reverse view.

| ID | Feature | Status | Where | Requirements |
| --- | --- | --- | --- | --- |
| [RAGIO-001](features/features.yml) | Episode catalog | shipped | [`ragio/catalog.py`](ragio/catalog.py) · [`README.md`](README.md) | FR1, FR2, FR13, NFR2 |
| [RAGIO-002](features/features.yml) | Local Whisper transcription | shipped | [`ragio/transcribe.py`](ragio/transcribe.py) · [`DESIGN.md`](DESIGN.md) | FR3, NFR1, NFR2 |
| [RAGIO-003](features/features.yml) | Segment chunking | shipped | [`ragio/chunk.py`](ragio/chunk.py) · [`DESIGN.md`](DESIGN.md) | FR4 |
| [RAGIO-004](features/features.yml) | Vector index and episode summaries | shipped | [`ragio/index.py`](ragio/index.py) · [`DESIGN.md`](DESIGN.md) | FR5, FR6 |
| [RAGIO-005](features/features.yml) | Hybrid RAG with citations | shipped | [`ragio/rag.py`](ragio/rag.py) · [`DESIGN.md`](DESIGN.md) | FR7, FR8, NFR4, NFR6 |
| [RAGIO-006](features/features.yml) | Audio clips | shipped | [`ragio/clips.py`](ragio/clips.py) · [`DESIGN.md`](DESIGN.md) | FR9, NFR5 |
| [RAGIO-007](features/features.yml) | Deep listen | partial | [`ragio/clips.py`](ragio/clips.py) · [`README.md`](README.md) | FR10 |
| [RAGIO-008](features/features.yml) | Retrieval evaluation | shipped | [`ragio/evaluate.py`](ragio/evaluate.py) · [`eval/README.md`](eval/README.md) | FR11 |
| [RAGIO-009](features/features.yml) | Web app | shipped | [`app.py`](app.py) · [`README.md`](README.md) | FR12, FR7, FR8, FR9, FR10, FR13 |
| [RAGIO-010](features/features.yml) | Full archive indexed at eval hit@5 ≥ 0.85 | planned | [`DESIGN.md`](DESIGN.md) | FR14 |
| [RAGIO-011](features/features.yml) | Episode routing via the summary collection | partial | [`ragio/rag.py`](ragio/rag.py) · [`docs/adr/0007-route-questions-by-episode-summaries.md`](docs/adr/0007-route-questions-by-episode-summaries.md) | FR15 |
| [RAGIO-012](features/features.yml) | GPU deep listen with a larger Whisper model | planned | [`DESIGN.md`](DESIGN.md) | FR16 |
| [RAGIO-013](features/features.yml) | Creative modes and an episode/people/themes knowledge graph | planned | [`DESIGN.md`](DESIGN.md) | FR17 |
| [RAGIO-014](features/features.yml) | Speaker diarization on transcript segments | shipped | [`ragio/context.py`](ragio/context.py) · [`docs/adr/0003-speaker-and-sound-context.md`](docs/adr/0003-speaker-and-sound-context.md) | FR18 |
| [RAGIO-015](features/features.yml) | Export pipeline metrics and traces over OTLP to bamr87/fleet-observe | planned | [`DESIGN.md`](DESIGN.md) | FR19 |
| [RAGIO-016](features/features.yml) | Health, readiness and version probes | shipped | [`app.py`](app.py) · [`README.md`](README.md) | NFR7 |
| [RAGIO-017](features/features.yml) | Missions in constitution §1 | shipped | [`docs/constitution.md`](docs/constitution.md) | §1.1 |
| [RAGIO-018](features/features.yml) | Timestamped citation export and deep links | shipped | [`ragio/cite.py`](ragio/cite.py) · [`README.md`](README.md) | FR20 |
| [RAGIO-019](features/features.yml) | Multiple podcast sources | planned | [`PRD.md`](PRD.md) | FR21 |
| [RAGIO-020](features/features.yml) | Transcript reader and synced player | shipped | [`static/js/episode.js`](static/js/episode.js) · [`README.md`](README.md) | FR22, FR12 |
| [RAGIO-021](features/features.yml) | Exact-word transcript search | shipped | [`ragio/textsearch.py`](ragio/textsearch.py) · [`docs/adr/0002-sqlite-fts5-for-exact-word-search.md`](docs/adr/0002-sqlite-fts5-for-exact-word-search.md) | FR23, NFR1 |
| [RAGIO-022](features/features.yml) | Research notebook | shipped | [`static/js/notebook.js`](static/js/notebook.js) · [`README.md`](README.md) | FR24 |
| [RAGIO-023](features/features.yml) | Sound and source context | shipped | [`static/js/score.js`](static/js/score.js) · [`README.md`](README.md) | FR25, FR12 |
| [RAGIO-024](features/features.yml) | Pipeline view and runs | shipped | [`static/js/pipeline.js`](static/js/pipeline.js) · [`docs/adr/0004-run-pipeline-steps-from-the-page.md`](docs/adr/0004-run-pipeline-steps-from-the-page.md) | FR26, FR27, FR13, NFR2 |
| [RAGIO-025](features/features.yml) | Transcription on a GPU with whisper.cpp | shipped | [`ragio/transcribe.py`](ragio/transcribe.py) · [`docs/adr/0005-transcribe-on-a-gpu-with-whisper-cpp.md`](docs/adr/0005-transcribe-on-a-gpu-with-whisper-cpp.md) | FR3, NFR1 |
| [RAGIO-026](features/features.yml) | Inserted ads left out of search | shipped | [`ragio/repeats.py`](ragio/repeats.py) · [`docs/adr/0006-leave-inserted-material-out-of-search.md`](docs/adr/0006-leave-inserted-material-out-of-search.md) | FR28, FR4, FR5, FR23 |
| [RAGIO-027](features/features.yml) | Browse and tag the episodes | shipped | [`static/js/episodes.js`](static/js/episodes.js) · [`README.md`](README.md) | FR29, FR12, FR6, FR25 |

**Requirement → feature trace**

| Requirement | Features |
| --- | --- |
| FR1 | RAGIO-001 |
| FR2 | RAGIO-001 |
| FR13 | RAGIO-001, RAGIO-009, RAGIO-024 |
| NFR2 | RAGIO-001, RAGIO-002, RAGIO-024 |
| FR3 | RAGIO-002, RAGIO-025 |
| NFR1 | RAGIO-002, RAGIO-021, RAGIO-025 |
| FR4 | RAGIO-003, RAGIO-026 |
| FR5 | RAGIO-004, RAGIO-026 |
| FR6 | RAGIO-004, RAGIO-027 |
| FR7 | RAGIO-005, RAGIO-009 |
| FR8 | RAGIO-005, RAGIO-009 |
| NFR4 | RAGIO-005 |
| NFR6 | RAGIO-005 |
| FR9 | RAGIO-006, RAGIO-009 |
| NFR5 | RAGIO-006 |
| FR10 | RAGIO-007, RAGIO-009 |
| FR11 | RAGIO-008 |
| FR12 | RAGIO-009, RAGIO-020, RAGIO-023, RAGIO-027 |
| FR14 | RAGIO-010 |
| FR15 | RAGIO-011 |
| FR16 | RAGIO-012 |
| FR17 | RAGIO-013 |
| FR18 | RAGIO-014 |
| FR19 | RAGIO-015 |
| NFR7 | RAGIO-016 |
| §1.1 | RAGIO-017 |
| FR20 | RAGIO-018 |
| FR21 | RAGIO-019 |
| FR22 | RAGIO-020 |
| FR23 | RAGIO-021, RAGIO-026 |
| FR24 | RAGIO-022 |
| FR25 | RAGIO-023, RAGIO-027 |
| FR26 | RAGIO-024 |
| FR27 | RAGIO-024 |
| FR28 | RAGIO-026 |
| FR29 | RAGIO-027 |
<!-- features:end -->
