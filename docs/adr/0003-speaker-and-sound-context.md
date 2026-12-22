# ADR 0003 — Speakers and sounds from small local models, as a layer beside the transcript

- **Status**: proposed
- **Date**: 2026-12-20
- **Deciders**: repo owner (by merging), proposed by an agent
- **Related**: PRD FR18, FR25; [DESIGN.md](../../DESIGN.md) § 4, § 6.1; RAGIO-014, RAGIO-023

## Context

Radiolab is made of voices, music and sound, and the transcript keeps only the words. A reader cannot see who is speaking, an answer cannot say who said what, and a stretch of music is a gap. DESIGN.md named WhisperX/pyannote for diarization, which brings PyTorch (over 2 GB) and a gated model that needs a Hugging Face account. The pipeline runs on a CPU as often as on a GPU, and transcribing the archive already takes days, so whatever is added must be cheap, optional and possible to run later.

## Decision

A separate stage, `python -m ragio context`, listens to each transcribed episode once.

- **Models** run on the CPU through `sherpa-onnx`: pyannote segmentation 3.0 and NeMo TitaNet-Small for who speaks when, CED-small (AudioSet) for what is heard. They are fetched once into `data/models/` from the sherpa-onnx releases and checked against a SHA-256 pinned in `ragio/audioscan.py`. Phone-quality audio needs no model: a telephone line carries nothing above about 3.4 kHz, and the drop is measured.
- **Listening and deciding are separate.** `ragio/audioscan.py` caches raw measurements in `data/context/<id>.json`; `ragio/context.py` derives speakers, utterances and spans from them and the word timings, so a rule can change without listening again.
- **It is a layer, not a pipeline status.** Results go to their own tables (`speakers`, `utterances`, `context_spans`, `context_runs`). An episode without them reads, searches and answers as before. Windows keep their boundaries and point ids; `index` embeds an episode again once its context is new.
- **A voice is not a name.** A speaker is "Voice 3" until the episode names them in words, a local LLM points to a sentence that does (opt-in, shown with a question mark), or the reader types the name. The evidence is stored and shown. Voice fingerprints group turns within one episode and are then dropped: nothing recognises a person across episodes.

## Consequences

**Positive**

- Speakers and sound reach the reader, the downloads, the embeddings, the prompt and the source cards from one place.
- About 13× realtime on 4 CPU threads (Ryzen 9 9950X3D, transcription running beside it), about 35 hours for the archive, and it can run at any time after transcription.

**Negative**

- It is an estimate. One person can appear as two voices (they are joined once both have the same name), short interjections get voices of their own, and a change of voice can be a word off.
- Sound labels are a hand-picked part of AudioSet, because the rest was wrong too often on this show. Quiet or unusual sounds are missed.
- One more network fetch, once, at first use. The constitution's local-first rule (and NFR1) allows only the feed and the MP3s; Whisper's weights already went beyond its wording and these models do too. Accepting this ADR needs an amendment that allows a one-time fetch of model weights.
- Embedding more than the words costs a little of what finds the words. Measured on 263 windows of 6 episodes, dense vectors only:

  | Embedded text | A window found by some of its words (top 8, 436 queries) | "What does NAME say?" (top 5 with that speaker, 18 names) |
  | --- | --- | --- |
  | Words alone (before) | 0.54 | 0.19 |
  | Names, sounds and section above the words (**chosen**) | 0.51 (−0.02 ± 0.03) | 0.49 |
  | A name on every turn | 0.49–0.51 | 0.51–0.57 |

  Sounds stay hard to find by meaning (0.09 of the top 5 for "laughter can be heard" and the like, 0 before). `python -m ragio eval` could not judge this: `eval/questions.jsonl` has no golden questions yet.

## Alternatives considered

- **WhisperX / pyannote.audio** — PyTorch, and a gated model behind an account.
- **A larger audio-language model for every minute** (Qwen2-Audio) — hours per episode, and prose instead of times. It stays the tool for a question about one clip.
- **A `speaker` column on `segments`** — a Whisper segment often holds two people.
- **Recognising the hosts by voice across episodes** — would name more turns, at the price of storing voiceprints of real people.

## Supersedes / Superseded by

- Supersedes: none
- Superseded by: none
