"""Speakers and sound (ragio/context.py, ragio/audioscan.py): from measurements to what is read.

Offline: the scan is written by hand, no model is loaded and nothing is fetched. The corpus is the
invented one in tests/corpus.py. What the models themselves hear is checked by ear, not here.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

import app as ragio_app
from ragio import audioscan, config, context, db, index, rag, transcript
from ragio.__main__ import main
from tests import corpus


def timed(start: float, text: str, pace: float = 0.4, idx: int = 0) -> dict:
    """A segment whose words follow each other every `pace` seconds."""
    words, at = [], 0
    for i, word in enumerate(text.split()):
        words.append([round(start + i * pace, 2), round(start + (i + 1) * pace, 2), at, at + len(word)])
        at += len(word) + 1
    return {"idx": idx, "start": start, "end": words[-1][1], "text": text, "words": words}


def said(segments: list[dict], pieces: list[dict]) -> list[tuple]:
    return [(p["speaker"], segments[p["segment"]]["text"][p["from"]:p["to"]].strip()) for p in pieces]


def scan(turns=(), tags=(), line=()) -> dict:
    return {"version": 1, "scanned_at": "2026-12-20T00:00:00+00:00", "duration": 40.0, "hop": 1.0, "window": 2.0,
            "turns": [list(t) for t in turns], "tags": list(tags), "line": list(line)}


class UtteranceTests(unittest.TestCase):
    def test_a_segment_two_people_share_is_cut_between_them(self) -> None:
        segs = [timed(0, "Is that right? Yes, it is.")]
        pieces = context.utterances(segs, [[0, 1.2, 0], [1.2, 2.4, 1]])
        self.assertEqual(said(segs, pieces), [(0, "Is that right?"), (1, "Yes, it is.")])

    def test_a_change_heard_a_word_late_moves_to_the_sentence_end(self) -> None:
        segs = [timed(0, "Is that right? Well, maybe a bit.")]
        pieces = context.utterances(segs, [[0, 1.6, 0], [1.6, 2.8, 1]])  # diarized after "Well,"
        self.assertEqual(said(segs, pieces), [(0, "Is that right?"), (1, "Well, maybe a bit.")])

    def test_a_word_stranded_before_a_pause_goes_with_its_sentence(self) -> None:
        segs = [timed(0, "We are signing off. Keep"), timed(5, "it down, could you?", idx=1)]
        pieces = context.utterances(segs, [[0, 2.0, 0], [5, 6.6, 1]])
        self.assertEqual(said(segs, pieces), [(0, "We are signing off."), (1, "Keep"), (1, "it down, could you?")])

    def test_a_change_at_a_pause_is_not_moved_to_a_sentence_end_further_off(self) -> None:
        segs = [timed(0, "He left. And then we"), timed(3, "wait for it", idx=1)]
        pieces = context.utterances(segs, [[0, 2.0, 0], [3, 4.2, 1]])
        self.assertEqual(said(segs, pieces), [(0, "He left. And then we"), (1, "wait for it")])

    def test_a_change_with_no_sentence_end_nearby_stays_where_it_was_heard(self) -> None:
        segs = [timed(0, "one two three four five six seven eight nine ten eleven twelve")]
        pieces = context.utterances(segs, [[0, 2.4, 0], [2.4, 4.8, 1]])
        self.assertEqual([p[0] for p in said(segs, pieces)], [0, 1])
        self.assertEqual(said(segs, pieces)[0][1], "one two three four five six")

    def test_a_stray_word_in_the_middle_of_a_sentence_goes_back(self) -> None:
        segs = [timed(0, "we went down to the river that day and swam across it slowly")]
        pieces = context.utterances(segs, [[0, 2.0, 0], [2.0, 2.4, 3], [2.4, 5.2, 0]])
        self.assertEqual([p[0] for p in said(segs, pieces)], [0])

    def test_the_pieces_are_the_whole_transcript_in_order(self) -> None:
        segs = [timed(i * 6, "Now what? I do not know. Do you? No.", idx=i) for i in range(5)]
        turns = [[t, t + 1.7, int(t) % 3] for t in np.arange(0, 30, 1.7)]
        pieces = context.utterances(segs, turns)
        for i, seg in enumerate(segs):
            mine = [p for p in pieces if p["segment"] == i]
            self.assertEqual("".join(seg["text"][p["from"]:p["to"]] for p in mine), seg["text"])
            self.assertEqual((mine[0]["start"], mine[-1]["end"]), (seg["start"], seg["end"]))

    def test_words_without_times_and_speech_nobody_claims(self) -> None:
        segs = [{"idx": 0, "start": 0, "end": 4, "text": "No word times here."}, {"idx": 1, "start": 20, "end": 24, "text": "Nor a voice."}]
        self.assertEqual(said(segs, context.utterances(segs, [[0, 5, 7]])), [(7, "No word times here."), (None, "Nor a voice.")])
        self.assertEqual(context.utterances([], []), [])


class NameTests(unittest.TestCase):
    KNOWN = ["Ada Marsh", "Robin Quill"]

    def names(self, *lines: tuple[int, str]) -> dict:
        segs, turns, at = [], [], 0.0
        for i, (voice, text) in enumerate(lines):
            segs.append(timed(at, text, idx=i))
            turns.append([at, segs[-1]["end"], voice])
            at = segs[-1]["end"] + 1
        found = context.introductions(segs, context.utterances(segs, turns), self.KNOWN)
        return {voice: claim["name"] for voice, claim in found.items()}

    def test_a_voice_is_named_by_its_own_introduction(self) -> None:
        self.assertEqual(self.names((0, "Hello there. I'm Ada Marsh."), (1, "My name is Colm Hale and I fell in."), (2, "Hi, this is Jo from Tampa.")),
                         {0: "Ada Marsh", 1: "Colm Hale", 2: "Jo"})

    def test_a_misheard_known_name_gets_its_spelling_and_others_are_left_alone(self) -> None:
        for heard in ("Ada March", "Adda Marsh", "Robin Quil"):
            self.assertIn(context.canonical_name(heard, self.KNOWN), self.KNOWN, heard)
        self.assertEqual(context.canonical_name("Colm Hale", self.KNOWN), "Colm Hale")
        self.assertEqual(context.canonical_name("Colm Hale", []), "Colm Hale")

    def test_the_hosts_as_whisper_has_written_them(self) -> None:
        hosts = ["Jad Abumrad|Chad Abumrad", "Robert Krulwich", "Molly Webster"]
        for heard, name in (("Chad Epumrod", "Jad Abumrad"), ("Chad Abumrad", "Jad Abumrad"), ("Jad Aboumrad", "Jad Abumrad"),
                            ("Robert Kovach", "Robert Krulwich"), ("Robert Krowich", "Robert Krulwich")):
            with self.subTest(heard=heard):
                self.assertEqual(context.canonical_name(heard, hosts), name)
        for guest in ("Robert Sapolsky", "Holly Foster", "Chad Rosen", "Colby Hall", "Tim Sestak"):
            with self.subTest(guest=guest):
                self.assertEqual(context.canonical_name(guest, hosts), guest, "a guest is not given a host's name")

    def test_two_introductions_in_one_breath_name_only_the_first(self) -> None:
        self.assertEqual(self.names((0, "I'm Ada Marsh. And I'm Robin Quill.")), {0: "Ada Marsh"})

    def test_a_voice_with_two_names_equally_often_has_none(self) -> None:
        self.assertEqual(self.names((0, "I'm Ada Marsh."), (1, "Oh."), (0, "I'm Robin Quill.")), {})
        self.assertEqual(self.names((0, "I'm Ada Marsh."), (1, "Oh."), (0, "I'm Robin Quill."), (1, "Oh."), (0, "I'm Ada Marsh.")), {0: "Ada Marsh"})

    def test_what_is_not_a_name(self) -> None:
        self.assertEqual(self.names((0, "This is Radiolab."), (1, "I'm not Going To Say."), (2, "I am New York Public Radio."), (3, "I'm Fine.")), {})

    def test_two_voices_that_give_one_name_are_joined_when_read_and_numbered_by_the_scan(self) -> None:
        segs = [timed(0, "I'm Ada Marsh.", idx=0), timed(3, "Who asked?", idx=1), timed(6, "I'm Ada March.", idx=2)]
        made = context.derive(segs, scan([[0, 2, 4], [2.2, 2.4, 7], [3, 4, 9], [6, 8, 5]]), self.KNOWN)
        self.assertEqual([(s["idx"], s["name"]) for s in made["speakers"]], [(0, "Ada Marsh"), (2, None), (3, "Ada Marsh")],
                         "a cough at 2.2 s is voice 2, though it has no words")
        joined = context._join_namesakes(made["speakers"], made["utterances"])
        self.assertEqual([(s["idx"], s["name"]) for s in joined], [(0, "Ada Marsh"), (2, None)])
        self.assertEqual([u["speaker"] for u in made["utterances"]], [0, 2, 0])
        self.assertEqual((joined[0]["evidence"], joined[0]["evidence_start"]), ("I'm Ada Marsh", 0))

    def test_a_suggested_name_must_be_said_nearby_and_brings_the_sentence_that_says_it(self) -> None:
        turns = [{"text": "Good evening. Here is the chemist, Dr. Ines Roth. She won.", "marks": [(0, 10.0), (14, 12.5)]},
                 {"text": "I'm with Robin Quil today.", "marks": [(0, 20.0)]}]
        with mock.patch.object(config, "KNOWN_VOICES", self.KNOWN):
            self.assertEqual(context._mention("Ines Roth", turns), ("Ines Roth", "Here is the chemist, Dr. Ines Roth.", 12.5))
            self.assertEqual(context._mention("Robin Quill", turns), ("Robin Quill", "I'm with Robin Quil today.", 20.0))
            for name in ("Maria Roth", "Ines", ""):
                self.assertIsNone(context._mention(name, turns), name)

    def test_the_model_is_not_believed_when_it_gives_one_name_to_two_voices(self) -> None:
        def answer(*voices: tuple[str, str]) -> str:
            body = {"message": {"content": json.dumps({"voices": [{"label": a, "name": b} for a, b in voices]})}}
            with mock.patch("httpx.post", return_value=mock.Mock(json=lambda: body)):
                return context._ask_for_name("Voice 3", "…")
        self.assertEqual(answer(("Voice 1", "Ada Marsh"), ("Voice 3", "Ines Roth")), "Ines Roth")
        self.assertEqual(answer(("Voice 1", "Ines Roth"), ("Voice 3", "Ines Roth")), "")
        self.assertEqual(answer(("Voice 1", "Ada Marsh")), "")


class SpanTests(unittest.TestCase):
    def layers(self, made: list[dict], layer: str) -> list[tuple]:
        return [(s["label"], s["detail"], s["start"], s["end"]) for s in made if s["layer"] == layer]

    def test_music_survives_a_dip_and_says_what_it_is_made_of(self) -> None:
        loud, dip = {"Music": 0.6, "Piano": 0.4}, {"Music": 0.05}
        made = context.sound_spans(scan(tags=[{}] * 5 + [loud] * 5 + [dip] * 2 + [loud] * 5 + [{}] * 8 + [{"Music": 0.3}] * 9))
        self.assertEqual(self.layers(made, "music"), [("Music", "piano", 5.5, 17.5)], "one bed; the faint one never starts")

    def test_a_blip_of_music_is_not_a_bed(self) -> None:
        self.assertEqual(context.sound_spans(scan(tags=[{}, {"Music": 0.9}, {}, {}, {}, {}])), [])

    def test_labels_for_one_thing_make_one_sound(self) -> None:
        made = context.sound_spans(scan(tags=[{}, {"Laughter": 0.5}, {"Giggle": 0.4}, {}, {}, {}, {"Bark": 0.2}]))
        self.assertEqual([s[0] for s in self.layers(made, "sound")], ["Laughter"])

    def test_labels_the_tagger_gets_wrong_are_not_kept(self) -> None:
        self.assertFalse({"Speech synthesizer", "Writing", "Mantra", "Narration, monologue"} & context.KEEP_TAGS)

    def test_a_phone_line_is_a_steep_drop_that_lasts(self) -> None:
        made = context.sound_spans(scan(line=[5, 6, None, 41, 38, 25, 40, 4, 5, None, 5, 5]))
        self.assertEqual(self.layers(made, "line"), [(context.LINE_LABEL, None, 3.5, 7.5)])

    def test_a_sponsor_message_runs_to_the_silence_after_it(self) -> None:
        def seg(start, end, text):
            return {"start": start, "end": end, "text": text}
        segs = [seg(0, 4, "Radiolab is supported by Acme."), seg(4.1, 9, "Acme makes anvils."), seg(9.2, 14, "Visit acme dot example."),
                seg(16, 20, "This episode is sponsored by Bolt."), seg(20, 25, "Bolts for all."), seg(25.2, 28, "This is Radiolab."), seg(28, 30, "Now, a story."),
                seg(90, 93, "This show was produced by Ada Marsh."), seg(93, 97, "With help from Robin Quill.")]
        self.assertEqual([(s["label"], s["start"], s["end"]) for s in context.section_spans(segs)],
                         [("Sponsor message", 0, 14), ("Sponsor message", 16, 25), ("Credits", 90, 97)])

    def test_cues_are_the_wordless_stretches_with_something_to_hear(self) -> None:
        pieces = [{"start": 10, "end": 20}, {"start": 21, "end": 30}, {"start": 40, "end": 50}]
        spans = [{"layer": "music", "start": 2, "end": 12, "label": "Music", "detail": "piano"},
                 {"layer": "sound", "start": 49, "end": 58, "label": "Applause", "detail": None}]
        self.assertEqual(context.cues(pieces, spans), [{"start": 2, "end": 10, "label": "Music (piano)"}, {"start": 50, "end": 58, "label": "Applause"}],
                         "nothing is heard from 30 to 40, so nothing is said about it")


class LineDropTests(unittest.TestCase):
    def test_a_voice_cut_off_above_the_telephone_band_stands_out(self) -> None:
        rng = np.random.default_rng(1)
        wide = rng.normal(0, 0.1, 16_000 * 6).astype(np.float32)
        spectrum = np.fft.rfft(wide)
        spectrum[np.fft.rfftfreq(len(wide), 1 / 16_000) > 3400] = 0
        narrow = np.fft.irfft(spectrum, len(wide)).astype(np.float32)
        self.assertLess(max(audioscan.line_drop(wide)), 5)
        self.assertGreater(min(audioscan.line_drop(narrow)), context.LINE_ON)
        self.assertEqual(set(audioscan.line_drop(np.zeros(16_000 * 4, np.float32))), {None}, "silence says nothing")
        self.assertEqual(audioscan.line_drop(np.zeros(10, np.float32)), [])


class ModelFetchTests(unittest.TestCase):
    def fetch(self, body: bytes, sha256: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        response = mock.MagicMock()
        response.__enter__.return_value.iter_bytes.return_value = [body]
        model = audioscan.Model("https://example.org/m.onnx", sha256, ("m.onnx",))
        with mock.patch.object(config, "MODEL_DIR", Path(tmp.name)), mock.patch("httpx.stream", return_value=response), \
                mock.patch.dict(audioscan.MODELS, {"m": model}), contextlib.redirect_stdout(io.StringIO()):
            try:
                return audioscan.model_files("m")[0].read_bytes()
            finally:
                self.left = sorted(p.name for p in Path(tmp.name).iterdir())

    def test_a_model_is_installed_only_if_it_is_the_pinned_one(self) -> None:
        self.assertEqual(self.fetch(b"weights", hashlib.sha256(b"weights").hexdigest()), b"weights")
        with self.assertRaisesRegex(audioscan.ScanUnavailable, "SHA-256"):
            self.fetch(b"something else", hashlib.sha256(b"weights").hexdigest())
        self.assertEqual(self.left, [], "and nothing is left behind")


class StoredContextTestCase(unittest.TestCase):
    """The invented episode "Placebo", listened to: two voices, music, a laugh, and a phone line."""

    SCAN = scan(
        turns=[[0, 12, 0], [12, 24, 1], [30, 38, 0]],
        tags=[{"Music": 0.7, "Cello": 0.5}] * 8 + [{}] * 10 + [{"Laughter": 0.6}] + [{}] * 5 + [{"Music": 0.7}] * 6 + [{}] * 8,
        line=[4.0] * 12 + [40.0] * 12 + [4.0] * 14)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name, value in (("DB_PATH", self.tmp / "ragio.sqlite"), ("TRANSCRIPT_DIR", self.tmp), ("CONTEXT_DIR", self.tmp / "context")):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        audio = self.tmp / "a.mp3"
        audio.write_bytes(b"x")
        corpus.seed([ep | {"audio_path": str(audio)} for ep in corpus.EPISODES])
        self.listened = mock.patch.object(audioscan, "scan", return_value=self.SCAN).start()
        self.addCleanup(mock.patch.stopall)
        self.client = TestClient(ragio_app.app)

    def run_stage(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["context", *args])
        return out.getvalue()

    def cli(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(list(args))
        return out.getvalue()


class StageTests(StoredContextTestCase):
    def test_it_listens_once_and_changes_no_pipeline_status(self) -> None:
        self.assertIn("2 voices", self.run_stage("--episode", "ep-placebo"))
        self.assertIn("cached scan", self.run_stage("--episode", "ep-placebo"))
        self.assertEqual(self.listened.call_count, 1)
        self.run_stage("--episode", "ep-placebo", "--redo")
        self.assertEqual(self.listened.call_count, 2)
        with db.tx() as conn:
            self.assertEqual({ep["status"] for ep in conn.execute("SELECT status FROM episodes")}, {"indexed"})

    def test_without_an_episode_it_does_what_is_left(self) -> None:
        self.assertIn("context: 4 episodes", self.run_stage())
        self.assertIn("context: 0 episodes", self.run_stage())

    def test_one_bad_file_does_not_stop_the_rest(self) -> None:
        self.listened.side_effect = [RuntimeError("ffmpeg could not decode"), self.SCAN, self.SCAN, self.SCAN]
        out = self.run_stage()
        self.assertEqual((out.count("✗"), out.count("✓")), (1, 3), out)
        self.assertIn("context: 1 episodes", self.run_stage(), "and it is tried again next time")

    def test_an_unknown_episode_and_a_missing_package_say_so(self) -> None:
        with self.assertRaisesRegex(SystemExit, "no transcribed episode"):
            self.run_stage("--episode", "nope")
        self.listened.side_effect = audioscan.ScanUnavailable("sherpa-onnx is not installed")
        with self.assertRaisesRegex(SystemExit, "sherpa-onnx is not installed"):
            self.run_stage()

    def test_an_indexed_episode_is_embedded_again_once(self) -> None:
        with db.tx() as conn:
            self.assertEqual(len(db.episodes_to_index(conn)), 0)
        self.run_stage("--episode", "ep-placebo")
        with db.tx() as conn:
            self.assertEqual([ep["id"] for ep in db.episodes_to_index(conn)], ["ep-placebo"])
        with mock.patch.object(index, "qdrant"), mock.patch.object(index, "vector_store"), mock.patch.object(index, "StorageContext"), \
                mock.patch.object(index, "VectorStoreIndex") as embedded, mock.patch.object(index, "configure_llamaindex"):
            self.cli("index")
            self.cli("index")
        self.assertEqual(embedded.call_count, 1)

    def test_a_name_the_reader_gives_is_kept_and_can_be_taken_back(self) -> None:
        self.run_stage("--episode", "ep-placebo")
        self.assertIn("named by you", self.cli("speakers", "ep-placebo", "--name", "2=Ines Roth"))
        self.run_stage("--episode", "ep-placebo")
        self.assertIn("Ines Roth", self.cli("speakers", "ep-placebo"), "deriving again keeps it")
        self.assertNotIn("Ines Roth", self.cli("speakers", "ep-placebo", "--name", "2="))
        with self.assertRaisesRegex(SystemExit, "no voice 9"):
            self.cli("speakers", "ep-placebo", "--name", "9=X Y")
        with self.assertRaisesRegex(SystemExit, "run `python -m ragio context"):
            self.cli("speakers", "ep-will")


    def test_two_voices_given_one_name_read_as_one_speaker_and_keep_their_numbers(self) -> None:
        self.run_stage("--episode", "ep-placebo")
        listed = self.cli("speakers", "ep-placebo", "--name", "1=Ada Marsh", "--name", "2=Ada Marsh")
        self.assertEqual(listed.count("Ada Marsh"), 2, "both halves can still be told apart to undo it")
        doc = self.client.get("/api/episodes/ep-placebo/transcript").json()
        self.assertEqual([(s["idx"], s["name"], s["seconds"]) for s in doc["context"]["speakers"]], [(0, "Ada Marsh", 32.0)])
        self.assertEqual({p["speaker"] for p in doc["paragraphs"]}, {0})

    def test_names_can_be_asked_for_later_and_an_outage_is_asked_again(self) -> None:
        self.run_stage()
        with db.tx() as conn:
            conn.execute("UPDATE context_runs SET embedded=1")
        with mock.patch.object(context, "SUGGEST_MIN_SECONDS", 5), mock.patch.object(context, "_ask_for_name") as ask, \
                mock.patch.object(context, "_mention", return_value=("Ines Roth", "Ines Roth is a chemist.", 3.0)):
            ask.side_effect = ConnectionError("Ollama is down")
            self.assertIn("Placebo: no names suggested: Ollama is down", self.run_stage("--suggest-names"))
            ask.side_effect = None
            out = self.run_stage("--suggest-names")
            self.assertRegex(out, r"Placebo: [12] names suggested", "it is asked again")
            self.assertNotIn("voices (", out, "nothing is derived again")
            asked = ask.call_count
            self.assertIn("context: 0 episodes", self.run_stage("--suggest-names"))
            self.assertEqual(ask.call_count, asked)
        self.assertEqual(self.listened.call_count, 4)
        with db.tx() as conn:
            self.assertIn("ep-placebo", [ep["id"] for ep in db.episodes_to_index(conn)], "a new name is embedded")


class ReadingTests(StoredContextTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.run_stage("--episode", "ep-placebo")
        self.cli("speakers", "ep-placebo", "--name", "2=Ines Roth")

    def test_paragraphs_belong_to_one_speaker_and_carry_the_context(self) -> None:
        doc = self.client.get("/api/episodes/ep-placebo/transcript").json()
        self.assertEqual([(p["speaker"], len(p["segments"])) for p in doc["paragraphs"]], [(0, 3), (1, 3), (0, 2)])
        self.assertEqual([s["label"] for s in doc["context"]["speakers"]], ["Voice 1", "Ines Roth"])
        self.assertEqual({s["layer"] for s in doc["context"]["spans"]}, {"music", "sound", "line"})
        self.assertEqual(doc["context"]["cues"], [{"start": 24.5, "end": 30.0, "label": "Music"}])
        self.assertEqual((doc["segments"], doc["words"]), (8, 47), "counted before any segment is cut")
        self.assertNotIn("utterances", doc["context"])

    def test_an_episode_nobody_listened_to_reads_as_before(self) -> None:
        doc = self.client.get("/api/episodes/ep-will/transcript").json()
        self.assertIsNone(doc["context"])
        self.assertNotIn("speaker", doc["paragraphs"][0])
        listed = {ep["id"]: ep["has_context"] for ep in self.client.get("/api/episodes").json()}
        self.assertEqual((listed["ep-placebo"], listed["ep-will"]), (True, False))

    def test_a_transcript_made_again_drops_the_context_cut_from_the_old_one(self) -> None:
        with db.tx() as conn:
            conn.execute("UPDATE segments SET text='Something else.' WHERE episode_id='ep-placebo' AND idx=0")
        self.assertIsNone(self.client.get("/api/episodes/ep-placebo/transcript").json()["context"])

    def test_the_files_name_the_speakers_and_the_music(self) -> None:
        def file(fmt: str) -> str:
            return self.client.get(f"/api/episodes/ep-placebo/transcript?format={fmt}").text
        self.assertIn("[0:12] Ines Roth: A doctor in Boston", file("txt"))
        self.assertIn("[0:24] [Music]", file("txt"))
        self.assertIn("<v Ines Roth>A doctor in Boston", file("vtt"))
        self.assertEqual(file("srt").count("Ines Roth:"), 1, "SRT says the name when the speaker changes")
        self.assertIn("[Music]", file("srt"))

    def test_words_are_moved_with_the_piece_they_are_in(self) -> None:
        seg = timed(0, "Is that right? Yes, it is.") | {"idx": 4}
        cut = transcript.by_speaker([seg], [{"segment": 0, "from": 0, "to": 15, "start": 0, "end": 1.2, "speaker": 0},
                                            {"segment": 0, "from": 15, "to": 26, "start": 1.2, "end": 2.4, "speaker": 1}])
        self.assertEqual([(c["idx"], c["text"], c["speaker"]) for c in cut], [(4, "Is that right?", 0), (4, "Yes, it is.", 1)])
        for piece in cut:
            self.assertEqual([piece["text"][a:b] for _, _, a, b in piece["words"]], piece["text"].split())

    def test_an_exact_word_hit_names_who_said_it_if_anyone_did(self) -> None:
        def speaker(q: str) -> str | None:
            return self.client.get("/api/find", params={"q": q, "episode": "ep-placebo"}).json()["episodes"][0]["hits"][0]["speaker"]
        self.assertEqual(speaker("Boston"), "Ines Roth")
        self.assertIsNone(speaker("sugar"), "Voice 1 is a number, not a name")

    def test_what_is_embedded_says_who_and_what_is_heard(self) -> None:
        with db.tx() as conn:
            ep = db.get_episode(conn, "ep-placebo")
            nodes = index._window_nodes(conn, ep)
            plain = index._window_nodes(conn, db.get_episode(conn, "ep-will"))
        first = nodes[0]
        self.assertEqual(first.text, "Radiolab — Placebo (2007-05-18)\nHeard: Music (cello)\n\n"
                                     "Welcome back to the lab today. We are asking about the placebo",
                         "a voice nobody has named is no help to a search")
        self.assertTrue(any("\nSpeakers: Ines Roth\n" in node.text for node in nodes))
        self.assertFalse(any("Ines Roth: " in node.text for node in nodes), "names stand apart from the words")
        self.assertEqual((first.metadata["speakers"], first.metadata["sounds"]), (["Voice 1"], ["Music (cello)"]))
        self.assertIn("Phone-quality audio", nodes[4].metadata["sounds"])
        self.assertEqual(plain[0].text, "Radiolab — Free Will & Fate (2012-03-02)\n\nDo we really have free will, or is it decided?")
        self.assertEqual(first.id_, index.node_id("ep-placebo", 0), "the same point, embedded anew")

    def test_the_prompt_and_the_sources_name_the_speakers(self) -> None:
        node = mock.Mock(metadata={"episode_id": "ep-placebo", "idx": 3, "title": "Placebo"}, score=1.0)
        with mock.patch.object(rag, "retriever") as retriever:
            retriever.return_value.retrieve.return_value = [node]
            hits = rag.retrieve("q", neighbors=0)
        prompt, [source] = rag.build_prompt("q", hits)
        self.assertIn("Heard: Laughter, Phone-quality audio\nInes Roth: A doctor in Boston ran trials.", prompt)
        self.assertEqual((source["speakers"], source["sounds"], source["section"]), (["Ines Roth"], ["Laughter", "Phone-quality audio"], None))
        self.assertTrue(source["excerpt"].startswith("A doctor"), "the excerpt stays the words alone")

    def test_music_is_not_listed_again_without_its_instrument(self) -> None:
        with db.tx() as conn:
            conn.execute("INSERT INTO context_spans(episode_id, layer, label, detail, start, end) VALUES ('ep-placebo','music','Music',NULL,3,8)")
            self.assertEqual(context.describe(conn, "ep-placebo", 0, 12)["sounds"], ["Music (cello)"])

    def test_a_suggested_name_is_marked_wherever_it_is_used_as_fact(self) -> None:
        with db.tx() as conn:
            conn.execute("UPDATE speakers SET source='suggested' WHERE name='Ines Roth'")
            about = context.describe(conn, "ep-placebo", 12, 24)
        self.assertEqual(about["speakers"], ["Ines Roth?"])
        self.assertTrue(about["dialogue"].startswith("Ines Roth?: "))


if __name__ == "__main__":
    unittest.main()
