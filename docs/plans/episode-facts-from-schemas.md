# Plan: episode facts from schemas that inherit

> A proposed plan for collecting structured facts about every episode (its type, its sponsors, its credits, and what each type of episode carries) from schema files that apply by rule and inherit from one another, so that all episodes can be queried, organised and grouped by those facts in the web app and for analytics, with every value traceable to the moment or feed field it came from.

- **Goal**: query, organise and group every episode by the structured data elements they share (type, show, series, sponsor, year, people, places, length, sound), both in the web app and for analytics, from facts that are complete, consistent enough to group on, and open about where each came from.
- **Status**: proposed, 2026-12-22, by an agent for the maintainer. Nothing here is a requirement or a feature until the maintainer approves it ([constitution](../constitution.md) § 4).
- **Progress**: the first step of § 3.0.3 and § 3.2.4, repeated and inserted material, is built as RAGIO-026 ([ADR 0006](../adr/0006-leave-inserted-material-out-of-search.md)), with decision 3 taken as recommended. It tells the two kinds apart by era across the archive, not by year spread (see the ADR).
- **Measured on**: the 626 indexed episodes on that date. The 55 being re-transcribed are left out.
- **Related**:
  - RAGIO-023 (sponsor messages and credits, found today by their opening words);
  - RAGIO-013 and FR17 (the people and themes graph);
  - [the plan to explore the archive](explore-the-archive.md), whose themes, people and roles (§ 4.1, 4.2) would become facts in this store;
  - [ADR 0003](../adr/0003-speaker-and-sound-context.md), [ADR 0004](../adr/0004-run-pipeline-steps-from-the-page.md).

## 1. What the data says now

| What | Measured | What it means |
| --- | --- | --- |
| Sponsor messages | 1,555 in 603 episodes, found by words like "Radiolab is supported by"; the sponsor is not stored | The spans exist; their content does not |
| Ads inserted at download | 1,103 of them share the same opening words across 5+ years up to 2026. One AT&T ad for a Samsung Galaxy Z Fold appears 559 times, including in episodes from 2005–2009 | Most "sponsors" belong to December 2026, when the files were downloaded, not to the episode |
| Inserted material outside them | 13.8 h more of lines repeated across 10+ episodes and 2007–2026: ads that never say "supported by" (Odoo, Wise), the membership drive, the 25th-anniversary appeal | It is chunked, embedded and searchable as if it were the episode, so an answer can cite an ad |
| Where inserted ads sit | 457 at the start, 634 in the middle, 12 at the end | Ad slots, not production |
| The episodes' own sponsors | National Science Foundation, 2004–2015; Alfred P. Sloan Foundation, 2008–2023; Simons Foundation's Science Sandbox, 2016–2023; Casper, 2016–2019; Corporation for Public Broadcasting; New York Community Trust, 2024 on | A real history, hidden under the inserted ads. Names need resolving ("Alford P." is Alfred P. Sloan) |
| Types in titles | 555 of 681 plain. Radiolab Presents 15, series parts 37 ("Border Trilogy Part 3"), bonus 8, mixtape 6, update 5, live 1, from the archives 1 | A title says little about what an episode is |
| Types in descriptions | "originally aired" 18, "series" 86, "presents" 12, "update" 25 | Descriptions say more, loosely |
| Other shows in the feed | More Perfect, Terrestrials, Dolly Parton's America, The Other Latif | An episode's show is not always Radiolab |
| Length | 87 episodes under 20 minutes, most 20–60 | Shorts can be told by length, among other things |
| The feed | The catalog keeps title, description, link, duration and date. Fields like iTunes' episode type, season and episode number are dropped | Some facts are in the feed already |

## 2. The design

### 2.1 Schemas are files that inherit

A schema is a YAML file in `schemas/`, committed: a schema is not content. It says which fields to collect, their types, and how each is found. A schema applies to an episode by a rule. It may **extend** one parent and mix in **traits**; its fields merge with theirs. A child may narrow what it inherits (make a field required, shrink a list of choices) but never widen it. Loading checks the whole tree, and CI rejects a schema that conflicts with its parent.

```yaml
id: sponsorship
version: 1
title: Sponsorship
applies_to: all                # every episode
scope: span                    # each value belongs to a stretch of audio, not the whole episode
fields:
  sponsor:   {type: entity, kind: organization, required: true, facet: true}
  kind:      {enum: [underwriting, advertisement, house-promo, membership-appeal], facet: true}
  origin:    {enum: [as-produced, inserted-at-download], required: true, facet: true}
  placement: {enum: [pre-roll, mid-roll, post-roll, in-credits], facet: true}
  read_by:   {type: entity, kind: person, facet: true}   # a host-read spot or a produced one
  offer:     {type: text}                                # free text: shown, never grouped
  seconds:   {type: number, measure: seconds}            # the span's length, to add up
find:
  - spans: section/Sponsor message                # from the scan (RAGIO-023)
  - spans: repeated-across-episodes                # § 3.0.3
  - rule: supported-by-phrase                      # "supported by X": the sponsor
  - model: prompts/sponsorship.md                  # what rules leave open, as suggestions
```

The tree this plan proposes, with the facts each node adds:

```text
episode                         applies to all: show, types, feed fields, length
├── sponsorship  (span)         applies to all: sponsor, kind, origin, placement, read by, offer
├── credits      (span)         applies to all: staff and roles, funders
└── by type (an episode can have several)
    ├── feature                 the default
    ├── short                   (no extra fields yet)
    ├── rerun                   original episode, original date, what was added
    │   └── update              the episode it follows up, what is new
    ├── series part             series, part, of how many
    ├── presents                partner show, partner organisation, host
    │   └── spin-off            show (More Perfect, Terrestrials…), season
    ├── live                    venue, city, date recorded, performers
    └── mixtape                 pieces of music: title, artist, start and end
traits, mixed in where they fit: has-guests (name, affiliation, field),
                                 has-places (place, kind), cites-studies (study, year, where said)
```

**Types are facts too.** They're found from the title, the description, the feed's episode type, the length, the transcript, and as a last resort the model. Each type carries its evidence. Which schemas apply is worked out again whenever an episode's types change. So a new rule that finds 30 more reruns brings the `rerun` schema to those 30 without anything else changing.

**Versions keep it dynamic.** Every value records the schema version that made it. Changing a schema bumps its version, and values made under the old one show as stale. `ragio facts --schema sponsorship` then fills only what is stale or missing. Adding a schema is a file and a run. The new schema's dry run lists the episodes it would apply to, and why, before anything is written.

### 2.2 Values: a fact store with provenance

Two new tables, both in `data/` (never committed):
- **`facts`:** one row per value. It holds the episode and, for span facts, the start and end; the schema, its version and the field; the value as JSON; the evidence (a quoted line with its time, or a feed field); the source (`feed`, `rule`, `repeat`, `model`, `reader`), with the rule's id or the model and prompt version; a confidence; a status (`suggested`, `confirmed`, `rejected`); and the run that made it. A changed value is a new row that supersedes the old one, so history is kept. A value the reader confirmed is never overwritten by a run.
- **`entities`:** organisations, people and places, with their aliases ("Alford P." and "the Sloan Foundation" both point to the Alfred P. Sloan Foundation). People link to the voices of the explore plan (§ 4.1) when one is known.

### 2.3 Transparency, as rules

- **Every value shows its evidence and how it was made.** The evidence plays (a moment) or quotes (a feed field), and the label says how: rule, repeat, model with prompt version, or reader.
- **Every episode shows which schemas apply and why:** "rerun, because its description says 'originally aired 2008', so the rerun schema applies".
- **A model's values are suggestions, marked with a question mark,** until the reader confirms them. A schema's model values lose the mark only once their measured precision on the check set (§ 3.0.1) passes a bar the maintainer sets.
- **Inserted material is labelled, not hidden.** The transcript still shows it, marked "inserted at download". What changes is that retrieval and answers leave it out (§ 3.2.4).
- **Each schema shows its coverage:** how many episodes it applies to, how much is filled, how much is confirmed, and when it last ran.

### 2.4 Querying, grouping and analytics

This is what the facts are for. A schema declares how each field is used:
- **`facet: true`** for fields to filter and group by: types, show, series, sponsor, origin, year, people, places.
- **`measure: seconds`** or **`measure: count`** for fields to add up: minutes of sponsor messages, music, a guest's talk time, the number of sponsors.

A field becomes a facet only when its values come from a closed list or from `entities`. Free text can't be grouped, so "the Sloan Foundation" and "Alfred P. Sloan Foundation" must already be one entity.

- **One table to query.** After each `ragio facts` run, `episode_facets` is rebuilt in SQLite. It holds one row per episode, facet and value: a rerun of a live show has two type rows, and an episode with three sponsors has three sponsor rows. Every filter and grouping reads it, so a query over 681 episodes is a single SQLite query, with no new database.
- **Inheritance counts in queries.** Asking for `presents` also finds `spin-off` episodes, because `spin-off` extends `presents`. Asking for `rerun` finds updates. The schema tree is the hierarchy you group by.
- **One query, three ways in.** A query has filters (field, operator, value), up to two group-by facets, optionally by year, and a measure. The same query runs:
  - from `ragio query` in the terminal, as a table, CSV or JSON;
  - from a read-only `GET /api/query` for the web app;
  - from a link: the page's URL carries the query, so a grouping can be bookmarked or saved to the notebook.
- **Every number opens its episodes.** A count, a cell or a bar lists the episodes behind it, and each fact behind them shows its evidence. Analytics stay traceable down to the moment.
- **Exports carry facts, not content.** For outside analysis, `ragio query --csv` writes episode ids, titles, dates, facts and time ranges, never transcript text or audio (NFR5). A fact's evidence is exported as its time range, not its words.
- **Coverage is part of every answer.** A grouping says how many of the matching episodes have the fact at all, and how many values are confirmed or only suggested. "Not known" is its own group, never left out silently.

Some questions this answers on day one, from the base schemas:
- the show's own sponsors by year and by episode type, apart from what was inserted at download;
- reruns and updates by year, and which episodes they repeat;
- series and their parts, in order;
- how long each type of episode runs, and how its length has changed over the years;
- the share of music, phone tape or sponsor time by type and by year (from RAGIO-023's spans, as measures).

## 3. Phases

### 3.0 Ground truth first

1. **A check set:** 30 episodes across the years and the types, with sponsorship and type checked by hand. An agent drafts the facts; the maintainer checks them. It measures every later step: precision, recall, and wrong values.
2. **Read the feed again, keeping everything.** Reading the feed is allowed (NFR1). Store each episode's whole feed entry as JSON, for provenance, and measure which fields actually carry types, seasons and episode numbers.
3. **Find repeated material across episodes.** Compare lines by their word shingles, so wording that drifts slightly still matches. Two kinds come out:
   - **Inserted at download:** repeated across five or more years, up to the newest episode, mostly at the start or in the middle.
   - **Recurring as produced:** repeated within an era only, such as credits, underwriting and the theme.

   Today's first pass, which matched only a message's opening words, already sorts 1,103 of 1,555 sponsor messages, and it runs in under a minute. Measure it on the check set.

Exit: the check set exists, and the repeat finder's precision and recall on it are known.

### 3.1 The registry and the store (an ADR)

1. **The loader and lint.** `schemas/` with a loader that resolves inheritance and traits and validates each schema's value shapes as a JSON Schema subset. CI runs the lint.
2. **Storage and the step.** The `facts` and `entities` tables, and a `ragio facts` step tracked as a run (ADR 0004) and shown on the Pipeline page.
3. **`ragio schemas`:** prints the tree, which episodes each schema applies to, its coverage and what is stale.
4. **The query layer (§ 2.4):** `episode_facets`, rebuilt after each run, with `ragio query`, `GET /api/query` and the URL form of a query. Inheritance-aware type filters, coverage and a "not known" group in every result.
5. **Offline tests,** on the invented corpus (`tests/corpus.py`):
   - inheritance and narrowing, and a conflicting schema rejected;
   - applicability changing with types;
   - a reader's value surviving a run, and stale values after a version bump;
   - a query for a parent type finding its children;
   - groupings that add up to their total, with "not known" counted;
   - an export holding no transcript text.

Exit: the tests pass, the lint runs in CI, and a query over the archive answers in well under a second.

### 3.2 The base schemas: episode, sponsorship, credits

1. **`episode`.** Types from rules (title markers, description phrases, length, feed fields), then the model for the rest, as suggestions. Measure on the check set.
2. **`sponsorship`.**
   - **Candidates:** the sponsor spans and the repeated spans.
   - **The sponsor:** from the "supported by X" phrase, which matches in 1,540 of 1,555 messages today. Its words need resolving to an entity.
   - **Kind, origin and placement:** by rules.
   - **Offer and reader:** by the model, as suggestions.

   Measure each field on the check set.
3. **`credits`.** Staff and their roles, and funders, from the credit spans. This feeds the explore plan's people work and its "show's own people" list (§ 4.1.5 there).
4. **Keep inserted material out of answers.** Mark inserted spans in the index, so that retrieval and `ask` leave them out, and re-index (about 7 minutes). Measure with `ragio eval` before and after, and count how many cited passages were ads before.

Exit: sponsorship and type facts for every episode, measured on the check set; inserted ads out of answers; eval no worse.

### 3.3 The type schemas

1. **`rerun` and `update`.** Link each to the episode it repeats or follows up. A rerun should share whole passages with its original. If so, the repeat finder (§ 3.0.3), run between pairs of episodes rather than across all of them, finds the original and the new material; this is untested. Measure it on the check set.
2. **`series part`, `presents`, `spin-off`, `live` and `mixtape`,** each with check-set rows of its own.
3. **The traits:** `has-guests`, `has-places`, `cites-studies`. Mostly the model, as suggestions with evidence. Measure a sample by hand.

Exit: each type schema measured on its check-set rows.

### 3.4 In the web app

Each view reads new GET endpoints that only read. Confirming or correcting a value from the page is a write, guarded as ADR 0004's endpoints are (loopback, header, Origin), and needs its own ADR. Each view comes with a table view, and every value or mark plays or opens its evidence.

1. **The Episodes explorer,** replacing today's list, which filters by title and pipeline stage only:
   - **Facets down the side,** each value with its count: type (as the schema tree, so a parent can be opened to its children), show, series, sponsor, origin, decade and year, people, places, length bands. Choosing values narrows the list, and every count updates.
   - **Group by any facet,** or two: episodes in sections by type, by series in part order, or by sponsor within each decade. Each section shows its count and total length.
   - **Sort** by date, length or any measure.
   - **The URL holds the query,** so a view can be bookmarked or saved to the notebook.
   - **Coverage on every facet:** how many episodes it is known for. "Not known" can be chosen like any other value.
2. **Analytics:**
   - a pivot of any two facets, or a facet against years, with a measure: episodes, minutes, sponsor messages, or a share;
   - beside it, one chart drawn from the same numbers: one axis, years along the bottom, small multiples rather than stacked colours;
   - every cell or bar opens the episodes behind it in the explorer;
   - ready-made views for the questions in § 2.4, of which sponsors over time is the first.
3. **Sponsors over time,** the first ready-made view:
   - one row per sponsor, with episodes along the years;
   - split by origin (as produced or inserted at download), and by episode type as small multiples;
   - every mark lists its sponsor messages, and each plays.

   Today's data already tells a story: science foundations underwrote the show as it was made, while what is inserted now is the same few ads in every episode, whatever its year.
4. **Facts on the episode page.** A panel grouped by schema, in inheritance order. Each value comes with its evidence and how it was made, and suggestions carry their question mark. A line says which schemas apply and why. Every value links to the explorer filtered by it: "all episodes with this sponsor".
5. **The schemas page.** The tree, each schema's fields and version, which fields are facets or measures, its coverage, what is stale, and the runs that filled it. Opening a schema lists its episodes in the explorer.
6. **Facts in search and ask.** The explorer's facets also filter search and ask: by type, sponsor, show or series. Answers can cite facts with their evidence, for example that an episode is a rerun, of which episode, and how the rerun says so.

Exit: each view works on the test corpus and the real archive, passes the UI's static checks, and is in the feature catalog with screenshots (desktop light, mobile dark).

### 3.5 Adding a schema later: an example

1. **The file.** To follow the Supreme Court cases in More Perfect, add `schemas/court-case.yml`, extending `spin-off`, with the fields case, year, decision and justices quoted.
2. **Lint.** `ragio schemas --lint` checks it against its parents.
3. **Dry run.** `ragio facts --schema court-case --dry-run` lists the episodes it applies to, and why: their show is More Perfect, by its evidence.
4. **Run it.** The Schemas page shows its coverage, and each episode page shows the new values with their evidence.

No code changes for a new schema unless it needs a new kind of rule.

## 4. Order and cost

| Step | Runs on | Estimated time | Needs |
| --- | --- | --- | --- |
| 3.0.1 check set | agent drafts, maintainer checks | a few hours of checking | — |
| 3.0.2 feed | network (feed only), CPU | minutes | — |
| 3.0.3 repeat finder | CPU | minutes (the first pass took under a minute) | — |
| 3.1 registry, store, query layer, tests | code | one or two PRs, with an ADR | — |
| 3.2 base schemas | CPU rules; GPU model for what rules leave | rules in minutes; time the model on 10 episodes first | GPU idle |
| 3.2.4 index without inserted material | GPU, embedding model | about 7 minutes | eval set (the explore plan's § 4.0.3) |
| 3.3 type schemas | mostly rules; model for traits | time on 10 episodes first | 3.2 |
| 3.4.1–3.4.2 explorer and analytics | — | one PR each | the query layer and the base schemas |
| 3.4.3–3.4.6 other views | — | one PR per view | the facts each reads |

## 5. Decisions for the maintainer

1. **The schema format:** YAML with a JSON Schema subset for value shapes, in a committed `schemas/` folder. Or another format.
2. **Showing model values:** whether they appear as marked suggestions before anyone confirms them (recommended), or only after.
3. **Inserted ads:** whether answers and retrieval leave them out by default (recommended), still labelled in the transcript.
4. **Whether to read the feed again** for the fields the catalog drops today.
5. **How far entities go:** organisations only at first, or people too. People overlap with the explore plan's voice work and its voiceprint decision.
6. **The bar for dropping the question mark:** the precision that model values must reach on the check set.
7. **Which fields are facets first:** the plan proposes type, show, series, sponsor, origin, year, people, places and length bands, with minutes and counts as measures.
8. **Exports for analytics:** whether `ragio query --csv` may leave the machine at all. It carries facts and time ranges, never transcript text or audio; even so, it stays personal research use (NFR5).

## 6. Proposed features (added to `features/features.yml` and the PRD only when approved)

| Proposed | What it does | Builds on |
| --- | --- | --- |
| Repeated and inserted material | Finds material repeated across episodes, labels what was inserted at download, and keeps it out of answers | RAGIO-023, RAGIO-005 |
| Schema registry and fact store | Schema files with inheritance and traits, versioned facts with evidence and provenance, `ragio facts` and `ragio schemas` | RAGIO-024 |
| Episode query | Facets and measures from the schemas, `episode_facets`, `ragio query` (table, CSV, JSON) and `GET /api/query`, inheritance-aware and with coverage | — |
| Episodes explorer | Facets with counts, group by one or two facets, sorting, queries in the URL | RAGIO-009 |
| Analytics | Pivots of facets against facets or years with a measure, one chart beside each, every number opening its episodes | RAGIO-009 |
| Episode types | Types as facts with evidence, deciding which schemas apply | RAGIO-001 |
| Sponsorship facts | Sponsor, kind, origin, placement, reader and offer for every sponsor message | RAGIO-023 |
| Type schemas | Rerun, update, series, presents, spin-off, live, mixtape, and the traits | — |
| Facts and schemas in the app | The facts panel, the schemas page, filters in search and ask | RAGIO-009 |
| Sponsors over time | Sponsors by year, origin and type | RAGIO-023 |
