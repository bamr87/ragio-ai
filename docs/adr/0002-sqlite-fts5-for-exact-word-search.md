# ADR 0002 — SQLite FTS5 for exact-word search

- **Status**: proposed
- **Date**: 2026-12-18
- **Deciders**: the maintainers
- **Related**: PRD FR23 and NFR1, feature RAGIO-021, issue #23, `ragio/db.py`, `ragio/textsearch.py`

## Context

The only search was `rag.search`: hybrid retrieval in Qdrant, which embeds the query through Ollama. It finds passages by meaning, and it answers nothing when either service is down, which on a laptop is most of the time the UI is open. It also cannot answer the plainest question a transcript archive gets, "where did they say this exact phrase?", because a fused dense and sparse score has no notion of a phrase, a prefix or an excluded word.

Qdrant already holds BM25 sparse vectors for every window, so one option was to query those alone. That still needs Qdrant running and fastembed loaded, gives ranking but no phrase or exclusion operators and no highlighting, and keeps the full text out of reach: Qdrant stores vectors and a light payload, and SQLite holds every window's text (DESIGN.md § 4).

## Decision

Exact-word search runs in SQLite, on an FTS5 index over the retrieval windows.

- `ragio/db.py` creates `windows_fts`, an **external-content** FTS5 table over `windows.text` (`content='windows'`), so the text is stored once. Three triggers on `windows` (insert, delete, update) keep the index in step with every writer: `ragio chunk` today, and any later stage or manual repair.
- The tokenizer is `porter unicode61 remove_diacritics 2`: words match by stem and without accents.
- The index is created once per database. `PRAGMA user_version` records that it exists and holds every window (`FTS_VERSION = 1`); the first connection to a database chunked before this change creates the index and fills it with FTS5's `rebuild`. `python -m ragio find --rebuild` runs the same `rebuild` on demand.
- The index unit is the **window** (~220 words), not the Whisper segment: words in a query only have to share a passage, and a phrase is found when Whisper split it across two segments. `ragio/textsearch.py` then narrows each hit to the segment its first match falls in (a window's text is its segments' texts joined by one space), which is where the hit's timestamp comes from.
- `textsearch.parse_query` turns what a person types into a MATCH expression in which every term is a quoted string, so punctuation can never be read as FTS5 syntax.
- A SQLite built without FTS5 keeps working: the pipeline tables are created as before, the missing module is logged once, and `GET /api/find` answers 501 with the reason.

## Consequences

**Positive**

- Search by words works with Qdrant and Ollama off, from the file the user already has. It adds no service, no dependency and no network call (NFR1).
- Phrases, prefixes, `OR` and exclusions, with highlighted snippets and timestamps to the segment. On a synthetic corpus the size of the archive (26k windows, 490k segments) a typical query answers in about 30 ms.
- The index cannot drift from the windows: it changes in the same transaction as they do.
- A second, independent route to the evidence: when a by-meaning result looks wrong, the exact words can be checked.

**Negative**

- The schema gains a virtual table, its shadow tables and three triggers, and the database file grows by the index itself (terms and their positions; the text is not stored twice).
- Windows overlap by one segment, so a mention in the shared segment matches both windows. Hits are de-duplicated by segment, but the per-episode count is of passages, not utterances, and can be one too high per such mention.
- An external-content index is keyed by `rowid`, and `windows` has no `INTEGER PRIMARY KEY`, so a `VACUUM` may renumber rows and leave the index pointing at the wrong ones. Nothing in the pipeline runs `VACUUM`; after a manual one, run `python -m ragio find --rebuild`.
- Porter stemming is English-only and occasionally over-eager; an exact-case, exact-form match is not offered.
- Two search paths to explain. The UI names them "Exact words" and "By meaning" and says which one needs the vector stack.

## Alternatives considered

- **Qdrant's BM25 sparse vectors only** — needs Qdrant up, and has no phrase, prefix or exclusion operators and no snippets.
- **`LIKE '%…%'` over `windows.text`** — no dependency at all, but a full scan per query, no ranking, no stemming and no word boundaries ("art" finds "part").
- **Indexing Whisper segments instead of windows** — exact timestamps for free, but a phrase split across two segments is missed and a two-word query almost never finds both words in one row.
- **A standalone FTS5 table with its own copy of the text** — immune to `VACUUM`, but doubles the text, and deleting an episode's rows needs a scan of an unindexed column per row.
- **A search service (Tantivy, Meilisearch, Elasticsearch)** — better ranking and typo tolerance, and one more process to install and keep running, against the single-machine, one-file spirit of DESIGN.md § 12.

## Supersedes / Superseded by

- Supersedes: none
- Superseded by: none
