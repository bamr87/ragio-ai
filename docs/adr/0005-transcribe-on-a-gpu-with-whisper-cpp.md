# ADR 0005 — Transcribe on a GPU with whisper.cpp, large-v3-turbo by default

- **Status**: proposed
- **Date**: 2026-12-21
- **Deciders**: repo owner (chose turbo; by merging), proposed by an agent
- **Related**: PRD FR3, NFR1; [DESIGN.md](../../DESIGN.md) § 7; [README](../../README.md#transcribing-on-a-gpu); RAGIO-002, RAGIO-025

## Context

Transcription is the long step. faster-whisper large-v3 (int8) on four threads of a 16-core desktop CPU (Ryzen 9 9950X3D2) runs at about 4.4 times real time, so the 500-odd hours of the archive take about five days. More CPU does not help: twelve threads were about 1.3 times faster than four, and three copies at once got through about 1.5 times what one did, most likely because they share the memory bus.

The machine has a GPU, an AMD Radeon RX 9070 XT (16 GB), that ragio could not use. faster-whisper's engine, CTranslate2, runs on NVIDIA GPUs only. Using PyTorch on AMD needs a ROCm install measured in gigabytes. whisper.cpp runs Whisper on any GPU with a Vulkan driver, and the Mesa driver that every Linux desktop already has is one. The same code builds for CUDA, and for Metal on a Mac.

Measured on that card, on minutes 10 to 20 of one episode that faster-whisper had already transcribed (whisper.cpp built with `-DGGML_VULKAN=ON`, Mesa 26.2; times include loading the model):

| whisper.cpp settings | Speed | Words that differ from faster-whisper large-v3 | Words in lines with no punctuation | Word starts within 0.5 s of faster-whisper's |
|---|---|---|---|---|
| large-v3, flash attention on (the default) | 12.8× | 5.2% | 10% | no word alignment |
| large-v3, word alignment, carried prompt | 9.1× | 5.0% | 1% | 98% (after a steady 0.24 s) |
| large-v3-turbo, word alignment, carried prompt | 36× | 6.1% | 0% | 96% (after a steady 0.32 s) |

"Differ" counts the word edits between two machine transcripts; it says how alike they are, not which one is right. No hand-checked transcript was available.

## Decision

**A third transcription backend, `whispercpp`**, runs whisper.cpp's `whisper-cli` once per episode (`ragio/transcribe.py`). The program and the model files are named by settings (`RAGIO_WHISPERCPP_BIN`, `_MODEL`, `_VAD_MODEL`), because neither comes from pip: the README shows how to build and fetch them. ffmpeg decodes the audio to a 16 kHz WAV first, as for faster-whisper, so every backend reads the same samples.

**large-v3-turbo is the default model for that backend.** It runs four times faster than large-v3 on the same card, for about one more word in a hundred that differs. The repo owner chose it. faster-whisper's default stays large-v3.

**whisper.cpp is asked for what faster-whisper is asked for.** That means beam search of 5, Silero voice detection, and word timings. Four of whisper.cpp's behaviours shape the command:

- It drops word alignment (`-dtw`) without a word whenever flash attention is on, so ragio turns flash attention off (`-nfa`). That costs about 30% of the speed (12.8× to 9.1× with large-v3).
- Without context from the window before, a tenth of the words came out with no punctuation or capitals. A context of zero (`-mc 0`) also drops any prompt. So ragio carries a short punctuated prompt into every window (`--carry-initial-prompt`), with a context exactly one token longer than the prompt. That leaves no room for text from the window before, which is what faster-whisper's `condition_on_previous_text=False` does.
- With voice detection on, segment times and aligned token times come back on the audio's clock. Each token's own `offsets` do not: they stay on a clock with the silences cut out, 43 s late after ten minutes. Word times therefore come only from the alignment.
- Its voice detection cuts far tighter by default than faster-whisper's. It cuts every silence over 100 ms, drops speech shorter than 250 ms and pads what it keeps by 30 ms. faster-whisper cuts only at 2 s of silence, keeps any speech and pads by 400 ms. On the whole of one 15-minute episode, whisper.cpp's defaults dropped four sentences from an accented speaker, 51 words. So ragio passes faster-whisper's settings (`-vspd 0 -vsd 2000 -vp 400`). With them all four came back, and 95.7% of faster-whisper's words were matched in order, against 93.2%; they also skipped one German question the defaults had transcribed. With one run each, on a card shared with another transcription, they ran at 38.5× against 42.3×: too few runs to call it a difference.

**Word times are moved 0.32 s earlier** (`RAGIO_WHISPERCPP_SHIFT`), the steady difference measured against faster-whisper's. That keeps old and new transcripts on one clock, and a clip that starts early beats one that clips the first word. A segment with any unaligned word gets no words at all, never guessed ones.

**Each run takes the next episode no one else has.** Before each episode, a transcribe run checks that the episode is still waiting and that no other live run is on it (from the `jobs` table, ADR 0004). A GPU run and a CPU run can then share the queue.

## Consequences

- The archive mixes models: episodes transcribed before keep faster-whisper large-v3, new ones get whisper.cpp large-v3-turbo. Each transcript's `model` field records which one made it (`whisper.cpp/ggml-large-v3-turbo`). Re-transcribing an episode means deleting its transcript JSON and setting it back to `downloaded`.
- The remaining archive takes hours, not days: about 12 h for the 420 hours left on the machine above, against about 4 days on its CPU.
- whisper.cpp is a program to build outside pip, so ragio checks it up front: a run without the program or its model fails before it touches an episode, and says which setting to fix.
- The GPU is shared with Ollama. The measurements ran while Ollama held an 8B model (5.3 GB) on the card. With a 14B answer model loaded as well, 16 GB may not be enough. GPU memory was not measured while Whisper ran.
- The 0.32 s offset was measured on one stretch of one episode with one model. Another model needs its own value (0.24 s for large-v3).
- whisper.cpp prints that RADV is "not a conformant Vulkan implementation". That is the driver's own notice, and it did not change the results.

## Alternatives considered

- **CTranslate2 (faster-whisper) built for ROCm**: it would keep one engine and code path, but it needs ROCm, a several-gigabyte install the machine does not have, and a CTranslate2 build for it. Not tried.
- **PyTorch (openai-whisper or transformers) on ROCm**: the same install. Not tried.
- **large-v3 on whisper.cpp**: the model the archive was started with, at 9.1× (about two days for the rest). The repo owner preferred turbo's speed.
- **Rough token times, without alignment**: 12.8× instead of 9.1× for large-v3, but 16% of word starts were more than half a second off once moved back to the audio's clock, too loose for the read-along.
- **More CPU copies**: measured above; the memory bus, not the cores, is the limit.

## Supersedes / Superseded by

Supersedes nothing. Superseded by nothing yet.
