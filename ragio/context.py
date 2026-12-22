"""Stage 2b — who is speaking, and what else can be heard, at every second of an episode.

    python -m ragio context [--limit N] [--episode ID] [--redo] [--suggest-names]
    python -m ragio speakers <episode_id> [--name 3="Robert Sapolsky"]

`ragio/audioscan.py` listens and caches raw measurements; this module combines them with the
transcript's word timings and writes, per episode, to SQLite:

  speakers       one row per voice, with a name when there is evidence for one
  utterances     the transcript cut where the voice changes: a piece of one Whisper segment each
  context_spans  what overlays the words: layers `music`, `sound`, `line` and `section`

It runs on any transcribed episode and changes no pipeline status: an episode without context
reads, searches and answers as before. Everything a reader needs is SQLite, so nothing here
imports LlamaIndex, and only the stage itself loads the models.

Names are never guessed from a voice. A speaker is "Voice 3" until the episode names them: they
say so themselves ("I'm Colby Hall"), a local model points to words in the transcript that do
(`suggested`, shown as such), or the reader types the name in (`edited`). The words and the second
they were said are kept as evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path

from . import config, db, jobs

DERIVE_VERSION = 1

# --- what counts as a sound -----------------------------------------------------------------------
#
# AudioSet has 527 labels. Most are useless here (it calls half of all speech "Speech synthesizer",
# and a quiet room "Writing"), so only labels that proved meaningful, or that name something
# unmistakable, are kept: label → (what the reader sees, the probability it must reach).

_SOUNDS: dict[str, tuple[str, float]] = {
    **dict.fromkeys(("Laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle", "Baby laughter"), ("Laughter", 0.3)),
    **dict.fromkeys(("Applause", "Clapping"), ("Applause", 0.4)),
    **dict.fromkeys(("Cheering", "Crowd"), ("Crowd", 0.4)),
    **dict.fromkeys(("Hubbub, speech noise, speech babble", "Chatter"), ("Background chatter", 0.4)),
    "Children playing": ("Children playing", 0.35),
    **dict.fromkeys(("Crying, sobbing", "Baby cry, infant cry", "Wail, moan"), ("Crying", 0.45)),
    **dict.fromkeys(("Screaming", "Yell", "Children shouting", "Shout"), ("Shouting", 0.45)),
    **dict.fromkeys(("Singing", "Choir", "Male singing", "Female singing", "Child singing", "A capella"), ("Singing", 0.4)),
    "Gasp": ("Gasp", 0.45), "Cough": ("Cough", 0.45), "Snoring": ("Snoring", 0.45),
    **dict.fromkeys(("Breathing", "Pant"), ("Breathing", 0.5)),
    **dict.fromkeys(("Heart sounds, heartbeat", "Heart murmur"), ("Heartbeat", 0.4)),
    **dict.fromkeys(("Rain", "Raindrop", "Rain on surface"), ("Rain", 0.4)),
    **dict.fromkeys(("Thunder", "Thunderstorm"), ("Thunder", 0.4)),
    **dict.fromkeys(("Ocean", "Waves, surf"), ("Waves", 0.4)),
    **dict.fromkeys(("Stream", "Water", "Splash, splatter", "Pour", "Waterfall"), ("Water", 0.5)),
    "Wind": ("Wind", 0.45), "Fire": ("Fire", 0.45), "Crackle": ("Fire", 0.6),
    **dict.fromkeys(("Bird", "Bird vocalization, bird call, bird song", "Chirp, tweet"), ("Birdsong", 0.4)),
    **dict.fromkeys(("Cricket", "Insect"), ("Insects", 0.45)),
    **dict.fromkeys(("Dog", "Bark", "Howl"), ("Dog", 0.45)), **dict.fromkeys(("Cat", "Meow"), ("Cat", 0.45)),
    **dict.fromkeys(("Horse", "Clip-clop"), ("Horse", 0.6)), "Whale vocalization": ("Whale song", 0.4),
    **dict.fromkeys(("Traffic noise, roadway noise", "Car passing by"), ("Traffic", 0.4)),
    **dict.fromkeys(("Siren", "Police car (siren)", "Ambulance (siren)", "Fire engine, fire truck (siren)"), ("Siren", 0.4)),
    **dict.fromkeys(("Vehicle horn, car horn, honking", "Honk"), ("Car horn", 0.45)),
    **dict.fromkeys(("Train", "Rail transport", "Subway, metro, underground", "Train horn", "Railroad car, train wagon"), ("Train", 0.45)),
    **dict.fromkeys(("Aircraft", "Airplane", "Fixed-wing aircraft, airplane"), ("Aircraft", 0.45)), "Helicopter": ("Helicopter", 0.45),
    **dict.fromkeys(("Boat, Water vehicle", "Motorboat, speedboat"), ("Boat", 0.45)),
    **dict.fromkeys(("Walk, footsteps", "Run"), ("Footsteps", 0.45)),
    **dict.fromkeys(("Door", "Slam", "Knock"), ("Door", 0.45)),
    **dict.fromkeys(("Telephone bell ringing", "Ringtone", "Telephone"), ("Telephone", 0.45)),
    **dict.fromkeys(("Telephone dialing, DTMF", "Dial tone", "Busy signal"), ("Phone tones", 0.4)),
    **dict.fromkeys(("Alarm", "Alarm clock", "Smoke detector, smoke alarm", "Buzzer"), ("Alarm", 0.45)),
    **dict.fromkeys(("Church bell", "Bell", "Bicycle bell"), ("Bell", 0.45)),
    **dict.fromkeys(("Tick-tock", "Tick", "Clock"), ("Ticking", 0.5)),
    **dict.fromkeys(("Gunshot, gunfire", "Machine gun", "Artillery fire"), ("Gunfire", 0.5)),
    **dict.fromkeys(("Explosion", "Boom"), ("Explosion", 0.45)), "Fireworks": ("Fireworks", 0.45),
    **dict.fromkeys(("Shatter", "Glass"), ("Glass", 0.5)),
    "Static": ("Static", 0.45),
}

# What a music bed is made of, when the tagger can tell. These only ever describe a music span.
_MUSIC_DETAIL = {
    "Piano": "piano", "Electric piano": "piano", "Guitar": "guitar", "Acoustic guitar": "guitar", "Electric guitar": "electric guitar",
    "Bass guitar": "bass", "Double bass": "double bass", "Drum": "drums", "Drum kit": "drums", "Snare drum": "drums", "Bass drum": "drums",
    "Percussion": "percussion", "Marimba, xylophone": "marimba", "Vibraphone": "vibraphone", "Glockenspiel": "glockenspiel",
    "Violin, fiddle": "violin", "Cello": "cello", "Bowed string instrument": "strings", "String section": "strings",
    "Orchestra": "orchestra", "Brass instrument": "brass", "French horn": "French horn", "Trumpet": "trumpet", "Trombone": "trombone",
    "Saxophone": "saxophone", "Clarinet": "clarinet", "Flute": "flute", "Harp": "harp", "Organ": "organ", "Accordion": "accordion",
    "Harmonica": "harmonica", "Banjo": "banjo", "Synthesizer": "synthesizer", "Theremin": "theremin",
    "Ambient music": "ambient", "Electronic music": "electronic", "Classical music": "classical", "Jazz": "jazz", "Rock music": "rock",
    "Folk music": "folk", "Blues": "blues", "Hip hop music": "hip hop",
}
MUSIC_ON, MUSIC_OFF = 0.35, 0.2      # a bed starts at the first probability and lasts until the second
MUSIC_MIN_SECONDS, SOUND_MIN_SECONDS = 3.0, 1.0
MUSIC_GAP, SOUND_GAP = 6.0, 2.0      # a dip this short does not end a span
DETAIL_PROB = 0.2
LINE_ON, LINE_OFF, LINE_MIN_SECONDS = 28.0, 22.0, 2.0  # decibels lost across 3.5 kHz (audioscan.line_drop)
LINE_LABEL = "Phone-quality audio"

KEEP_TAGS = {"Music", *_SOUNDS, *_MUSIC_DETAIL}

LAYERS = ("music", "sound", "line", "section")
MINOR_SECONDS = 4.0    # a voice heard for less than this is "Another voice", not a numbered one
CUE_SECONDS = 3.0      # a stretch without words this long says what is heard instead


# --- from words and turns to utterances --------------------------------------------------------------

SENTENCE_END = (".", "?", "!", "…", '."', '?"', '!"', ".”", "?”", "!”")
SNAP_WORDS, SNAP_SECONDS = 4, 1.6
PAUSE_SECONDS = 0.5


def _units(segments: list[dict]) -> list[dict]:
    """The words of the transcript in order; a segment whose words are not timed is one unit."""
    units = []
    for at, seg in enumerate(segments):
        for start, end, a, b in seg.get("words") or [[seg["start"], seg["end"], 0, len(seg["text"])]]:
            units.append({"seg": at, "from": a, "to": b, "start": start, "end": end,
                          "stop": seg["text"][a:b].endswith(SENTENCE_END), "voice": None})
    return units


def _assign_voices(units: list[dict], turns: list[list]) -> None:
    """Give each word the voice it overlaps most, or the nearest one within a second."""
    turns = sorted(turns)
    first = 0
    for unit in units:
        while first < len(turns) and turns[first][1] < unit["start"] - 30:
            first += 1  # no turn that ended half a minute ago matters; longer ones may still overlap
        best, nearest = (0.0, None), (1.0, None)
        for start, end, voice in turns[first:]:
            if start > unit["end"] + 1:
                break
            shared = min(end, unit["end"]) - max(start, unit["start"])
            if shared > best[0]:
                best = (shared, voice)
            elif shared <= 0 and -shared < nearest[0]:
                nearest = (-shared, voice)
        unit["voice"] = best[1] if best[1] is not None else nearest[1]


def _tidy_changes(units: list[dict]) -> None:
    """Move each change of voice to the sentence end beside it.

    Diarization and Whisper time a word a fraction of a second apart, so a change lands a word or
    two late: "Well, | maybe a little bit." People mostly change at the end of a sentence, at a
    pause, or where Whisper started a new segment, so a change moves to the nearest of those
    within a few words, if there is one. A stray word
    given to another voice in the middle of a sentence goes back to the voice around it.
    """
    def ends_sentence(i: int) -> bool:
        return units[i - 1]["stop"]

    def clean(i: int) -> bool:
        before, after = units[i - 1], units[i]
        return before["stop"] or after["seg"] != before["seg"] or after["start"] - before["end"] >= PAUSE_SECONDS

    changes = [i for i in range(1, len(units)) if units[i]["voice"] != units[i - 1]["voice"]]
    for n, at in enumerate(changes):
        if units[at]["voice"] == units[at - 1]["voice"] or ends_sentence(at):
            continue  # an earlier move already took this one with it, or it is where it belongs
        low = max(changes[n - 1] + 1 if n else 1, at - SNAP_WORDS)
        high = min(changes[n + 1] - 1 if n + 1 < len(changes) else len(units) - 1, at + SNAP_WORDS)
        near = [i for i in range(low, high + 1) if abs(i - at) <= 1 or abs(units[i]["start"] - units[at]["start"]) <= SNAP_SECONDS]
        # Already at a pause, only a sentence end one word away is better: "signing off. Keep | (pause) it down".
        options = [i for i in near if ends_sentence(i) and (abs(i - at) <= 1 or not clean(at))] or [i for i in near if clean(i)]
        if not options:
            continue
        to = min(options, key=lambda i: (abs(i - at), i))
        before, after = units[at - 1]["voice"], units[at]["voice"]
        for i in range(to, at):
            units[i]["voice"] = after
        for i in range(at, to):
            units[i]["voice"] = before
        changes[n] = to

    start = 0
    while start < len(units):
        end = start
        while end + 1 < len(units) and units[end + 1]["voice"] == units[start]["voice"]:
            end += 1
        inside = 0 < start and end < len(units) - 1 and units[start - 1]["voice"] == units[end + 1]["voice"]
        if inside and end - start < 2 and not (clean(start) and clean(end + 1)):
            for i in range(start, end + 1):
                units[i]["voice"] = units[start - 1]["voice"]
        start = end + 1


def utterances(segments: list[dict], turns: list[list]) -> list[dict]:
    """The segments cut where the voice changes: {segment, from, to, start, end, speaker}, in order.

    `segments` carry `words` where they are timed (transcript.attach_words). Every character of
    every segment lands in exactly one piece, so the pieces put together are the transcript.
    """
    units = _units(segments)
    _assign_voices(units, turns)
    _tidy_changes(units)
    out: list[dict] = []
    for unit in units:
        last = out[-1] if out else None
        if last and last["segment"] == unit["seg"] and last["speaker"] == unit["voice"]:
            last["to"], last["end"] = unit["to"], max(last["end"], unit["end"])
            continue
        out.append({"segment": unit["seg"], "from": unit["from"], "to": unit["to"],
                    "start": unit["start"], "end": unit["end"], "speaker": unit["voice"]})
    for i, piece in enumerate(out):  # Whisper's own times at a segment's edges, and nothing lost between pieces
        seg = segments[piece["segment"]]
        opens = i == 0 or out[i - 1]["segment"] != piece["segment"]
        closes = i + 1 == len(out) or out[i + 1]["segment"] != piece["segment"]
        if opens:
            piece["from"], piece["start"] = 0, seg["start"]
        if closes:
            piece["to"], piece["end"] = len(seg["text"]), max(seg["end"], piece["start"])
        else:
            piece["to"] = out[i + 1]["from"]
    return out


# --- names --------------------------------------------------------------------------------------------

_NAME = r"[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+){1,2}"
_INTRODUCTION = re.compile(
    rf"\b(?:(?:[Mm]y name(?:['’]s| is)|I['’]m|I am)\s+(?:(?:Dr|Mr|Ms|Mrs|Prof)\.?\s+|Professor\s+)?(?P<a>{_NAME})"
    rf"|(?:Hi|Hello|Hey|Yes)[,.!]?\s+[Tt]his is\s+(?P<b>[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+){{0,2}}))")
_NOT_A_NAME = {"Radiolab", "Radio", "Lab", "WNYC", "NPR", "Public", "National", "American", "New", "Professor", "Dr"}


def canonical_name(name: str, known: list[str] | None = None) -> str:
    """The voice in `known` this name is a mishearing of ("Robert Kovach"), or the name as it is.

    Strict on purpose: a guest left with a misspelt name is a nuisance, a guest given a host's name
    is an error. A mishearing too far off to match is listed beside the name: "Jad Abumrad|Chad Abumrad".
    """
    best, score = name, 0.0
    for spellings in config.KNOWN_VOICES if known is None else known:
        right, *_ = names = spellings.split("|")
        for spelling in names:
            likeness = SequenceMatcher(None, name.lower(), spelling.lower()).ratio()
            same_start = name.split()[0] == spelling.split()[0] and name.split()[-1][0] == spelling.split()[-1][0]
            if likeness >= (0.6 if same_start else 0.75) and likeness > score:
                best, score = right, likeness
    return best


def _turn_texts(segments: list[dict], pieces: list[dict]) -> list[dict]:
    """Consecutive pieces of one voice as one text: {speaker, start, end, text}."""
    out: list[dict] = []
    for piece in pieces:
        text = segments[piece["segment"]]["text"][piece["from"]:piece["to"]].strip()
        if out and out[-1]["speaker"] == piece["speaker"]:
            out[-1]["text"] += " " + text
            out[-1]["end"] = piece["end"]
            out[-1]["marks"].append((len(out[-1]["text"]) - len(text), piece["start"]))
        else:
            out.append({"speaker": piece["speaker"], "start": piece["start"], "end": piece["end"],
                        "text": text, "marks": [(0, piece["start"])]})
    return out


def introductions(segments: list[dict], pieces: list[dict], known: list[str] | None = None) -> dict[int, dict]:
    """{voice: {name, evidence, evidence_start}} for voices that say their own name.

    Only the first introduction in a turn counts, because "I'm Jad Abumrad. And I'm Robert
    Krulwich." heard as one voice proves neither. A voice that gives two names equally often
    keeps none.
    """
    claims: dict[int, dict[str, list]] = {}
    for turn in _turn_texts(segments, pieces):
        if turn["speaker"] is None or not (found := _INTRODUCTION.search(turn["text"])):
            continue
        said = found["a"] or found["b"]
        if _NOT_A_NAME & set(said.split()):
            continue
        start = max(at for at in turn["marks"] if at[0] <= found.start())[1]
        claims.setdefault(turn["speaker"], {}).setdefault(canonical_name(said, known), []).append((start, found[0]))
    out = {}
    for voice, names in claims.items():
        ranked = sorted(names.items(), key=lambda item: -len(item[1]))
        if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
            continue
        name, [(start, quote), *_] = ranked[0]
        out[voice] = {"name": name, "evidence": quote, "evidence_start": start}
    return out


def _number_speakers(pieces: list[dict], names: dict[int, dict], turns: list[list]) -> list[dict]:
    """One row per voice that has words, and its number in place of the scan's own in `pieces`.

    Voices are numbered in the order the scan first hears them, words or not. The numbers therefore
    depend on nothing decided here, so a name a reader gave voice 3 is still voice 3's after the
    rules above change.
    """
    number = {voice: idx for idx, voice in enumerate(dict.fromkeys(voice for _, _, voice in sorted(turns)))}
    speakers: dict[int, dict] = {}
    for piece in pieces:
        voice = piece["speaker"]
        if voice is None:
            continue
        idx = piece["speaker"] = number[voice]
        if idx not in speakers:
            named = names[voice] | {"source": "introduced"} if voice in names else dict.fromkeys(("name", "source", "evidence", "evidence_start"))
            speakers[idx] = {"idx": idx, "seconds": 0.0, **named}
        speakers[idx]["seconds"] = round(speakers[idx]["seconds"] + piece["end"] - piece["start"], 2)
    return [speakers[idx] for idx in sorted(speakers)]


# --- spans ----------------------------------------------------------------------------------------------

def _runs(values: list[float], on: float, off: float, gap: float, minimum: float, hop: float, window: float) -> list[tuple]:
    """[(start, end, peak)] where a measurement rises to `on` and stays above `off`, in seconds.

    Each value covers `window` seconds from its hop, so the edges are put a quarter window in.
    """
    found, start, last, peak = [], None, 0, 0.0
    for i, value in enumerate([*values, *[0.0] * (int(gap / hop) + 2)]):
        if start is None:
            if value >= on:
                start = last = i
                while start and values[start - 1] >= off and start - 1 > (found[-1][3] if found else -1):
                    start -= 1
                peak = value
        elif value >= off:
            last, peak = i, max(peak, value)
        elif (i - last) * hop > gap:
            found.append((start * hop + window / 4, last * hop + window * 3 / 4, peak, last))
            start = None
    return [(round(a, 2), round(b, 2), round(p, 2)) for a, b, p, _ in found if b - a >= minimum]


def sound_spans(scan: dict) -> list[dict]:
    """The `music`, `sound` and `line` layers of a scan."""
    tags, hop, window = scan["tags"], scan["hop"], scan["window"]
    spans = []
    for start, end, peak in _runs([t.get("Music", 0.0) for t in tags], MUSIC_ON, MUSIC_OFF, MUSIC_GAP, MUSIC_MIN_SECONDS, hop, window):
        heard: dict[str, float] = {}
        inside = tags[int(start / hop):int(end / hop) + 1]
        for tag in inside:
            for label, prob in tag.items():
                if label in _MUSIC_DETAIL and prob >= DETAIL_PROB:
                    heard[_MUSIC_DETAIL[label]] = heard.get(_MUSIC_DETAIL[label], 0.0) + prob
        # What is heard once in a long bed does not describe it.
        named = [name for name, total in sorted(heard.items(), key=lambda item: -item[1]) if total >= max(0.4, 0.04 * len(inside))]
        spans.append({"layer": "music", "start": start, "end": end, "label": "Music",
                      "detail": ", ".join(named[:3]) or None, "score": peak})
    for label in sorted({name for name, _ in _SOUNDS.values()}):
        sources = [(raw, on) for raw, (name, on) in _SOUNDS.items() if name == label]
        on = min(level for _, level in sources)
        # Labels with a higher bar are scaled down to it, so one threshold serves the group.
        values = [max(tag.get(raw, 0.0) * on / level for raw, level in sources) for tag in tags]
        spans += [{"layer": "sound", "start": a, "end": b, "label": label, "detail": None, "score": peak}
                  for a, b, peak in _runs(values, on, on * 0.6, SOUND_GAP, SOUND_MIN_SECONDS, hop, window)]
    spans += [{"layer": "line", "start": a, "end": b, "label": LINE_LABEL, "detail": None, "score": peak}
              for a, b, peak in _runs([drop or 0.0 for drop in scan["line"]], LINE_ON, LINE_OFF, 2.0, LINE_MIN_SECONDS, hop, window)]
    return spans


_SPONSOR = re.compile(r"\b(?:radio ?lab|this (?:episode|podcast|show))\b.{0,20}\b(?:supported|sponsored|brought to you)\b", re.I)
_CREDITS = re.compile(r"\b(?:radio ?lab|this (?:show|episode|podcast|hour))\b.{0,12}\b(?:was|is) (?:produced|created) by\b", re.I)
_PROGRAMME = re.compile(r"\bthis is radio ?lab\b", re.I)
SPONSOR_GAP, SPONSOR_MIN, SPONSOR_MAX = 1.4, 6.0, 100.0


def section_spans(segments: list[dict]) -> list[dict]:
    """The `section` layer: sponsor messages and closing credits, from the words that open them.

    A sponsor message runs to the first real silence after it, or to "This is Radiolab": spots are
    dropped into the file with one on either side. Credits run to the end of their paragraph.
    """
    spans: list[dict] = []
    for i, seg in enumerate(segments):
        kind = "Sponsor message" if _SPONSOR.search(seg["text"]) else "Credits" if _CREDITS.search(seg["text"]) else None
        if kind is None or (spans and seg["start"] < spans[-1]["end"]):
            continue
        last = seg
        for following in segments[i + 1:]:
            silence = following["start"] - last["end"]
            if (silence >= SPONSOR_GAP and last["end"] - seg["start"] >= SPONSOR_MIN) or following["end"] - seg["start"] > SPONSOR_MAX \
                    or _PROGRAMME.search(following["text"]):
                break
            last = following
        spans.append({"layer": "section", "start": seg["start"], "end": last["end"], "label": kind, "detail": None, "score": None})
    return spans


def derive(segments: list[dict], scan: dict, known: list[str] | None = None) -> dict:
    """Everything the scan and the words say together: {speakers, utterances, spans}."""
    pieces = utterances(segments, scan["turns"])
    speakers = _number_speakers(pieces, introductions(segments, pieces, known), scan["turns"])
    spans = sorted([*sound_spans(scan), *section_spans(segments)], key=lambda s: (LAYERS.index(s["layer"]), s["start"]))
    return {"speakers": speakers, "utterances": pieces, "spans": spans}


# --- storage --------------------------------------------------------------------------------------------

def transcript_key(segments) -> str:
    """Which transcript the utterances were cut from: another one makes them meaningless."""
    digest = hashlib.sha256()
    for seg in segments:
        digest.update(f"{seg['start']}|{seg['end']}|{seg['text']}\n".encode())
    return digest.hexdigest()[:16]


def store(conn: sqlite3.Connection, episode_id: str, segments: list[dict], scan: dict, derived: dict) -> None:
    """Replace the episode's context. Names a reader typed or a model suggested outlive a new
    derivation of the same scan, whose voices are the same; a new scan numbers voices afresh."""
    key = transcript_key(segments)
    old = conn.execute("SELECT transcript_key, scanned_at FROM context_runs WHERE episode_id=?", (episode_id,)).fetchone()
    kept = {}
    if old and (old["transcript_key"], old["scanned_at"]) == (key, scan["scanned_at"]):
        kept = {row["idx"]: dict(row) for row in conn.execute(
            "SELECT * FROM speakers WHERE episode_id=? AND source IN ('edited','suggested')", (episode_id,))}
    for table in ("speakers", "utterances", "context_spans", "context_runs"):
        conn.execute(f"DELETE FROM {table} WHERE episode_id=?", (episode_id,))
    for speaker in derived["speakers"]:
        mine = kept.get(speaker["idx"])
        if mine and (mine["source"] == "edited" or not speaker["name"]):
            speaker |= {field: mine[field] for field in ("name", "source", "evidence", "evidence_start")}
        conn.execute("INSERT INTO speakers (episode_id, idx, name, source, evidence, evidence_start, seconds) VALUES (?,?,?,?,?,?,?)",
                     (episode_id, *(speaker[f] for f in ("idx", "name", "source", "evidence", "evidence_start", "seconds"))))
    conn.executemany(
        'INSERT INTO utterances (episode_id, idx, segment, from_char, to_char, start, "end", speaker) VALUES (?,?,?,?,?,?,?,?)',
        [(episode_id, i, u["segment"], u["from"], u["to"], u["start"], u["end"], u["speaker"])
         for i, u in enumerate(derived["utterances"])])
    conn.executemany(
        'INSERT INTO context_spans (episode_id, layer, start, "end", label, detail, score) VALUES (?,?,?,?,?,?,?)',
        [(episode_id, s["layer"], s["start"], s["end"], s["label"], s["detail"], s["score"]) for s in derived["spans"]])
    conn.execute("INSERT INTO context_runs (episode_id, version, transcript_key, scanned_at, duration) VALUES (?,?,?,?,?)",
                 (episode_id, DERIVE_VERSION, key, scan["scanned_at"], scan["duration"]))


def speaker_label(speaker: dict) -> str:
    """What to call a voice: its name, "Voice 3", or "Another voice" when it is barely heard."""
    if speaker["name"]:
        return speaker["name"]
    return "Another voice" if speaker["seconds"] < MINOR_SECONDS else f"Voice {speaker['idx'] + 1}"


_CERTAINTY = ("edited", "introduced", "suggested", None)


def _join_namesakes(speakers: list[dict], pieces: list[dict]) -> list[dict]:
    """One speaker for every name: a voice the diarizer split in two is one person once both halves
    are named. Only what is read is joined; the stored voices keep their numbers."""
    first: dict[str, dict] = {}
    moved: dict[int, int] = {}
    kept = []
    for speaker in speakers:
        same = first.setdefault(speaker["name"], speaker) if speaker["name"] else speaker
        if same is speaker:
            kept.append(speaker)
            continue
        moved[speaker["idx"]] = same["idx"]
        seconds = round(same["seconds"] + speaker["seconds"], 1)
        if _CERTAINTY.index(speaker["source"]) < _CERTAINTY.index(same["source"]):
            same |= {field: speaker[field] for field in ("source", "evidence", "evidence_start")}
        same["seconds"] = seconds
    for piece in pieces:
        piece["speaker"] = moved.get(piece["speaker"], piece["speaker"])
    return kept


def load(conn: sqlite3.Connection, episode_id: str, segments: list | None = None, joined: bool = True) -> dict | None:
    """The episode's stored context, or None without one, or when the transcript has changed since.

    {speakers, spans, cues, utterances, scanned_at, duration}. `cues` are the stretches without
    words in which something is heard: what a reader would otherwise see as nothing at all. Voices
    with the same name are one speaker unless `joined` is off; `idx` is a speaker's number, not its
    place in the list.
    """
    run = conn.execute("SELECT * FROM context_runs WHERE episode_id=?", (episode_id,)).fetchone()
    if run is None:
        return None
    if segments is None:
        segments = db.get_segments(conn, episode_id)
    if run["transcript_key"] != transcript_key(segments):
        return None
    speakers = [dict(row) for row in conn.execute(
        "SELECT idx, name, source, evidence, evidence_start, seconds FROM speakers WHERE episode_id=? ORDER BY idx", (episode_id,))]
    pieces = [dict(row) for row in conn.execute(
        'SELECT segment, from_char AS "from", to_char AS "to", start, "end", speaker FROM utterances WHERE episode_id=? ORDER BY idx',
        (episode_id,))]
    if joined:
        speakers = _join_namesakes(speakers, pieces)
    for speaker in speakers:
        speaker |= {"label": speaker_label(speaker), "minor": not speaker["name"] and speaker["seconds"] < MINOR_SECONDS}
    spans = [dict(row) for row in conn.execute(
        'SELECT layer, start, "end", label, detail, score FROM context_spans WHERE episode_id=? ORDER BY rowid', (episode_id,))]
    return {"speakers": speakers, "spans": spans, "cues": cues(pieces, spans), "utterances": pieces,
            "scanned_at": run["scanned_at"], "duration": run["duration"]}


def cues(pieces: list[dict], spans: list[dict]) -> list[dict]:
    """[{start, end, label}] for each stretch of CUE_SECONDS or more without words but with music or a sound."""
    out, silent_from = [], 0.0
    ends = [*((p["start"], p["end"]) for p in pieces),
            *([(max(s["end"] for s in spans),) * 2] if spans else [])]
    for start, end in ends:
        heard = [s for s in spans if s["layer"] in ("music", "sound") and min(s["end"], start) - max(s["start"], silent_from) >= 1.0]
        if start - silent_from >= CUE_SECONDS and heard:
            a, b = max(silent_from, min(s["start"] for s in heard)), min(start, max(s["end"] for s in heard))
            out.append({"start": round(a, 2), "end": round(b, 2), "label": " · ".join(dict.fromkeys(map(span_label, heard)))})
        silent_from = max(silent_from, end)
    return out


def span_label(span: dict) -> str:
    return f"{span['label']} ({span['detail']})" if span.get("detail") else span["label"]


def describe(conn: sqlite3.Connection, episode_id: str, start: float, end: float) -> dict | None:
    """What is known about [start, end], for an embedding, a prompt or a source card:
    {speakers, sounds, section, dialogue}, or None without context. `dialogue` is the words with
    the speaker named at each change; a name that is only suggested carries a question mark."""
    segments = db.get_segments(conn, episode_id)
    found = load(conn, episode_id, segments)
    return _about(found, segments, start, end) if found else None


def windows(conn: sqlite3.Connection, episode_id: str) -> list[tuple[sqlite3.Row, dict | None]]:
    """Every retrieval window of an episode with its description (see `describe`)."""
    segments = db.get_segments(conn, episode_id)
    found = load(conn, episode_id, segments)
    return [(w, _about(found, segments, w["start"], w["end"]) if found else None)
            for w in db.get_windows(conn, episode_id, 0, 10**9)]


def _about(found: dict, segments: list, start: float, end: float) -> dict:
    names = {s["idx"]: s["label"] + ("?" if s["source"] == "suggested" else "") for s in found["speakers"]}
    named = {names[s["idx"]] for s in found["speakers"] if s["name"]}
    lines: list[list] = []
    spoke: dict[str, float] = {}
    for piece in found["utterances"]:
        seg = segments[piece["segment"]]
        if seg["start"] < start or seg["end"] > end:
            continue
        name = names.get(piece["speaker"], "Another voice")
        spoke[name] = spoke.get(name, 0.0) + piece["end"] - piece["start"]
        text = seg["text"][piece["from"]:piece["to"]].strip()
        if lines and lines[-1][0] == name:
            lines[-1][1] += " " + text
        elif text:
            lines.append([name, text])
    inside = [(s, min(s["end"], end) - max(s["start"], start)) for s in found["spans"]]
    inside = [(s, shared) for s, shared in inside if shared >= min(1.0, s["end"] - s["start"])]
    section = next((s["label"] for s, shared in inside if s["layer"] == "section" and shared >= (end - start) / 2), None)
    speakers = [name for name, _ in sorted(spoke.items(), key=lambda item: -item[1]) if name != "Another voice"]
    sounds = list(dict.fromkeys(span_label(s) for s, _ in inside if s["layer"] != "section"))
    if any(sound.startswith("Music (") for sound in sounds):
        sounds = [sound for sound in sounds if sound != "Music"]  # "Music, Music (cello)" says it twice
    return {
        "speakers": speakers,
        "named": [name for name in speakers if name in named],
        "sounds": sounds,
        "section": section,
        "dialogue": "\n".join(f"{name}: {text}" for name, text in lines),
    }


# --- the stage --------------------------------------------------------------------------------------------

def context_pending(limit: int | None = None, episode: str | None = None, redo: bool = False, names: bool = False) -> None:
    """Scan and derive every transcribed episode that has no current context (or the one named)."""
    from . import audioscan, transcript

    with db.tx() as conn:
        rows = conn.execute(
            "SELECT e.*, r.version AS done, r.asked FROM episodes e LEFT JOIN context_runs r ON r.episode_id = e.id "
            "WHERE EXISTS (SELECT 1 FROM segments s WHERE s.episode_id = e.id) ORDER BY e.published").fetchall()
    if episode:
        rows = [row for row in rows if row["id"] == episode]
        if not rows:
            raise SystemExit(f"context: no transcribed episode {episode}")
    elif not redo:
        rows = [row for row in rows if row["done"] != DERIVE_VERSION or (names and not row["asked"])]
    rows = rows[:limit] if limit else rows
    print(f"context: {len(rows)} episodes")
    with jobs.track("context", len(rows), {"limit": limit, "episode": episode, "redo": redo, "suggest_names": names}) as job:
        for ep in rows:
            job.item(ep["id"], ep["title"])
            if names and not episode and not redo and ep["done"] == DERIVE_VERSION:
                _suggest(ep)  # its context is there; only the question was never put
                job.advance()
                continue
            try:
                segments = [dict(row) for row in _segments(ep["id"])]
                transcript.attach_words(segments, transcript.cached_segments(ep["id"]))
                scan, speed = audioscan.load_or_scan(ep["id"], Path(ep["audio_path"]), KEEP_TAGS, redo)
                derived = derive(segments, scan)
                with db.tx() as conn:
                    store(conn, ep["id"], segments, scan, derived)
            except audioscan.ScanUnavailable as exc:
                raise SystemExit(f"context: {exc}") from exc
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the archive; the episode stays usable
                print(f"  ✗ {ep['title'][:60]}: {exc}")
                job.advance(ok=False, message=f"{ep['title'][:60]}: {exc}")
                continue
            named = [s["name"] for s in derived["speakers"] if s["name"]]
            print(f"  ✓ {ep['title'][:50]}  {len(derived['speakers'])} voices ({', '.join(named) or 'none named'}), "
                  f"{len(derived['spans'])} spans{f', {speed:.0f}x realtime' if speed else ' (from the cached scan)'}")
            if names:
                _suggest(ep)
            job.advance(audio=(scan.get("duration") or 0.0) if speed else 0.0)  # a cached scan says nothing of speed


def _suggest(ep: sqlite3.Row) -> None:
    try:
        print(f"    {ep['title'][:50]}: {suggest_names(ep['id'])} names suggested")
    except Exception as exc:  # noqa: BLE001 - the context is stored; a run with --suggest-names asks again
        print(f"  ✗ {ep['title'][:50]}: no names suggested: {exc}")


def _segments(episode_id: str) -> list[sqlite3.Row]:
    with db.tx() as conn:
        return db.get_segments(conn, episode_id)


def rename(episode_id: str, idx: int, name: str) -> None:
    """A reader's own name for a voice; an empty one clears it. Its windows are embedded again."""
    with db.tx() as conn:
        changed = conn.execute(
            "UPDATE speakers SET name=?, source=?, evidence=NULL, evidence_start=NULL WHERE episode_id=? AND idx=?",
            (name.strip() or None, "edited" if name.strip() else None, episode_id, idx)).rowcount
        if not changed:
            raise SystemExit(f"speakers: episode {episode_id} has no voice {idx + 1}")
        conn.execute("UPDATE context_runs SET embedded=0 WHERE episode_id=?", (episode_id,))


# --- names a local model finds in the transcript ----------------------------------------------------------

SUGGEST_MIN_SECONDS = 45.0  # a voice worth a question to the model


def suggest_names(episode_id: str) -> int:
    """Ask the local LLM who the unnamed voices are, and keep only answers the transcript bears out.

    The model sees the words around a voice's first turns. Its answer is stored only if the name is
    said there, and the sentence that says it is looked up here rather than taken from the model:
    it paraphrases what it is asked to quote. That proves the name was spoken nearby, not that it
    is this voice's, so the name is shown with a question mark until a reader confirms it.
    """
    with db.tx() as conn:
        segments = db.get_segments(conn, episode_id)
        found = load(conn, episode_id, segments, joined=False)
    if found is None:
        return 0
    turns = _turn_texts([dict(s) for s in segments], found["utterances"])
    labels = {s["idx"]: s["label"] for s in found["speakers"]}
    kept = 0
    for speaker in found["speakers"]:
        if speaker["name"] or speaker["seconds"] < SUGGEST_MIN_SECONDS:
            continue
        excerpt = _excerpt(turns, speaker["idx"], labels)
        name = _ask_for_name(speaker["label"], excerpt)
        # A voice that says "the chemist, Ines Roth" is introducing her, so its own turns prove nothing.
        near = [turn for turn in turns if turn["speaker"] != speaker["idx"] and turn["text"][-700:] in excerpt]
        if not (found_at := _mention(name, near)):
            continue
        name, quote, at = found_at
        with db.tx() as conn:
            conn.execute("UPDATE speakers SET name=?, source='suggested', evidence=?, evidence_start=? WHERE episode_id=? AND idx=?",
                         (name, quote, at, episode_id, speaker["idx"]))
        kept += 1
    with db.tx() as conn:  # last, so an outage half-way leaves the episode to be asked about again
        conn.execute("UPDATE context_runs SET asked=1, embedded=CASE WHEN ? THEN 0 ELSE embedded END WHERE episode_id=?", (kept, episode_id))
    return kept


def _excerpt(turns: list[dict], idx: int, labels: dict[int, str], before: int = 5, count: int = 3) -> str:
    """The first turns of a voice with the ones that lead into them, where a guest gets introduced."""
    wanted: set[int] = set()
    for at in [i for i, turn in enumerate(turns) if turn["speaker"] == idx][:count]:
        wanted |= set(range(max(0, at - before), min(len(turns), at + 2)))
    return "\n".join(f"{labels.get(turns[i]['speaker'], 'Another voice')}: {turns[i]['text'][-700:]}" for i in sorted(wanted))


def _ask_for_name(label: str, excerpt: str) -> str:
    """The model's answer for one voice, or an empty string.

    It is asked about every voice in the excerpt at once: settling who the presenter is, is most of
    what tells the guest apart from the person introducing them.
    """
    import httpx

    hosts = ", ".join(known.split("|")[0] for known in config.KNOWN_VOICES)
    prompt = (
        "Below is part of a radio transcript. Each line starts with a label for the voice that speaks. Work out who each voice is.\n"
        "- A presenter usually names a guest in the sentence just before, or just after, the guest's first words "
        "(\"I spoke to the chemist, Ines Roth.\" and the next voice is Ines Roth).\n"
        "- The voice that says a guest's name is not that guest, unless it says \"I'm\" or \"my name is\".\n"
        f"- The presenters are usually among: {hosts}. Transcription may misspell names.\n"
        "- For each voice give its `label` and its `name`: the full name as the transcript writes it, or an empty string when "
        "the transcript does not say.\n\n" + excerpt)
    entry = {"type": "object", "required": ["label", "name"], "properties": {"label": {"type": "string"}, "name": {"type": "string"}}}
    reply = httpx.post(f"{config.OLLAMA_URL}/api/chat", timeout=180, json={
        "model": config.LLM_MODEL, "stream": False, "options": {"temperature": 0, "num_ctx": config.LLM_CONTEXT},
        "format": {"type": "object", "required": ["voices"], "properties": {"voices": {"type": "array", "items": entry}}},
        "messages": [{"role": "user", "content": prompt}]})
    reply.raise_for_status()
    try:
        voices = json.loads(reply.json()["message"]["content"])["voices"]
        mine = next(voice for voice in voices if voice["label"] == label)
        # A name given to two voices was a guess for at least one of them.
        if sum(_plain(voice["name"]) == _plain(mine["name"]) for voice in voices) > 1:
            return ""
        return mine["name"].strip()
    except (KeyError, StopIteration, TypeError, ValueError):
        return ""


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[\w'’]+", text.lower()))


def _sentences(text: str) -> list[tuple[int, str]]:
    """[(where it starts, sentence)]; "Dr. Ines Roth" and "V. S. Naipaul" do not end one."""
    out, start = [], 0
    for stop in re.finditer(r"[.?!]+[\"”']?\s+", text):
        if re.search(r"\b(?:Dr|Mr|Ms|Mrs|Prof|St|[A-Z])\.\s+$", text[:stop.end()]):
            continue
        out.append((start, text[start:stop.end()].strip()))
        start = stop.end()
    return [*out, (start, text[start:].strip())]


def _mention(name: str, turns: list[dict]) -> tuple[str, str, float] | None:
    """Where the turns say this name: (the name, the sentence that says it, when), or None.

    A full name only. A known voice is recognised in its misspellings too, and gets its spelling.
    """
    if len(name.split()) < 2:
        return None
    wanted = canonical_name(name)
    for turn in turns:
        for start, text in _sentences(turn["text"]):
            if f" {_plain(name)} " not in f" {_plain(text)} " and wanted not in map(canonical_name, re.findall(_NAME, text)):
                continue
            at = max(mark for mark in turn["marks"] if mark[0] <= start)[1]
            words = text.split()
            return (wanted if wanted != name else name.title() if name.islower() else name,
                    text if len(words) <= 30 else " ".join(words[:30]) + "…", at)
    return None
