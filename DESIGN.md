# Ragio-Lab — Architecture & Design
> How Ragio-Lab is built: the local stack, the pipeline from RSS feed to cited answers, the episode → window → segment data model, the API, the compute plan, risks and the decisions log.

*A local AI engine stack with every Radiolab episode as its retrieval corpus.* Status: v0.1 design + starter repo (`ragio-lab-starter.zip`) — September 15, 2026

---

## 1. Goal

Make the entire Radiolab archive (~700+ episodes, ~500–600 hours of audio) available as **grounded context** for a local LLM, so that any question — analytical ("how has the show treated free will over 20 years?"), review ("summarize the episode on CRISPR and list who was interviewed"), or creative ("write a lesson plan that threads three episodes on memory") — is answered with **citations down to the second** and the ability to **hear the clip**.

Non-goals for v0.1: multi-user auth, cloud deployment, redistributing audio.

## 2. Stack (your four-part framework, made concrete)

| Layer | Component | Role |
|---|---|---|
| Audio ingestion | **Whisper**, local — `faster-whisper` (CTranslate2) on Linux/NVIDIA/CPU, `mlx-whisper` on Apple Silicon, whisper.cpp's `whisper-cli` on any GPU through Vulkan, CUDA or Metal (ADR 0005) | MP3 → segments with start/end + word timestamps; VAD filter to skip music beds |
| Database & RAG | **Qdrant** (Docker, on disk) + **LlamaIndex**; **SQLite** as catalog/docstore | Qdrant holds vectors + light payload; SQLite holds pipeline state, the full text of every segment/window (the "parent" side of parent → child) and an FTS5 index over the windows for exact-word search |
| Brain | **Ollama** serving `qwen2.5:14b` (text) and `nomic-embed-text` (embeddings); **Qwen2-Audio-7B-Instruct** as an optional audio tool | Text model answers with citations; audio model "listens" to a retrieved clip when the question is about sound, not words |
| Web wrapper | **FastAPI**, single `app.py` + one static page (`static/`: HTML, a stylesheet, ES modules; no build step) | JSON + Server-Sent Events streaming, transcripts, seekable episode audio, clip serving; the UI of § 6.1 |

### Two corrections to the brief, made in the design

1. **Ollama doesn't run audio-input models** (it serves text and vision), and the model usually referred to as "Qwen2.5-Audio" ships as *Qwen2-Audio-7B-Instruct* (Qwen2.5-Omni is the newer any-to-any successor). So the brain is a text LLM in Ollama, and the audio model is a *tool* the app calls with a short clip — via a vLLM OpenAI-compatible endpoint on a GPU box, or `transformers` in-process on the Mac. This is also the cheaper architecture: you don't push an hour of audio through a 7B multimodal model per question; text retrieval finds the 90 seconds that matter first.
2. **Llama-3.2-Vision adds nothing to a radio archive.** Kept out of the critical path; it could later caption episode art or show-notes images.

## 3. Architecture

```mermaid
flowchart LR
  RSS[Radiolab RSS feed] --> CAT[catalog.py<br/>episodes → SQLite]
  CAT --> DL[download<br/>MP3 → data/audio]
  DL --> WH[transcribe.py<br/>Whisper local<br/>segments + word timestamps]
  WH --> CX[context.py · audioscan.py<br/>voices · music · sounds · sections<br/>optional]
  CX --> S
  WH --> RP[repeats.py<br/>shingles across every transcript<br/>inserted at download · as produced]
  RP --> CH
  WH --> CH[chunk.py<br/>segments → ~220-word windows<br/>without inserted material]
  CH --> IX[index.py · LlamaIndex<br/>dense + BM25 → Qdrant]
  IX --> Q[(Qdrant<br/>ragio_segments<br/>ragio_episodes)]
  CH --> S[(SQLite<br/>episodes · segments · windows<br/>windows_fts · repeats)]
  U[Browser<br/>static/ UI] --> API[FastAPI app.py]
  API --> TXT[textsearch.py · transcript.py<br/>exact words, paragraphs, audio]
  TXT --> S
  API --> RAG[rag.py<br/>hybrid retrieve → expand ±1 → group by episode]
  RAG --> Q
  RAG --> S
  RAG --> LLM[Ollama<br/>qwen2.5:14b]
  API --> CLIP[clips.py · ffmpeg<br/>cut start–end]
  CLIP --> AUD[Qwen2-Audio<br/>optional deep listen]
```

Everything runs on one machine; the only network calls are the RSS feed and MP3 downloads.

Each step records its runs in a `jobs` table in the same SQLite file. The API reads them for the UI's Pipeline view, and can start a step as a child process ([ADR 0004](docs/adr/0004-run-pipeline-steps-from-the-page.md)).

## 4. Data model — parent → child (Episode → Timestamps)

```
episode  id, guid, title, published, description, page_url, audio_url, duration_sec,
         audio_path, status, error, summary
  └── window[idx]   start, end, text, part  ← embedded child node (~220 words, ≤120 s, 1-segment overlap)
        └── segment[idx] start, end, text   ← raw Whisper segment (2–10 s); word timings in transcript JSON
  └── repeat        start, end, segments, origin, rule, episodes, years  ← material heard in many episodes
```

- **Qdrant point id** = `uuid5(episode_id:idx)` → re-indexing upserts, never duplicates. After writing a batch, `index` deletes its episodes' other points (`index.drop_stale`): an episode cut into fewer windows than before would otherwise keep its old last ones.
- **Qdrant payload** = `episode_id, idx, title, published, start, end, page_url` — enough to jump to the moment without a second lookup; the embedded text is prefixed with `Radiolab — <title> (<date>)` so the title contributes to the vector.
- **Parent context** is *not* stored as a giant node. A hit expands to its ±N neighbors from SQLite at query time, and overlapping expansions inside one episode merge into a single passage while it still fits one clip (`clips.MAX_CLIP_SECONDS`, 10 min, the longest `/api/clip` cuts); past that the next hit starts a new passage, so every cited passage plays. Neither crosses material inserted at download: a window's `part` numbers the stretches between it, and a neighbour or a merge from another part is left out, or a source's clip would play the ad. This gives the "auto-merging" effect with one table and no docstore ceremony.
- **Second collection, `ragio_episodes`**: one node per episode holding an LLM-written summary + themes + people, for the "which episodes are about X?" class of question that segment-level retrieval handles poorly. Built after the first index pass (`index --summaries`). The model reads the episode's segments without inserted material; a transcript too long for its context keeps evenly spaced blocks of 40 segments, the first and last always kept. The transcript comes before the instructions, because Ollama cuts an over-long prompt from its start ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md)).
- **Exact-word index, `windows_fts`**: an FTS5 table over `windows.text` in the same SQLite file (external content, so the text is stored once), kept in step by insert, delete and update triggers on `windows`. `PRAGMA user_version` marks a database whose index exists; one chunked earlier is indexed on first open. A hit is narrowed from its window to the segment that holds its first match, because a window's text is its segments' texts joined by one space ([ADR 0002](docs/adr/0002-sqlite-fts5-for-exact-word-search.md)).
- **A readable transcript** is built from `segments`, not `windows`: windows overlap by a segment, so reading them back would repeat a line at every boundary. `transcript.paragraphs` starts a new paragraph at a pause of 2 s, at the first sentence end past 60 words, or at 160 words.
- **Word timings** stay where the transcribe stage cached them, in `data/transcripts/<id>.json`; SQLite has none. `transcript.load(..., words=True)` reads the cache and gives each segment `words: [[start, end, from, to], ...]`, seconds and the word's character range in the segment's text, found by locating each Whisper token in that text in order. A segment whose cached text differs from SQLite's, or whose tokens do not spell its text, gets no words rather than wrong ones.
- **Speakers and sound** (`ragio context`, [ADR 0003](docs/adr/0003-speaker-and-sound-context.md)) sit beside the transcript in four tables. `utterances` cuts each segment where the voice changes, as character ranges of the segment's text, so the words are stored once and the pieces always add up to the transcript. `speakers` holds one row per voice with its name, where the name came from and the words that prove it; voices are numbered in the order the scan first hears them, so a number survives a change of rules, and voices with one name are joined only when read. `context_spans` holds the layers `music`, `sound`, `line` and `section`. `context_runs` records which transcript and which scan they were made from (a transcript made again hides the old context) whether the index holds them yet, and whether a model has been asked for names.
- **What a window embeds** gains a line for the people named in it, one for its sounds and one for its section (`index.window_text`); the words follow as they are, because a name on every turn made them harder to find. Its boundaries and point id do not change, so `index` upserts, and `windows.text`, which exact-word search and excerpts use, stays the words alone.
- **Repeated material** (`ragio repeats`, [ADR 0006](docs/adr/0006-leave-inserted-material-out-of-search.md)): every transcript is compared with every other by 8-word shingles. A segment is repeated when shingles that 10 or more episodes say cover half its words; runs of repeated segments are judged by how the episodes that say them spread over the archive (the oldest and newest thirds alike: added to every file; one third missing: one era of the show), and the ad slot settles the rest. `repeats` holds each span with its origin (`inserted` or `produced`), the rules that decided it, how many episodes share it, their years, and the transcript it was found in; each run rewrites it whole in seconds and sends an episode whose inserted spans changed back to `transcribed`. `chunk` leaves inserted segments out of the windows, so search by meaning, exact-word search and answers never see them; the transcript keeps them, and its JSON lists every span.
- **Pipeline state** is a status column per episode: `catalogued → downloaded → transcribed → chunked → indexed` (or `failed` with the error). Every stage is idempotent and resumable; transcripts are cached as JSON on disk. A stage never picks up a `failed` episode by itself; `download --retry-failed` puts the episodes whose download failed (`error` starts with `download:`) back to `catalogued`, `transcribe --retry-failed` puts those whose transcription failed back to `downloaded`, and `status` lists the failed episodes with their error. The transcript cache heals itself: a transcript is written to `<id>.json.part` and moved over `<id>.json` with `os.replace`, so a crash never leaves a partial file, and a cached file that does not parse or lacks its segments is deleted and transcribed again instead of failing the episode on every retry.

- **Runs** (`ragio/jobs.py`, [ADR 0004](docs/adr/0004-run-pipeline-steps-from-the-page.md)): one `jobs` row per run of a step, written by the step as it goes. Each row holds:
  - what the step was asked to do, its episodes done and failed of total, and the episode it is on;
  - the seconds of audio finished and the seconds spent on them, which give the speed;
  - where it was started (`terminal`, `timer` or `page`), its pid with the host and pid namespace that pid means something in, a heartbeat every 10 s, and its end (`done`, `failed` with why, `stopped`).

  A run whose process this server can see (its own child, or a process in the same pid namespace, through `/proc`) is alive while that process is. Any other run is `lost` after 10 minutes without a heartbeat. The limit is long because an audio-scan model call holds the GIL and stalls the heartbeat thread.
- **Unrecorded transcription**: transcripts appearing after the last recorded transcription mean a run the page cannot see, such as one started with older code. The page says so and does not start another.

Why not LlamaIndex's `HierarchicalNodeParser` + `AutoMergingRetriever`? It works, but it needs a persisted docstore alongside Qdrant and hides the timestamp logic. The explicit table is easier to inspect, debug, and evolve (speaker labels were added beside it without touching a window).

## 5. Query flow

1. **Hybrid retrieval** — dense (`nomic-embed-text`) + BM25 sparse (fastembed) in one Qdrant query, fused server-side. Hybrid matters here: proper nouns (guest names, "HeLa", "Krulwich") are exactly where dense-only search fails.
2. **Neighbor expansion** — ±1 window from SQLite; merge overlaps, up to 10 min per passage (one playable clip).
3. **Group by episode**, rank episodes by best passage score. With **episode routing** (`RAGIO_ROUTING`, FR15) the summaries in `ragio_episodes` first name 8 candidate episodes (`RAGIO_ROUTE_EPISODES`). `fuse` adds those episodes' best passages to the hits and ranks episodes by reciprocal rank fusion of the two orders; `filter` searches only their passages. It is off by default, because on the golden set it is not yet as good as without ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md)).
4. **Prompt** — evidence blocks labelled `[E3] Title (2019-04-12) @ 12:04–14:31`; the system prompt requires inline labels and forbids answering beyond the evidence. The evidence is a ranked prefix cut at a 24k-character budget: passages go in ranking order until the first that does not fit, and labels are given only to kept passages, so they run `E1..En` without gaps.
5. **Generate** — Ollama; streamed to the UI as SSE (sources arrive first so the UI renders players before the first token).
6. **Sources** — each carries `clip_url → /api/clip?ep&start&end` (ffmpeg cut, cached, ±0.5 s pad) and the episode page URL.

**The other way in, exact words** (`ragio/textsearch.py`, no Qdrant, no Ollama): `parse_query` turns the typed query into an FTS5 MATCH expression of quoted strings (words AND-ed, `"phrases"`, `prefix*`, `OR`, `-excluded`); one query ranks the matching episodes by their best bm25 score and counts passages per episode and per year; a second fetches the page's hits with FTS5's `highlight()`, from which each hit's snippet, highlight ranges and segment (so its timestamp) are derived. Overlapping windows that share a mention become one hit that plays to the end of the later window.

Optional step 7, **deep listen**: `POST /api/listen {episode_id, start, end, prompt}` cuts a WAV and asks the audio model. Use it for "what's the music under this segment?", "does the guest sound nervous?", "what does the archival tape sound like?". The UI offers it on words selected in a transcript when `GET /api/capabilities` says an audio model is configured; a model that is configured and does not answer is a 503 with the reason, like Qdrant and Ollama.

## 6. API (FastAPI, `app.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | UI (`static/index.html`); its stylesheet and scripts are under `/static/`, sent with `Cache-Control: no-cache` so each load revalidates them |
| GET | `/api/episodes` | catalog + pipeline status (and the error of a failed episode), with each episode's summary, its themes and people, the voices named in it and the sounds heard (`ragio/browse.py`) |
| GET | `/api/episodes/{id}` | episode + windows (the retrieval units) |
| GET | `/api/episodes/{id}/transcript` | the transcript as paragraphs of timestamped segments, with `has_audio`; `&words=true` adds word timings and `word_timings`, the number of segments that have them; `?format=txt\|vtt\|srt` for a file (404 when not transcribed yet) |
| | | after `ragio context`: `speaker` on each paragraph and segment, and `context` `{speakers, spans, cues, duration, scanned_at}` (null before); the files name speakers and `[Music]` |
| GET | `/api/episodes/{id}/audio` | the downloaded episode; answers Range requests (206), so a browser seeks without downloading what comes before; 404 when the file is not on disk |
| GET | `/api/find?q=` | exact-word search (SQLite FTS5), grouped by episode: `sort`, `year_from`, `year_to`, `episode`, `limit`, `offset`, `per_episode`; 400 for a query with nothing to look for, 501 without FTS5 |
| GET | `/api/search?q=` | retrieval by meaning only, grouped by episode |
| POST | `/api/ask` | answer + sources (JSON); `cite: text\|md\|bibtex\|json` adds `references` |
| POST | `/api/ask/stream` | same, SSE: `sources` → `token`… → `done`; on a failure `error` → `done` |
| GET | `/api/clip?ep&start&end` | MP3 clip (≤10 min) |
| POST | `/api/listen` | audio-native answer about a clip (≤3 min); 501 with no model configured, 503 when it does not answer |
| GET | `/api/capabilities` | what this server is set up to do: `deep_listen` (a model is configured, not that it runs), its length limit, the clip limit, `exact_word_search` (FTS5 present); reads configuration only |
| GET | `/healthz` | liveness: `{"status":"ok"}`, touches no dependency (UPS-BE-10) |
| GET | `/readyz` | readiness: SQLite `SELECT 1` + Qdrant `get_collections` (1 s timeout) → 200 `ok`, or 503 `degraded` with each failing check's error; Ollama not checked (UPS-BE-10) |
| GET | `/version` | `{"name","version","commit","built_at"}`: the release-please version (`ragio.__version__`), `$GIT_SHA`, `$BUILT_AT`, null when unset (UPS-BE-11) |
| GET | `/api/pipeline` | episodes per status, what waits for each step, transcription speed and finish time, runs in progress and the last 12, the steps with their options and why each may not start now, and the settings in effect (a URL's user and password never shown); SQLite and the transcript folder only |
| POST | `/api/jobs` | `{stage, options}` → 202 and the run (`starting`), after running `python -m ragio <stage> <flags>` as a child in its own session; 422 unknown step or option, 409 a run in the way |
| POST | `/api/jobs/{id}/stop` | SIGTERM to the process group of a step the page started, then SIGKILL after 15 s; 404 unknown, 409 not running or started elsewhere |
| GET | `/api/jobs/{id}/log` | the last lines (`lines`, ≤2000) of a page-started step's output, from `data/jobs/` only |

The three probes are unauthenticated and sent with `Cache-Control: no-store`.

The two POSTs under `/api/jobs` are the only endpoints that change anything. They answer 403 unless all of these hold:

- `RAGIO_JOBS` is on.
- The request's host is `localhost`, `127.0.0.1` or `::1`, so a server on `0.0.0.0` shows other machines the pipeline but does not let them run it, and a DNS-rebinding page is refused.
- The request carries `X-Ragio-Control: 1`, which another site cannot send without a CORS preflight that is never granted.
- Any `Origin` is the server's own.

`GET /api/pipeline` says which steps the request may start and why not, so the page disables what would be refused ([ADR 0004](docs/adr/0004-run-pipeline-steps-from-the-page.md)).

`/api/search` and `/api/ask` answer 503 when a dependency is down (an `OSError` such as a refused or timed-out connection, an `httpx` error, a Qdrant transport error or 5xx, or an Ollama `ResponseError`), with `detail` carrying the error's one-line reason; validation errors stay 422 and anything else stays 500, including a Qdrant 4xx (Qdrant is up and refused the request: the collection was never indexed, or the query is malformed), so real bugs are not disguised as outages. `/api/ask/stream` cannot change its status once the stream is open, so every failure there becomes an `{"type":"error","message":…}` event followed by `{"type":"done"}`, and no exception escapes the generator. The UI checks `res.ok`, renders `detail` or the `error` event in the answer box, and re-enables Ask in a `finally` (issue #21).

`/api/clip` and `/api/listen` share their failure codes: 400 when `start` or `end` is not finite, `start` is negative or the window is empty or over the limit; 404 for an unknown episode or one without downloaded audio; 503 when ffmpeg is not on `PATH`; 502 when ffmpeg fails, with its last stderr line. ffmpeg writes to a temp file beside the cache path that keeps the real extension, and the file is moved into place only on success, so a failed cut caches nothing and a retry cuts again. A cut recreates `data/clips/` if it was deleted while the server runs.

### 6.1 The UI (`static/`)

One page, no build step, no dependency, nothing fetched from the network. `index.html` holds the shell (header, the one `<main id="main-content">`, the player bar, a toast, the shortcuts dialog); `app.js` routes `location.hash` to a view; each view is an ES module under `static/js/`.

| Route | Module | Reads |
| --- | --- | --- |
| `#/ask` | `ask.js` | `POST /api/ask/stream` |
| `#/search?q=&mode=&sort=&year=` | `search.js` | `GET /api/find`, or `GET /api/search` for `mode=meaning` |
| `#/episodes?q=&status=&from=&to=&length=&series=&has=&theme=&person=&sound=&tag=&sort=&group=&detail=` | `episodes.js` | `GET /api/episodes`; the reader's tags from `localStorage` (`tags.js`) |
| `#/episode/{id}?t=&q=` | `episode.js` | `GET /api/episodes/{id}/transcript?words=true`; `POST /api/listen` from `listen.js` |
| `#/notebook` | `notebook.js` | nothing: `localStorage` |
| `#/pipeline` | `pipeline.js` | `GET /api/pipeline` every 3 s while a run is going (15 s otherwise, none while the tab is hidden); `POST /api/jobs`, `POST /api/jobs/{id}/stop`, `GET /api/jobs/{id}/log` |

- **One player** (`player.js`) plays the episode's own file from `/api/episodes/{id}/audio` and seeks by Range request, rather than cutting a clip per source: playback starts at once, needs no ffmpeg, and can run on past the cited range (a cited range pauses at its end; pressing play carries on). On every `timeupdate` it finds the segment being spoken, shows it as a caption, and dispatches `ragio:tick`; the episode view listens and marks that line. The local file is used, not the feed's URL, because the timestamps were measured on it.
- **State lives where Back expects it.** A search's query, mode, order and year, the episode filter and a transcript's `?t=`/`?q=` are in the URL; the router remembers the scroll position of each one and restores it on Back and Forward once the view says its content is laid out. An answer is kept in memory, so it survives a visit to a transcript.
- **Nothing from the API becomes markup.** Every node is built by `h()` in `ui.js`, which sets text and attributes only; feed links pass `safeUrl` (http and https only).
- **Pure logic is separate and tested.** `core.js` (routes, citations, parsing the answer's `[E2 @ 14:02]` citations, the caption lookup, find-in-transcript) touches no DOM; `tests/ui/core.test.mjs` tests it under `node --test`, and `tests/test_ui.py` runs that from pytest and holds the browser's citation strings equal to `ragio/cite.py`'s.
- **Down to the word.** Where segments carry word timings, the episode view lights the word being spoken with the CSS Custom Highlight API (`CSS.highlights`), which paints a `Range` without touching the DOM, so find-in-page marks and the highlight never fight over the text nodes. `timeupdate` arrives about four times a second and a word lasts about a third of one, so while the audio plays the highlight is moved on every animation frame. A click maps the pointer to a character with `caretPositionFromPoint` (or WebKit's `caretRangeFromPoint`) and plays from the word there; a selection is timed from the word its start falls in to the word its end falls in.
- **Speakers and sound** come with the transcript document. `score.js` draws the overview: a lane per voice (the six most heard in a colour, always beside the name; the rest together) and one per layer, on one time axis that is also a keyboard slider. Lanes are told apart by label, so colour is only the thread between a lane, a paragraph's edge and the player. In the text, words over music are underlined, a sound is noted at the segment it starts in (outside the quotable text), and each fact about a second comes from one tested function, `spokenNow`, which the overview and the player share.
- **The Pipeline view** polls, so nothing a reader can focus is rebuilt on a poll unless it changed: running runs are cards updated in place, the step forms are built once (an option typed in survives every refresh), and the lists are redrawn only when their content differs. A step's options come from the server with its flags, and the page shows the command they make (`stepCommand`, the same rule as `jobs.argv`). A run that ends while the view is open is announced in the toast.
- **The episode list** is filtered, sorted and grouped in the browser, by pure functions in `core.js`: 681 episodes are a few hundred kilobytes, and a filter answers as you type. `ragio/browse.py` reads each summary's `Themes:` and `People:` lines as the model wrote them (near-duplicates are not joined yet), and adds the voices named by `ragio context` and the sounds it heard. Every value chosen of a theme, person, sound or tag must match; each select counts the episodes it would leave. Grouped by a theme, person, sound or tag, an episode is in a group for each of its values, so groups start closed past 12 and draw their rows when opened. Facet values with several values in the URL are joined by `|`, because a sound label can hold a comma.
- **The reader's tags** are kept like the notebook, in `localStorage` under `ragio.tags` (`{episode id: [tag]}`), and leave and come back as JSON (`schema: ragio-tags/v1`), merged on import. A tag is one line of at most 40 characters, without `|`; commas separate tags as they are typed. They are added on a row, on an episode's page, or to every episode shown, renamed and deleted from the list, each change with Undo where it touches many episodes.
- **The notebook** keeps saved moments (`{id, episode_id, title, published, page_url, start, end, quote?, excerpt?, note?, context?, saved_at}`) in `localStorage` under `ragio.notebook`, and leaves as Markdown, BibTeX or JSON (`schema: ragio-notebook/v1`); JSON comes back in through Import, merged by id. Every view that shows a moment can save it; `ragio:notebook` events keep the header's count and the open notebook current, and a `storage` event does so across tabs.
- **Tokens.** Every colour, space, radius, layer and duration is a custom property in the one `:root` block of `app.css`, each colour as `light-dark(<light>, <dark>)`; `data-theme` on `<html>` (auto, light or dark, kept in `localStorage`) picks the side before first paint. The roles follow the fleet standard's names (bg, bg-elevated, ink, ink-muted, border, link, accent), so adopting the fleet tokens (issue #4) is a re-map, not a redesign. `tests/test_ui.py` fails on a colour literal outside that block and on any remote URL in `static/`.
- **Data colours** are separate from the amber accent: one blue for the single-series timeline (passages per year), and one hue stepping in lightness for the ordered pipeline stages, with the status red for `failed`. Both were checked in each theme: the chart colour for contrast against its surface, the ramp for one hue and even, visible lightness steps.

## 7. Compute plan

| Backend | Hardware | Speed | Whole archive |
|---|---|---|---|
| `mlx-whisper` large-v3 | Apple Silicon | ~8–15× realtime | ~40–70 h (run overnight, resumable) |
| `faster-whisper` large-v3 fp16 | RTX 3090/4090 | ~30–50× | ~12–20 h |
| whisper.cpp large-v3-turbo, Vulkan | AMD RX 9070 XT | ~36× (measured 2026-12) | ~15 h |
| whisper.cpp large-v3, Vulkan | AMD RX 9070 XT | ~9× (measured 2026-12) | ~2.5 days |
| `faster-whisper` large-v3 int8 | 16-core desktop CPU, 4 threads | ~4.5× (measured 2026-12) | ~5 days |
| `faster-whisper` medium.en int8 | CPU | ~1–2× | weeks |

whisper.cpp's rows are with the settings ragio uses: word alignment (flash attention off), voice detection with faster-whisper's settings, and a punctuated prompt carried into every window. Its word times are moved 0.32 s earlier to match faster-whisper's. A transcribe run checks before each episode that it is still waiting and that no other live run is on it, so a GPU run and a CPU run can share the queue. [ADR 0005](docs/adr/0005-transcribe-on-a-gpu-with-whisper-cpp.md) has the measurements.

Embedding ~700 episodes × ~35 windows ≈ 25k nodes with `nomic-embed-text` is under an hour on a Mac. Episode summaries with a 14B model on the RX 9070 XT: 7 s each at the median, 1.4 h for 668 episodes (measured 2026-12); run it after the segment index is already useful.

Storage: audio ~30 GB; transcripts ~1 GB (with word timestamps); Qdrant ~ 200 MB.

## 8. Phased plan

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | `make pipeline` on 3 episodes; ask one question with correct citations | you can click play on a cited clip and hear the quoted line |
| 1 | Full archive transcribed + indexed | `ragio status` shows all episodes `indexed`; eval hit@5 ≥ 0.85 on the golden questions, checked by the maintainer |
| 2 | Episode summary index; "which episodes…" routing (query the parent collection first when the question is about episodes rather than facts) | cross-episode questions list the right episodes |
| 3 | Deep-listen tool wired to a GPU box or MPS | tone/music questions answered from audio |
| 4 | Creative propagation modes (§9); knowledge graph of people/themes across episodes | a themed reading list or lesson plan cites ≥3 episodes correctly |
| 5 | Diarization (shipped as `ragio context`, ADR 0003); per-host/guest queries | "what has Latif said about…" works |

## 9. Creative knowledge propagation — what the engine enables

Each of these is a prompt template over the same retrieval layer, exposed as a mode in the UI:

- **Thread** — given a theme, retrieve across episodes and write a narrative connecting how the show's treatment evolved over the years, citing moments.
- **Curriculum** — build a lesson plan / reading list around a topic with timestamped listening assignments.
- **Debate map** — extract the competing positions across episodes on a contested question and who voiced them.
- **Timeline** — chronological view of every mention of an entity (person, idea, experiment). Exact-word search is a first, literal form of it: passages per year for a word or phrase, ordered oldest first.
- **Companion** — for one episode: summary, glossary, questions for discussion, related episodes (from the summary index).
- **Sound study** (deep listen) — how music and sound design are used at a chosen moment.

Guardrail: generation always shows its sources; creative modes remix *understanding*, they never reproduce transcript text at length.

## 10. Evaluation

`eval/questions.jsonl` holds 60 golden questions, 15 each of facts, people, sounds and "which episode is about…", each with the episodes that answer it and the second the answer is said ([eval/README.md](eval/README.md)). `python -m ragio eval` prints hit@1/3/5 and moment@5 (a cited passage covers that second), overall and by kind. The baseline of 2026-12-23, unchecked, is hit@5 0.97 and moment@5 0.93; the questions share their passages' words, so it is likely optimistic. Episode routing scores hit@1 0.80 (fuse) and 0.77 (filter) on the same set ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md)). Tune in this order: hybrid on/off → window size (150/220/300 words) → top-k/neighbors → embedding model (`nomic-embed-text` vs `bge-m3` vs `mxbai-embed-large`). Add LlamaIndex faithfulness/relevancy evaluators once retrieval is stable — retrieval quality dominates answer quality in this domain.

## 11. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Whisper hallucination on music/silence ("Thanks for watching") | VAD filter on; `condition_on_previous_text=False`; drop windows with < 20 words |
| Proper-noun misspellings in transcripts | hybrid BM25 helps partially; Phase 2: build an alias list from episode descriptions and inject as Whisper `initial_prompt` |
| Feed only exposes recent episodes | check `catalog` count vs radiolab.org; supplement with archived feed snapshots if needed |
| Ollama context overflow with many passages | prompt builder caps evidence at 24k chars, as a ranked prefix (nothing ranked below a passage that did not fit); `RAGIO_LLM_CONTEXT=16384` set explicitly |
| A browser seeking in a variable-bitrate MP3 without a seek table can land a few seconds off, so the marked line would lead or trail the audio | podcast feeds serve constant-bitrate files in practice; `/api/clip` cuts with ffmpeg and stays exact, and every source and hit carries its `clip_url`. Not yet measured on real episodes |
| A wrong name on a voice | names come only from words in the episode or the reader, with the evidence shown; a model's suggestion keeps a question mark, in the prompt too |
| Copyright | personal research use only; nothing redistributed; clips served locally |
| Exact-word index out of step with `windows` after a manual `VACUUM` (ADR 0002) | nothing in the pipeline vacuums; `python -m ragio find --rebuild` re-reads every window |
| The show's own words taken for an inserted spot, or a spot for the show's own (ADR 0006) | every span keeps its rule, its episodes and their years, and the transcript shows it labelled; measured on the archive by reading samples. The show's ident right after a pre-roll is the known case: about 15 minutes over the archive are left out with the spot |

## 12. Decisions log

- SQLite as docstore + status tracker (not a JSON manifest, not LlamaIndex's docstore): queryable, transactional, one file.
- Ollama for embeddings *and* LLM: one runtime to manage on the Mac; swap `RAGIO_EMBED_MODEL` if eval says so.
- Hybrid search from day one: the corpus is name-heavy.
- Audio model as a tool, not the brain: cost and Ollama compatibility.
- A GPU transcribes through whisper.cpp, which reaches AMD cards through the Vulkan driver every Linux desktop has, rather than through a ROCm build of CTranslate2 or PyTorch. Its default model is large-v3-turbo, four times faster than large-v3 on the same card, so the archive mixes models and each transcript records its own ([ADR 0005](docs/adr/0005-transcribe-on-a-gpu-with-whisper-cpp.md)).
- Env-var configuration, no config framework: single-file spirit of the brief. `.env` is read by `ragio/config.py`: when it had to be sourced by hand, a forgotten `source` sent `index` to whatever Qdrant answered on the default port.
- The UI stays one page without a build step, but is no longer one file: `static/index.html`, `app.css` and ES modules under `static/js/`, served by FastAPI's `StaticFiles`. At four views and a player a single file stopped being reviewable; native modules cost nothing to run and let the pure logic be unit-tested under Node.
- The UI plays an episode's own audio through Range requests instead of an ffmpeg clip per source (§ 6.1). `/api/clip` remains for a standalone cut and for deep listen.
- Exact-word search is SQLite FTS5 over the windows, not Qdrant's sparse vectors: [ADR 0002](docs/adr/0002-sqlite-fts5-for-exact-word-search.md).
- Material the ad server inserted into the files at download is left out of the windows rather than filtered at query time: a window that is half an ad still embeds the ad, and a filter would have to be repeated in search, exact-word search and every passage merge. It is found by repetition across the archive, from the transcripts alone, and stays in the transcript, labelled ([ADR 0006](docs/adr/0006-leave-inserted-material-out-of-search.md)).
- Episode routing is built and off by default (`RAGIO_ROUTING`): fusing the summaries' ranking with the passages' lifts "which episode is about…" questions and lowers the others on the golden set, and the plan's exit asks for no loss. Only routing questions about episodes would need a test of its own ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md)).
- The notebook, and the reader's tags on episodes, live in the browser's `localStorage`, not in SQLite behind a write API: it needs no endpoint that changes state (the app's only ones start and stop pipeline steps, and are guarded for that; [ADR 0004](docs/adr/0004-run-pipeline-steps-from-the-page.md)), it is private to the reader, and export and import carry it anywhere. The cost is that another browser or a cleared profile does not have it; Export JSON is the backup.
- Word timings are read from the transcribe stage's cached JSON at request time rather than copied into SQLite: the cache already exists, only the episode being read pays for it, and SQLite stays one row per segment. A deleted cache only loses the word level.
- The ffmpeg CLI decodes audio for faster-whisper, which receives samples rather than a path: faster-whisper 1.2.1 decodes through PyAV with `av.open(metadata_errors=…)`, which PyAV 19 removed, so every fresh install failed every episode. ffmpeg is already required for clips, and the fleet installs dependencies at their latest version, so a ceiling on PyAV was not an option.
