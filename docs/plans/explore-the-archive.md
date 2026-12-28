# Plan: explore the archive by who, what and when

> A proposed plan to measure and enrich ragio's data (voices and names, episode summaries, passage vectors) and to let readers explore it in the web app as people, maps and timelines, phase by phase, each with a measured exit.

- **Status**: proposed, 2026-12-22, by an agent for the maintainer. Nothing here is a requirement or a feature until the maintainer approves it ([constitution](../constitution.md) § 4). The numbers below were measured on the full archive on that date.
- **Progress**: § 4.0.3 is drafted: 60 questions in `eval/questions.jsonl`, with how they were made in [eval/README.md](../../eval/README.md). On the unchecked set the baseline is hit@1 0.82, hit@3 0.95, hit@5 0.97 and moment@5 0.93, measured 2026-12-23. It waits for the maintainer's check. § 4.2.1 and § 4.2.3 are done: all 681 episodes have a summary, and routing is built behind `RAGIO_ROUTING`, off by default. Fuse lifts "about" questions (hit@1 0.73 to 0.87) but scores hit@1 0.80 overall against 0.82, so the exit is not met ([ADR 0007](../adr/0007-route-questions-by-episode-summaries.md)).
- **Related**: PRD FR14, FR15, FR17; RAGIO-010, RAGIO-011, RAGIO-013, RAGIO-014, RAGIO-023; [ADR 0003](../adr/0003-speaker-and-sound-context.md) (speakers and sound), [ADR 0004](../adr/0004-run-pipeline-steps-from-the-page.md) (runs from the page).

## 1. Where the data stands

| What | Measured | What it means |
| --- | --- | --- |
| Episodes | 681, 2006–2026. 496 transcribed by whisper.cpp large-v3-turbo, 185 by faster-whisper large-v3 | The whole feed is in. 55 GPU episodes are being transcribed again with the fixed voice detection (ADR 0005) |
| Passages | 24,506 windows before the redo, about 207 words and 36 per episode; 768-d `nomic-embed-text` vectors plus BM25 in Qdrant | Re-embedding everything takes about 7 minutes (200 episodes indexed in 111 s) |
| Voices (this row and those below: the 626 episodes not being redone) | 28,490, a median of 41 per episode. Of those, 14 talk for 30 s or more and 5 for 2 minutes or more | One person is often split into several voices (§ 2) |
| Names | 7% of voices, 18% of speech time, all from people introducing themselves; 821 distinct names | `context --suggest-names` exists but has never run (0 of 626 episodes asked) |
| Hosts | Jad Abumrad named in 377 episodes, Latif Nasser 95, Robert Krulwich 89, Lulu Miller 79 | Hosts are named only where they say their own name |
| Name forms | "Jad" apart from "Jad Abumrad" in 11 episodes; many first names only | One person, several entries |
| Unnamed talk | 4,710 unnamed voices with a minute or more each, 251 h of speech | Most of the archive's talk has no one attached |
| Sound | 147 h of music, 1,535 sponsor messages, 417 credits, 8 h of phone-quality audio, 6 h of other sounds (laughter 3,059 times, singing 482, applause 438…) | Rich, already timed, and only shown inside one episode at a time |
| Summaries | 3 of 681 episodes | Episode routing (FR15) and themes have nothing to work from |
| Eval set | 3 questions in `eval/questions.jsonl` | Too few to tell whether any change to retrieval helps (constitution § 7) |
| Transcript checks | Speech heard but not transcribed: 0.90% (GPU) and 1.00% (CPU). One invented passage found: "I'm a great pleasure to be here today." nine times in *Mixtape: The Wandering Soul* | Sound overall; spot problems exist |

## 2. One episode, looked at closely: *Terminal Delirium*

In *Terminal Delirium* (2026-11-20), the reporter tells the story of her father's death. At 11:40, the page shows her as two voices: Voice 15 says "Christmas with my dying dad.", and Voice 9 goes on with "I imagine like a, I think what we all imagine when we think about death…". She is the same person, more upset in one line than the next.

A test, with the same speaker model the scan uses (NeMo TitaNet-Small) and no new scan:
- **The test:** a print for each voice from up to 30 s of its longest lines, at most 8 s from any one line, compared with every other.
- **The reporter:** Voices 9 and 15 score **0.82** against each other. That's higher than Voice 9 scores against itself, split into two halves (0.73). With Voices 20 and 25, she is four voices, at 0.70–0.82 with each other.
- **Lulu Miller** is three voices: the one named "Lulu Miller", and Voices 13 and 16, at 0.70–0.79.
- **Every other pair** scores 0.46 or lower. A merge at about 0.65 joins both groups and nothing else. One voice, at 0.52–0.58 against Lulu's group, is a "maybe".
- **The reverse error:** one voice scores only 0.44 against itself, so it probably mixes two people.
- **Voice changes mid-sentence:** "But I also, like, I want to | know what that was like for him." and "It's a condition | called terminal delirium?".

Across episodes, the same prints recognise a person:
- **The test:** Lulu Miller, Latif Nasser and Jad Abumrad, three 2026 episodes each.
- **Same person, other episode:** 0.71–0.86 (median 0.74).
- **Different people:** 0.37 at most (median 0.13).
- **Cost:** nine prints from 8.1 h of audio took 17 s, mostly decoding.
- **Not yet tested:** this was three hosts in clear studio sound. Guests, phone tape and the 2006–2015 episodes are untested.

The scripts that made these numbers ran outside the repo, on the live archive. Phase 1 turns them into code with tests.

## 3. Rules the plan keeps

- **Local first, nothing in git:** every new table and file lives in `data/`. No step calls out beyond the feed, the MP3s and the models already fetched (NFR1, NFR5).
- **A voice is not a name** ([ADR 0003](../adr/0003-speaker-and-sound-context.md)). A name always carries its evidence: the sentence that says it, the reader who typed it, or a model's suggestion shown with a question mark. A voice match is one more kind of evidence. It is shown with its score and the episode it came from, and is never presented as fact.
- **Measure, then change:**
  - retrieval changes are re-measured with `python -m ragio eval` (constitution § 7);
  - voice changes are measured on a hand-checked truth set (§ 4.0);
  - each phase records its numbers before and after.
- **Long work runs as tracked steps** ([ADR 0004](../adr/0004-run-pipeline-steps-from-the-page.md)), shown on the Pipeline page. Anything that needs the GPU waits while transcription runs.
- **The web app's rules hold:**
  - no build step and nothing loaded from the network;
  - nodes built with `h()`, every colour a token;
  - light and dark, keyboard access;
  - a table view beside every chart, and every mark plays or opens the moment it stands for.

## 4. Phases

### 4.0 Measure first

1. **Finish the redo of the 55 episodes**, then re-run the speech-left-out check on them, before and after. Record the result in ADR 0005.
2. **A re-transcribe command.** Today, redoing an episode by hand leaves old search-index entries when the new transcript is shorter. Plain `context` also skips the episode, because a context exists, even though it no longer matches the transcript. A `transcribe --redo <id>` should clear both, as the scratch script used for the 55 did. `context` should treat a context made from another transcript as missing.
3. **Grow the eval set from 3 to about 60 questions.** Spread them across the years and across kinds of question: a fact, a person ("what did X say about Y"), a sound or music ("the episode with whale song"), and "which episode is about…". An agent drafts each question with the expected episode and time from the transcripts; the maintainer checks them. Record hit@1/3/5 as the baseline (FR14 asks for hit@5 ≥ 0.85).
4. **A voice truth set:** five episodes from different years, with who speaks when checked by hand, at least at the level of "which voices are the same person and who they are". It measures everything in Phase 1:
   - people per episode against voices per episode;
   - how often one voice mixes two people;
   - how often the hosts are found;
   - how many names are wrong.
5. **`ragio audit`:** the table in § 1 as one command and a section of the Pipeline page, so every later phase shows its effect. It includes the transcript checks: speech left out, repeated lines and unpunctuated stretches.

Exit: baseline eval and voice numbers recorded, and the audit runs.

### 4.1 Voices: who is speaking, by name or by role

1. **Join split voices within an episode.** After the scan:
   - make a print per voice (as in § 2) and join the voices whose prints are as close as a voice is to itself;
   - set the threshold on the truth set, starting near 0.65;
   - drop the prints afterwards, as today.

   This changes no stored scan, so it runs from the cached scans in `data/context/`. It needs about 30 s of audio per voice. Measure it on the truth set: voices per episode should come close to the number of people, with no two people joined.
2. **Split mixed voices.** A voice whose halves score low against each other (0.44 in § 2) holds two people. Re-cluster its turns' prints into two, or flag the voice for the reader. Measure it on the truth set.
3. **Cut at the right word.** Measure, on the truth set, how often a change of voice falls mid-sentence. Then widen the step that moves changes to sentence ends, or let it use the prints of the words on each side.
4. **Ask the model for names, as already built.** Run `context --suggest-names` on 10 episodes first, to time it and check its suggestions by hand, then on the rest. It asks the local LLM about voices with 45 s or more and shows its answers with a question mark. Measure named speech time (18% today) and wrong names on the truth set.
5. **Recognise people across episodes:** a decision for the maintainer, and a new ADR that supersedes part of ADR 0003. Three options:
   - **No prints kept** (today). Names spread only by joining within an episode, by the model, and by the reader.
   - **Reference prints of the show's own people only (recommended).** A short list of hosts, reporters and producers, each with a print made from episodes where they introduce themselves or are credited. Every episode's voices are compared with that list and only the match is stored: the person, the score and the episode the reference came from. No print of a guest is ever kept. This names the hosts in nearly every episode, where Jad Abumrad is named in 377 of 626 today.
   - **Prints of every voice kept.** Recurring guests are found too ("this voice is also in 6 other episodes"), at the cost ADR 0003 named: voiceprints of every real person in the archive, kept in `data/`.
6. **Roles for voices with no name.** For a voice with a minute or more and no name, the local model reads its lines and the narration around its first turn, and writes a short description with the sentence it rests on. For example: "a firefighter in Montana", "an ER doctor in Toronto", "an actor reading Darwin's letters". The page shows it in italics as a description, never as a name. The data adds plain signals: "on the phone" from phone-quality audio, "singing", "the show's staff" from a reference match. Check a sample by hand.
7. **One name per person.** Map "Jad" to "Jad Abumrad" and other short forms to the archive's own full names, building on the step that already normalises names (`canonical_name`). Keep the original as evidence.
8. **Re-index.** About 7 minutes: each window's "Speakers" line carries the new names and roles. Measure the eval's person questions before and after.

Exit (targets to be set from Phase 0's baseline):
- voices per episode within a set margin of the truth set's people;
- no two people joined, and no wrong host name, on the truth set;
- named-or-described speech time well above 18%;
- eval no worse.

### 4.2 Episodes: summaries, themes and people (FR15, FR17)

1. **Summaries for all 681**, built as `index --summaries` already does: 3 done, the rest waiting. Time 10 first: each sends up to 60,000 characters of transcript to the 14B model. That is close to its 16,384-token context (`RAGIO_LLM_CONTEXT`), so check that none is cut short. Then run the rest while the GPU is otherwise idle.
2. **Themes, people and places as data.** Store the summary's "Themes:" and "People:" lines as tables (`episode_themes`, `episode_people`), each item with the sentence that supports it. Join near-duplicate themes ("memory", "human memory") into one list, checked by the maintainer.
3. **Route questions to episodes first (FR15).** Measure on the eval set with and without routing.
4. **Who appears with whom:** person-to-episode links from voices (who speaks) and from summaries (who is mentioned). This is the knowledge graph FR17 names.

Exit: summaries for every episode; eval with routing at least as good as without.

### 4.3 Passages and vectors (FR14)

1. **Compare embedding models** that run in Ollama on this machine, against `nomic-embed-text`. Each goes in a scratch collection and is measured on the eval set; keep the current model unless another wins on hit@5. About 7 minutes per model to embed.
2. **Window size and what a window embeds:** 220 words, at most 120 s, with names, sounds and section lines. Measure each change on the eval set, one at a time.
3. **Coordinates for a map.** Compute 2-D coordinates for episodes (the mean of their window vectors, or their summary's vector) and for passages. Start with PCA in numpy (no new dependency), and only reach for UMAP if PCA's map doesn't separate topics; that would add a dependency and need an ADR. `ragio map` recomputes them after `index` and stores them in `data/`.
4. **Topics:** k-means over passage vectors. The local model names each cluster from its most central passages, and the maintainer checks the names. A passage's topic becomes a filter in search and a colour on the map.

Exit: the eval baseline holds or improves; coordinates and topics exist for every passage.

### 4.4 Explore in the web app

Each view reads new GET endpoints that only read. Naming a voice from the page is the one write, guarded as ADR 0004's endpoints are (loopback, header, Origin), and it needs its own ADR. Every view is built on the invented test corpus (`tests/corpus.py`) and checked by hand in a browser, desktop light and mobile dark, with screenshots in `docs/assets/ui/`.

1. **People:**
   - everyone named in the archive, with talk time, episodes and the years they appear;
   - a person's page: a timeline of their appearances across the years, the moments they speak (each plays), who they appear with, and where each name came from (introduction, reader, model, voice match, with its score);
   - roles and unnamed voices listed apart, never mixed in with names.
2. **Voices in the episode:**
   - in the existing score, a lane per person rather than per split voice;
   - a "maybe the same as Voice 12" prompt the reader can accept or reject;
   - "also heard in 37 episodes" for a recognised staff voice;
   - names and roles editable in place, through the guarded write.
3. **Map:**
   - the archive as a map of episodes, coloured by year or topic, zooming into passages;
   - search results and the notebook's saved moments light up on it;
   - every point opens the episode at its moment;
   - a table view lists the same points.
4. **Sound and time across the years:**
   - music's share of each year's audio;
   - sponsor-message minutes per year, phone-quality share per year, and the most common sounds;
   - clicking a bar lists the moments behind it.

   These are small charts with one axis each: years along the bottom, one measure each.
5. **Topics through the years:** the topics from 4.3 by year, as small multiples or a stream. Each opens its passages.

Exit: each view works on the test corpus and on the real archive, passes the UI's static checks in `tests/ui/`, and is in the feature catalog with screenshots.

## 5. Order, cost and what runs where

| Step | Runs on | Estimated time | Needs |
| --- | --- | --- | --- |
| 4.0.1–4.0.2 redo check, `--redo` | CPU | under an hour of work | — |
| 4.0.3 eval set | agent drafts, maintainer checks | an hour or two of checking | — |
| 4.0.4 voice truth set | maintainer listens | about an hour per episode | — |
| 4.1.1–4.1.2 join and split voices | CPU, cached scans | about half an hour for the archive (estimate from § 2: 17 s for 8 h of audio) | truth set |
| 4.1.4 model names | GPU, 14B model | time 10 episodes first | GPU idle |
| 4.1.5 reference prints | CPU | minutes | the maintainer's decision, an ADR |
| 4.1.6 roles | GPU, 14B model | time 10 episodes first | GPU idle |
| 4.1.8, 4.3 re-index or re-embed | GPU, embedding model | about 7 minutes a pass | eval set |
| 4.2.1 summaries | GPU, 14B model | time 10 episodes first | GPU idle |
| 4.3.3–4.3.4 map and topics | CPU | minutes | index |
| 4.4 views | — | one PR per view | the data each reads |

Phases 4.1 and 4.2 can run side by side: one uses the CPU and the cached scans, the other the GPU. Each view in 4.4 can start once its data exists. The people view needs only 4.1, the map only 4.3.

## 6. Decisions for the maintainer

1. Recognising people across episodes (4.1.5): no prints, prints of the show's own people only (recommended), or prints of everyone.
2. Whether the page may write names and merges (4.4.2), with a guarded endpoint and an ADR, or whether that stays in the CLI (`speakers --name`).
3. The exit targets for 4.1 and 4.3, once Phase 0's baseline is in.
4. Whether a new dependency is acceptable for the map (UMAP), if PCA is not enough.
5. Which of the proposed features below to add to the catalog, and in which order.

## 7. Proposed features (added to `features/features.yml` and the PRD only when approved)

| Proposed | What it does | Builds on |
| --- | --- | --- |
| Archive audit | `ragio audit` and a Pipeline section with the numbers in § 1 | RAGIO-024 |
| Re-transcribe an episode | `transcribe --redo <id>`: clears search entries and stale context | RAGIO-002, RAGIO-014 |
| One voice per person | Join and split voices within an episode with transient prints | RAGIO-014 |
| Show staff by voice | Reference prints of the show's own people, matches stored with their score | RAGIO-014, ADR to come |
| Voice roles | A described role, with evidence, for unnamed voices | RAGIO-014 |
| Episode themes and people | Summaries for every episode, themes and people as data | RAGIO-004, RAGIO-011, RAGIO-013 |
| People view | People, their appearances and who they appear with | RAGIO-013 |
| Map view | Episodes and passages on a map, by year or topic | RAGIO-009 |
| Sound and time view | Music, sponsors, phone audio and sounds by year | RAGIO-023 |
