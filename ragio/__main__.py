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
STATUS_FAILED_ROWS = 20


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ragio")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("catalog", help="parse the RSS feed into SQLite")
    d = sub.add_parser("download", help="download audio for catalogued episodes")
    d.add_argument("--limit", type=int, help="download at most N pending episodes")
    d.add_argument("--retry-failed", action="store_true",
                   help="first put episodes whose download failed back in the queue")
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
    s = sub.add_parser("search", help="retrieval only, no generation")
    s.add_argument("question")
    st = sub.add_parser("status", help="pipeline progress, and the episodes that failed")
    st.add_argument("--failed", type=int, default=STATUS_FAILED_ROWS, metavar="N",
                    help=f"list at most N failed episodes with their error (default {STATUS_FAILED_ROWS})")
    e = sub.add_parser("eval", help="retrieval hit-rate against eval/questions.jsonl")
    e.add_argument("--file", default=str(DEFAULT_EVAL_FILE), help="JSONL of {\"q\": ..., \"expect\": [episode ids]}")

    args = p.parse_args(argv)

    if args.cmd == "catalog":
        from .catalog import build_catalog
        build_catalog()
    elif args.cmd == "download":
        from .catalog import download_audio
        download_audio(limit=args.limit, retry_failed=args.retry_failed)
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
        for s in out["sources"]:
            print(f"  [{s['label']}] {s['title']} @ {s['start_hms']}–{s['end_hms']}  {s['page_url']}")
    elif args.cmd == "search":
        from .rag import search
        print(json.dumps(search(args.question), indent=2))
    elif args.cmd == "status":
        from . import db
        with db.tx() as conn:
            rows = conn.execute("SELECT status, COUNT(*) n FROM episodes GROUP BY status").fetchall()
            n_win = conn.execute("SELECT COUNT(*) FROM windows").fetchone()[0]
            failed = conn.execute(
                "SELECT id, title, error FROM episodes WHERE status='failed' "
                "ORDER BY updated_at DESC, id LIMIT ?", (max(args.failed, 0),)
            ).fetchall()
        for r in rows:
            print(f"{r['status']:>12}: {r['n']}")
        print(f"{'windows':>12}: {n_win}")
        if failed:
            n_failed = sum(r["n"] for r in rows if r["status"] == "failed")
            print(f"\nfailed ({len(failed)} of {n_failed} shown):")
            for r in failed:
                print(f"  {r['id']}  {r['title'][:50]}  — {r['error'] or 'no error recorded'}")
            print("retry: `python -m ragio download --retry-failed` (download: errors), "
                  "`python -m ragio transcribe --retry-failed` (transcribe: errors)")
    elif args.cmd == "eval":
        from .evaluate import run_eval
        run_eval(args.file)


if __name__ == "__main__":
    main(sys.argv[1:])
