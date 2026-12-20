# Ragio-Lab

> Ragio-Lab's direction is to become the ultimate open home for all things grounded audio knowledge: data, tools, resources and transparency, with a local Radiolab archive, second-accurate citations, playable clips, and cited AI for everyone ([constitution](docs/constitution.md) §1).

A fully local AI engine whose knowledge base is **every Radiolab episode** — audio, transcripts with exact timestamps, and episode context — served through a RAG stack you can query, review, and build on.

```
RSS feed ──► catalog (SQLite) ──► download MP3 ──► Whisper (local) ──► windows ──► Qdrant (LlamaIndex)
                                                                          │              │
                                                                 SQLite FTS5 index       │
                                                                          │              │
 browser ◄── FastAPI ◄── transcripts + audio · exact-word search ◄────────┘              │
                │    ◄── Ollama LLM ◄── hybrid retrieval + neighbor expansion ◄──────────┘
                └── ffmpeg clip ──► (optional) Qwen2-Audio "deep listen"
```

![The Ask view: a streamed answer whose citations play their source, with the player and its live caption at the bottom](docs/assets/ui/ask--desktop.png)

## Stack

| Layer | Choice | Why |
|---|---|---|
| Audio ingestion | **Whisper** via `faster-whisper` (Linux/NVIDIA/CPU) or `mlx-whisper` (Apple Silicon) | word-level timestamps, VAD to skip music beds, fully offline |
| Catalog / docstore | **SQLite** | pipeline state per episode; full text of every segment + window; parent/neighbor lookups; an FTS5 index for exact-word search |
| Vectors | **Qdrant** (Docker, local) | hybrid dense + BM25 in one collection, payload filters, survives restarts |
| RAG framework | **LlamaIndex** | Qdrant + Ollama integrations, retriever abstraction, evaluators |
| Embeddings | `nomic-embed-text` via **Ollama** | one runtime for embeddings and generation |
| Brain | `qwen2.5:14b` (or `llama3.1:8b`) via **Ollama** | text answers with citations |
| Deep listen (optional) | **Qwen2-Audio-7B-Instruct** on the retrieved clip | questions about tone, music, sound design |
| App | **FastAPI**, single `app.py` + one static page (`static/`: HTML, one stylesheet, ES modules, no build step) | JSON + SSE streaming, transcripts, seekable audio, clip serving |

## Quick start

```bash
# 0. prerequisites: Python 3.11+, Docker, ffmpeg, Ollama (https://ollama.com)
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
#   Apple Silicon: pip install mlx-whisper  and set RAGIO_WHISPER_BACKEND=mlx
cp .env.example .env    # edit, then: set -a; source .env; set +a

make up                 # Qdrant on :6333 (dashboard at http://localhost:6333/dashboard)
ollama pull nomic-embed-text && ollama pull qwen2.5:14b

# 1. first taste: 3 episodes end-to-end
make pipeline
python -m ragio ask "What does Radiolab say about the placebo effect?"
python -m ragio find '"placebo effect"'   # exact words: needs neither Qdrant nor Ollama

# 2. the whole archive (resumable — rerun any stage any time)
python -m ragio download
python -m ragio transcribe        # the long one: see "Compute plan" below
python -m ragio chunk
python -m ragio index
python -m ragio index --summaries # optional parent index (needs the LLM)

# 3. serve
make serve                        # http://localhost:8000
```

`python -m ragio status` shows how many episodes are at each stage.

## The web UI

`make serve` and open <http://localhost:8000>. One page, five views, and one player that follows you between them:

| View | What it does |
| --- | --- |
| **Ask** | Streams an answer written only from retrieved passages. Each citation is a button that plays its source; each source can be played, read in its transcript, or copied as a citation. The answer stays while you visit a transcript. |
| **Search** | *Exact words* finds every passage where the words were said, as you type, with passages per year as a timeline that filters. *By meaning* finds passages about them. Every hit starts at the second it was said. |
| **Episodes** | The catalog and how far the pipeline has taken each episode, filtered by title or stage. A failed episode shows its error. |
| **An episode** | Its transcript, read while its own audio plays: the line being spoken is marked and kept in view, and where Whisper timed the words, the word too; a click plays from the word under it. Select words to copy them as a timed quotation, save them, or, with an audio model configured, ask about the sound. Download the transcript as text, WebVTT or SRT. |
| **Notebook** | Moments saved from answers, hits, selections or the player (`s`), each with your note. Reorder, play, export as Markdown, BibTeX or JSON, import JSON. Kept in this browser only. |

![An episode page: the transcript follows the audio, and a found phrase is marked](docs/assets/ui/transcript--desktop.png)

Every moment has a link: `/#/episode/<id>?t=754` opens that transcript at 12:34, cued. The header shows **Ready**, or **Words only** when Qdrant is down. `?` lists the keyboard shortcuts. The page loads nothing from the network. The screenshots show an invented corpus, not Radiolab's.

## Search: by words or by meaning

*By meaning* (`python -m ragio search`, `GET /api/search`) is hybrid retrieval in Qdrant with the query embedded by Ollama, so it needs both running. *Exact words* (`python -m ragio find`, `GET /api/find`) is an FTS5 index in the SQLite file and needs nothing else:

| Query | Finds passages with |
| --- | --- |
| `placebo effect` | both words, anywhere in the same passage (a retrieval window, about 220 words) |
| `"placebo effect"` | the exact phrase, even where Whisper split it across two segments |
| `placeb*` | any word starting with `placeb` |
| `crispr OR cas9` | either word |
| `memory -sleep` | `memory`, but not `sleep` |

Words match by stem and without accents (`placebos` finds "placebo"). Hits are grouped by episode and start at the segment that says them. `--sort relevance|mentions|newest|oldest`, `--from YEAR`, `--to YEAR`, `--episode ID` and `--json` shape the output; the API takes the same. Put `--` before a query that starts with `-`.

Triggers keep the index in step with the windows, and a database chunked before the index existed is indexed when it is first opened ([ADR 0002](docs/adr/0002-sqlite-fts5-for-exact-word-search.md)). After a manual `VACUUM`, run `python -m ragio find --rebuild`.

## Transcripts and citations

```bash
python -m ragio transcript <episode_id>                 # plain text, [mm:ss] before each paragraph
python -m ragio transcript <episode_id> --format vtt    # or srt, or json
python -m ragio ask "…" --cite bibtex                   # the sources as references: text | md | bibtex | json
```

`GET /api/episodes/{id}/transcript` returns the transcript as paragraphs of timestamped segments (`&words=true` adds Whisper's word timings), or as a file with `?format=txt|vtt|srt`. `GET /api/episodes/{id}/audio` serves the downloaded episode and answers Range requests, so a player seeks to a second without fetching the hour before it. It is the file the timestamps were measured on; feeds stitch different ads into each download.

`POST /api/ask` with `"cite": "text" | "md" | "bibtex" | "json"` adds `references`, built from `sources`; without `cite` the response is unchanged. A citation names the show, the episode, its date, the time range and the episode page (`Radiolab, "Placebo" (2007-05-18), 12:34–14:02, https://…`) and never carries transcript text. The UI's Copy citation and Copy Markdown write the same strings; Copy link gives the deep link.

## Endpoints

`make serve` serves the UI at `/` and the JSON API under `/api/`; [DESIGN.md § 6](DESIGN.md#6-api-fastapi-apppy) lists every route. Three operational probes sit beside them. They need no authentication and are sent with `Cache-Control: no-store`, so a container health check or a monitor can poll them:

| Route | Answers |
| --- | --- |
| `GET /healthz` | Liveness: `200 {"status":"ok"}`. Touches neither SQLite nor Qdrant. |
| `GET /readyz` | Readiness: `200 {"status":"ok","checks":{"db":"ok","qdrant":"ok"}}` when SQLite answers `SELECT 1` and Qdrant answers within 1 s; otherwise `503` with `"status":"degraded"` and the failing check's error in place of `"ok"`. Ollama is not checked. |
| `GET /version` | `{"name":"ragio-lab","version":"<release-please version>","commit":"$GIT_SHA","built_at":"$BUILT_AT"}`; `commit` and `built_at` are `null` when the variable is unset. |

### When Qdrant or Ollama is down

`/api/find`, transcripts and audio need neither and keep answering. `/api/search` and `/api/ask` answer `503` with a JSON `detail` naming the dependency error, for example `{"detail":"a dependency is unavailable: ResponseHandlingException: [Errno 111] Connection refused"}`. Only dependency failures (refused or timed-out connections, a 5xx from Qdrant, an error from Ollama) are a 503: a request that fails validation is still a `422`, and any other error is still a `500`. That includes a 4xx from Qdrant, such as a 404 because nothing has been indexed yet: run `make pipeline`. `/api/ask/stream` has already sent `200` and its headers when retrieval starts, so a failure there, before or during the answer, arrives in the stream as `{"type":"error","message":"…"}` followed by `{"type":"done"}`. The UI shows either kind of error in the answer box and re-enables Ask. `GET /readyz` says which dependency is down.

## Data model: parent → child

```
episode (id, title, published, description, audio_url, page_url, summary, status)
  └── window[idx]  (start, end, text)       ← what gets embedded; ~220 words / ≤120 s, 1-segment overlap
        └── segment[idx] (start, end, text) ← raw Whisper segments; exact word timing lives in the JSON
```

Qdrant point ids are `uuid5(episode_id:idx)`, so re-indexing an episode upserts instead of duplicating. Every Qdrant payload carries `episode_id, idx, title, published, start, end, page_url` — enough to jump straight to the moment in the audio without touching SQLite. SQLite is consulted only to expand a hit with its neighboring windows (parent context) before generation.

## Query flow (`ragio/rag.py`)

1. Hybrid search (dense + BM25) → top-8 windows
2. Expand each hit ±1 window from SQLite; merge overlapping ranges within an episode, up to 10 minutes per passage so each one plays as a single clip
3. Group by episode, rank by best score
4. Prompt with labelled evidence `[E3] Title (date) @ 12:04–14:31` and ask the LLM to cite labels
5. Return answer + sources, each with `clip_url` → `/api/clip?ep=…&start=…&end=…` (ffmpeg, cached)

## Troubleshooting clips

The UI plays the episode's own audio, which needs no ffmpeg. `/api/clip` cuts a cited range into a standalone MP3 (each source and hit carries its `clip_url`), and `/api/listen` cuts one for the audio model. When a cut can't be served, both say why:

| Status | Means | Do |
| --- | --- | --- |
| `400` | `start` or `end` is not a finite number of seconds, `start` is negative, or the window is empty or too long (10 min for a clip, 3 min for deep listen) | Fix the request |
| `404` `no audio for episode …` | The episode is unknown, or its MP3 hasn't been downloaded | `python -m ragio status`, then `python -m ragio download` |
| `503` `ffmpeg not found on PATH` | ffmpeg isn't installed, or isn't on the `PATH` of the process running `make serve` | Install ffmpeg (`brew install ffmpeg`, `apt install ffmpeg`); the next request finds it |
| `502` `ffmpeg failed: …` | ffmpeg ran and failed on that episode's audio; the message is its last error line | Check or re-download the episode's MP3 under `data/audio/`. Nothing was cached, so a retry runs the cut again |

A clip is cached in `data/clips/` only when ffmpeg succeeds. Earlier versions could leave a truncated clip there after a failed cut and serve it from then on: if a clip plays short or not at all, delete `data/clips/`. It is only a cache: there is no need to stop the server, and clips are cut again on demand.

## Compute plan

Radiolab has ~700+ episodes averaging ~45 min ⇒ roughly **500–600 hours of audio**.

| Backend | Hardware | Speed | Wall time for the archive |
|---|---|---|---|
| `mlx-whisper` large-v3 | M-series Mac | ~8–15× realtime | ~40–70 h |
| `faster-whisper` large-v3 fp16 | RTX 3090/4090 | ~30–50× | ~12–20 h |
| `faster-whisper` medium.en int8 | CPU only | ~1–2× | weeks — use `--limit` and let it run |

Transcription is resumable and idempotent (transcript JSON is cached), so run it in the background over several nights. Everything downstream (chunk/index) is minutes, not hours. An episode whose transcription fails is marked `failed` with the reason, and later runs skip it: `python -m ragio transcribe --retry-failed` puts those episodes back in the queue.

## Configuration

All knobs are environment variables with defaults in `ragio/config.py` — chunk size, top-k, hybrid on/off, model names, collection names, audio backend. See `.env.example`.

## Evaluation

Put 20–30 questions with known answers in `eval/questions.jsonl` (`python -m ragio search "…"` shows episode ids), then `python -m ragio eval` prints hit@1/3/5. Re-run after every retrieval change. The file ships with three example questions whose `expect` is the placeholder `REPLACE_WITH_EPISODE_ID`: `eval` skips and counts those rows, and exits with an error until at least one row names a real episode id.

## A note on the audio-native model

Ollama serves text and vision models; it does not (as of this writing) run audio-input models, and the model usually called "Qwen2.5-Audio" ships as **Qwen2-Audio-7B-Instruct** (Qwen2.5-Omni is the newer any-to-any successor). Ragio therefore uses a text LLM in Ollama as the brain and treats the audio model as a *tool* invoked on a short retrieved clip: `RAGIO_AUDIO_BACKEND=openai-compatible` with `vllm serve Qwen/Qwen2-Audio-7B-Instruct --port 8001` on a GPU box, or `transformers` in-process. Llama-3.2-Vision is a vision model — no benefit for a radio archive; keep it for a future "episode art / show notes images" feature if you like.

## License

The code in this repository is MIT-licensed: see [LICENSE](LICENSE).

The licence does not cover Radiolab's content. The audio and transcripts belong to WNYC / Radiolab. This project is for personal research and analysis; don't redistribute the audio, clips, or transcripts.

## Layout

```
app.py                FastAPI app (all endpoints)
ragio/config.py       env-driven settings
ragio/db.py           SQLite schema + docstore helpers; the FTS5 search index and its triggers
ragio/catalog.py      RSS → episodes; MP3 download
ragio/transcribe.py   Whisper backends → transcripts JSON + segments
ragio/chunk.py        segments → windows
ragio/index.py        LlamaIndex + Qdrant (segments + episode summaries)
ragio/rag.py          retrieve / expand / prompt / answer
ragio/textsearch.py   exact-word search over the transcripts (SQLite FTS5)
ragio/transcript.py   a transcript as paragraphs, plain text, WebVTT or SRT
ragio/cite.py         citations: text, Markdown, BibTeX, JSON
ragio/clips.py        ffmpeg clips + audio-native "deep listen"
ragio/evaluate.py     retrieval hit-rate
static/index.html     the UI's page: header, player bar, shortcuts dialog
static/app.css        its stylesheet: one token block (light and dark), then components
static/app.js         the shell: routes #/ask, #/search, #/episodes, #/episode/<id>
static/js/            one module per view, the player, and core.js (pure logic, unit-tested)
eval/questions.jsonl  your golden questions
tests/                offline tests (python -m pytest -q; no Qdrant, Ollama or corpus needed)
tests/ui/             the UI's logic tests (node --test, run from pytest by tests/test_ui.py)
docs/                 constitution, ADRs, amendments; docs/README.md indexes every document
docs/assets/ui/       screenshots of the UI on an invented corpus
features/             feature catalog (features.yml)
tools/                fleet tools vendored from bamr87/bamr87, such as docs_index.py
```

## Documentation

Every document in the repository is listed, one line each, in [docs/README.md](docs/README.md): the requirements in [PRD.md](PRD.md), the architecture in [DESIGN.md](DESIGN.md), how to work here in [AGENTS.md](AGENTS.md), and the constitution, ADRs and amendments under `docs/`.
