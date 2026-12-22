"""Stage 2 — local Whisper transcription with exact timestamps.

Three interchangeable backends:
  * faster-whisper  — CTranslate2; best on Linux/NVIDIA, fine on CPU with int8
  * mlx             — mlx-whisper; fastest option on Apple Silicon (Metal)
  * whispercpp      — whisper.cpp's whisper-cli on a GPU through Vulkan, CUDA or Metal. On an AMD
                      RX 9070 XT (Vulkan), large-v3-turbo ran at 36x real time, against 4.4x for
                      faster-whisper large-v3 on four CPU threads (docs/adr/0005)

Output: data/transcripts/<episode_id>.json  +  rows in the `segments` table.

    python -m ragio transcribe [--limit N] [--backend whispercpp] [--retry-failed]
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from . import config, db, jobs
from .clips import FfmpegMissing

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16_000  # Whisper's input rate


def decode_audio(path: Path) -> np.ndarray:
    """Decode an audio file to 16 kHz mono float32 samples with the ffmpeg CLI.

    faster-whisper decodes a path through PyAV, and faster-whisper 1.2.1 calls
    `av.open(..., metadata_errors=...)`, which PyAV 19 removed: on a fresh install every episode
    failed. ffmpeg is already required for clips, and this is the decode openai-whisper uses.
    """
    import numpy as np  # installed with faster-whisper

    return np.frombuffer(_ffmpeg(path, "-f", "s16le", "-"), np.int16).astype(np.float32) / 32768.0


def _ffmpeg(path: Path, *output: str) -> bytes:
    """Decode `path` to 16 kHz mono 16-bit samples, written as `output` says; ffmpeg's stdout."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise FfmpegMissing("ffmpeg not found on PATH; install ffmpeg")
    proc = subprocess.run(
        [exe, "-nostdin", "-loglevel", "error", "-threads", "0", "-i", str(path),
         "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), *output],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode {path.name}: {_reason(proc.stderr, proc.returncode)}")
    return proc.stdout


def _reason(stderr: bytes, returncode: int) -> str:
    """The line of a program's error output that says what went wrong: the last naming an error."""
    lines = [line.strip() for line in stderr.decode(errors="replace").splitlines() if line.strip()]
    named = [line for line in lines if re.search(r"error|fail", line, re.IGNORECASE)]
    return (named or lines or [f"exit status {returncode}"])[-1][:300]


def _transcribe_faster_whisper(path: Path) -> dict:
    from faster_whisper import WhisperModel  # lazy import: heavy

    model = _transcribe_faster_whisper.model  # type: ignore[attr-defined]
    if model is None:
        model = WhisperModel(config.WHISPER_MODEL, device="auto", compute_type=config.WHISPER_COMPUTE)
        _transcribe_faster_whisper.model = model  # type: ignore[attr-defined]
    seg_iter, info = model.transcribe(
        decode_audio(path),  # samples, not a path: keeps faster-whisper's PyAV decoder out of it
        beam_size=5,
        vad_filter=True,               # skips music beds / silence → fewer hallucinations
        word_timestamps=True,
        condition_on_previous_text=False,  # prevents runaway repetition loops on long audio
    )
    segments = []
    for s in seg_iter:
        segments.append({
            "start": round(s.start, 2),
            "end": round(s.end, 2),
            "text": s.text.strip(),
            "words": [{"w": w.word, "s": round(w.start, 2), "e": round(w.end, 2)} for w in (s.words or [])],
        })
    return {"language": info.language, "duration": info.duration, "segments": segments,
            "model": f"faster-whisper/{config.WHISPER_MODEL}/{config.WHISPER_COMPUTE}"}


_transcribe_faster_whisper.model = None  # type: ignore[attr-defined]


def _transcribe_mlx(path: Path) -> dict:
    import mlx_whisper  # lazy import

    out = mlx_whisper.transcribe(
        str(path),
        path_or_hf_repo=config.WHISPER_MLX_REPO,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    segments = [{
        "start": round(s["start"], 2),
        "end": round(s["end"], 2),
        "text": s["text"].strip(),
        "words": [{"w": w["word"], "s": round(w["start"], 2), "e": round(w["end"], 2)} for w in s.get("words", [])],
    } for s in out["segments"]]
    duration = segments[-1]["end"] if segments else 0.0
    return {"language": out.get("language"), "duration": duration, "segments": segments,
            "model": f"mlx/{config.WHISPER_MLX_REPO}"}


# A punctuated opening line in every 30-second window keeps whisper.cpp writing punctuation and
# capitals: without it, a tenth of the words came out bare. A context of the prompt's 9 tokens plus one
# carries the prompt and no text from the window before, as faster-whisper's
# condition_on_previous_text=False (a longer prompt is cut to its last 9 tokens, with a warning).
WHISPERCPP_PROMPT = "Hello, and welcome to Radiolab."
WHISPERCPP_CONTEXT = 10

# Voice detection as faster-whisper's own defaults (its VadOptions): no shortest speech, a cut only at
# 2 s of silence, 400 ms of padding. whisper.cpp's defaults (250 ms, 100 ms, 30 ms) cut far tighter, and
# on a full episode dropped four sentences from an accented speaker (ADR 0005).
WHISPERCPP_VAD_ARGS = ("-vspd", "0", "-vsd", "2000", "-vp", "400")

# whisper.cpp's alignment-head presets, for word times (`-dtw`), named as its ggml files are
DTW_PRESETS = ("tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en",
               "large.v1", "large.v2", "large.v3", "large.v3.turbo")


class WhisperCppMissing(RuntimeError):
    """whisper.cpp's program, or a file it needs, is not where the settings say."""


def dtw_preset(model: Path) -> str:
    """The alignment preset for a ggml model file: ggml-large-v3-turbo-q8_0.bin -> large.v3.turbo."""
    name = re.sub(r"-q\d+(_\w+)?$", "", model.stem.removeprefix("ggml-")).replace("-", ".")
    if name not in DTW_PRESETS:
        raise WhisperCppMissing(f"cannot time words with whisper.cpp model {model.name}: name it as whisper.cpp "
                                f"does, ggml-<{'|'.join(p.replace('.', '-') for p in DTW_PRESETS)}>[-q…].bin")
    return name


def whispercpp_paths() -> tuple[str, Path, Path | None]:
    """whisper-cli, the model and the voice detector the settings name, each checked to be there."""
    exe = shutil.which(config.WHISPERCPP_BIN)
    if exe is None:
        raise WhisperCppMissing(f"whisper.cpp's program {config.WHISPERCPP_BIN!r} not found: build whisper-cli "
                                "(README, Transcribing on a GPU) and set RAGIO_WHISPERCPP_BIN")
    model = Path(config.WHISPERCPP_MODEL)
    if not model.is_file():
        raise WhisperCppMissing(f"whisper.cpp model {model} not found: set RAGIO_WHISPERCPP_MODEL")
    dtw_preset(model)
    vad = Path(config.WHISPERCPP_VAD_MODEL) if config.WHISPERCPP_VAD_MODEL else None
    if vad is not None and not vad.is_file():
        raise WhisperCppMissing(f"whisper.cpp voice detector {vad} not found: set RAGIO_WHISPERCPP_VAD_MODEL, "
                                "or leave it empty to transcribe every second")
    return exe, model, vad


def _transcribe_whispercpp(path: Path) -> dict:
    exe, model, vad = whispercpp_paths()
    with tempfile.TemporaryDirectory(prefix="ragio-whispercpp-") as tmp:
        wav, out = Path(tmp) / "audio.wav", Path(tmp) / "out"
        _ffmpeg(path, str(wav))  # one decoder for every backend
        with wave.open(str(wav)) as w:
            duration = w.getnframes() / w.getframerate()
        cmd = [exe, "-m", str(model), "-f", str(wav), "-l", "auto", "-t", str(config.WHISPERCPP_THREADS),
               "-bs", "5",
               "-nfa", "-dtw", dtw_preset(model),  # word times: whisper.cpp drops them when flash attention is on
               "--prompt", WHISPERCPP_PROMPT, "--carry-initial-prompt", "-mc", str(WHISPERCPP_CONTEXT),
               "-ojf", "-of", str(out)]
        if vad is not None:
            cmd += ["--vad", "-vm", str(vad), *WHISPERCPP_VAD_ARGS]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        result = out.with_suffix(".json")
        if proc.returncode != 0 or not result.is_file():
            raise RuntimeError(f"whisper.cpp could not transcribe {path.name}: {_reason(proc.stderr, proc.returncode)}")
        # token texts are raw bytes, and a token can end inside a character: keep the bytes, join them per word
        raw = json.loads(result.read_text(encoding="utf-8", errors="surrogateescape"))
    return parse_whispercpp(raw, duration, model)


def _utf8(pieces: list[str]) -> str:
    return "".join(pieces).encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def parse_whispercpp(raw: dict, duration: float, model: Path, shift: float | None = None) -> dict:
    """ragio's transcript from whisper-cli's full JSON (`-ojf`).

    Segment times are in milliseconds and, with voice detection, already on the audio's clock; so are
    the aligned token times (`t_dtw`, centiseconds). The tokens' own `offsets` are not: they stay on the
    clock with the silences cut out, minutes late by the end of an episode, so they are never used. A word
    starts at its first token's aligned time less `shift`, kept inside its segment and never before the
    word it follows, and ends where the next word starts. A segment with any unaligned word has no words.
    """
    shift = config.WHISPERCPP_SHIFT if shift is None else shift
    segments = []
    for seg in raw.get("transcription", []):
        start, end = seg["offsets"]["from"] / 1000, seg["offsets"]["to"] / 1000
        text = _utf8([seg.get("text", "")]).strip()
        if not text:
            continue
        found: list[tuple[list[str], float]] = []  # (token texts, start) per word
        aligned = True
        for tok in seg.get("tokens", []):
            piece = tok.get("text", "")
            if piece.startswith("[_"):  # [_BEG_], [_TT_150]: timestamp and control tokens
                continue
            if piece.startswith(" ") or not found:
                at = tok.get("t_dtw", -1)
                aligned = aligned and at >= 0
                floor = found[-1][1] if found else start
                found.append(([piece], min(max(at / 100 - shift, floor), end)))
            else:
                found[-1][0].append(piece)
        words = []
        if aligned:
            for i, (pieces, s) in enumerate(found):
                word = _utf8(pieces)
                if word.strip():
                    e = found[i + 1][1] if i + 1 < len(found) else end
                    words.append({"w": word, "s": round(s, 2), "e": round(e, 2)})
        segments.append({"start": round(start, 2), "end": round(end, 2), "text": text, "words": words})
    return {"language": raw.get("result", {}).get("language"), "duration": duration, "segments": segments,
            "model": f"whisper.cpp/{model.stem}"}


BACKENDS = {"faster-whisper": _transcribe_faster_whisper, "mlx": _transcribe_mlx, "whispercpp": _transcribe_whispercpp}


def transcribe_file(path: Path, backend: str = config.WHISPER_BACKEND) -> dict:
    return BACKENDS[backend](path)


def requeue_failed(conn: sqlite3.Connection) -> int:
    """Put every episode whose transcription failed back to `downloaded`, so the next run retries it.

    Only failures recorded by this stage (`error` starts with `transcribe:`) of episodes with an
    audio path; a failed download stays failed.
    """
    return conn.execute(
        "UPDATE episodes SET status='downloaded', error=NULL, updated_at=CURRENT_TIMESTAMP "
        "WHERE status='failed' AND error LIKE 'transcribe:%' AND audio_path IS NOT NULL"
    ).rowcount


def load_cached_transcript(path: Path) -> dict | None:
    """The cached transcript at `path`, or None when there is none to trust.

    A file that does not parse or has no segment list (a truncated write from an older version, a
    disk-full) is deleted, so the episode is transcribed again instead of failing on every retry.
    """
    if not path.exists():
        return None
    try:
        result = json.loads(path.read_text())
        if not isinstance(result, dict) or not isinstance(result.get("segments"), list):
            raise ValueError("no segment list")
        if not all(isinstance(s, dict) and {"start", "end", "text"} <= s.keys() for s in result["segments"]):
            raise ValueError("a segment lacks start, end or text")
    except (ValueError, UnicodeDecodeError) as exc:
        print(f"  ! {path.name}: unusable cached transcript ({exc}); transcribing again")
        path.unlink(missing_ok=True)
        return None
    return result


def write_transcript(path: Path, result: dict) -> None:
    """Write `result` as JSON atomically: to `<id>.json.part`, then `os.replace` over `<id>.json`.

    An interrupted or failed write leaves no `<id>.json` behind, so the cache never holds a
    partial transcript.
    """
    tmp = path.with_name(path.name + ".part")
    try:
        tmp.write_text(json.dumps(result, ensure_ascii=False))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def transcribe_pending(limit: int | None = None, backend: str = config.WHISPER_BACKEND,
                       retry_failed: bool = False) -> None:
    with db.tx() as conn:
        if retry_failed:
            print(f"transcribe: {requeue_failed(conn)} failed episodes back in the queue")
        todo = db.episodes_with_status(conn, "downloaded")
    if limit:
        todo = todo[:limit]
    print(f"transcribe[{backend}]: {len(todo)} episodes")
    model ={"faster-whisper": config.WHISPER_MODEL, "mlx": config.WHISPER_MLX_REPO,
             "whispercpp": Path(config.WHISPERCPP_MODEL).name}.get(backend)
    options = {"limit": limit, "backend": backend, "retry_failed": retry_failed, "model": model}
    with jobs.track("transcribe", len(todo), options) as job:
        if backend == "whispercpp" and todo:
            try:  # a missing program fails the run, not every episode in it
                whispercpp_paths()
            except WhisperCppMissing as exc:
                raise SystemExit(f"transcribe: {exc}") from exc
        for ep in todo:
            if _still_waiting(ep["id"], job):
                _transcribe_one(ep, backend, job)
            else:  # another run took it since this one read the list
                print(f"  · {ep['title'][:60]}: taken by another run")
                job.advance()


def _still_waiting(episode_id: str, job: jobs.Job) -> bool:
    """Whether an episode still waits for this run: not transcribed since the list was read, and not
    the one another live run is on. Two runs can share the queue that way, each taking the next episode
    the other has not; a run started before runs were recorded is not seen."""
    with db.tx() as conn:
        row = conn.execute("SELECT status FROM episodes WHERE id=?", (episode_id,)).fetchone()
        taken = any(other["stage"] == "transcribe" and other["item_id"] == episode_id and other["id"] != job.id
                    for other in jobs.active(conn, time.time()))
    return row is not None and row["status"] == "downloaded" and not taken


def _transcribe_one(ep: sqlite3.Row, backend: str, job: jobs.Job) -> None:
    out_path = config.TRANSCRIPT_DIR / f"{ep['id']}.json"
    t0 = time.time()
    job.item(ep["id"], ep["title"])
    try:
        result = load_cached_transcript(out_path)
        fresh = result is None
        if result is None:
            result = transcribe_file(Path(ep["audio_path"]), backend)
            result["episode_id"] = ep["id"]
            write_transcript(out_path, result)  # a stopped run never leaves half a transcript to be read back
        with db.tx() as conn:
            conn.execute("DELETE FROM segments WHERE episode_id=?", (ep["id"],))
            conn.executemany(
                'INSERT INTO segments (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                [(ep["id"], i, s["start"], s["end"], s["text"]) for i, s in enumerate(result["segments"])],
            )
            db.set_status(conn, ep["id"], "transcribed")
        speed = (result.get("duration") or 0) / max(time.time() - t0, 1e-6)
        print(f"  ✓ {ep['title'][:60]}  ({len(result['segments'])} segs, {speed:.1f}x realtime)")
        job.advance(audio=(result.get("duration") or 0.0) if fresh else 0.0)  # a cached transcript says nothing of speed
    except Exception as exc:  # noqa: BLE001
        with db.tx() as conn:
            db.set_status(conn, ep["id"], "failed", f"transcribe: {exc}")
        print(f"  ✗ {ep['title'][:60]}: {exc}")
        job.advance(ok=False, message=f"{ep['title'][:60]}: {exc}")
