"""Transcription decodes audio with the ffmpeg CLI, runs on whisper.cpp too, and can retry failed episodes.

faster-whisper 1.2.1 decodes a path through PyAV with `av.open(..., metadata_errors=...)`, which
PyAV 19 removed, so a fresh install failed every episode. ragio now decodes with ffmpeg and hands
faster-whisper the samples. Offline: a stub `ffmpeg`, a stub `whisper-cli` and a fake
`faster_whisper` module stand in for the real ones, so no model, GPU, audio or ffmpeg install is needed.
"""
from __future__ import annotations

import json
import os
import shlex
import stat
import sys
import tempfile
import time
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


# Writes three seconds of 16 kHz mono silence to the file it is asked for, like `ffmpeg -i x out.wav`.
WAV_FFMPEG = """#!{python}
import sys, wave
with wave.open(sys.argv[-1], "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(16000)
    w.writeframes(bytes(2 * 16000 * 3))
"""

# Records its arguments; writes PAYLOAD to `<-of>.json` as whisper-cli -ojf does, or fails like a bad model.
WHISPER_CLI = """#!{python}
import pathlib, sys
args = sys.argv[1:]
pathlib.Path({args_file!r}).write_text("\\n".join(args))
if {fail!r}:
    print("whisper_print_system_info: n_threads = 4", file=sys.stderr)
    print("whisper_init_from_file_with_params_no_state: failed to load model", file=sys.stderr)
    print("whisper_print_timings: total time = 1.00 ms", file=sys.stderr)
    sys.exit(2)
pathlib.Path(args[args.index("-of") + 1] + ".json").write_bytes({payload!r})
"""


def token(text: str, dtw: int = -1) -> dict:
    return {"text": text, "t_dtw": dtw, "offsets": {"from": 0, "to": 0}}  # offsets: on the VAD clock, unused


def whisper_json() -> bytes:
    """A whisper-cli -ojf result: one sentence, then a word whose 'é' is split across two tokens."""
    doc = {"result": {"language": "en"}, "transcription": [
        {"offsets": {"from": 1000, "to": 4000}, "text": " Hello, world.",
         "tokens": [token("[_BEG_]"), token(" Hello", 150), token(",", 170), token(" world", 230),
                    token(".", 260), token("[_TT_150]")]},
        {"offsets": {"from": 10000, "to": 12000}, "text": " Pokémon",
         "tokens": [token("<<A>>", 1005), token("<<B>>", 1030)]},
    ]}
    return (json.dumps(doc, ensure_ascii=False).encode()
            .replace(b"<<A>>", " Pok".encode() + b"\xc3").replace(b"<<B>>", b"\xa9mon"))


class WhisperCppBackendTests(TranscribeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.cli_args = self.tmp / "cli-args"
        self.model = self.tmp / "ggml-large-v3-turbo-q8_0.bin"
        self.vad = self.tmp / "ggml-silero-v5.1.2.bin"
        for f in (self.model, self.vad):
            f.write_bytes(b"weights")
        bin_dir = self.tmp / "gpu-bin"
        bin_dir.mkdir()
        self.ffmpeg = bin_dir / "ffmpeg"
        self.cli = bin_dir / "whisper-cli"
        self.write_tool(self.ffmpeg, WAV_FFMPEG.format(python=sys.executable))
        self.write_cli()
        self.use_path(bin_dir, *os.environ.get("PATH", os.defpath).split(os.pathsep))
        for name, value in (("WHISPERCPP_BIN", str(self.cli)), ("WHISPERCPP_MODEL", self.model),
                            ("WHISPERCPP_VAD_MODEL", str(self.vad)), ("WHISPERCPP_THREADS", 4),
                            ("WHISPERCPP_SHIFT", 0.32)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def write_tool(path: Path, text: str) -> None:
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def write_cli(self, fail: bool = False) -> None:
        self.write_tool(self.cli, WHISPER_CLI.format(python=sys.executable, args_file=str(self.cli_args),
                                                     fail=fail, payload=whisper_json()))

    def args(self) -> list[str]:
        return self.cli_args.read_text().splitlines()

    def test_words_take_their_aligned_times_less_the_shift(self) -> None:
        result = transcribe._transcribe_whispercpp(self.audio)
        self.assertEqual(result["model"], "whisper.cpp/ggml-large-v3-turbo-q8_0")
        self.assertEqual(result["language"], "en")
        self.assertEqual(result["duration"], 3.0, "measured from the decoded audio")
        first, second = result["segments"]
        self.assertEqual(first, {"start": 1.0, "end": 4.0, "text": "Hello, world.", "words": [
            {"w": " Hello,", "s": 1.18, "e": 1.98},  # 1.50 s aligned, less 0.32
            {"w": " world.", "s": 1.98, "e": 4.0},   # the last word ends with its segment
        ]})
        self.assertEqual(second["text"], "Pokémon")
        self.assertEqual(second["words"], [{"w": " Pokémon", "s": 10.0, "e": 12.0}],
                         "a character split across tokens is whole again; 9.73 s is kept inside the segment")

    def test_whisper_cli_is_asked_for_word_alignment_voice_detection_and_the_prompt(self) -> None:
        transcribe._transcribe_whispercpp(self.audio)
        args = self.args()
        for flag, value in (("-m", str(self.model)), ("-dtw", "large.v3.turbo"), ("-vm", str(self.vad)),
                            ("-bs", "5"), ("-mc", "10"), ("--prompt", transcribe.WHISPERCPP_PROMPT), ("-t", "4")):
            self.assertEqual(args[args.index(flag) + 1], value, flag)
        for flag in ("-nfa", "--vad", "--carry-initial-prompt", "-ojf"):
            self.assertIn(flag, args)
        self.assertTrue(args[args.index("-f") + 1].endswith(".wav"), "it reads the audio ffmpeg decoded")

    def test_voice_detection_cuts_as_faster_whisper_does(self) -> None:
        transcribe._transcribe_whispercpp(self.audio)
        args = self.args()
        for flag, value in (("-vspd", "0"), ("-vsd", "2000"), ("-vp", "400")):
            self.assertEqual(args[args.index(flag) + 1], value, flag)

    def test_no_voice_detector_transcribes_every_second(self) -> None:
        with mock.patch.object(config, "WHISPERCPP_VAD_MODEL", ""):
            transcribe._transcribe_whispercpp(self.audio)
        args = self.args()
        self.assertNotIn("--vad", args)
        self.assertNotIn("-vsd", args, "no voice detector, no voice-detector settings")

    def test_a_failed_run_names_the_error_line(self) -> None:
        self.write_cli(fail=True)
        with self.assertRaisesRegex(RuntimeError, "ep1.mp3: whisper_init_from_file_with_params_no_state: failed"):
            transcribe._transcribe_whispercpp(self.audio)

    def test_a_segment_with_an_unaligned_word_has_no_words(self) -> None:
        raw = {"transcription": [{"offsets": {"from": 0, "to": 2000}, "text": " Two words",
                                  "tokens": [token(" Two", 20), token(" words")]}]}
        result = transcribe.parse_whispercpp(raw, 2.0, self.model, shift=0.0)
        self.assertEqual(result["segments"][0]["words"], [])
        self.assertEqual(result["segments"][0]["text"], "Two words")

    def test_word_starts_never_run_backwards(self) -> None:
        raw = {"transcription": [{"offsets": {"from": 0, "to": 3000}, "text": " a b c",
                                  "tokens": [token(" a", 100), token(" b", 80), token(" c", 200)]}]}
        words = transcribe.parse_whispercpp(raw, 3.0, self.model, shift=0.0)["segments"][0]["words"]
        self.assertEqual([(w["s"], w["e"]) for w in words], [(1.0, 1.0), (1.0, 2.0), (2.0, 3.0)])

    def test_alignment_presets_follow_the_file_name(self) -> None:
        for name, preset in (("ggml-large-v3-turbo.bin", "large.v3.turbo"), ("ggml-large-v3-q5_0.bin", "large.v3"),
                             ("ggml-medium.en.bin", "medium.en"), ("ggml-small.en-q8_0.bin", "small.en")):
            self.assertEqual(transcribe.dtw_preset(Path(name)), preset, name)
        with self.assertRaisesRegex(transcribe.WhisperCppMissing, "my-finetune.bin"):
            transcribe.dtw_preset(Path("my-finetune.bin"))

    def test_a_missing_program_fails_the_run_before_any_episode(self) -> None:
        with db.tx() as conn:
            conn.execute("INSERT INTO episodes (id, title, published, audio_path, status) VALUES (?,?,?,?,?)",
                         ("ep", "Waiting", "2006-01-01", str(self.audio), "downloaded"))
        with mock.patch.object(config, "WHISPERCPP_BIN", str(self.tmp / "nowhere" / "whisper-cli")), \
                self.assertRaisesRegex(SystemExit, "whisper-cli' not found"):
            transcribe.transcribe_pending(backend="whispercpp")
        with db.tx() as conn:
            self.assertEqual(conn.execute("SELECT status FROM episodes WHERE id='ep'").fetchone()[0], "downloaded")
            self.assertEqual(conn.execute("SELECT state FROM jobs").fetchone()[0], "failed")

    def test_the_cli_offers_the_backend(self) -> None:
        from ragio.__main__ import main

        with mock.patch.object(transcribe, "transcribe_pending") as stage:
            main(["transcribe", "--backend", "whispercpp"])
        self.assertEqual(stage.call_args.kwargs["backend"], "whispercpp")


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

    def test_an_episode_another_run_took_is_skipped(self) -> None:
        """Two runs read the same list; each episode is checked as it comes up, not only at the start."""
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='downloaded', error=NULL WHERE id IN ('tfail', 'noaudio')")
            conn.execute("UPDATE episodes SET audio_path=? WHERE id='noaudio'", (str(self.audio),))

        def other_run_takes_the_next(path: Path) -> dict:
            with db.tx() as conn:
                conn.execute("UPDATE episodes SET status='transcribed' WHERE id='noaudio'")
            return {"language": "en", "duration": 1.0, "segments": []}

        self.backend.side_effect = other_run_takes_the_next
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_called_once()
        self.assertEqual(self.statuses()["noaudio"][0], "transcribed")

    def test_the_episode_another_live_run_is_on_is_left_to_it(self) -> None:
        """The other run is in a container sharing the database: alive while its heartbeat is recent."""
        with db.tx() as conn:
            conn.execute("UPDATE episodes SET status='downloaded', error=NULL WHERE id='tfail'")
            now = time.time()
            conn.execute("INSERT INTO jobs (stage, origin, state, host, pid, started, beat, item_id) "
                         "VALUES ('transcribe', 'page', 'running', 'a-container pid:[4026532]', 40, ?, ?, 'tfail')",
                         (now - 60, now))
        transcribe.transcribe_pending(backend="fake")
        self.backend.assert_not_called()
        self.assertEqual(self.statuses()["tfail"][0], "downloaded", "still the other run's")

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
