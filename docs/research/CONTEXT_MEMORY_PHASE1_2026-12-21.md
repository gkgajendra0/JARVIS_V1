# Context memory, phase 1: JARVIS finds the evidence itself (21 Dec 2026)

Phase 0 result (owner run, 20 Dec, gold evidence supplied, 46 development
questions): Gemini 3.8 Live 43/46 (93.5%; 44/46 after a scorer fix), first
audio p50 0.89 s. Flash-Lite 45/46. Gate passed: the native voice model answers
correctly when the right note arrives before the question. Billing probe:
3.8 Live re-bills the whole session every turn (prompt tokens 4,472 → 6,594
over four turns; cached fixed at 2,048).

Phase 1 removes the gold note. The application-owned context engine searches
the owner's whole archive and builds the note itself; the voice model only
answers.

## What is new

- `src/jarvis/memory/context_engine.py`: deterministic search over the owner's
  own lines (one copy of repeated lines, at the latest date):
  - lexical lists over an in-memory SQLite FTS5 index: exact words, word stems
    (prefixes for Hinglish and Hindi endings) and a small table of everyday
    cross-language synonyms (language knowledge, not owner facts);
  - lines where the owner speaks about themselves, ranked as their own list for
    first-person questions, so many lines about other people cannot crowd them
    out;
  - the owner's previous turn, for follow-ups such as "aur uski battery?";
  - optional meaning search with the local Qwen3-Embedding-0.6B encoder
    (`jarvis.memory.retrieval_models.Qwen3EmbeddingEncoder`, same pinned
    revision as production);
  - weighted reciprocal-rank fusion (word, stem and synonym lists count once
    per line), then two hops from the best lines: the same project's latest
    lines and lines naming the same rare entity (corrections);
  - at most 10 lines in the note, oldest first, each with its date.
  Search takes under 2 ms per question on the fictional archives and under
  1 ms on a 20,000-line synthetic index (lexical part).
- Harder fictional archive (owners A and B): 25 and 20 look-alike lines (a
  neighbour's red Creta, Neha's anniversary, Papa's Alto, office Ladakh trip,
  someone else's bathroom work...) and 150 distinct everyday lines each. Unique
  owner lines: A 212, B 202 (was 37 and 34). No gold answer changed. Owner C
  (held out) is unchanged and still unused.
- Scorer: spoken numbers ("सत्रह"), ISO dates and ordinals count; "jankari"
  spelling; short Devanagari words match as whole words; A16 now refuses a
  wrong "kal". Replies are also checked (reported, not scored) for keeping the
  question's language.
- Answering rules (oracle prompt, to carry into production): name undecided
  options, combine both topics of a linked question, speak dates as words, use
  "kal" only for the real yesterday, answer in the question's language and
  script.
- Runner: `--evidence retrieved`, `--dense auto|on|off`, `--retrieval-only`
  (no provider call); the report shows, per failure, whether the search found
  every needed line, so retrieval misses and answering misses are separated.

## Lexical result (measured here, no model)

All needed lines found for **37/42** answerable development questions. The five
misses need meaning, not words: "gaadiyan" ↔ Jimny/Tigor/Classic (A01, A19),
"kya kaam karti hoon" ↔ "गणित पढ़ाती हूँ" (B10), "car" ↔ Creta (B16, B19). These
are what the Qwen3 encoder is for; it cannot be downloaded in the cloud
workspace, so the hybrid number comes from the owner's machine.

## Owner run

```powershell
& E:\Jarvis\Temp\context-oracle-launcher.ps1 -Commit <sha>
```

Defaults: Gemini 3.8 Live, retrieved evidence, meaning search only if the
Qwen3 model is already cached (`-Dense on` may download it, about 1.2 GB once;
`-Dense off` skips it). `-RetrievalOnly` runs the search alone with no Gemini
call. `-Evidence gold` repeats phase 0. `-BillingProbe` adds the probe.

Gate for phase 1: Live with retrieved evidence ≥ 90% on the development set,
and every failure explained (search miss vs answer miss).

## Owner runs (21 Dec)

| Run | Search | Live passed | Search complete |
| --- | --- | --- | --- |
| 5fe232d0, lexical only (Qwen3 not cached) | words | 42/46 (91.3%) | 37/42 |
| 5fe232d0, `-Dense on` (Qwen3 on CUDA) | words + meaning | 41/46 (89.1%; 42/46 after the A10 scorer fix) | 38/42 |

Meaning search fixed B10, B16, B19 but pushed the right lines out of the note
for A11 (a14) and B17 (b13, b14): every list was summed with equal weight, the
meaning list added 20 candidates to every question, and the note had 10 slots.
A01/A19 ("gaadiyan") failed both ways. Scorer: A10 refused "haven't"; the
language check read English "the" as Hinglish and Hindi replies with brand
names as English (both fixed; real misses were A14 and A18).

Changes after the runs:
- `EngineSettings` (defaults: 12 lines, meaning weight 0.7, meaning depth 10,
  everyday synonyms appended to the meaning query, hops at 0.8 of the best
  line) and a search-only settings sweep (`--sweep`, default in the launcher
  for retrieved evidence) that picks the settings with the most complete
  searches before the Live run; ties keep the default. The sweep tunes on the
  46 development questions, so the held-out owner remains the check against
  over-fitting.
- The note ends with the reply language decided from the question
  (`question_language`, all 63 questions classified correctly), instead of
  leaving the language to the model.
- Query embeddings and line embeddings are cached per text during a sweep.

## Third owner run (3b908033, sweep, Qwen3 on CUDA)

**Live 44/46 = 95.7%**, search complete 40/42. The sweep chose 10 lines,
meaning weight 0.5, meaning depth 10, no synonyms in the meaning query, hop
0.5; these are now the defaults. Remaining: A01 and A19 ("which/all of my
vehicles"): A01 named the sold Tigor as owned.

## Round 4: current facts and a scale check

- **Current facts.** "What do I have now" is a list question; searching old
  lines answers it badly at any archive size. The note now opens with the
  checked current facts about owned things, each with its status (owned, SOLD,
  corrected), as JARVIS's learning system holds them. In this test they are
  written by hand from the owner's own mentions (`CURRENT_FACTS` in
  `stories.py`, with source ids); extracting them automatically is the
  per-session learning phase. `--no-facts` (launcher `-NoFacts`) measures
  without them. Lexical search with facts: 41/42 complete (B10 still needs
  meaning).
- **Scale check** (`--scale N`, launcher default 20,000): each development
  owner's archive gets N more unique lines, including other people's vehicles,
  phones and trips (nouns chosen so that no gold answer changes), and the
  search is timed with nothing cached: index build (and embedding every line
  when meaning search is on) and, per question, the question's embedding.
  Lexical, in the cloud workspace: ~20,200 lines per owner, build 0.5-0.7 s,
  search p50 1.2-2.1 ms, p95 5.6-7.4 ms, complete 40/42 (B10, and B20 whose
  "वहाँ कब" follow-up met many "... घूमने जा रही है" lines).

## Production finding (not changed here)

The production FTS5 tables (`conversation_event_fts`,
`semantic_assertion_fts`) use `porter unicode61 remove_diacritics 2`. That
tokenizer treats Devanagari vowel signs as separators, so "बाथरूम" is indexed as
"ब", "थर", "म" and Hindi words cannot be matched as words. The engine adds the
vowel signs as token characters. Fixing production needs a migration to
rebuild both indexes; it is left for an owner-approved change.

## Not done yet

- Production wiring (engine → `ControlledGeminiLiveSession._generate`, using the
  existing `instructions`/`turn_complete=False` slot before `activityEnd`) is
  phase 2, after this gate.
- Structured current facts at session start (from the existing learning
  system) are not in this test; the fictional owners have no structured facts.
- Gemini Live 1 billing probe: deferred by the owner.
