"""The transcript as a document: an episode's Whisper segments read back as paragraphs, and
rendered as plain text, WebVTT or SRT.

Everything here reads SQLite only (no Qdrant, no Ollama, no LlamaIndex import), so a transcript
can be read, followed along with the audio and exported while the rest of the stack is down.

    python -m ragio transcript <episode_id> [--format txt|vtt|srt|json]

The windows in SQLite overlap by one segment (they are retrieval units), so a readable
transcript is built from the segments instead: each one appears exactly once.
"""
from __future__ import annotations

from pathlib import Path

from . import db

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


def paragraphs(segments: list[dict]) -> list[dict]:
    """Group consecutive segments into paragraphs: {start, end, start_hms, segments}."""
    out: list[dict] = []
    current: list[dict] = []
    words = 0
    for seg in segments:
        if current:
            previous = current[-1]
            paused = seg["start"] - previous["end"] >= PARAGRAPH_GAP_SECONDS
            sentence_done = words >= PARAGRAPH_MIN_WORDS and previous["text"].endswith(SENTENCE_END)
            if paused or sentence_done or words >= PARAGRAPH_MAX_WORDS:
                out.append(_paragraph(current))
                current, words = [], 0
        current.append(seg)
        words += len(seg["text"].split())
    if current:
        out.append(_paragraph(current))
    return out


def _paragraph(segments: list[dict]) -> dict:
    return {"start": segments[0]["start"], "end": segments[-1]["end"],
            "start_hms": fmt_ts(segments[0]["start"]), "segments": segments}


def load(episode_id: str) -> dict | None:
    """The episode and its transcript, or None for an unknown episode.

    An episode that is not transcribed yet has no paragraphs; its `status` says how far the
    pipeline got. `has_audio` is whether the downloaded file is on disk to play.
    """
    with db.tx() as conn:
        ep = db.get_episode(conn, episode_id)
        if ep is None:
            return None
        segments = [dict(row) for row in db.get_segments(conn, episode_id)]
    audio = ep["audio_path"]
    episode = {key: ep[key] for key in ("id", "title", "published", "duration_sec", "page_url",
                                        "status", "error", "description", "summary")}
    episode["has_audio"] = bool(audio) and Path(audio).is_file()
    return {"episode": episode, "paragraphs": paragraphs(segments), "segments": len(segments),
            "words": sum(len(seg["text"].split()) for seg in segments)}


def render(doc: dict, fmt: str) -> str:
    """The transcript `load` returned, as `txt`, `vtt` or `srt`."""
    if fmt == "txt":
        return _text(doc)
    if fmt == "vtt":
        return "WEBVTT\n\n" + _cues(doc, decimal=".", numbered=False, escape=_vtt_text)
    if fmt == "srt":
        return _cues(doc, decimal=",", numbered=True, escape=_srt_text)
    raise ValueError(f"unknown transcript format {fmt!r}; expected one of {', '.join(FORMATS)}")


def _text(doc: dict) -> str:
    ep = doc["episode"]
    head = [ep["title"], " · ".join(part for part in ("Radiolab", ep["published"], ep["page_url"]) if part), ""]
    body = [f"[{p['start_hms']}] " + " ".join(seg["text"] for seg in p["segments"]) + "\n"
            for p in doc["paragraphs"]]
    return "\n".join(head + body)


def _vtt_text(text: str) -> str:
    """WebVTT cue text is markup: escape it, which also takes care of a literal "-->"."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _srt_text(text: str) -> str:
    """SRT has no escaping; only the timing arrow must not appear in the text."""
    return text.replace("-->", "->")


def _cues(doc: dict, decimal: str, numbered: bool, escape) -> str:
    """One cue per Whisper segment. A cue is a block ended by a blank line, so its text is one line."""
    cues = []
    segments = [seg for p in doc["paragraphs"] for seg in p["segments"]]
    for number, seg in enumerate(segments, start=1):
        timing = f"{cue_ts(seg['start'], decimal)} --> {cue_ts(max(seg['end'], seg['start']), decimal)}"
        text = escape(" ".join(seg["text"].split()))
        cues.append((f"{number}\n" if numbered else "") + f"{timing}\n{text}\n")
    return "\n".join(cues)
