"""Stage 2 — local Whisper transcription with exact timestamps.

Two interchangeable backends:
  * faster-whisper  — CTranslate2; best on Linux/NVIDIA, fine on CPU with int8
  * mlx             — mlx-whisper; fastest option on Apple Silicon (Metal)

Output: data/transcripts/<episode_id>.json  +  rows in the `segments` table.

    python -m ragio transcribe [--limit N] [--backend mlx] [--retry-failed]
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import config, db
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

    exe = shutil.which("ffmpeg")
    if exe is None:
        raise FfmpegMissing("ffmpeg not found on PATH; install ffmpeg")
    proc = subprocess.run(
        [exe, "-nostdin", "-loglevel", "error", "-threads", "0", "-i", str(path),
         "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True,
    )
    if proc.returncode != 0:
        lines = proc.stderr.decode(errors="replace").strip().splitlines()
        reason = lines[-1].strip()[:300] if lines else f"exit status {proc.returncode}"
        raise RuntimeError(f"ffmpeg could not decode {path.name}: {reason}")
    return np.frombuffer(proc.stdout, np.int16).astype(np.float32) / 32768.0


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


BACKENDS = {"faster-whisper": _transcribe_faster_whisper, "mlx": _transcribe_mlx}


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
    for ep in todo:
        out_path = config.TRANSCRIPT_DIR / f"{ep['id']}.json"
        t0 = time.time()
        try:
            result = load_cached_transcript(out_path)
            if result is None:
                result = transcribe_file(Path(ep["audio_path"]), backend)
                result["episode_id"] = ep["id"]
                write_transcript(out_path, result)
            with db.tx() as conn:
                conn.execute("DELETE FROM segments WHERE episode_id=?", (ep["id"],))
                conn.executemany(
                    'INSERT INTO segments (episode_id, idx, start, "end", text) VALUES (?,?,?,?,?)',
                    [(ep["id"], i, s["start"], s["end"], s["text"]) for i, s in enumerate(result["segments"])],
                )
                db.set_status(conn, ep["id"], "transcribed")
            speed = (result.get("duration") or 0) / max(time.time() - t0, 1e-6)
            print(f"  ✓ {ep['title'][:60]}  ({len(result['segments'])} segs, {speed:.1f}x realtime)")
        except Exception as exc:  # noqa: BLE001
            with db.tx() as conn:
                db.set_status(conn, ep["id"], "failed", f"transcribe: {exc}")
            print(f"  ✗ {ep['title'][:60]}: {exc}")
