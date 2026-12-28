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
| Audio ingestion | **Whisper** via `faster-whisper` (Linux/NVIDIA/CPU), `mlx-whisper` (Apple Silicon) or whisper.cpp's `whisper-cli` (any GPU through Vulkan, CUDA or Metal) | word-level timestamps, VAD to skip music beds, fully offline |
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
#   a GPU, AMD included: see "Transcribing on a GPU" below, then RAGIO_WHISPER_BACKEND=whispercpp
cp .env.example .env    # edit; read by every command, and a variable already set wins

make up                 # Qdrant on :6333 (dashboard at http://localhost:6333/dashboard)
ollama pull nomic-embed-text && ollama pull qwen2.5:14b

# 1. first taste: 3 episodes end-to-end
make pipeline
python -m ragio ask "What does Radiolab say about the placebo effect?"
python -m ragio find '"placebo effect"'   # exact words: needs neither Qdrant nor Ollama

# 2. the whole archive (resumable — rerun any stage any time)
python -m ragio download
python -m ragio transcribe        # the long one: see "Compute plan" below
python -m ragio context           # optional: who is speaking, music and sounds (see "Speakers and sound")
python -m ragio repeats           # what the ad server inserted at download, left out of search (see below)
python -m ragio chunk
python -m ragio index
python -m ragio index --summaries # optional: one summary per episode, for routing (needs the LLM)

# 3. serve
make serve                        # http://localhost:8000
```

`python -m ragio status` shows how many episodes are at each stage, and the runs in progress. The **Pipeline** view in the web UI shows the same, with speed and a finish time, and starts steps for you.

## The web UI

`make serve` and open <http://localhost:8000>. One page, six views, and one player that follows you between them:

| View | What it does |
| --- | --- |
| **Ask** | Streams an answer written only from retrieved passages. Each citation is a button that plays its source; each source can be played, read in its transcript, or copied as a citation. The answer stays while you visit a transcript. |
| **Search** | *Exact words* finds every passage where the words were said, as you type, with passages per year as a timeline that filters. *By meaning* finds passages about them. Every hit starts at the second it was said. |
| **Episodes** | The catalog and how far the pipeline has taken each episode. Search titles, summaries, themes, people, sounds and your tags; narrow by stage, years, length, series, theme, person, sound heard or tag, each with how many episodes have it; sort by date, title or length; group by year, series, length, stage, theme, person, sound or tag; show each episode's summary with its themes and people, one click from filtering by them. Tag episodes one at a time or all those shown; your tags stay in this browser, and leave and come back as JSON. The whole view is in the URL. A failed episode shows its error. |
| **An episode** | Its transcript, read while its own audio plays: the line being spoken is marked and kept in view, and where Whisper timed the words, the word too; a click plays from the word under it. Select words to copy them as a timed quotation, save them, or, with an audio model configured, ask about the sound. Download the transcript as text, WebVTT or SRT. Your tags sit under its title, and its summary's themes and people, and its series, link to the episodes that share them. |
| **Notebook** | Moments saved from answers, hits, selections or the player (`s`), each with your note. Reorder, play, export as Markdown, BibTeX or JSON, import JSON. Kept in this browser only. |
| **Pipeline** | Where the archive stands: episodes per stage, the transcription speed and when it will be done, every run in progress (from a terminal, a timer or this page) with the episode it is on and the time left, the recent runs, and the settings. Start any step with its options, see the command it runs, and stop a step started here. |

![The Episodes view on an invented catalog: filtered by a theme, with summaries shown and the themes and people of the episodes shown offered as filters](docs/assets/ui/episodes--desktop.png)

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

## Speakers and sound

`python -m ragio context` listens to each transcribed episode once, on the CPU, and adds what the words leave out. It is optional, changes no pipeline status, and can run at any time after `transcribe`; run `python -m ragio index` afterwards to put it into search by meaning.

| Layer | What it holds |
| --- | --- |
| Speakers | Every turn has a voice: a name, or "Voice 3" until something names it |
| Music | Where a bed runs, and its instruments when they are clear |
| Sounds | 44 kinds, such as laughter, applause, rain, birdsong, sirens and footsteps |
| Phone quality | Audio with nothing above 3.5 kHz: a call, a voicemail, or an effect that imitates one |
| Sections | Sponsor messages and closing credits |

On an episode page this is an overview of the hour with a lane per voice and layer (point to read a moment, click to go there), a name on every change of speaker, a dotted line under words spoken over music, notes where sounds start, and the wordless stretches. The player says who and what is heard as it plays. Answers name the speaker, source cards list voices and sounds, and the text, WebVTT and SRT downloads carry both.

```bash
python -m ragio context --limit 5                         # ~4–5 min per hour of audio on 4 threads (RAGIO_CONTEXT_THREADS)
python -m ragio context --suggest-names                   # also ask the local LLM who unnamed voices are, now or later (needs Ollama)
python -m ragio speakers <episode_id>                     # the voices, their numbers, and why each has its name
python -m ragio speakers <episode_id> --name 18="Robert Sapolsky"   # name or correct one; --name 18= clears it
```

**These are estimates.** A voice is named only by words in the episode ("I'm Colby Hall"), by you, or by a suggestion, which keeps a question mark until you confirm it. One person can appear as two voices: give both the same name and they read as one. Voices are never matched across episodes and no voiceprint is kept. The first run fetches three models (about 150 MB, pinned by checksum) into `data/models/`. Why these models: [ADR 0003](docs/adr/0003-speaker-and-sound-context.md).

## Inserted at download

The feed's ad server puts spots into each file as it is downloaded, so a 2008 episode can open with a 2026 phone ad. `python -m ragio repeats` finds them, from the transcripts alone, in seconds for the whole archive: it compares every transcript with every other for material heard in many episodes, and tells what was inserted from what recurs in the show as produced.

| Origin | How it is told | Examples | What happens to it |
| --- | --- | --- | --- |
| Inserted at download | heard in old and new episodes alike, or in the same ad slot as such a spot | phone, therapy and cat food ads, the membership drive, other shows' promos | left out of every passage: search by meaning, exact-word search and answers never return it, and no source's clip plays it |
| Recurring in the show | heard only in one era of the show | credits, underwriting by science foundations, the show's ident | kept, like the rest of the episode |

The transcript keeps inserted material where it is heard, set apart under a heading that says how many episodes share it and in which years, and the text download marks it too. `--dry-run` reports without storing anything. `repeats` is the first step of `update`, because a new episode can make material in older ones common: an episode whose inserted material changed goes back to be split and indexed again. On this machine's archive it found 41.8 hours inserted in 677 of 681 episodes (8% of the audio), holding 1,311 of the 1,690 sponsor messages; the show's ident is sometimes left out with a pre-roll that ends right before it ([ADR 0006](docs/adr/0006-leave-inserted-material-out-of-search.md)).

## Transcripts and citations

```bash
python -m ragio transcript <episode_id>                 # plain text, [mm:ss] before each paragraph
python -m ragio transcript <episode_id> --format vtt    # or srt, or json
python -m ragio ask "…" --cite bibtex                   # the sources as references: text | md | bibtex | json
```

`GET /api/episodes/{id}/transcript` returns the transcript as paragraphs of timestamped segments (`&words=true` adds Whisper's word timings), with `repeats` listing the material heard in many episodes (its origin, rule, episodes and years), or as a file with `?format=txt|vtt|srt`. `GET /api/episodes/{id}/audio` serves the downloaded episode and answers Range requests, so a player seeks to a second without fetching the hour before it. It is the file the timestamps were measured on; feeds stitch different ads into each download.

`POST /api/ask` with `"cite": "text" | "md" | "bibtex" | "json"` adds `references`, built from `sources`; without `cite` the response is unchanged. A citation names the show, the episode, its date, the time range and the episode page (`Radiolab, "Placebo" (2007-05-18), 12:34–14:02, https://…`) and never carries transcript text. The UI's Copy citation and Copy Markdown write the same strings; Copy link gives the deep link.

## Endpoints

`make serve` serves the UI at `/` and the JSON API under `/api/`; [DESIGN.md § 6](DESIGN.md#6-api-fastapi-apppy) lists every route. Three operational probes sit beside them. They need no authentication and are sent with `Cache-Control: no-store`, so a container health check or a monitor can poll them:

| Route | Answers |
| --- | --- |
| `GET /healthz` | Liveness: `200 {"status":"ok"}`. Touches neither SQLite nor Qdrant. |
| `GET /readyz` | Readiness: `200 {"status":"ok","checks":{"db":"ok","qdrant":"ok"}}` when SQLite answers `SELECT 1` and Qdrant answers within 1 s; otherwise `503` with `"status":"degraded"` and the failing check's error in place of `"ok"`. Ollama is not checked. |
| `GET /version` | `{"name":"ragio-lab","version":"<release-please version>","commit":"$GIT_SHA","built_at":"$BUILT_AT"}`; `commit` and `built_at` are `null` when the variable is unset. |

### Running steps from the page

The Pipeline view starts a step by running the same command you would type, `python -m ragio <step> [options]`, as a child of the server in a session of its own, so it keeps going if the server restarts. Its output is kept in `data/jobs/`. Every step, wherever it was started, records its run in SQLite as it goes, which is how the page shows runs started in a terminal or by a timer; it can stop only the runs it started. One run of a step at a time, and `index` and `context` wait for each other. These two endpoints are the only ones that change anything, and they answer only a page opened at `localhost` or `127.0.0.1`; set `RAGIO_JOBS=0` to turn them off ([ADR 0004](docs/adr/0004-run-pipeline-steps-from-the-page.md)).

| Route | Does |
| --- | --- |
| `GET /api/pipeline` | Episodes per stage, what waits for each step, speed and finish time, runs in progress and recent, settings. Reads SQLite only. |
| `POST /api/jobs` | `{"stage": "transcribe", "options": {"limit": 5}}` → `202` and the run, `starting`; `422` for an unknown step or option, `409` when a run in progress is in the way, `403` unless it comes from the page at localhost. |
| `POST /api/jobs/{id}/stop` | Stops a step the page started: SIGTERM, then a kill after 15 s. `409` for a run started elsewhere: stop it there. |
| `GET /api/jobs/{id}/log` | The last lines of a step's output. |

`python -m ragio update` runs `repeats`, `chunk`, `context` and `index` in turn: what makes new transcripts searchable, and what to put on a timer while a long transcription runs.

### When Qdrant or Ollama is down

`/api/find`, transcripts and audio need neither and keep answering. `/api/search` and `/api/ask` answer `503` with a JSON `detail` naming the dependency error, for example `{"detail":"a dependency is unavailable: ResponseHandlingException: [Errno 111] Connection refused"}`. Only dependency failures (refused or timed-out connections, a 5xx from Qdrant, an error from Ollama) are a 503: a request that fails validation is still a `422`, and any other error is still a `500`. That includes a 4xx from Qdrant, such as a 404 because nothing has been indexed yet: run `make pipeline`. `/api/ask/stream` has already sent `200` and its headers when retrieval starts, so a failure there, before or during the answer, arrives in the stream as `{"type":"error","message":"…"}` followed by `{"type":"done"}`. The UI shows either kind of error in the answer box and re-enables Ask. `GET /readyz` says which dependency is down.

## Data model: parent → child

```
episode (id, title, published, description, audio_url, page_url, summary, status)
  └── window[idx]  (start, end, text, part) ← what gets embedded; ~220 words / ≤120 s, 1-segment overlap
        └── segment[idx] (start, end, text) ← raw Whisper segments; exact word timing lives in the JSON
  └── speakers, utterances, context_spans   ← from `ragio context`: segments cut by voice, and what overlays them
  └── repeats                               ← from `ragio repeats`: material heard in many episodes, inserted or as produced
```

Qdrant point ids are `uuid5(episode_id:idx)`, so re-indexing an episode upserts instead of duplicating, and deletes the episode's points that are no longer windows. Every Qdrant payload carries `episode_id, idx, title, published, start, end, page_url`, and `speakers, sounds, section` where known — enough to jump straight to the moment in the audio without touching SQLite. SQLite is consulted only to expand a hit with its neighboring windows (parent context) before generation.

## Query flow (`ragio/rag.py`)

1. Hybrid search (dense + BM25) → top-8 windows
2. Expand each hit ±1 window from SQLite; merge overlapping ranges within an episode, up to 10 minutes per passage so each one plays as a single clip, never across material inserted at download
3. Group by episode, rank by best score. With `RAGIO_ROUTING=fuse`, the episode summaries also name 8 candidate episodes, their best passages join the hits, and episodes are ranked by both orders fused; `filter` searches only those episodes' passages. Routing is off by default: on the golden set it lifts "which episode is about…" questions and costs the others ([ADR 0007](docs/adr/0007-route-questions-by-episode-summaries.md))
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
| whisper.cpp large-v3-turbo, Vulkan | AMD RX 9070 XT | ~36× (measured) | ~15 h |
| whisper.cpp large-v3, Vulkan | AMD RX 9070 XT | ~9× (measured) | ~2.5 days |
| `faster-whisper` large-v3 int8 | 16-core desktop CPU, 4 threads | ~4.5× (measured) | ~5 days |
| `faster-whisper` medium.en int8 | CPU only | ~1–2× | weeks — use `--limit` and let it run |

Episode summaries (`index --summaries`) took 1.4 hours for 668 episodes with `qwen2.5:14b` on the RX 9070 XT, 7 s each at the median.

On that 16-core CPU, more threads or more copies at once added little: three copies side by side got through about 1.5 times what one did, not three times, most likely because they share the memory bus. A GPU, not more CPU, is the way to go faster.

### Transcribing on a GPU

`RAGIO_WHISPER_BACKEND=whispercpp` runs whisper.cpp's `whisper-cli` once per episode, on whatever GPU it was built for: Vulkan covers AMD and Intel cards with no ROCm install, CUDA covers NVIDIA, and Metal is on by default on a Mac. Build it once:

```bash
git clone --depth 1 https://github.com/ggml-org/whisper.cpp && cd whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON   # or -DGGML_CUDA=ON; neither on a Mac
cmake --build build -j --target whisper-cli                  # Vulkan needs libvulkan-dev and glslc
sh models/download-ggml-model.sh large-v3-turbo              # 1.6 GB
sh models/download-vad-model.sh silero-v5.1.2                # 0.9 MB: voice detection, as faster-whisper's
```

Then point ragio at them (defaults: `whisper-cli` on `PATH`, both files in `data/models/`):

```bash
RAGIO_WHISPER_BACKEND=whispercpp
RAGIO_WHISPERCPP_BIN=/path/to/whisper.cpp/build/bin/whisper-cli
RAGIO_WHISPERCPP_MODEL=/path/to/whisper.cpp/models/ggml-large-v3-turbo.bin
RAGIO_WHISPERCPP_VAD_MODEL=/path/to/whisper.cpp/models/ggml-silero-v5.1.2.bin
```

ragio asks for word alignment (with flash attention off: whisper.cpp drops word times when it is on), voice detection with faster-whisper's settings (whisper.cpp's own cut tightly enough to drop whole sentences), and a short punctuated prompt carried into every 30-second window, without which a tenth of the words came out with no punctuation or capitals. Word times are moved 0.32 s earlier (`RAGIO_WHISPERCPP_SHIFT`; 0.24 for large-v3) to line up with faster-whisper's. On ten minutes of one episode, turbo's words differed from faster-whisper large-v3's on 6% of words (large-v3 on whisper.cpp: 5%), and 90% of word starts agreed within 0.28 s. Each transcript records the model that made it, so an archive can mix them; [ADR 0005](docs/adr/0005-transcribe-on-a-gpu-with-whisper-cpp.md) has the measurements. The GPU is shared with Ollama: a large answer model and Whisper at once may not fit in its memory.

Two runs of `transcribe` can share the queue, say one on the GPU and one on the CPU: before each episode a run checks that it is still waiting and that no other live run is on it, so each takes the next episode the other has not. A run started before runs were recorded cannot be seen: stop it first.

Transcription is resumable and idempotent (transcript JSON is cached), so run it in the background over several nights. Everything downstream (chunk/index) is minutes, not hours. An episode whose download or transcription fails is marked `failed` with the reason, and later runs skip it; see [Troubleshooting the pipeline](#troubleshooting-the-pipeline) to retry it.

## Troubleshooting the pipeline

`python -m ragio status` counts the episodes in each state and lists up to 20 failed episodes (`--failed N` for more) with their id, title and error. The error's prefix names the stage that failed and the command that retries it:

| Error starts with | Cause | Retry |
|---|---|---|
| `download:` | the MP3 could not be fetched (timeout, 404, network down) | `python -m ragio download --retry-failed` puts those episodes back to `catalogued` and downloads them again |
| `transcribe:` | Whisper or ffmpeg failed on the audio | `python -m ragio transcribe --retry-failed` puts those episodes back to `downloaded` and transcribes them again |

Each flag requeues only its own stage's failures. The transcript cache in `data/transcripts/` heals itself: a transcript is written to `<id>.json.part` and moved into place only when complete, and a cached `<id>.json` that does not parse (a truncated write from an older version, a full disk) is deleted and the episode transcribed again, so there is no need to delete it by hand.

## Configuration

All knobs are environment variables with defaults in `ragio/config.py` — chunk size, top-k, hybrid on/off, episode routing (`RAGIO_ROUTING`), model names, collection names, audio backend, and whether the page may start steps (`RAGIO_JOBS`). See `.env.example`; the Pipeline view lists every setting in effect and whether it is set or the default.

## Evaluation

`eval/questions.jsonl` holds 60 golden questions: facts, people, sounds and "which episode is about…", from 2007 to 2026, each with every episode that answers it and the second the answer is said. [`eval/README.md`](eval/README.md) says how they were drafted, how to check one, and the baseline. `python -m ragio eval` prints hit@1/3/5, moment@5 (a cited passage plays the answer) and the same for each kind, with how many questions the maintainer has checked. Re-run it after every retrieval change. A row whose `expect` is still the placeholder `REPLACE_WITH_EPISODE_ID` is skipped and counted.

| On 2026-12-23, unchecked | hit@1 | hit@3 | hit@5 | moment@5 |
| --- | --- | --- | --- | --- |
| 60 questions | 0.82 | 0.95 | 0.97 | 0.93 |
| with `RAGIO_ROUTING=fuse` | 0.80 | 0.93 | 0.97 | 0.93 |
| with `RAGIO_ROUTING=filter` | 0.77 | 0.87 | 0.88 | 0.82 |

The questions share many of their passages' words, so these scores are likely higher than for a reader's own wording (see [`eval/README.md`](eval/README.md#baseline)).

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
ragio/repeats.py      material heard in many episodes: what was inserted at download, what recurs as produced
ragio/chunk.py        segments → windows, without inserted material
ragio/index.py        LlamaIndex + Qdrant (segments + episode summaries)
ragio/rag.py          retrieve / expand / prompt / answer
ragio/textsearch.py   exact-word search over the transcripts (SQLite FTS5)
ragio/browse.py       the Episodes view's catalog: summaries read into themes and people, named voices, sounds
ragio/transcript.py   a transcript as paragraphs, plain text, WebVTT or SRT
ragio/cite.py         citations: text, Markdown, BibTeX, JSON
ragio/clips.py        ffmpeg clips + audio-native "deep listen"
ragio/evaluate.py     retrieval hit-rate
static/index.html     the UI's page: header, player bar, shortcuts dialog
static/app.css        its stylesheet: one token block (light and dark), then components
static/app.js         the shell: routes #/ask, #/search, #/episodes, #/episode/<id>
static/js/            one module per view, the player, and core.js (pure logic, unit-tested)
eval/questions.jsonl  the golden questions (eval/README.md)
tests/                offline tests (python -m pytest -q; no Qdrant, Ollama or corpus needed)
tests/ui/             the UI's logic tests (node --test, run from pytest by tests/test_ui.py)
docs/                 constitution, ADRs, amendments; docs/README.md indexes every document
docs/assets/ui/       screenshots of the UI on an invented corpus
features/             feature catalog (features.yml)
tools/                fleet tools vendored from bamr87/bamr87, such as docs_index.py
```

## Documentation

Every document in the repository is listed, one line each, in [docs/README.md](docs/README.md): the requirements in [PRD.md](PRD.md), the architecture in [DESIGN.md](DESIGN.md), how to work here in [AGENTS.md](AGENTS.md), and the constitution, ADRs and amendments under `docs/`.
