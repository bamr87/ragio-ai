# ADR 0006 — Find what was inserted at download by repetition, and leave it out of search

- **Status**: proposed
- **Date**: 2026-12-22
- **Deciders**: repo owner (by merging), proposed by an agent
- **Related**: PRD FR4, FR5, FR23, FR28, NFR4; [DESIGN.md](../../DESIGN.md) § 4; [README](../../README.md#inserted-at-download); [the facts plan](../plans/episode-facts-from-schemas.md) §§ 2.3, 3.0.3, 3.2.4 and its decision 3; RAGIO-023, RAGIO-026

## Context

The feed's ad server inserts spots into each MP3 as it is downloaded, so what a file holds depends on when it was fetched, not when the episode was made. Every file in this archive was fetched in December 2026, so a 2008 episode opens with a 2026 phone ad. The same AT&T spot for a Samsung Galaxy Z Fold is in 559 files.

Those spots were transcribed, chunked, embedded and indexed like the rest. A question about phones or cat food could be answered from an ad, and a cited source could play one. The sponsor sections that `ragio context` finds (RAGIO-023) cannot tell the two kinds apart: the show's own underwriting ("support for Radiolab comes from the Alfred P. Sloan Foundation…") reads like an ad, and many inserted spots never say "supported by".

What tells them apart is the archive itself. An inserted spot is heard in episodes of every era, because every file was fetched at once. Material the show made (credits, underwriting, its ident, a listener read) is heard only in the years it was made.

## Decision

**`ragio repeats` finds material heard in many episodes, from the transcripts alone.**

- Every transcript is cut into 8-word shingles (lowercased, without punctuation) and hashed. A shingle that 10 or more episodes say is common.
- A segment is repeated when common shingles cover half its words or more.
- A run of repeated segments is judged by how its episodes spread over the archive, split into thirds by publication date:
  - heard in the oldest and the newest third alike (each 15% or more of its episodes): **everywhere**;
  - under 5% in either: **of an era**, which means produced by the show;
  - anything else is unclear.
- An everywhere run of 15 s or more seeds an ad slot. The ad slot then settles the rest:
  - an undecided run with inserted runs on both sides, within 8 s, is **inside a slot**;
  - an unclear run beside a slot whose shingles are heard mostly beside slots elsewhere is **beside a slot**.
- A seed's edge segments that are heard mostly outside slots, such as the show's ident right after a pre-roll, are taken off it first.
- Everything else repeated is **as produced** (rules "of an era" and "not in a slot").
- Runs of one origin merge into spans. An inserted span can bridge up to 60 s of words heard nowhere else, such as a local promo between two spots. Spans under 6 s are dropped.

**The spans are kept in SQLite with their evidence.** The `repeats` table holds each span's segments, its origin, every rule it took in, how many episodes share it, their years and the transcript it was found in. A span whose transcript has changed is ignored. Each run rewrites the table in seconds and sends an episode whose inserted spans changed back to `transcribed`. It is the first step of `update`, because a new episode can make material in older ones common.

**Inserted material is left out of the windows.**

- `chunk` skips inserted segments, and no window spans them. A window's `part` numbers the stretches between them.
- Retrieval adds neighbours, and merges passages, only within one part.
- So search by meaning, exact-word search and answers never return inserted material, and no source's clip plays it.
- `index` deletes an episode's points that are no longer windows (`index.drop_stale`). Otherwise an episode cut into fewer windows would keep its old last ones.

**The transcript keeps everything, labelled.** Inserted spans stay where they are heard. They are set apart under the heading "Inserted at download", with how many episodes share the span, their years and why. The text download marks them, and the transcript JSON lists every span, inserted and as produced. Nothing is deleted, and nothing outside retrieval changes.

This applies the facts plan's recommended answer to its decision 3: leave inserted material out of search and answers by default, and label it in the transcript.

## Consequences

**Positive**

Measured on this machine's archive (681 episodes, 508 h of audio):

- **What was found:**
  - 1,268 inserted spans in 677 episodes, 41.8 h (8.2% of the audio);
  - 1,501 spans as produced, 9.2 h;
  - the finder takes about 8.5 s, and chunking the archive about 5 s.
- **The sponsor sections from `ragio context`:**
  - of 1,690, 1,311 are inserted;
  - 262 are as produced: all of them Sloan, NSF and listener reads;
  - 117 are in no span: campaigns heard in fewer than 10 files.
- **Read by hand:** 15 of 15 sampled inserted spans were ads or promos, and 20 of 20 spans as produced were the show's own.
- **The windows:** 24,524 fell to 22,693 (−8.9% of the text). Windows that mention the Galaxy Z Fold fell from 944 to 1.

- **Retrieval before and after,** on the same archive with the same embedding model. The questions were written for this, because the golden set is still placeholders. A passage counts as an ad when half its time or more lies inside inserted spans:

  | Questions | Passages that were ads | Cited sources that were ads | Top passage an ad |
  | --- | --- | --- | --- |
  | 10 that an inserted spot answers ("a foldable phone deal with a trade-in") | 34 of 77 → 0 of 74 | 30 of 67 → 0 of 64 | 6 → 0 |
  | 30 about what the show covers ("how does the placebo effect work") | 1 of 183 → 0 of 176 | 1 of 157 → 0 of 157 | 0 → 0 |
  | 80 episodes, each looked up by the first sentence of its own feed description | 15 of 512 → 0 of 525 | 14 of 441 → 0 of 473 | 2 → 0 |

- **Finding an episode is no worse.** For those 80 lookups, hit@1 went from 0.46 to 0.54 and hit@5 from 0.76 to 0.78, while hit@3 went from 0.71 to 0.70. 12 episodes ranked higher and 9 lower; one fell out of the top 8. The change at hit@1 is six questions; the others are one each, too few to tell from chance.
- **Stale points were deleted.** After re-indexing the 615 episodes whose windows changed, the collection held exactly one point per window (22,693).

**Negative**

- **The show's ident and opening right after a pre-roll** are often left out with it. That is at most 464 lines, about 15 minutes over the whole archive. These lines are heard in every era too, and they sit beside a slot.
- **Small campaigns are missed.** A campaign heard in fewer than 10 files is not common, so it stays searchable. A larger archive, or a lower threshold, would find more of it, at the risk of taking a two-part episode's recap for an ad.
- **The thresholds were tuned on this archive.** The thresholds are 10 episodes, 15%/5% era shares, a 15 s seed and an 80% slot share. A feed whose files were fetched over years, not days, would blur the era test: an old file would hold the ads of its own fetch.
- **The first run re-indexes nearly everything.** Almost every episode's windows change, so the first `update` with this step re-embeds the archive (about 7 minutes on the GPU). After that, only episodes whose spans change are redone.
- **`ragio eval` cannot measure this yet.** `eval/questions.jsonl` still holds placeholders. The measurement above uses questions written for it, not the golden set (the explore plan's § 4.0.3).

## Alternatives considered

- **Mark inserted spans in the index and filter at query time.** This is the facts plan's first wording. A window that is half an ad still embeds the ad, so its vector points at phones whatever the filter says. The filter would also have to be repeated in search, exact-word search, neighbour expansion and every passage merge. Leaving the segments out of the windows covers all of them at once.
- **Classify each segment on its own.** Blocks of spots split, and a spot's first line came out as produced, because shingles that cross into it carry the line before. Joining whole blocks first swallowed the Sloan underwriting that sits beside them. Runs judged by their own shingles, then settled by the slot, fixed both.
- **Year spread as min and max year,** as the facts plan first proposed ("repeated across five or more years, up to the newest episode"). The credits and the ident span every year too, so they came out inserted, while ad variants heard only in old files came out produced. Shares of the oldest and newest thirds are robust to a few stray episodes.
- **The sponsor sections alone (RAGIO-023).** They cannot tell underwriting from ads, and they miss spots that never say "supported by". They are kept as a check, not as the finder.
- **Audio fingerprints.** Exact on identical audio, but they need the audio and a second model pass. Transcripts are already there, and wording is what retrieval sees.

## Supersedes / Superseded by

Supersedes nothing. Superseded by nothing yet.
