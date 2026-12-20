"""Citations for a cited moment: plain text, Markdown, BibTeX or JSON (issue #26).

Pure functions over the `sources` that `rag.build_prompt` returns: no I/O, no network (NFR1).
A citation names the show, the episode, its date, the time range and the public episode page.
It never carries the excerpt or any transcript text (NFR5).

    python -m ragio ask "…" --cite bibtex
    POST /api/ask {"question": "…", "cite": "md"}  →  adds "references"
"""
from __future__ import annotations

import re

SHOW = "Radiolab"
STYLES = ("text", "md", "bibtex", "json")

_BIBTEX_SPECIAL = re.compile(r"[\\&%$#_{}~^]")
_BIBTEX_ESCAPES = {"\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def format_citation(source: dict, style: str = "text") -> str | dict:
    """One source as a citation: a string for `text`, `md` and `bibtex`, a dict for `json`."""
    if style not in STYLES:
        raise ValueError(f"unknown citation style {style!r}; expected one of {', '.join(STYLES)}")
    title, published, url = source["title"], source.get("published") or "", source.get("page_url") or ""
    span = f"{source['start_hms']}–{source['end_hms']}"
    if style == "json":
        return {"label": source.get("label"), "show": SHOW, "title": title, "published": published or None,
                "episode_id": source["episode_id"], "start": source["start"], "end": source["end"],
                "start_hms": source["start_hms"], "end_hms": source["end_hms"], "page_url": url or None}
    if style == "bibtex":
        return _bibtex(source, title, published, url)
    date = f" ({published})" if published else ""
    if style == "md":
        linked = f"[{_md(title)}]({url})" if url else _md(title)
        return f'{SHOW}, "{linked}"{date}, {span}'
    return f'{SHOW}, "{title}"{date}, {span}' + (f", {url}" if url else "")


def references(sources: list[dict], style: str = "text") -> str | list[dict]:
    """Every source as one block: labelled lines, BibTeX entries, or a list of dicts for `json`."""
    cited = [format_citation(source, style) for source in sources]
    if style == "json":
        return cited
    if style == "bibtex":
        return "\n\n".join(cited)
    return "\n".join(f"[{source['label']}] {line}" for source, line in zip(sources, cited))


def _md(text: str) -> str:
    """Keep a title from closing the link it sits in."""
    return text.replace("[", r"\[").replace("]", r"\]")


def _tex(text: str) -> str:
    return _BIBTEX_SPECIAL.sub(lambda m: _BIBTEX_ESCAPES.get(m.group(), "\\" + m.group()), text)


def _bibtex(source: dict, title: str, published: str, url: str) -> str:
    key = f"radiolab_{source['episode_id']}_{int(source['start'])}"
    fields = [("author", "{" + SHOW + "}"), ("title", _tex(title)), ("howpublished", "Podcast episode")]
    if published[:4].isdigit():
        fields.append(("year", published[:4]))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", published):
        fields.append(("month", str(int(published[5:7]))))
    fields.append(("note", f"Cited passage: {source['start_hms']}--{source['end_hms']}"))
    if url:
        fields.append(("url", url))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields)
    return f"@misc{{{key},\n{body}\n}}"
