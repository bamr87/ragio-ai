# ADR 0007 — Route questions to episodes by their summaries, off until it scores as well

- **Status**: proposed
- **Date**: 2026-12-23
- **Deciders**: repo owner (by merging), proposed by an agent
- **Related**: PRD FR6, FR15; [DESIGN.md](../../DESIGN.md) §§ 4, 5, 8; [eval/README.md](../../eval/README.md#routing); [the explore plan](../plans/explore-the-archive.md) § 4.2; RAGIO-004, RAGIO-011

## Context

Retrieval searches passages, so it finds an episode by the words someone says in it. A question about what a whole episode is about, such as "which episode is a conversation about…", depends on one passage happening to say so. On the golden set, these "about" questions score lowest: hit@1 0.73, against 0.80 to 0.93 for the other kinds.

`index --summaries` existed, but only 3 of 681 episodes had a summary. Its prompt put the instructions before up to 60,000 characters of transcript. Ollama cuts an over-long prompt from its start, so an episode too long for the model's context would have lost the instructions first.

## Decision

**Every episode gets a summary, written from its transcript.**

- The transcript is built from the episode's segments, without material inserted at download (ADR 0006).
- A transcript too long for the model's context (`RAGIO_LLM_CONTEXT`, less 700 tokens for the reply, at 3.5 characters a token) keeps blocks of 40 segments, evenly spaced, with the first and last always kept, joined by ` [...] `.
- The transcript comes first and the instructions last, so a prompt cut short loses transcript, not instructions.
- The reply is three lines: `Summary:`, `Themes:` and `People:`. Each episode prints how many tokens the model read, and warns when the prompt may have been cut or the reply is not in that form.

**Routing is a setting, `RAGIO_ROUTING`, and it is off by default.**

- `off`: passages alone, as before.
- `fuse`: the summaries name the 8 best episodes (`RAGIO_ROUTE_EPISODES`), and the best passages of those episodes are searched as well. Episodes are ranked by reciprocal rank fusion (k = 60) of the passage search's order and the summaries' order, and as many are kept as the passage search alone gives.
- `filter`: only the routed episodes' passages are searched.

With no summary indexed, routing warns once and retrieval runs without it.

Routing stays off because the plan's exit asks that "eval with routing [be] at least as good as without", and on this set it is not.

## Consequences

Measured on 2026-12-23 on the full archive, with the golden set unchecked:

| Routing | hit@1 | hit@3 | hit@5 | moment@5 | about hit@1 | sound hit@1 | median retrieval |
| --- | --- | --- | --- | --- | --- | --- | --- |
| off | 0.82 | 0.95 | 0.97 | 0.93 | 0.73 | 0.80 | 54 ms |
| fuse | 0.80 | 0.93 | 0.97 | 0.93 | 0.87 | 0.67 | 88 ms |
| filter | 0.77 | 0.87 | 0.88 | 0.82 | 0.87 | 0.60 | 62 ms |

- **Fuse helps what it is for.** All three "about" questions that moved went up (rank 4 to 2, 3 to 1, 2 to 1). No "about" question went down.
- **Fuse costs the other kinds.** Eight fact, person and sound questions went down, all within the top 5, and three went up. A summary names the episode's topic, so it can pull the episode about a topic above the one where a detail is said.
- **Filter loses answers.** Five questions whose episode the summaries did not name fell out of the top 5, and moment@5 fell to 0.82.
- **Each change is one or a few questions,** on a set the maintainer has not yet checked, so none of these differences is large enough to tell from chance.
- **Summaries are cheap now.** The remaining 668 took 1.4 hours of model time with `qwen2.5:14b` on the RX 9070 XT (median 7 s). 69 were cut down to excerpts. The largest prompt was 13,460 tokens of the 15,684 allowed, and every reply was in the asked form.
- **Restart to pick up a first summary index.** The summary collection is looked for once per process.

## Alternatives considered

- **Turn fuse on, since it helps "about" questions.** The plan's exit says not to, and the fact and sound questions are the archive's main use.
- **Route only questions about episodes,** as DESIGN § 8 phase 2 puts it. Telling them apart by wording ("which episode…") would be tuned to the golden set's own phrasing, so it needs questions written for that test first.
- **Weight the two rankings unequally.** One more knob tuned on 60 unchecked questions would measure the set, not the method.
- **Keep the summary prompt as it was.** No prompt in this archive is cut short today. The order matters only for a model with a smaller context.

## Supersedes / Superseded by

None.
