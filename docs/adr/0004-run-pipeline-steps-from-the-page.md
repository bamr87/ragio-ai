# ADR 0004 — Record every pipeline run in SQLite, and let the page start and stop steps

- **Status**: proposed
- **Date**: 2026-12-21
- **Deciders**: repo owner (by merging), proposed by an agent
- **Related**: PRD FR13, FR26, FR27; [DESIGN.md](../../DESIGN.md) § 4, § 6, § 6.1; RAGIO-024

## Context

Taking the archive through the pipeline takes days: on a CPU, transcription runs at about four times real time, and the archive holds about 500 hours of audio. Until now, progress was visible only as counts per status (`python -m ragio status`, the Episodes view). Nothing said what was running, which episode it was on, how fast it went, or when it would finish. Every step had to be started from a terminal, with flags read from `--help`.

The server had no endpoint that changed anything. DESIGN.md counted that as a strength: with nothing to change, there was no cross-site request to guard against. A page that starts steps ends that, so the decision needs a record.

A run is started in one of three places: a terminal, a timer (such as a systemd unit that makes new transcripts searchable), or the page. Whatever the page shows has to cover all three.

## Decision

**Every step records itself.** A `jobs` table in the same SQLite file holds one row per run of a step (`ragio/jobs.py`, `track`). Each row holds:

- what the step was asked to do;
- how many episodes it took on, and how many are done or failed;
- the episode it is on now;
- the seconds of audio finished and the seconds spent on them, which give the speed;
- where it was started (`RAGIO_JOB_ORIGIN`: terminal, timer or page);
- its pid, with the host and pid namespace that pid belongs to;
- a heartbeat every 10 seconds.

The six stages, episode summaries and the new `python -m ragio update` (chunk, then context, then index) all record themselves. A run ends as `done`, `failed` (with the reason), or `stopped` (Ctrl-C, or SIGTERM, which the CLI turns into an orderly unwind).

Recording never stops the work: a write that fails because the database is busy is logged and skipped.

**A run that dies without saying so is `lost`.** The server can see a process with the same host and pid namespace through `/proc`, and its own children directly. For those it checks that the process is still there. Otherwise it relies on the heartbeat, and a run silent for 10 minutes is `lost`. That limit is long on purpose: an audio-scan model call holds the GIL, which stalls the heartbeat thread for minutes.

**Transcripts appearing with no transcription recorded mean a run the page cannot see.** That is a run started before runs were recorded, or by an older copy of the code. The page says so, and refuses to start a second transcription beside it.

**The page starts a step as a child process.** `POST /api/jobs {stage, options}` checks the options against the step's own (`jobs.STEPS`) and turns them into its command-line flags. It then runs `python -m ragio <step> <flags>` in a session of its own, so the step outlives a server restart. The server makes the row first, `starting`, and passes its id (`RAGIO_JOB_ID`); the step takes that row when it begins. The output goes to `data/jobs/<id>-<step>.log`, and `GET /api/jobs/{id}/log` serves its last lines.

These rules decide when a step may start:

- Only one run of a step at a time.
- `index` and `context` wait for each other, so the index never takes an episode whose speakers are half written.
- `update` waits for any run of the steps it contains.
- A run in progress anywhere counts, wherever it was started.

**Only a run the page started can be stopped from the page.** `POST /api/jobs/{id}/stop` sends SIGTERM to the step's process group. If the step has not ended 15 seconds later, the server kills the group and records the run as stopped. The step may be stuck inside one model call, and Python answers a signal only between bytecodes. A kill loses at most the episode in progress: what is finished is committed, and the transcript and scan caches are written to a temporary name and renamed.

Runs started in a terminal or by a timer are stopped there. The page shows their pid.

**The two POSTs answer only the page.** A request must meet all of these:

- `RAGIO_JOBS` is on (the default).
- The request's host is `localhost`, `127.0.0.1` or `::1`. A server started with `--host 0.0.0.0` still shows the pipeline to other machines but does not let them run it, and a DNS-rebinding page, whose Host is its own name, is refused.
- The request carries `X-Ragio-Control: 1`. Another site can send that header only after a CORS preflight, which this server never grants.
- Any `Origin` it sends is the server's own.

Everything else stays read-only.

## Consequences

**Positive**

- One view answers the questions the terminal could not: what is running, what episode it is on, how fast, and when the archive will be done. It covers runs started anywhere.
- Every option a step takes can be set on the page, which also shows the command that runs. The command line stays the one way to run a step; the page runs the same command.
- `python -m ragio status` prints the runs in progress too.
- A stopped step leaves no half-written transcript.

**Negative**

- The server now has endpoints that change state, and so a cross-site surface. It is closed by the checks above. A local program that can already run commands as the user can also call these endpoints, as it always could run the steps itself.
- A heartbeat stalled by a long model call makes a run look quiet. The page shows how long it has been quiet. Only a process the server cannot see is ever declared lost, after 10 minutes.
- Transcription speed is measured from files when no transcription is recorded. The feed's episode lengths leave out the ads, so the server scales them by the ratio measured on the episodes whose audio has been scanned.

## Alternatives considered

- **A task queue (Celery, RQ, Huey)** — needs a broker or a worker process for one researcher on one machine. SQLite and a child process cover it.
- **Running steps in the server's own threads** — a transcription would share the server's memory and GIL. It would also die with a `--reload`, and a crash in a model would take the API down with it.
- **systemd units started by the server** — Linux-only, and they belong to the machine, not to the repo.
- **No Stop button, only progress** — a step started by mistake from the page would then have to be found and killed by hand.

## Supersedes / Superseded by

- Supersedes: none
- Superseded by: none
