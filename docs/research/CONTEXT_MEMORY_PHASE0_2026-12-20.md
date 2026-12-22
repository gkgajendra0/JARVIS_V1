# Context memory, phase 0: corpus, scorer and correct-evidence oracle (20 Dec 2026)

Decision record: [context intelligence review](https://claude.ai/artifact/TeXDYiQh4qoBjEpm1xmgRC).
JARVIS moves retrieval out of the realtime model: an application-owned context
engine selects evidence and delivers it before the model answers. Phase 0 tests
the premise before anything is built: given the *correct* evidence, does each
answering model answer correctly?

## What is here

- `src/jarvis/context_eval/stories.py`: three fictional owners (A Hinglish, B
  Hindi in Devanagari, C English) with dated mentions (purchases, a sale, a
  correction, decided / tentative / cancelled plans, third-party facts,
  project facts) and 63 questions with gold evidence and required answer
  content. Categories: current state, correction, temporal, decision,
  preference, third party, project, cross-project, reference (recent turns),
  ambiguity, abstention, simple reasoning. Owner C (17 questions) is held out:
  skipped unless `--include-heldout`, scored once at phase 4.
- `src/jarvis/context_eval/corpus.py`: a deterministic archive of about 3,750
  turns (61 days, small talk and look-alike distractors around the mentions)
  for the phase 1 retrieval competition; the evidence note format.
- `src/jarvis/context_eval/scorer.py`: deterministic scoring, no model judge.
  Required items (any alternative), conditional requirements (naming the sold
  Tigor requires saying it was sold), and expected behaviour (answer, say "I
  don't know", or ask which one) in English, Hindi and Hinglish.
- `tools/windows/context_oracle.py` and `Start-JarvisContextOracle.ps1`: the
  owner-run oracle on Flash-Lite, Gemini 3.5 Flash and Gemini 3.8 Live. Live
  receives the note with `send_client_content(turn_complete=False)` before the
  question, as the context engine will deliver it. A billing probe asks four
  questions in one Live session and records usage metadata per turn, to settle
  whether earlier turns are billed again.

## Gate

- Gemini Live with gold evidence at 90% or more on the development questions:
  the native path with pre-fetch is viable.
- Below 90% while a text model is at 90% or more: exact-recall questions take
  the reasoned path (text model answers, Live speaks).
- Both below 90%: inspect failures by category before phase 1; the problem is
  the answering model or the note format, not retrieval.

## Limits

63 questions is the first slice of the planned 300; phase 1 extends the set
with paraphrases and more Hinglish. Text-in to Live does not test speech
recognition; experiment 5 does. Fictional data only; no owner memory is read.
