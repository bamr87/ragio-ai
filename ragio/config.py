"""Central configuration. Everything is overridable via environment variables (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# The repo's .env, so a command run without `source .env` still talks to the services it names.
# A variable that is already set wins, and a missing file is fine.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

ROOT = Path(os.environ.get("RAGIO_ROOT", Path(__file__).resolve().parent.parent))
DATA = ROOT / "data"
AUDIO_DIR = DATA / "audio"
TRANSCRIPT_DIR = DATA / "transcripts"
CLIP_DIR = DATA / "clips"
CONTEXT_DIR = DATA / "context"  # what ragio/audioscan.py measured, one JSON per episode
MODEL_DIR = DATA / "models"     # the weights it fetched
DB_PATH = DATA / "ragio.sqlite"

for _d in (AUDIO_DIR, TRANSCRIPT_DIR, CLIP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# --- Source -----------------------------------------------------------------
# Radiolab's public podcast feed (confirm at radiolab.org if it ever moves).
FEED_URL = os.environ.get("RAGIO_FEED_URL", "https://feeds.simplecast.com/EmVW7VGp")

# --- Whisper ----------------------------------------------------------------
WHISPER_BACKEND = os.environ.get("RAGIO_WHISPER_BACKEND", "faster-whisper")  # faster-whisper | mlx | whispercpp
WHISPER_MODEL = os.environ.get("RAGIO_WHISPER_MODEL", "large-v3")
WHISPER_COMPUTE = os.environ.get("RAGIO_WHISPER_COMPUTE", "int8")  # faster-whisper compute_type
WHISPER_MLX_REPO = os.environ.get("RAGIO_WHISPER_MLX_REPO", "mlx-community/whisper-large-v3-mlx")
# whispercpp: whisper.cpp's whisper-cli, built for a GPU (Vulkan, CUDA or Metal), and its ggml files
WHISPERCPP_BIN = os.environ.get("RAGIO_WHISPERCPP_BIN", "whisper-cli")  # a path, or a name on PATH
WHISPERCPP_MODEL = Path(os.environ.get("RAGIO_WHISPERCPP_MODEL", str(MODEL_DIR / "ggml-large-v3-turbo.bin")))
# Silero voice detection, as faster-whisper's vad_filter; empty to transcribe every second
WHISPERCPP_VAD_MODEL = os.environ.get("RAGIO_WHISPERCPP_VAD_MODEL", str(MODEL_DIR / "ggml-silero-v5.1.2.bin"))
WHISPERCPP_THREADS = int(os.environ.get("RAGIO_WHISPERCPP_THREADS", "4"))
# Seconds taken off whisper.cpp's word times, which run later than faster-whisper's: 0.32 for
# large-v3-turbo (0.24 for large-v3), measured over ten minutes of one episode. Keeps old and new
# transcripts' words on one clock.
WHISPERCPP_SHIFT = float(os.environ.get("RAGIO_WHISPERCPP_SHIFT", "0.32"))

# --- Speakers and sound (python -m ragio context) --------------------------------
CONTEXT_THREADS = int(os.environ.get("RAGIO_CONTEXT_THREADS", "4"))
# How unlike two voices must be to count as two people: lower splits one person in two, higher
# takes two people for one. 0.8 was the best of 0.5–0.85 on two episodes, checked by reading.
VOICE_THRESHOLD = float(os.environ.get("RAGIO_VOICE_THRESHOLD", "0.8"))
# Voices the show's listeners know. Whisper spells them a dozen ways ("Chad Epumrod"); a name a
# speaker gives for themselves that is close to one of these is written this way. A mishearing that
# is not close is added after a bar.
KNOWN_VOICES = [name.strip() for name in os.environ.get(
    "RAGIO_KNOWN_VOICES", "Jad Abumrad|Chad Abumrad, Robert Krulwich, Lulu Miller, Latif Nasser, Molly Webster").split(",") if name.strip()]

# --- Chunking (child nodes = timestamp windows) --------------------------------
WINDOW_TARGET_WORDS = int(os.environ.get("RAGIO_WINDOW_WORDS", "220"))
WINDOW_MAX_SECONDS = float(os.environ.get("RAGIO_WINDOW_SECONDS", "120"))
WINDOW_OVERLAP_SEGMENTS = int(os.environ.get("RAGIO_WINDOW_OVERLAP", "1"))

# --- Qdrant + embeddings ------------------------------------------------------
QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")
SEGMENT_COLLECTION = os.environ.get("RAGIO_SEGMENT_COLLECTION", "ragio_segments")
EPISODE_COLLECTION = os.environ.get("RAGIO_EPISODE_COLLECTION", "ragio_episodes")
EMBED_MODEL = os.environ.get("RAGIO_EMBED_MODEL", "nomic-embed-text")  # served by Ollama
HYBRID = os.environ.get("RAGIO_HYBRID", "1") == "1"  # dense + BM25 sparse in Qdrant

# --- LLMs -----------------------------------------------------------------------
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.environ.get("RAGIO_LLM_MODEL", "qwen2.5:14b")  # text brain
LLM_CONTEXT = int(os.environ.get("RAGIO_LLM_CONTEXT", "16384"))
# Optional audio-native model for the "deep listen" path (see ragio/clips.py)
AUDIO_LLM_BACKEND = os.environ.get("RAGIO_AUDIO_BACKEND", "none")  # none | openai-compatible | transformers
AUDIO_LLM_URL = os.environ.get("RAGIO_AUDIO_URL", "http://localhost:8001/v1")
AUDIO_LLM_MODEL = os.environ.get("RAGIO_AUDIO_MODEL", "Qwen/Qwen2-Audio-7B-Instruct")

# --- Retrieval ------------------------------------------------------------------
TOP_K = int(os.environ.get("RAGIO_TOP_K", "8"))
SPARSE_TOP_K = int(os.environ.get("RAGIO_SPARSE_TOP_K", "12"))
NEIGHBOR_WINDOWS = int(os.environ.get("RAGIO_NEIGHBORS", "1"))  # expand each hit by ±N windows
# Episode routing (FR15): find candidate episodes by their summaries (`index --summaries`) first.
#   off     passages alone, as before
#   fuse    also search the passages of the routed episodes, and rank episodes by both
#   filter  search only the passages of the routed episodes
ROUTING = os.environ.get("RAGIO_ROUTING", "off")
ROUTINGS = ("off", "fuse", "filter")
if ROUTING not in ROUTINGS:
    raise SystemExit(f"RAGIO_ROUTING is one of {', '.join(ROUTINGS)}, not {ROUTING!r}")
ROUTE_EPISODES = int(os.environ.get("RAGIO_ROUTE_EPISODES", "8"))  # candidate episodes per question

# --- Pipeline runs (ragio/jobs.py, the UI's Pipeline view) ------------------------------
# Whether the page may start and stop pipeline steps. Even when on, only a page opened at
# localhost may (docs/adr/0004-run-pipeline-steps-from-the-page.md).
JOBS = os.environ.get("RAGIO_JOBS", "1") == "1"
JOB_LOG_DIR = DATA / "jobs"  # the output of each step the page started
