"""Stage 4 — embed windows into Qdrant through LlamaIndex.

Two collections:
  * ragio_segments — one point per timestamp window (child). Hybrid dense+BM25.
  * ragio_episodes — one point per episode summary (parent). Built with --summaries
                     once you have an LLM running; answers "which episodes are about X?"

    python -m ragio index [--summaries] [--recreate]
"""
from __future__ import annotations

import time
import uuid

import qdrant_client
from qdrant_client import models
from llama_index.core import Settings, StorageContext, VectorStoreIndex
from llama_index.core.schema import TextNode
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.llms.ollama import Ollama
from llama_index.vector_stores.qdrant import QdrantVectorStore

from . import config, context, db, jobs, repeats

NAMESPACE = uuid.UUID("7d3a4f7e-2d0b-4b83-9d2c-000000000001")


def node_id(episode_id: str, idx: int | None = None) -> str:
    """Qdrant needs UUID point ids; derive them deterministically so re-indexing upserts."""
    key = episode_id if idx is None else f"{episode_id}:{idx}"
    return str(uuid.uuid5(NAMESPACE, key))


def configure_llamaindex() -> None:
    Settings.embed_model = OllamaEmbedding(model_name=config.EMBED_MODEL, base_url=config.OLLAMA_URL)
    Settings.llm = Ollama(model=config.LLM_MODEL, base_url=config.OLLAMA_URL,
                          request_timeout=300.0, context_window=config.LLM_CONTEXT)


def qdrant(timeout: int | None = None) -> qdrant_client.QdrantClient:
    """A Qdrant client. Pass `timeout` (seconds) for a short-lived probe such as /readyz: it caps
    every request and skips the client's server-version handshake, one more request to a server
    that may be down."""
    if timeout is None:
        return qdrant_client.QdrantClient(url=config.QDRANT_URL)
    return qdrant_client.QdrantClient(url=config.QDRANT_URL, timeout=timeout, check_compatibility=False)


def vector_store(collection: str) -> QdrantVectorStore:
    kwargs = {}
    if config.HYBRID:
        kwargs = {"enable_hybrid": True, "fastembed_sparse_model": "Qdrant/bm25"}
    return QdrantVectorStore(client=qdrant(), collection_name=collection, **kwargs)


def load_index(collection: str) -> VectorStoreIndex:
    configure_llamaindex()
    return VectorStoreIndex.from_vector_store(vector_store(collection))


def window_text(ep, window, about: dict | None) -> str:
    """What gets embedded for a window: its episode and its words and, where the audio has been
    listened to, a line each for the people named in it, what else is heard and the part it is.
    A name on every turn, or a "Voice 12", made the words themselves harder to find (measured:
    docs/adr/0003). The windows are the same either way, and so are their ids."""
    head = f"Radiolab — {ep['title']} ({ep['published']})"
    if not about:
        return f"{head}\n\n{window['text']}"
    notes = [("Speakers", ", ".join(about["named"])), ("Heard", ", ".join(about["sounds"])), ("Part", about["section"])]
    return "\n".join([head, *(f"{name}: {value}" for name, value in notes if value), "", window["text"]])


def _window_nodes(conn, ep) -> list[TextNode]:
    nodes = []
    for w, about in context.windows(conn, ep["id"]):
        nodes.append(TextNode(
            id_=node_id(ep["id"], w["idx"]),
            text=window_text(ep, w, about),
            metadata={
                "episode_id": ep["id"], "idx": w["idx"], "title": ep["title"],
                "published": ep["published"] or "", "start": w["start"], "end": w["end"],
                "page_url": ep["page_url"] or "",
                "speakers": about["speakers"] if about else [], "sounds": about["sounds"] if about else [],
                "section": (about["section"] if about else None) or "",
            },
            excluded_embed_metadata_keys=["episode_id", "idx", "start", "end", "page_url", "speakers", "sounds", "section"],
            excluded_llm_metadata_keys=["episode_id", "idx", "page_url"],
        ))
    return nodes


def drop_stale(client: qdrant_client.QdrantClient, collection: str, episode_ids: list[str], kept: list[str]) -> None:
    """Delete the points of these episodes that are not in `kept`, the ones just written.

    Point ids come from the window's number, so re-indexing overwrites them; but an episode cut
    into fewer windows than before (a new transcript, inserted material left out) keeps its old
    last ones, holding words no window has now. Deleting after writing means an episode is never
    missing from search meanwhile.
    """
    if not kept and not client.collection_exists(collection):
        return  # nothing was written, so there may be no collection yet to delete from
    client.delete(collection, wait=True, points_selector=models.FilterSelector(filter=models.Filter(
        must=[models.FieldCondition(key="episode_id", match=models.MatchAny(any=episode_ids))],
        must_not=[models.HasIdCondition(has_id=kept)])))


def index_segments(recreate: bool = False, batch_episodes: int = 10) -> None:
    configure_llamaindex()
    client = qdrant()
    if recreate and client.collection_exists(config.SEGMENT_COLLECTION):
        client.delete_collection(config.SEGMENT_COLLECTION)
    store = vector_store(config.SEGMENT_COLLECTION)
    ctx = StorageContext.from_defaults(vector_store=store)
    with db.tx() as conn:
        todo = db.episodes_to_index(conn)
    print(f"index: {len(todo)} episodes → {config.SEGMENT_COLLECTION}")
    with jobs.track("index", len(todo), {"recreate": recreate}) as job:
        for i in range(0, len(todo), batch_episodes):
            batch = todo[i:i + batch_episodes]
            job.item(batch[0]["id"], batch[0]["title"] + (f" and {len(batch) - 1} more" if len(batch) > 1 else ""))
            with db.tx() as conn:
                nodes = [n for ep in batch for n in _window_nodes(conn, ep)]
            VectorStoreIndex(nodes=nodes, storage_context=ctx, show_progress=True)
            drop_stale(client, config.SEGMENT_COLLECTION, [ep["id"] for ep in batch], [n.id_ for n in nodes])
            with db.tx() as conn:
                for ep in batch:
                    db.set_status(conn, ep["id"], "indexed")
                    conn.execute("UPDATE context_runs SET embedded=1 WHERE episode_id=?", (ep["id"],))
            print(f"  ✓ {len(nodes)} windows from {len(batch)} episodes")
            job.advance(count=len(batch))


# The transcript comes first and the instructions last: a prompt too long for the context is cut
# from its start, which would leave the instructions in place (summary_source keeps it short enough).
SUMMARY_PROMPT = (
    "Below, between the lines, is the transcript{excerpts} of an episode of the radio show Radiolab "
    "titled \"{title}\".\n----\n{text}\n----\n"
    "You are cataloguing this episode. Using only the transcript above, write exactly three lines:\n"
    "Summary: 3 to 5 sentences on what the episode is about and how it unfolds.\n"
    "Themes: 5 to 10 themes or topics, separated by commas.\n"
    "People: the notable guests and figures it names, separated by commas, or none.\n"
    "Be concrete and factual, and do not invent details."
)
SUMMARY_ANSWER_TOKENS = 700  # room for the three lines
CHARS_PER_TOKEN = 3.5  # conservative: these transcripts run about 4 characters a token
BLOCK_SEGMENTS = 40  # a long transcript is cut by blocks of this many segments, a minute or two each


def summary_source(conn, episode_id: str) -> tuple[str, bool]:
    """The episode's own words for its summary, and whether they had to be cut to fit the model's
    context. Material inserted at download is left out (docs/adr/0006). A transcript too long keeps
    blocks spread evenly over the whole episode, not only its start, with [...] where one was left out."""
    segments = [dict(r) for r in db.get_segments(conn, episode_id)]
    cut = repeats.inserted_segments(conn, episode_id, segments)
    lines = [s["text"].strip() for s in segments if s["idx"] not in cut and s["text"].strip()]
    budget = int((config.LLM_CONTEXT - SUMMARY_ANSWER_TOKENS) * CHARS_PER_TOKEN) - len(SUMMARY_PROMPT)
    text = " ".join(lines)
    if len(text) <= budget:
        return text, False
    blocks = [" ".join(lines[i:i + BLOCK_SEGMENTS]) for i in range(0, len(lines), BLOCK_SEGMENTS)]
    keep = min(len(blocks), max(1, int(len(blocks) * budget / len(text))))
    while True:  # `keep` blocks evenly spaced, the first and the last among them
        picks = sorted({round(i * (len(blocks) - 1) / max(1, keep - 1)) for i in range(keep)})
        text = " [...] ".join(blocks[i] for i in picks)
        if len(text) <= budget or keep == 1:
            return text, True
        keep -= 1


def index_episode_summaries(recreate: bool = False, limit: int | None = None, redo: tuple[str, ...] = ()) -> None:
    """Parent index: one node per episode with an LLM summary (needs Ollama running). Each run writes
    the summaries still missing, at most `limit` of them, or, given `redo`, those episodes' summaries
    again and no others; and adds every summary that has no point in the collection yet."""
    configure_llamaindex()
    client = qdrant()
    if recreate and client.collection_exists(config.EPISODE_COLLECTION):
        client.delete_collection(config.EPISODE_COLLECTION)
    store = vector_store(config.EPISODE_COLLECTION)
    ctx = StorageContext.from_defaults(vector_store=store)
    with db.tx() as conn:
        eps = [dict(r) for r in conn.execute("SELECT * FROM episodes WHERE status='indexed' ORDER BY published")]
    todo = [ep for ep in eps if ep["id"] in redo] if redo else [ep for ep in eps if not ep["summary"]][:limit]
    have = set()
    if client.collection_exists(config.EPISODE_COLLECTION):
        ids = [node_id(ep["id"]) for ep in eps if ep["summary"]]
        have = {str(p.id) for p in client.retrieve(config.EPISODE_COLLECTION, ids=ids, with_payload=False)} if ids else set()
    unindexed = [ep for ep in eps if ep["summary"] and node_id(ep["id"]) not in have and ep not in todo]
    print(f"summaries: {len(todo)} to write, {len(unindexed)} written but not indexed → {config.EPISODE_COLLECTION}")
    if unindexed:
        VectorStoreIndex(nodes=[_summary_node(ep) for ep in unindexed], storage_context=ctx)
    with jobs.track("summaries", len(todo), {"recreate": recreate, "limit": limit}) as job:
        for ep in todo:
            job.item(ep["id"], ep["title"])
            with db.tx() as conn:
                text, excerpts = summary_source(conn, ep["id"])
            started = time.monotonic()
            reply = Settings.llm.complete(SUMMARY_PROMPT.format(
                title=ep["title"], text=text, excerpts=" (excerpts spread over the whole episode)" if excerpts else ""))
            ep["summary"] = reply.text.strip()
            tokens = (reply.raw or {}).get("prompt_eval_count") or 0
            with db.tx() as conn:
                conn.execute("UPDATE episodes SET summary=? WHERE id=?", (ep["summary"], ep["id"]))
            VectorStoreIndex(nodes=[_summary_node(ep)], storage_context=ctx)
            warn = ""
            if tokens >= config.LLM_CONTEXT - SUMMARY_ANSWER_TOKENS:
                warn = "  !! the prompt may have been cut short"
            elif not ep["summary"].lstrip("*# ").lower().startswith("summary"):
                warn = "  !! the reply is not in the asked form"
            print(f"  ✓ {ep['title'][:50]:50} {len(text):>6} chars{' (excerpts)' if excerpts else ''}, "
                  f"{tokens:>5} tokens in, {time.monotonic() - started:5.1f} s{warn}")
            job.advance()


def _summary_node(ep: dict) -> TextNode:
    return TextNode(
        id_=node_id(ep["id"]),
        text=f"Radiolab — {ep['title']} ({ep['published']})\n\n{ep['summary']}",
        metadata={"episode_id": ep["id"], "title": ep["title"], "published": ep["published"] or "",
                  "page_url": ep["page_url"] or "", "duration_sec": ep["duration_sec"] or 0},
        excluded_embed_metadata_keys=["episode_id", "page_url", "duration_sec"],
    )
