"""CLI entry point:  python -m ragio <stage> [options]

Stages run in order and are resumable — each episode carries a status, so you
can stop at any point and re-run the same command to pick up where you left off.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Resolved from the package, not the working directory, so `eval` works from anywhere.
DEFAULT_EVAL_FILE = Path(__file__).resolve().parent.parent / "eval" / "questions.jsonl"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ragio")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("catalog", help="parse the RSS feed into SQLite")
    d = sub.add_parser("download", help="download audio for catalogued episodes")
    d.add_argument("--limit", type=int, help="download at most N pending episodes")
    t = sub.add_parser("transcribe", help="run Whisper on downloaded episodes")
    t.add_argument("--limit", type=int, help="transcribe at most N downloaded episodes")
    t.add_argument("--backend", choices=["faster-whisper", "mlx"], help="override RAGIO_WHISPER_BACKEND")
    t.add_argument("--retry-failed", action="store_true",
                   help="first put episodes whose transcription failed back in the queue")
    sub.add_parser("chunk", help="merge Whisper segments into retrieval windows")
    i = sub.add_parser("index", help="embed windows into Qdrant")
    i.add_argument("--recreate", action="store_true", help="drop and rebuild the Qdrant collection(s) first")
    i.add_argument("--summaries", action="store_true", help="also build the per-episode summary index (needs LLM)")
    a = sub.add_parser("ask", help="one-shot question from the terminal")
    a.add_argument("question")
    a.add_argument("--cite", choices=["text", "md", "bibtex", "json"],
                   help="print the sources as references in this style instead of the plain list")
    s = sub.add_parser("search", help="retrieval by meaning, no generation (needs Qdrant and Ollama)")
    s.add_argument("question")
    f = sub.add_parser("find", help="exact-word search over the transcripts (SQLite only)",
                       description='Words must share a passage. "a phrase", prefix*, a OR b, -excluded. '
                                   'Put -- before a query that starts with "-".')
    f.add_argument("query", nargs="?")
    f.add_argument("--sort", choices=["relevance", "newest", "oldest", "mentions"], default="relevance")
    f.add_argument("--from", dest="year_from", type=int, metavar="YEAR", help="published in or after YEAR")
    f.add_argument("--to", dest="year_to", type=int, metavar="YEAR", help="published in or before YEAR")
    f.add_argument("--episode", help="search one episode id")
    f.add_argument("--limit", type=int, default=20, help="episodes to show (default 20)")
    f.add_argument("--per-episode", type=int, default=5, help="hits to show per episode (default 5)")
    f.add_argument("--json", action="store_true", help="print the full result as JSON")
    f.add_argument("--rebuild", action="store_true", help="re-read every window into the search index, then exit")
    tr = sub.add_parser("transcript", help="print one episode's transcript")
    tr.add_argument("episode_id")
    tr.add_argument("--format", choices=["txt", "vtt", "srt", "json"], default="txt")
    sub.add_parser("status", help="pipeline progress")
    e = sub.add_parser("eval", help="retrieval hit-rate against eval/questions.jsonl")
    e.add_argument("--file", default=str(DEFAULT_EVAL_FILE), help="JSONL of {\"q\": ..., \"expect\": [episode ids]}")

    args = p.parse_args(argv)

    if args.cmd == "catalog":
        from .catalog import build_catalog
        build_catalog()
    elif args.cmd == "download":
        from .catalog import download_audio
        download_audio(limit=args.limit)
    elif args.cmd == "transcribe":
        from . import config
        from .transcribe import transcribe_pending
        transcribe_pending(limit=args.limit, backend=args.backend or config.WHISPER_BACKEND,
                           retry_failed=args.retry_failed)
    elif args.cmd == "chunk":
        from .chunk import chunk_pending
        chunk_pending()
    elif args.cmd == "index":
        from .index import index_episode_summaries, index_segments
        index_segments(recreate=args.recreate)
        if args.summaries:
            index_episode_summaries(recreate=args.recreate)
    elif args.cmd == "ask":
        from .rag import ask
        out = ask(args.question)
        print(out["answer"], "\n")
        if args.cite:
            from .cite import references
            refs = references(out["sources"], args.cite)
            print(refs if isinstance(refs, str) else json.dumps(refs, indent=2, ensure_ascii=False))
        else:
            for s in out["sources"]:
                print(f"  [{s['label']}] {s['title']} @ {s['start_hms']}–{s['end_hms']}  {s['page_url']}")
    elif args.cmd == "search":
        from .rag import search
        print(json.dumps(search(args.question), indent=2))
    elif args.cmd == "find":
        from . import db, textsearch
        if args.rebuild:
            with db.tx() as conn:
                db.rebuild_fts(conn)
            print("find: search index rebuilt")
            return
        if not args.query:
            p.error("find needs a query (or --rebuild)")
        try:
            out = textsearch.find(args.query, sort=args.sort, year_from=args.year_from, year_to=args.year_to,
                                  episode=args.episode, limit=args.limit, per_episode=args.per_episode)
        except (textsearch.QueryError, textsearch.Unavailable) as exc:
            raise SystemExit(f"find: {exc}") from exc
        if args.json:
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return
        print(f"{out['total']} passages in {out['episodes_total']} episodes")
        for ep in out["episodes"]:
            print(f"\n{ep['title']} ({ep['published']})  {ep['n']} passages  [{ep['episode_id']}]")
            for hit in ep["hits"]:
                print(f"  {hit['start_hms']:>8}  {hit['snippet']}")
    elif args.cmd == "transcript":
        from . import transcript
        doc = transcript.load(args.episode_id)
        if doc is None:
            raise SystemExit(f"transcript: unknown episode {args.episode_id}")
        if args.format == "json":
            print(json.dumps(doc, indent=2, ensure_ascii=False))
        elif not doc["paragraphs"]:
            raise SystemExit(f"transcript: episode {args.episode_id} is not transcribed yet "
                             f"(status: {doc['episode']['status']})")
        else:
            print(transcript.render(doc, args.format), end="")
    elif args.cmd == "status":
        from . import db
        with db.tx() as conn:
            rows = conn.execute("SELECT status, COUNT(*) n FROM episodes GROUP BY status").fetchall()
            n_win = conn.execute("SELECT COUNT(*) FROM windows").fetchone()[0]
        for r in rows:
            print(f"{r['status']:>12}: {r['n']}")
        print(f"{'windows':>12}: {n_win}")
    elif args.cmd == "eval":
        from .evaluate import run_eval
        run_eval(args.file)


if __name__ == "__main__":
    main(sys.argv[1:])
