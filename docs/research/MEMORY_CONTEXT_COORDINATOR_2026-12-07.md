# Memory context coordinator — incremental integration contract

**Continuation:** [Memory and Context Development Charter](../MEMORY_CONTEXT_DEVELOPMENT.md) is the active workstream entry point. This file preserves the first-slice design.

2026-12-07. Isolated candidate based on Release 4 `f8e3a7ae7aa95823692021732b2bbb495f2a2f7a`.
Release 5 remains a separate pinned candidate; no merge, install, migration,
provider call or activation is authorized by this change.

## Why

The existing PersonalContextSession already owns exact-turn consent, current
snapshot checks, locking, query replay, page tokens and private output
retirement. A parallel autonomous coordinator would create competing state.
Extend that session as the request owner, factoring deterministic preparation
decisions into a shared memory context coordinator. Keep canonical storage,
learning authority and project archive ownership unchanged.

## First implemented slice: evidence preparation

1. Gemini proposes scoped identify/relevant/list requests. The existing
   parser and authorization boundary accept or reject them.
2. The existing projection resolves identity and relevance on an authorized
   canonical snapshot. The coordinator prioritizes actual uniquely identified
   assertion IDs, then ranked evidence, then supporting inventory. No query
   expansion, new retrieval backend, or scope widening.
3. Existing page item/byte limits, tokens, currentness checks and page caps
   remain intact. A named result selected in the snapshot is not necessarily
   present in a page. Track prepared named evidence separately from
   selection and inventory completeness; oversized items never count as
   fully prepared. This is a preparation status, NOT a provider receipt.
4. Both native personal tools and the controlled text driver already use the
   same PersonalContextSession; no separate harness-only fix. The native
   model may still omit a needed scope or ignore a continuation request.

## Remaining integration (not implemented in this slice)

- Normalize ambiguous model learning proposals and clarify/commit through
  existing lifecycle, without introducing an alternate store or authority.
- Shared accepted-turn identity, immutable clock and request/coverage
  contract across personal and project memory. Required project capture and
  durable receipts before dependent answers; preserve project boundaries.
- Characterize actual pinned native provider tool delivery; distinguish
  prepared, dispatched, model-visible and played evidence. Do not equate
  preparation with delivery. Application-owned bounded continuation requires
  proof of provider sequencing and aggregate byte/permit budgets; do not
  bypass the existing limit or replay facts to an unverified transport.
- Typed factual response grounding where the output boundary permits it,
  with native speech, barge-in, cancellation and privacy gates preserved.
- Reconcile Release 5 against this candidate after independent review;
  retain the exact R4 and R5 branches. All frozen acceptance/held-out gates
  remain unchanged. Qualification needs exact-head CI, repeated fresh
  controlled runs and integrated owner-machine native voice acceptance.

This is an incremental implementation of the agreed coordinator, not
certification of the whole memory system. No autonomous agent, new service,
model call, dependency or schema change is introduced.
