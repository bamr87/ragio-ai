"""CLI entry point:  python -m ragio <stage> [options]

Stages run in order and are resumable — each episode carries a status, so you
can stop at any point and re-run the same command to pick up where you left off.
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time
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
    t.add_argument("--backend", choices=["faster-whisper", "mlx", "whispercpp"], help="override RAGIO_WHISPER_BACKEND")
    t.add_argument("--retry-failed", action="store_true",
                   help="first put episodes whose transcription failed back in the queue")
    c = sub.add_parser("context", help="who speaks when, and the music and sounds behind the words",
                       description="Listens to each transcribed episode once (cached in data/context/). Fetches three small "
                                   "models into data/models/ the first time.")
    c.add_argument("--limit", type=int, help="do at most N episodes")
    c.add_argument("--episode", help="only this episode id, done or not")
    c.add_argument("--redo", action="store_true", help="listen again instead of using the cached scan")
    c.add_argument("--suggest-names", action="store_true",
                   help="ask the local LLM who unnamed voices are; keeps only names the transcript bears out (needs Ollama)")
    sp = sub.add_parser("speakers", help="list an episode's voices, or name them")
    sp.add_argument("episode_id")
    sp.add_argument("--name", action="append", default=[], metavar='N="NAME"', help='name voice N; an empty name clears it')
    rp = sub.add_parser("repeats", help="find material heard in many episodes, and what of it was inserted at download",
                        description="Compares every transcript with every other (seconds; needs no Qdrant or Ollama). Material "
                                    "inserted into the files at download is then left out of the passages: episodes whose "
                                    "inserted material changed go back to transcribed, for `update` to split and index again.")
    rp.add_argument("--dry-run", action="store_true", help="report what it finds without storing it")
    sub.add_parser("chunk", help="merge Whisper segments into retrieval windows, leaving out inserted material")
    i = sub.add_parser("index", help="embed windows into Qdrant")
    i.add_argument("--recreate", action="store_true", help="drop and rebuild the Qdrant collection(s) first")
    i.add_argument("--summaries", action="store_true", help="also build the per-episode summary index (needs LLM)")
    sub.add_parser("update", help="make new transcripts searchable: repeats, chunk, context, then index")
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
    st = sub.add_parser("status", help="pipeline progress, the runs going, and the episodes that failed")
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
    elif args.cmd == "context":
        from .context import context_pending
        context_pending(limit=args.limit, episode=args.episode, redo=args.redo, names=args.suggest_names)
    elif args.cmd == "speakers":
        from . import context, db
        from .transcript import fmt_ts
        for given in args.name:
            number, sep, name = given.partition("=")
            if not sep or not number.strip().isdigit() or int(number) < 1:
                p.error(f"--name takes a voice number and a name, like 3=\"Robert Sapolsky\", not {given!r}")
            context.rename(args.episode_id, int(number) - 1, name)
        with db.tx() as conn:
            found = context.load(conn, args.episode_id, joined=False)
        if found is None:
            raise SystemExit(f"speakers: no context for {args.episode_id}: run `python -m ragio context --episode {args.episode_id}`")
        for s in found["speakers"]:
            why = {"introduced": "says so", "suggested": "suggested", "edited": "named by you"}.get(s["source"], "")
            if s["evidence"]:
                why += f" at {fmt_ts(s['evidence_start'] or 0)}: “{s['evidence']}”"
            print(f"  {s['idx'] + 1:>3}  {s['label'][:32]:32} {fmt_ts(s['seconds']):>7}  {why}")
    elif args.cmd == "repeats":
        from .repeats import find_repeats
        find_repeats(dry_run=args.dry_run)
    elif args.cmd == "chunk":
        from .chunk import chunk_pending
        chunk_pending()
    elif args.cmd == "index":
        from .index import index_episode_summaries, index_segments
        index_segments(recreate=args.recreate)
        if args.summaries:
            index_episode_summaries(recreate=args.recreate)
    elif args.cmd == "update":
        from . import jobs
        from .chunk import chunk_pending
        from .context import context_pending
        from .index import index_segments
        from .repeats import find_repeats
        steps = (("repeats", find_repeats), ("chunk", chunk_pending), ("context", context_pending), ("index", index_segments))
        with jobs.track("update", len(steps)) as job:
            for name, run in steps:
                job.item(name, jobs.STEPS[name].label)
                run()
                job.advance()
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
            failed = conn.execute(
                "SELECT id, title, error FROM episodes WHERE status='failed' "
                "ORDER BY updated_at DESC, id LIMIT ?", (max(args.failed, 0),)
            ).fetchall()
        for r in rows:
            print(f"{r['status']:>12}: {r['n']}")
        print(f"{'windows':>12}: {n_win}")
        from . import jobs
        with db.tx() as conn:
            running = jobs.active(conn, time.time())
        for job in running:
            now_on = f", on {job['item_title']}" if job["item_title"] else ""
            print(f"{'running':>12}: {job['stage']} {job['done'] + job['failed']}/{job['total'] if job['total'] is not None else '?'}"
                  f" ({jobs.origin_label(job)}){now_on}")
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
    from .jobs import stop_on_sigterm
    signal.signal(signal.SIGTERM, stop_on_sigterm)  # a stopped step unwinds, so its run is recorded as stopped
    main(sys.argv[1:])
