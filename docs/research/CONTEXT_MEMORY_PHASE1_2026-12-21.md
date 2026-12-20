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
