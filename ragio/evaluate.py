"""Retrieval evaluation: does the right episode show up in the top results, and does a passage
from it play the moment the answer is said?

eval/questions.jsonl holds one question per line (eval/README.md says how they were made):
  {"q": "How many symphonies can the musician hear in his head at the same time?",
   "expect": ["<episode_id>", "<a rerun of it>"], "kind": "fact", "at": 451.0,
   "answer": "Four", "checked": false}

`expect` lists every episode that holds the answer, reruns included; a hit is any of them.
`kind` (fact, person, sound, about) groups the scores, so a change can be judged by the kind of
question it should help. `at`, the second the answer is said in the first expected episode, gives
moment@5: one of that episode's passages, among the top five episodes, covers it. `checked` says
whether the maintainer has confirmed the row; until then the set is a draft.

Rows whose "expect" still holds the shipped REPLACE_WITH_EPISODE_ID placeholder are
skipped (and counted) rather than scored as misses, so the metric reflects only real
golden questions.
"""
from __future__ import annotations

import json
from pathlib import Path

from .rag import retrieve


PLACEHOLDER = "REPLACE_WITH_EPISODE_ID"
TOP = 5
LEAD_SECONDS = 5.0  # a passage that starts this little after the answer still plays it


def run_eval(path: str) -> dict:
    rows = [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
    qs = [q for q in rows if PLACEHOLDER not in q["expect"]]
    skipped = len(rows) - len(qs)
    if skipped:
        print(f"  skipping {skipped} question(s) whose expect is still {PLACEHOLDER}")
    if not qs:
        raise SystemExit(f"no scorable questions in {path}: replace {PLACEHOLDER} with real episode ids "
                         "(`python -m ragio search \"…\"` shows them)")
    scored = []
    for q in qs:
        hits = retrieve(q["q"])
        rank = next((i + 1 for i, h in enumerate(hits) if h.episode_id in q["expect"]), None)
        moment = None
        if q.get("at") is not None:
            moment = any(h.episode_id == q["expect"][0] and p.start - LEAD_SECONDS <= q["at"] <= p.end
                         for h in hits[:TOP] for p in h.passages)
        scored.append({"kind": q.get("kind") or "other", "rank": rank, "moment": moment})
        mark = "✓" if rank and rank <= TOP else "✗"
        where = "" if moment is None else ("  at the moment" if moment else "  not at the moment")
        print(f"  {mark} {rank or '-':>2}  {q.get('kind', ''):6} {q['q'][:66]}{where}")
    result = {**_score(scored), "skipped": skipped, "checked": sum(bool(q.get("checked")) for q in qs)}
    kinds = sorted({s["kind"] for s in scored})
    if len(kinds) > 1:
        result["by_kind"] = {k: _score([s for s in scored if s["kind"] == k]) for k in kinds}
    if result["checked"] < result["n"]:
        print(f"  {result['n'] - result['checked']} of {result['n']} questions are not yet checked by the maintainer")
    print(json.dumps(result, indent=2))
    return result


def _score(scored: list[dict]) -> dict:
    n = len(scored)
    out = {"n": n, **{f"hit@{k}": round(sum(bool(s["rank"] and s["rank"] <= k) for s in scored) / n, 4) for k in (1, 3, 5)}}
    timed = [s["moment"] for s in scored if s["moment"] is not None]
    if timed:
        out[f"moment@{TOP}"] = round(sum(timed) / len(timed), 4)
        out["timed"] = len(timed)
    return out
