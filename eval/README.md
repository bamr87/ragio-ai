# The golden eval set

> Sixty questions, each with the episodes and the second that answer it, which `python -m ragio eval` scores retrieval against. An agent drafted them from the transcripts, and the maintainer checks them.

`questions.jsonl` is the set the [explore plan](../docs/plans/explore-the-archive.md) asks for in § 4.0.3. It has 15 questions of each kind, spread over the years 2007 to 2026. Every later retrieval change is measured against it (constitution § 7).

## A row

```json
{"q": "How many symphonies can the musician hear in his head at the same time?",
 "expect": ["16b98315a1f5", "d78cd28844c6", "1f1a5b66bc7e"], "kind": "fact", "at": 451.0,
 "answer": "Four, and he would go no further", "checked": false}
```

| Field | What it holds |
| --- | --- |
| `q` | The question, in the drafter's words |
| `expect` | Every episode that holds the answer. The drafted episode is first, followed by its reruns, its updates and the other parts of its series. A hit is any of them |
| `kind` | `fact`, `person` ("what did X say about Y"), `sound` (a sound or music heard in the episode) or `about` ("which episode is about…") |
| `at` | The second the answer starts in the first episode of `expect`; `null` for `about` |
| `answer` | A note of what is said there, in the drafter's words: at most 25 words, never a quotation |
| `checked` | `true` once the maintainer has confirmed the row |

`eval` prints, for the whole set and for each kind:
- hit@1, hit@3 and hit@5: an expected episode is among the top 1, 3 or 5;
- moment@5: among the top five episodes, a passage of the first expected episode covers `at`, so the source it cites plays the answer;
- how many rows are checked.

## How it was made

The set was drafted on 2026-12-23 from the 681 episodes then indexed.

1. **The sample.** Three episodes a year from 2007 to 2026, each at least 15 minutes long, drawn with a fixed seed. The single episode from 2006 counts with 2007. The four kinds take turns, so each gets 15.
2. **The material each question was written from:**
   - **fact and person:** a passage from the middle three fifths of the episode. For person, the passage names people other than the hosts;
   - **sound:** a moment where the context scan found a sound or an instrument and the transcript speaks of it within seconds;
   - **about:** the feed's description, reworded.
3. **Replacements.** Seven sound picks were only music under talk or credits, so stronger moments from the same year replaced them. Three passages were replaced by another from the same episode: one was a promo, one a personal aside with no clear fact, and one ended before its answer.
4. **Written blind.** Each question was written from its material alone, before retrieval was run on it. No question was changed after the baseline.
5. **The expected episodes** were found by exact words (`ragio find`), never by retrieval. They are the reruns, updates and series parts that hold the same story. An episode that only mentions it in passing does not count.
6. **`at`** is the start of the segment where a phrase of the answer is said.

## Checking a row

Open the app at `/#/episode/<the first expect>?t=<at>`, for example `http://localhost:8000/#/episode/16b98315a1f5?t=451`, and listen. Then:
- **if the question is answered there** and `expect` lists every episode that answers it, set `checked` to `true`;
- **if `expect` or `at` is wrong,** fix them;
- **if the question is unclear,** reword it, or delete the row.

Never reword a question so that retrieval finds it: that measures nothing.

## Changing the set

- **Add questions rather than edit them.** Keep all four kinds, at least ten each.
- **Record the baseline again** when the set changes, with the date and the state of the index.
- **No quotations.** A question or an answer is in your own words, never transcript text (NFR5).

## Baseline

Measured on 2026-12-23 on the full archive, with the set unchecked. The index held 681 episodes in 22,693 windows: `nomic-embed-text` with BM25, hybrid, and inserted ads left out ([ADR 0006](../docs/adr/0006-leave-inserted-material-out-of-search.md)).

| Questions | n | hit@1 | hit@3 | hit@5 | moment@5 |
| --- | --- | --- | --- | --- | --- |
| All | 60 | 0.82 | 0.95 | 0.97 | 0.93 (of 45 timed) |
| fact | 15 | 0.80 | 1.00 | 1.00 | 0.93 |
| person | 15 | 0.93 | 1.00 | 1.00 | 1.00 |
| sound | 15 | 0.80 | 0.93 | 0.93 | 0.87 |
| about | 15 | 0.73 | 0.87 | 0.93 | — |

**Missed:**
- "Which episode plays never-released tape and reveals the production tricks used to make it sing?" (Making the Hippo Dance);
- "the episode with songs sung between the stories by students from LaGuardia High School" (Loops).

**Found, but no cited passage plays the answer:**
- the hypnosis cure (Placebo);
- the LaGuardia singers;
- the song sung at a professor's funeral (The Age of Aquaticus).

**These scores are likely optimistic.** Each question was written after reading its passage, so many share its distinctive words, such as a name, "Kaluli" or "carbon foam", which BM25 matches at once. A reader's own wording is usually vaguer. For comparison, 80 episodes looked up by the first sentence of their own feed description reached hit@5 0.78 ([ADR 0006](../docs/adr/0006-leave-inserted-material-out-of-search.md)). Judge a change by how it moves these numbers, not by FR14's target alone.

## Routing

The same day, with every episode summarised, `RAGIO_ROUTING` was measured on the same set ([ADR 0007](../docs/adr/0007-route-questions-by-episode-summaries.md)). Routing off reproduced the baseline above.

| Routing | hit@1 | hit@3 | hit@5 | moment@5 | about hit@1 | fact | person | sound |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| off | 0.82 | 0.95 | 0.97 | 0.93 | 0.73 | 0.80 | 0.93 | 0.80 |
| fuse | 0.80 | 0.93 | 0.97 | 0.93 | 0.87 | 0.80 | 0.87 | 0.67 |
| filter | 0.77 | 0.87 | 0.88 | 0.82 | 0.87 | 0.73 | 0.87 | 0.60 |

The kind columns are hit@1. Fuse lifted three "about" questions and none fell. Of the other kinds, eight fell and three rose, all within the top five. Filter dropped five answers out of the top five. Each row is a few questions apart on an unchecked set; run all three again once the set is checked:

```bash
for r in off fuse filter; do RAGIO_ROUTING=$r python -m ragio eval > eval-$r.log; done
```
