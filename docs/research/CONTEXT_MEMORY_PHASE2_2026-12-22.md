# Context memory, phase 2: recall in the voice runtime (22 Dec 2026)

## Decisions (owner, 21 Dec 2026)

- On by default; not behind an off-by-default switch. `JARVIS_MEMORY_RECALL=off`
  restores the previous tools.
- One Windows Hello per session: the existing `PersonalLearningAuthority`
  session grant (standard categories; ends on lock, user switch or exit).
- Hindi-aware search index migration, with a backup first (migration 0008).

## Why a tool (Live probes, Windows TTS, Gemini 3.8 Live, daily VAD settings)

| Run | Mode | Result |
| --- | --- | --- |
| eb06b43b | note at first input transcript | 0/3: the transcript arrived ~2 s after the speech ended, after the reply had started |
| eb06b43b | note before the audio | 3/3 |
| eb06b43b | no note | once invented "light gray ceramic tiles" |
| ad053c05 | recall tool | recall called 6/6 (answers lost to a probe bug: empty turn_complete after the tool call) |
| ea12c4e3 | recall tool | **6/6 correct**, reply audio 1.56-2.53 s after speech end (median ~1.75 s; ~0.8 s more than a note up front) |

A note cannot reach the model in time on the daily path (Gemini ends the turn
itself), so the application answers one model-called tool instead.

## What changed

- `jarvis.voice.recall_tool`: `recall(question)`. The owner's accepted words
  (not the model's paraphrase) decide what is read.
  - Facts: `choose_scopes` ranks the owner's current facts with the context
    engine (scope words + fact text, everyday synonyms) and proposes up to four
    scopes, then two, then one. `PersonalContextSession.recall_for_question`
    releases the first selecting candidate through the same question-bound
    read as `query_for_question`: session grant, four-fact budget, three
    attempts, staleness watchdog, playback gate, and the same parser (a
    target_quote must be words of the question; the application never names a
    label the owner did not say).
  - History: the existing authorized project search (project separation,
    forgotten rows, quarantine and dependency filters unchanged, Hindi-aware
    index), queried with the content words and synonyms of the question and
    the owner's previous turn. For recall it reads up to 60 matches in BM25
    order (`snapshot(relevance=True)`, part of the authorized read material)
    and the context engine keeps the best 8 owner rows. Measured on the
    fictional archive (history only, no facts): the default newest-evidence
    order with 8 hits found every needed line for 27/42 questions; relevance
    candidates + engine + previous turn: 34/42 (31/42 with 20,000 extra lines).
    The remaining misses are vehicle/job questions that current facts answer
    in production, and renovation-project questions that the current
    project's preload already carries.
  - One dated note: facts (with state), then saved conversation, then the
    reply language from the question. One log line per call:
    `Memory recall | status=found|nothing_saved | facts=N | history=N | ms=N`
    (no private text). Questions that found nothing are kept in memory as the
    session's gap list.
- Tool set: recall replaces `read_personal_context_for_question` and
  `search_project_history`. Unchanged: remember/correct/forget, the correction
  catalog (`personal_context_catalog`, `read_personal_context`), topic tools,
  `prepare_project_turn`, `forget_saved_history`.
- Instructions: memory reads go to recall; corrections still use the catalog.
- Voice lab allowlist includes recall.
- Migration 0008 and backup-before-migration (see phase 1 doc).

## Known limits

- Conversation history comes from project memory. The owner's live
  configuration (temporal memory audit, 16 Nov 2026) has
  `JARVIS_PROJECT_MEMORY_MODE=voice` together with personal context and
  learning `apply` (coexistence resolved, `docs/PROJECT_MEMORY_COEXISTENCE.md`),
  so recall reads both facts and saved conversation there. With project memory
  off, recall answers from current facts only.
- Unchanged existing behaviour: after private facts are released, the wake
  session ends when that answer finishes; the next personal question needs a
  new wake.
- Gap list: unanswered recall questions are kept in the encrypted memory
  database (migration 0009, `jarvis.memory.recall_gaps`), only while the
  owner's memory session (one Windows Hello) is active, at most 200 rows and 30
  days. `python -m jarvis.memory.recall_gaps list|clear` (owner, on the PC).
  `JARVIS_MEMORY_RECALL_GAPS=off` stops keeping them. Turning a gap into a test
  case is an owner decision; nothing is sent anywhere.
- Meaning search (Qwen3) is not used in the production recall yet; lexical +
  synonyms only (lexical with facts found every needed line for 41/42
  fictional questions).

## Owner voice test (isolated lab, fictional memory)

1. Seed a fresh lab (one Hello; no model call):
   `Start-JarvisProjectMemoryLab.ps1 -Commit <sha> -Model gemini-3.5-flash-lite -LabRoot E:\Jarvis\Temp\recall-lab-1 -SeedVoiceEval`
2. Talk to it: `Start-JarvisProjectVoiceLab.ps1 -Commit <sha> -LabRoot E:\Jarvis\Temp\recall-lab-1 -ResumeLab -PersonalContext`
3. Ask, one per wake: vehicles (Thar + Ather), Spiti stay (four nights in
   Kaza), Spiti travel (fly to Chandigarh, local driver), something never said
   (must be "don't know"). Each memory question should log one
   `Memory recall` line.
