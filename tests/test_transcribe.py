"""Transcription decodes audio with the ffmpeg CLI and can retry failed episodes.

faster-whisper 1.2.1 decodes a path through PyAV with `av.open(..., metadata_errors=...)`, which
PyAV 19 removed, so a fresh install failed every episode. ragio now decodes with ffmpeg and hands
faster-whisper the samples. Offline: a stub `ffmpeg` and a fake `faster_whisper` module stand in
for the real ones, so no model, audio or ffmpeg install is needed.
"""
from __future__ import annotations

import json
import os
import shlex
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from ragio import config, db, transcribe
from ragio.clips import FfmpegMissing

# Records its arguments, writes STDOUT_OCTAL (printf octal escapes) to stdout, prints STDERR and
# exits with EXIT_CODE, like `ffmpeg ... -f s16le -` writing raw samples to a pipe.
STUB = """#!/bin/sh
printf '%s\\n' "$@" > {args}
printf '{stdout}'
printf '%s\\n' {stderr} >&2
exit {exit_code}
"""

# Three little-endian int16 samples: -32768, 32767, 0.
SAMPLES_OCTAL = "\\000\\200\\377\\177\\000\\000"


class TranscribeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.args_file = self.tmp / "ffmpeg-args"
        self.audio = self.tmp / "ep1.mp3"
        self.audio.write_bytes(b"not really audio")
        transcripts = self.tmp / "transcripts"
        transcripts.mkdir()
        # config is read once at import; db and transcribe read these attributes at call time.
        for name, value in (("DB_PATH", self.tmp / "ragio.sqlite"), ("TRANSCRIPT_DIR", transcripts)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def use_path(self, *dirs: Path) -> None:
        patcher = mock.patch.dict(os.environ, {"PATH": os.pathsep.join(str(d) for d in dirs)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def with_stub_ffmpeg(self, *, exit_code: int = 0, stdout: str = SAMPLES_OCTAL, stderr: str = "") -> None:
        bin_dir = self.tmp / "stub-bin"
        bin_dir.mkdir()
        stub = bin_dir / "ffmpeg"
        stub.write_text(STUB.format(args=shlex.quote(str(self.args_file)), stdout=stdout,
                                    stderr=shlex.quote(stderr), exit_code=exit_code))
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.use_path(bin_dir, *os.environ.get("PATH", os.defpath).split(os.pathsep))

    def ffmpeg_args(self) -> list[str]:
        return self.args_file.read_text().splitlines()


class DecodeAudioTests(TranscribeTestCase):
    def test_decodes_16khz_mono_int16_into_float32(self) -> None:
        self.with_stub_ffmpeg()
        samples = transcribe.decode_audio(self.audio)
        self.assertEqual(samples.dtype, np.float32)
        np.testing.assert_allclose(samples, [-1.0, 32767 / 32768, 0.0])
        args = self.ffmpeg_args()
        self.assertIn(str(self.audio), args)
        for flag, value in (("-ar", "16000"), ("-ac", "1"), ("-f", "s16le")):
            self.assertEqual(args[args.index(flag) + 1], value, flag)
        self.assertEqual(args[-1], "-", "samples go to stdout, not a file")

    def test_a_failed_decode_names_ffmpegs_last_error_line(self) -> None:
        self.with_stub_ffmpeg(exit_code=1, stdout="", stderr="Invalid data found when processing input")
        with self.assertRaisesRegex(RuntimeError, "ep1.mp3: Invalid data found when processing input"):
            transcribe.decode_audio(self.audio)

    def test_without_ffmpeg_on_path(self) -> None:
        empty = self.tmp / "empty-bin"
        empty.mkdir()
        self.use_path(empty)
        with self.assertRaises(FfmpegMissing):
            transcribe.decode_audio(self.audio)


class FasterWhisperBackendTests(TranscribeTestCase):
    def test_faster_whisper_gets_samples_not_a_path(self) -> None:
        """A path would send faster-whisper through its PyAV decoder; samples skip it."""
        self.with_stub_ffmpeg()
        seen = {}

        class FakeModel:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def transcribe(self, audio, **kwargs):
                seen["audio"] = audio
                seen["kwargs"] = kwargs
                word = types.SimpleNamespace(word=" hi", start=0.0, end=0.5)
                segment = types.SimpleNamespace(start=0.0, end=0.5, text=" hi ", words=[word])
                return iter([segment]), types.SimpleNamespace(language="en", duration=3 / 16000)

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = FakeModel
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(transcribe._transcribe_faster_whisper, "model", None):
            result = transcribe._transcribe_faster_whisper(self.audio)

        self.assertIsInstance(seen["audio"], np.ndarray)
        self.assertEqual(len(seen["audio"]), 3)
        self.assertTrue(seen["kwargs"]["word_timestamps"])
        self.assertEqual(result["segments"], [{"start": 0.0, "end": 0.5, "text": "hi",
                                               "words": [{"w": " hi", "s": 0.0, "e": 0.5}]}])


class RetryFailedTests(TranscribeTestCase):
    def setUp(self) -> None:
        super().setUp()
        with db.tx() as conn:
            conn.executemany(
                "INSERT INTO episodes (id, title, published, audio_path, status, error) VALUES (?,?,?,?,?,?)",
                [
                    ("tfail", "Transcription failed", "2006-01-01", str(self.audio), "failed",
                     "transcribe: open() got an unexpected keyword argument 'metadata_errors'"),
                    ("dfail", "Download failed", "2006-01-02", None, "failed", "download: 404"),
                    ("noaudio", "Transcribe failure, audio gone", "2006-01-03", None, "failed",
                     "transcribe: no audio"),
                    ("done", "Already indexed", "2006-01-04", str(self.audio), "indexed", None),
                ],
            )
        fake = mock.Mock(return_value={"language": "en", "duration": 1.0,
                                       "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "words": []}]})
        patcher = mock.patch.dict(transcribe.BACKENDS, {"fake": fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend = fake

    def statuses(self) -> dict[str, tuple[str, str | None]]:
        with db.tx() as conn:
            return {r["id"]: (r["status"], r["error"]) for r in conn.execute("SELECT id, status, error FROM episodes")}

    def test_a_plain_run_leaves_failed_episodes_alone(self) -> None:
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_not_called()
        self.assertEqual(self.statuses()["tfail"][0], "failed")

    def test_retry_failed_requeues_only_transcription_failures_with_audio(self) -> None:
        transcribe.transcribe_pending(backend="fake", retry_failed=True)
        self.backend.assert_called_once_with(self.audio)
        statuses = self.statuses()
        self.assertEqual(statuses["tfail"], ("transcribed", None))
        self.assertEqual(statuses["dfail"], ("failed", "download: 404"))
        self.assertEqual(statuses["noaudio"], ("failed", "transcribe: no audio"))
        self.assertEqual(statuses["done"], ("indexed", None))
        with db.tx() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM segments WHERE episode_id='tfail'").fetchone()[0], 1)

    def test_the_cli_flag_reaches_the_stage(self) -> None:
        from ragio.__main__ import main

        with mock.patch.object(transcribe, "transcribe_pending") as stage:
            main(["transcribe", "--retry-failed", "--limit", "2"])
        self.assertTrue(stage.call_args.kwargs["retry_failed"])
        self.assertEqual(stage.call_args.kwargs["limit"], 2)



class TranscriptCacheTests(TranscribeTestCase):
    """The transcript JSON is a cache: a broken file is rebuilt, and a write is never partial."""

    def setUp(self) -> None:
        super().setUp()
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO episodes (id, title, published, audio_path, status) VALUES (?,?,?,?,?)",
                ("ep1", "Episode one", "2006-01-01", str(self.audio), "downloaded"),
            )
        self.out = config.TRANSCRIPT_DIR / "ep1.json"
        fake = mock.Mock(return_value={"language": "en", "duration": 1.0,
                                       "segments": [{"start": 0.0, "end": 1.0, "text": "hi", "words": []}]})
        patcher = mock.patch.dict(transcribe.BACKENDS, {"fake": fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend = fake

    def status(self) -> tuple[str, str | None]:
        with db.tx() as conn:
            r = conn.execute("SELECT status, error FROM episodes WHERE id='ep1'").fetchone()
        return r["status"], r["error"]

    def test_a_truncated_cached_transcript_is_transcribed_again(self) -> None:
        self.out.write_text('{"language": "en", "segments": [{"start": 0.0, "text": "cut of')
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_called_once_with(self.audio)
        self.assertEqual(self.status(), ("transcribed", None))
        self.assertEqual(json.loads(self.out.read_text())["segments"][0]["text"], "hi")

    def test_a_cached_transcript_without_segments_is_transcribed_again(self) -> None:
        self.out.write_text('{"language": "en"}')
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_called_once_with(self.audio)
        self.assertEqual(self.status(), ("transcribed", None))

    def test_a_valid_cached_transcript_is_reused(self) -> None:
        self.out.write_text(json.dumps({"segments": [{"start": 0.0, "end": 2.0, "text": "cached"}]}))
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_not_called()
        self.assertEqual(self.status(), ("transcribed", None))

    def test_the_write_goes_through_a_part_file_and_os_replace(self) -> None:
        real_replace = os.replace
        calls = []

        def spy(src, dst):
            calls.append((Path(src).name, Path(dst).name))
            return real_replace(src, dst)

        with mock.patch.object(transcribe.os, "replace", side_effect=spy):
            transcribe.transcribe_pending(backend="fake")
        self.assertEqual(calls, [("ep1.json.part", "ep1.json")])
        self.assertTrue(self.out.exists())
        self.assertEqual(list(config.TRANSCRIPT_DIR.glob("*.part")), [])
        self.assertEqual(self.status(), ("transcribed", None))

    def test_a_result_that_cannot_be_serialised_leaves_no_transcript(self) -> None:
        self.backend.return_value = {"segments": [{"start": 0.0, "end": 1.0, "text": object()}]}
        transcribe.transcribe_pending(backend="fake")
        self.assertFalse(self.out.exists())
        self.assertEqual(list(config.TRANSCRIPT_DIR.iterdir()), [])
        status, error = self.status()
        self.assertEqual(status, "failed")
        self.assertTrue(error.startswith("transcribe:"))
        # The next retry transcribes from scratch instead of reading a half-written file.
        self.backend.return_value = {"segments": [{"start": 0.0, "end": 1.0, "text": "hi"}]}
        transcribe.transcribe_pending(backend="fake", retry_failed=True)
        self.assertEqual(self.status(), ("transcribed", None))

    def test_an_interrupted_write_leaves_no_transcript(self) -> None:
        with mock.patch.object(transcribe.os, "replace", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            transcribe.write_transcript(self.out, {"segments": []})
        self.assertEqual(list(config.TRANSCRIPT_DIR.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
