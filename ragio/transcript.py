"""The transcript as a document: an episode's Whisper segments read back as paragraphs, and
rendered as plain text, WebVTT or SRT.

Everything here reads SQLite and the cached transcript JSON only (no Qdrant, no Ollama, no
LlamaIndex import), so a transcript can be read, followed along with the audio and exported
while the rest of the stack is down.

    python -m ragio transcript <episode_id> [--format txt|vtt|srt|json]

The windows in SQLite overlap by one segment (they are retrieval units), so a readable
transcript is built from the segments instead: each one appears exactly once.

Word timings: SQLite keeps each segment's text and times, and Whisper's per-word times stay in
data/transcripts/<episode_id>.json, written by the transcribe stage. `load(..., words=True)` reads
them back and attaches them to each segment as [start, end, from, to]: seconds, and the word's
character range in the segment's text, so a reader can light up the word being spoken and seek
to the word under a click. A segment whose words cannot be matched to its text gets none.

Speakers and sound: once `python -m ragio context` has run, a segment is cut where the voice
changes, a paragraph belongs to one speaker, and the document carries `context` (the speakers, the
spans of music, sounds, phone-quality audio and sponsor messages, and the wordless stretches). The
files say it too: names in the text, <v Name> voices in WebVTT, [Music] where nobody speaks.

Repeated material: once `python -m ragio repeats` has run, `repeats` lists what the episode shares
with many others, each span with its origin and why (ragio/repeats.py). What was inserted at
download stays in the transcript, in paragraphs of its own, and the text file says where it is.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import browse, config, context, db, repeats

log = logging.getLogger("ragio.transcript")

FORMATS = ("json", "txt", "vtt", "srt")
MEDIA_TYPES = {"txt": "text/plain", "vtt": "text/vtt", "srt": "application/x-subrip"}

# A paragraph ends at a pause this long (a music bed, a scene change)...
PARAGRAPH_GAP_SECONDS = 2.0
# ...or at the first sentence end once it holds this many words...
PARAGRAPH_MIN_WORDS = 60
# ...or, when Whisper gave no punctuation to break on, at this many words.
PARAGRAPH_MAX_WORDS = 160
SENTENCE_END = (".", "?", "!", "…", '."', '?"', '!"', ".”", "?”", "!”")


def fmt_ts(seconds: float) -> str:
    """12:34, or 1:02:03 past the hour: the timestamp shown in citations and transcripts."""
    s = int(seconds)
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def cue_ts(seconds: float, decimal: str = ".") -> str:
    """HH:MM:SS.mmm, the subtitle timestamp (SRT writes the decimal mark as a comma)."""
    ms = max(0, round(seconds * 1000))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{decimal}{ms:03d}"


def paragraphs(segments: list[dict], breaks: list[float] = ()) -> list[dict]:
    """Group consecutive segments into paragraphs: {start, end, start_hms, segments}.

    With speakers known, each segment has a `speaker`; a change of speaker starts a paragraph, which
    then names its `speaker`. So does each second in `breaks`, where a sponsor message starts or ends.
    """
    out: list[dict] = []
    current: list[dict] = []
    words = 0
    for seg in segments:
        if current:
            previous = current[-1]
            paused = seg["start"] - previous["end"] >= PARAGRAPH_GAP_SECONDS
            sentence_done = words >= PARAGRAPH_MIN_WORDS and previous["text"].endswith(SENTENCE_END)
            turned = seg.get("speaker") != previous.get("speaker")
            crossed = any(previous["start"] < at <= seg["start"] for at in breaks)
            if paused or sentence_done or turned or crossed or words >= PARAGRAPH_MAX_WORDS:
                out.append(_paragraph(current))
                current, words = [], 0
        current.append(seg)
        words += len(seg["text"].split())
    if current:
        out.append(_paragraph(current))
    return out


def _paragraph(segments: list[dict]) -> dict:
    para = {"start": segments[0]["start"], "end": segments[-1]["end"],
            "start_hms": fmt_ts(segments[0]["start"]), "segments": segments}
    if "speaker" in segments[0]:
        para["speaker"] = segments[0]["speaker"]
    return para


def by_speaker(segments: list[dict], pieces: list[dict]) -> list[dict]:
    """The segments cut into `pieces` (context.utterances), each with its `speaker`.

    A piece keeps its segment's `idx`; its text is trimmed and its word ranges moved to match.
    """
    out = []
    for piece in pieces:
        seg = segments[piece["segment"]]
        raw = seg["text"][piece["from"]:piece["to"]]
        text = raw.strip()
        if not text:
            continue
        at = piece["from"] + len(raw) - len(raw.lstrip())
        cut = {"idx": seg["idx"], "start": piece["start"], "end": piece["end"], "text": text, "speaker": piece["speaker"]}
        words = [[start, end, a - at, b - at] for start, end, a, b in seg.get("words", ()) if a >= at and b <= at + len(text)]
        if words:
            cut["words"] = words
        out.append(cut)
    return out


def load(episode_id: str, words: bool = False) -> dict | None:
    """The episode and its transcript, or None for an unknown episode.

    An episode that is not transcribed yet has no paragraphs; its `status` says how far the
    pipeline got. `has_audio` is whether the downloaded file is on disk to play. With `words`,
    each segment whose word timings are known carries them (see `attach_words`), and
    `word_timings` counts those segments. `context` is None until `ragio context` has run.
    `episode.about` is the summary read into its text, themes and people (`browse.parse_summary`).
    """
    with db.tx() as conn:
        ep = db.get_episode(conn, episode_id)
        if ep is None:
            return None
        segments = [dict(row) for row in db.get_segments(conn, episode_id)]
        found = context.load(conn, episode_id, segments) if segments else None
        repeated = repeats.spans(conn, episode_id, segments) if segments else []
    audio = ep["audio_path"]
    episode = {key: ep[key] for key in ("id", "title", "published", "duration_sec", "page_url",
                                        "status", "error", "description", "summary")}
    episode["has_audio"] = bool(audio) and Path(audio).is_file()
    episode["about"] = browse.parse_summary(ep["summary"])  # the summary's text, themes and people
    counted = {"segments": len(segments), "words": sum(len(seg["text"].split()) for seg in segments)}
    if words:
        counted["word_timings"] = attach_words(segments, cached_segments(episode_id))
    breaks = [at for s in repeated if s["origin"] == repeats.INSERTED for at in (s["start"], s["end"])]
    if found:
        segments = by_speaker(segments, found.pop("utterances"))
        breaks += [at for s in found["spans"] if s["layer"] == "section" for at in (s["start"], s["end"])]
    return {"episode": episode, "paragraphs": paragraphs(segments, breaks), **counted, "context": found,
            "repeats": repeated}


def cached_segments(episode_id: str) -> list | None:
    """The segments of the transcript JSON the transcribe stage cached, or None if there is none."""
    path = config.TRANSCRIPT_DIR / f"{episode_id}.json"
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("word timings unavailable for %s: %s", episode_id, exc)
        return None
    segments = cached.get("segments") if isinstance(cached, dict) else None
    return segments if isinstance(segments, list) else None


def attach_words(segments: list[dict], cached: list | None) -> int:
    """Give each segment the word timings of the cached segment at the same index; return how many got them.

    A cached segment is used only if its text is the segment's text (the cache and SQLite were
    written from the same run). Each word is then found in that text in order, which yields its
    character range; Whisper's word tokens carry their own leading space and punctuation. If a
    word is not where the next one should be, the segment gets no words rather than wrong ones.
    """
    if not cached:
        return 0
    matched = 0
    for seg in segments:
        source = cached[seg["idx"]] if 0 <= seg["idx"] < len(cached) else None
        if not isinstance(source, dict) or str(source.get("text", "")).strip() != seg["text"]:
            continue
        aligned = align_words(seg["text"], source.get("words") or [])
        if aligned:
            seg["words"] = aligned
            matched += 1
    return matched


def align_words(text: str, words: list) -> list[list] | None:
    """[[start, end, from, to], ...] for Whisper's words in `text`, or None when they do not fit it."""
    out, cursor = [], 0
    try:
        for word in words:
            token = str(word["w"]).strip()
            start, end = float(word["s"]), float(word["e"])
            if not token:
                continue
            at = text.find(token, cursor)
            # Only blanks may lie between one word and the next: anything else means a mismatch.
            if at < 0 or text[cursor:at].strip():
                return None
            cursor = at + len(token)
            out.append([round(start, 2), round(max(end, start), 2), at, cursor])
    except (KeyError, TypeError, ValueError):
        return None
    if not out or text[cursor:].strip():
        return None
    return out


def render(doc: dict, fmt: str) -> str:
    """The transcript `load` returned, as `txt`, `vtt` or `srt`."""
    if fmt == "txt":
        return _text(doc)
    if fmt == "vtt":
        return "WEBVTT\n\n" + _cues(doc, decimal=".", numbered=False, escape=_vtt_text)
    if fmt == "srt":
        return _cues(doc, decimal=",", numbered=True, escape=_srt_text)
    raise ValueError(f"unknown transcript format {fmt!r}; expected one of {', '.join(FORMATS)}")


def _names(doc: dict) -> dict[int | None, str]:
    return {s["idx"]: s["label"] for s in (doc.get("context") or {}).get("speakers", ())}


def _text(doc: dict) -> str:
    ep = doc["episode"]
    head = [ep["title"], " · ".join(part for part in ("Radiolab", ep["published"], ep["page_url"]) if part), ""]
    names = _names(doc)
    body, speaking = [], None
    for p in doc["paragraphs"]:
        said = " ".join(seg["text"] for seg in p["segments"])
        name = names.get(p.get("speaker"), "")
        body.append((p["start"], f"[{p['start_hms']}] {f'{name}: ' if name and name != speaking else ''}{said}\n"))
        speaking = name or speaking
    body += [(cue["start"], f"[{fmt_ts(cue['start'])}] [{cue['label']}]\n") for cue in (doc.get("context") or {}).get("cues", ())]
    # Before the paragraph that opens it: a sort is stable, and these come first.
    body = [(s["start"], f"[{fmt_ts(s['start'])}–{fmt_ts(s['end'])}] [{s['label']}: left out of search and answers]\n")
            for s in doc.get("repeats", ()) if s["origin"] == repeats.INSERTED] + body
    return "\n".join(head + [line for _, line in sorted(body, key=lambda item: item[0])])


def _vtt_text(text: str) -> str:
    """WebVTT cue text is markup: escape it, which also takes care of a literal "-->"."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _srt_text(text: str) -> str:
    """SRT has no escaping; only the timing arrow must not appear in the text."""
    return text.replace("-->", "->")


def _cues(doc: dict, decimal: str, numbered: bool, escape) -> str:
    """One cue per Whisper segment, or per speaker's part of one; and one per wordless stretch.

    A cue is a block ended by a blank line, so its text is one line. WebVTT has a tag for who is
    speaking; SRT has none, so there the name goes in the text when the speaker changes.
    """
    names = _names(doc)
    timed = [(seg["start"], seg["end"], seg["text"], names.get(seg.get("speaker"), ""))
             for p in doc["paragraphs"] for seg in p["segments"]]
    timed += [(cue["start"], cue["end"], f"[{cue['label']}]", "") for cue in (doc.get("context") or {}).get("cues", ())]
    cues, speaking = [], None
    for number, (start, end, said, name) in enumerate(sorted(timed, key=lambda item: item[0]), start=1):
        timing = f"{cue_ts(start, decimal)} --> {cue_ts(max(end, start), decimal)}"
        text = escape(" ".join(said.split()))
        if name and numbered and name != speaking:
            text = f"{escape(name)}: {text}"
        elif name and not numbered:
            text = f"<v {escape(name)}>{text}"
        speaking = name or speaking
        cues.append((f"{number}\n" if numbered else "") + f"{timing}\n{text}\n")
    return "\n".join(cues)
