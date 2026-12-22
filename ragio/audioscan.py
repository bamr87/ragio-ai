"""Stage 2b, the listening half — what the audio itself says about each second of an episode.

Whisper writes down the words. This reads the same file again for what words leave out: who is
speaking when (diarization), what else can be heard (music, laughter, rain, a siren), and whether
the voice comes down a telephone line. The result is raw measurements, cached as JSON in
data/context/<episode_id>.json; `ragio/context.py` turns them into speakers and spans, and can do
so again without listening again.

Three local models, run on the CPU through sherpa-onnx (no PyTorch), fetched once into
data/models/ and checked against the SHA-256 pinned below, like Whisper's own weights:

  * pyannote segmentation 3.0   where a voice starts and stops, and where two overlap
  * NeMo TitaNet-Small          a voice's fingerprint, used only to group one episode's turns and
                                then dropped: no voiceprint is stored or compared across episodes
  * CED-small                   AudioSet tagging: which of 527 kinds of sound a clip holds

See docs/adr/0003-speaker-and-sound-context.md.
"""
from __future__ import annotations

import hashlib
import json
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from . import config
from .transcribe import SAMPLE_RATE, decode_audio

if TYPE_CHECKING:
    import numpy as np

SCAN_VERSION = 1           # raise it when the measurements change: older caches are then redone
WINDOW_SECONDS = 2.0       # each tag and line measurement covers this much audio...
HOP_SECONDS = 1.0          # ...and there is one every second
MIN_TAG_PROB = 0.08        # tags below this are not worth keeping
QUIET_DB = -50.0           # a window quieter than this says nothing about the line it came down

_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


class Model(NamedTuple):
    url: str
    sha256: str
    files: tuple[str, ...]  # what it leaves in data/models/


MODELS = {
    "segmentation": Model(
        f"{_RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
        ("sherpa-onnx-pyannote-segmentation-3-0/model.onnx",)),
    "voice": Model(
        f"{_RELEASES}/speaker-recongition-models/nemo_en_titanet_small.onnx",  # the release's own spelling
        "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",
        ("nemo_en_titanet_small.onnx",)),
    "tagging": Model(
        f"{_RELEASES}/audio-tagging-models/sherpa-onnx-ced-small-audio-tagging-2024-04-19.tar.bz2",
        "a3c9ef3e7f8dcf2720b148bb3c32a882a896a4abb00450a6c091772c54d11ef5",
        ("sherpa-onnx-ced-small-audio-tagging-2024-04-19/model.int8.onnx",
         "sherpa-onnx-ced-small-audio-tagging-2024-04-19/class_labels_indices.csv")),
}


class ScanUnavailable(RuntimeError):
    """The scan cannot run on this machine as it is set up; the message says what to do."""


# --- models ---------------------------------------------------------------------------------------

def model_files(name: str) -> list[Path]:
    """A model's files on disk, fetched and verified the first time they are asked for."""
    model = MODELS[name]
    paths = [config.MODEL_DIR / file for file in model.files]
    if not all(path.is_file() for path in paths):
        _fetch(name, model)
    return paths


def _fetch(name: str, model: Model) -> None:
    import httpx

    config.MODEL_DIR.mkdir(parents=True, exist_ok=True)
    archive = config.MODEL_DIR / model.url.rsplit("/", 1)[1]
    part = archive.with_name(archive.name + ".part")
    print(f"context: fetching the {name} model ({archive.name})")
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", model.url, follow_redirects=True, timeout=60) as response, open(part, "wb") as out:
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 16):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != model.sha256:
            raise ScanUnavailable(f"{archive.name} does not match its pinned SHA-256; nothing was installed")
        if archive.name.endswith(".tar.bz2"):
            with tarfile.open(part) as tar:
                tar.extractall(config.MODEL_DIR, members=[tar.getmember(file) for file in model.files], filter="data")
        else:
            part.replace(archive)
    except httpx.HTTPError as exc:
        raise ScanUnavailable(f"could not fetch {model.url}: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)


def _sherpa():
    try:
        import sherpa_onnx
    except ImportError as exc:
        raise ScanUnavailable("sherpa-onnx is not installed: pip install -r requirements.txt") from exc
    return sherpa_onnx


# --- the three measurements -----------------------------------------------------------------------

_loaded: dict = {}  # one process scans many episodes with the same models


def _diarizer():
    if "diarizer" not in _loaded:
        so = _sherpa()
        [segmentation], [voice] = model_files("segmentation"), model_files("voice")
        _loaded["diarizer"] = so.OfflineSpeakerDiarization(so.OfflineSpeakerDiarizationConfig(
            segmentation=so.OfflineSpeakerSegmentationModelConfig(
                pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(segmentation)),
                num_threads=config.CONTEXT_THREADS),
            embedding=so.SpeakerEmbeddingExtractorConfig(model=str(voice), num_threads=config.CONTEXT_THREADS),
            clustering=so.FastClusteringConfig(num_clusters=-1, threshold=config.VOICE_THRESHOLD),
            min_duration_on=0.3, min_duration_off=0.5))
    return _loaded["diarizer"]


def voices(samples: np.ndarray) -> list[list]:
    """[[start, end, voice], ...]: who speaks when. The numbers mean nothing outside this episode."""
    turns = _diarizer().process(samples).sort_by_start_time()
    return [[round(turn.start, 2), round(turn.end, 2), int(turn.speaker)] for turn in turns]


def _tagger():
    if "tagger" not in _loaded:
        so = _sherpa()
        model, labels = model_files("tagging")
        _loaded["tagger"] = so.AudioTagging(so.AudioTaggingConfig(
            model=so.AudioTaggingModelConfig(ced=str(model), num_threads=config.CONTEXT_THREADS),
            labels=str(labels), top_k=20))
    return _loaded["tagger"]


def tags(samples: np.ndarray, keep: set[str]) -> list[dict[str, float]]:
    """For each hop, the `keep` labels heard in the window that starts there, with their probability."""
    tagger, size, hop = _tagger(), int(WINDOW_SECONDS * SAMPLE_RATE), int(HOP_SECONDS * SAMPLE_RATE)
    out = []
    for at in range(0, max(1, len(samples) - size // 2), hop):
        stream = tagger.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples[at:at + size])
        out.append({event.name: round(float(event.prob), 2) for event in tagger.compute(stream)
                    if event.prob >= MIN_TAG_PROB and event.name in keep})
    return out


def line_drop(samples: np.ndarray) -> list[float | None]:
    """For each hop, how many decibels the sound falls across 3.5 kHz, or None where it is too quiet.

    A telephone line carries nothing above about 3.4 kHz, so a voice recorded down one falls off a
    cliff there: 35 dB and more in the calls of the four episodes this was measured on, where half
    of all lines fall about 5 dB and 95 in 100 fall less than 20.
    """
    import numpy as np

    frame = 512
    count = len(samples) // frame
    if not count:
        return []
    window = np.hanning(frame).astype(np.float32)
    hertz = np.fft.rfftfreq(frame, 1 / SAMPLE_RATE)
    below, above = (hertz >= 2500) & (hertz < 3300), (hertz >= 3700) & (hertz < 4500)
    low, high, level = (np.empty(count, np.float32) for _ in range(3))
    for at in range(0, count, 8192):  # in blocks: an hour of spectra at once is most of a gigabyte
        frames = samples[at * frame:min(at + 8192, count) * frame].reshape(-1, frame)
        power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
        low[at:at + len(frames)] = power[:, below].mean(axis=1)
        high[at:at + len(frames)] = power[:, above].mean(axis=1)
        level[at:at + len(frames)] = (frames ** 2).mean(axis=1)
    out: list[float | None] = []
    seconds = len(samples) / SAMPLE_RATE
    for hop in range(max(1, int(np.ceil((seconds - WINDOW_SECONDS / 2) / HOP_SECONDS)))):
        a = int(hop * HOP_SECONDS * SAMPLE_RATE / frame)
        b = max(a + 1, int((hop * HOP_SECONDS + WINDOW_SECONDS) * SAMPLE_RATE / frame))
        loud = level[a:b] >= np.percentile(level[a:b], 40) if len(level[a:b]) else np.zeros(0, bool)
        if not loud.any() or 10 * np.log10(level[a:b][loud].mean() + 1e-12) < QUIET_DB:
            out.append(None)
            continue
        out.append(round(float(10 * np.log10((low[a:b][loud].mean() + 1e-12) / (high[a:b][loud].mean() + 1e-12))), 1))
    return out


# --- one episode ----------------------------------------------------------------------------------

def scan(path: Path, keep: set[str]) -> dict:
    """Listen to one audio file: {version, scanned_at, models, duration, hop, window, turns, tags, line}."""
    _sherpa()  # say what is missing before spending seconds on decoding
    samples = decode_audio(path)
    return {
        "version": SCAN_VERSION, "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "models": {name: Path(model.files[0]).as_posix() for name, model in MODELS.items()},
        "voice_threshold": config.VOICE_THRESHOLD,
        "duration": round(len(samples) / SAMPLE_RATE, 2), "hop": HOP_SECONDS, "window": WINDOW_SECONDS,
        "turns": voices(samples), "tags": tags(samples, keep), "line": line_drop(samples),
    }


def load_or_scan(episode_id: str, audio_path: Path, keep: set[str], redo: bool = False) -> tuple[dict, float | None]:
    """The episode's cached scan, or a new one (then also how many times realtime it ran)."""
    path = config.CONTEXT_DIR / f"{episode_id}.json"
    if not redo and path.is_file():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("version") == SCAN_VERSION:
            return cached, None
    began = time.monotonic()
    result = scan(audio_path, keep)
    config.CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    part.replace(path)
    return result, result["duration"] / max(time.monotonic() - began, 1e-6)
