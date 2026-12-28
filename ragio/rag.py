"""Query layer: hybrid retrieval → neighbor expansion → grouped, timestamp-cited answer.

Pipeline for one question:
  1. Hybrid search (dense + BM25) over `ragio_segments` → top-k windows. With routing on
     (RAGIO_ROUTING, FR15), the summaries in `ragio_episodes` name candidate episodes first, and
     their passages are searched too ("fuse") or alone ("filter")
  2. Expand each hit by ±N neighboring windows from SQLite (parent context)
  3. Merge overlapping ranges (a passage never outgrows one playable clip), group by episode,
     rank episodes by best score, or, routed, by both rankings fused
  4. Build a prompt whose evidence blocks are labelled [E1 @ 12:34–14:02] ...
  5. Ask the local LLM; return answer + machine-readable sources (with clip URLs)
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Iterator

from llama_index.core import Settings
from llama_index.core.vector_stores import FilterOperator, MetadataFilter, MetadataFilters

from . import config, context, db
from .clips import MAX_CLIP_SECONDS
from .index import load_index, qdrant
from .transcript import fmt_ts

log = logging.getLogger("ragio.rag")
RRF_K = 60  # reciprocal rank fusion's constant: a rank r adds 1 / (RRF_K + r)


@dataclass
class Passage:
    episode_id: str
    title: str
    published: str
    page_url: str
    start: float
    end: float
    text: str
    score: float
    lo_idx: int
    hi_idx: int
    # From `ragio context`; empty for an episode it has not run on.
    speakers: list[str] = field(default_factory=list)
    sounds: list[str] = field(default_factory=list)
    section: str | None = None   # "Sponsor message" or "Credits" when most of the passage is one
    dialogue: str = ""           # the text with its speakers named, for the prompt


@dataclass
class EpisodeHit:
    episode_id: str
    title: str
    published: str
    page_url: str
    score: float
    passages: list[Passage] = field(default_factory=list)


_retriever = None
_indexes: dict = {}


def _index(collection: str):
    if collection not in _indexes:
        _indexes[collection] = load_index(collection)
    return _indexes[collection]


def _retriever_kwargs(top_k: int) -> dict:
    kwargs = {"similarity_top_k": top_k}
    if config.HYBRID:
        kwargs |= {"sparse_top_k": config.SPARSE_TOP_K, "vector_store_query_mode": "hybrid"}
    return kwargs


def retriever():
    global _retriever
    if _retriever is None:
        _retriever = _index(config.SEGMENT_COLLECTION).as_retriever(**_retriever_kwargs(config.TOP_K))
    return _retriever


def route(question: str) -> list[str]:
    """The episodes whose summaries best match the question, best first (FR15). None when no
    summary has been indexed: routing then has nothing to go on, and retrieval runs without it."""
    if "summaries" not in _indexes:  # looked for once per process: restart to pick up a first index
        client = qdrant()
        if client.collection_exists(config.EPISODE_COLLECTION) and client.count(config.EPISODE_COLLECTION).count:
            _indexes["summaries"] = _index(config.EPISODE_COLLECTION).as_retriever(**_retriever_kwargs(config.ROUTE_EPISODES))
        else:
            log.warning("routing is %s, but %s holds no summaries: run `python -m ragio index --summaries`",
                        config.ROUTING, config.EPISODE_COLLECTION)
            _indexes["summaries"] = None
    if _indexes["summaries"] is None:
        return []
    seen: list[str] = []
    for n in _indexes["summaries"].retrieve(question):
        if n.metadata["episode_id"] not in seen:
            seen.append(n.metadata["episode_id"])
    return seen


def routed_nodes(question: str, episode_ids: list[str]) -> list:
    """The best passages of these episodes only."""
    only = MetadataFilters(filters=[MetadataFilter(key="episode_id", operator=FilterOperator.IN, value=episode_ids)])
    return _index(config.SEGMENT_COLLECTION).as_retriever(filters=only, **_retriever_kwargs(config.TOP_K)).retrieve(question)


def retrieve(question: str, neighbors: int = config.NEIGHBOR_WINDOWS) -> list[EpisodeHit]:
    routed = route(question) if config.ROUTING != "off" else []
    nodes = [] if routed and config.ROUTING == "filter" else retriever().retrieve(question)
    by_words = _episode_order(nodes)  # the passage search's own ranking, before routing adds to it
    if routed:
        nodes = _unique(nodes + routed_nodes(question, routed))
    by_episode: dict[str, EpisodeHit] = {}
    with db.tx() as conn:
        for n in nodes:
            md = n.metadata
            ep_id, idx = md["episode_id"], int(md["idx"])
            rows = _one_part(db.get_windows(conn, ep_id, idx - neighbors, idx + neighbors), idx)
            if rows and not _playable(rows[0]["start"], rows[-1]["end"]):
                rows = db.get_windows(conn, ep_id, idx, idx)  # with neighbors it would not play
            if not rows:
                continue
            passage = Passage(
                episode_id=ep_id, title=md.get("title", ""), published=md.get("published", ""),
                page_url=md.get("page_url", ""), start=rows[0]["start"], end=rows[-1]["end"],
                text=" ".join(r["text"] for r in rows), score=float(n.score or 0.0),
                lo_idx=rows[0]["idx"], hi_idx=rows[-1]["idx"],
            )
            hit = by_episode.setdefault(ep_id, EpisodeHit(
                episode_id=ep_id, title=passage.title, published=passage.published,
                page_url=passage.page_url, score=passage.score))
            hit.score = max(hit.score, passage.score)
            hit.passages.append(passage)
    for hit in by_episode.values():
        hit.passages = _merge_overlaps(sorted(hit.passages, key=lambda p: p.lo_idx))
    with db.tx() as conn:
        for p in (p for hit in by_episode.values() for p in hit.passages):
            about = context.describe(conn, p.episode_id, p.start, p.end)
            if about:
                p.speakers, p.sounds, p.section, p.dialogue = (about[k] for k in ("speakers", "sounds", "section", "dialogue"))
    if routed:
        return _fuse(by_episode, by_words or _episode_order(nodes), routed)
    return sorted(by_episode.values(), key=lambda h: h.score, reverse=True)


def _episode_order(nodes: list) -> list[str]:
    """Episodes in the order of their best passage."""
    order: list[str] = []
    for n in sorted(nodes, key=lambda n: n.score or 0.0, reverse=True):
        if n.metadata["episode_id"] not in order:
            order.append(n.metadata["episode_id"])
    return order


def _unique(nodes: list) -> list:
    """One node per window, the best scored. Scores of two searches are not on one scale (a hybrid
    search normalises its own), so they only order the passages; episodes are ranked by _fuse."""
    best: dict[str, object] = {}
    for n in nodes:
        key = n.node.node_id if hasattr(n, "node") else id(n)
        if key not in best or (n.score or 0.0) > (best[key].score or 0.0):
            best[key] = n
    return list(best.values())


def _fuse(by_episode: dict[str, EpisodeHit], by_passages: list[str], by_summary: list[str]) -> list[EpisodeHit]:
    """Rank episodes by reciprocal rank fusion of the passage search and the summary search, and keep
    as many as the passage search alone would give."""
    for hit in by_episode.values():
        hit.score = sum(1 / (RRF_K + order.index(hit.episode_id) + 1)
                        for order in (by_passages, by_summary) if hit.episode_id in order)
    return sorted(by_episode.values(), key=lambda h: h.score, reverse=True)[:config.TOP_K]


def _one_part(rows: list, idx: int) -> list:
    """The rows in the same part as window `idx`: a neighbour across material inserted at download
    would make the passage's clip play the ad (chunk.py, docs/adr/0006)."""
    part = next((row["part"] for row in rows if row["idx"] == idx), None)
    return [row for row in rows if row["part"] == part]


def _playable(start: float, end: float) -> bool:
    """True when /api/clip accepts the clip URL build_prompt writes for [start, end]. The URL carries
    0.1 s-rounded times and the endpoint subtracts those, so compare the same rounded values."""
    return float(f"{end:.1f}") - float(f"{start:.1f}") <= MAX_CLIP_SECONDS


def _merge_overlaps(passages: list[Passage]) -> list[Passage]:
    """Hits in the same episode whose expanded ranges touch become one passage, while it still fits
    one clip and holds no inserted material. Past that, the hit starts a new passage after the last
    one, so every source plays and no two sources repeat a window."""
    merged: list[Passage] = []
    for p in passages:
        if merged and p.lo_idx <= merged[-1].hi_idx + 1:
            last = merged[-1]
            if p.hi_idx <= last.hi_idx:  # already inside the last passage
                last.score = max(last.score, p.score)
                continue
            with db.tx() as conn:
                rows = db.get_windows(conn, p.episode_id, last.lo_idx, p.hi_idx)
            if len({r["part"] for r in rows}) == 1 and _playable(rows[0]["start"], rows[-1]["end"]):
                last.hi_idx = rows[-1]["idx"]
                last.end = rows[-1]["end"]
                last.text = " ".join(r["text"] for r in rows)
                last.score = max(last.score, p.score)
                continue
            rows = [r for r in rows if r["idx"] > last.hi_idx]
            p.lo_idx, p.start = rows[0]["idx"], rows[0]["start"]
            p.text = " ".join(r["text"] for r in rows)
        merged.append(p)
    return merged


SYSTEM = (
    "You are Ragio, an analyst with access to transcripts of every Radiolab episode. Answer the question "
    "using ONLY the evidence blocks. Cite evidence inline with its label, e.g. [E2 @ 14:02]. If the evidence "
    "doesn't answer the question, say what is and isn't covered rather than guessing. Be specific about which "
    "episode says what; when multiple episodes touch the topic, contrast them. Where a block names its speakers, "
    "attribute words to the speaker the block gives them to; a name with a question mark is not certain, and an "
    "unnamed voice stays unnamed. \"Heard\" lists sounds detected behind the words. A sponsor message is advertising, "
    "not reporting."
)


def build_prompt(question: str, hits: list[EpisodeHit], max_chars: int = 24_000) -> tuple[str, list[dict]]:
    """The prompt and its sources: evidence blocks labelled E1..En, best-ranked first.

    The evidence is a ranked prefix cut at the budget (NFR6): passages are taken in ranking order
    (episode by episode, as `retrieve` sorted them) until the first one that does not fit, and
    nothing ranked below it is added. A label is given only to a passage that is kept, so labels
    run without gaps and every label in the prompt is a source, and the other way round.
    """
    blocks, sources, used = [], [], 0
    for hit, p in ((hit, p) for hit in hits for p in hit.passages):
        tag = f"E{len(blocks) + 1}"
        notes = "".join(f"{name}: {value}\n" for name, value in (("Heard", ", ".join(p.sounds)), ("Part", p.section)) if value)
        block = (f"[{tag}] {hit.title} ({hit.published}) @ {fmt_ts(p.start)}–{fmt_ts(p.end)}\n{notes}{p.dialogue or p.text}\n")
        if used + len(block) > max_chars:
            break
        used += len(block)
        blocks.append(block)
        sources.append({
            "label": tag, "episode_id": hit.episode_id, "title": hit.title, "published": hit.published,
            "page_url": hit.page_url, "start": p.start, "end": p.end,
            "start_hms": fmt_ts(p.start), "end_hms": fmt_ts(p.end), "score": round(p.score, 4),
            "clip_url": f"/api/clip?ep={hit.episode_id}&start={p.start:.1f}&end={p.end:.1f}",
            "excerpt": p.text[:280] + ("…" if len(p.text) > 280 else ""),
            "speakers": p.speakers, "sounds": p.sounds, "section": p.section,
        })
    prompt = f"{SYSTEM}\n\n# EVIDENCE\n" + "\n".join(blocks) + f"\n# QUESTION\n{question}\n\n# ANSWER\n"
    return prompt, sources


def ask(question: str) -> dict:
    hits = retrieve(question)
    prompt, sources = build_prompt(question, hits)
    answer = Settings.llm.complete(prompt).text.strip()
    return {"question": question, "answer": answer, "sources": sources,
            "episodes": [{"episode_id": h.episode_id, "title": h.title, "score": round(h.score, 4)} for h in hits]}


def ask_stream(question: str) -> Iterator[dict]:
    """Yields {'type': 'sources', ...} first, then {'type': 'token', 'text': ...} chunks, then {'type': 'done'}."""
    hits = retrieve(question)
    prompt, sources = build_prompt(question, hits)
    yield {"type": "sources", "sources": sources}
    for chunk in Settings.llm.stream_complete(prompt):
        yield {"type": "token", "text": chunk.delta}
    yield {"type": "done"}


def search(question: str) -> list[dict]:
    return [
        {"episode_id": h.episode_id, "title": h.title, "published": h.published, "score": round(h.score, 4),
         "passages": [asdict(p) | {"start_hms": fmt_ts(p.start), "end_hms": fmt_ts(p.end)} for p in h.passages]}
        for h in retrieve(question)
    ]
