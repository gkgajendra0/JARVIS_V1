# Focused semantic completion correction

> **Superseded** by `docs/HANDS_RELEASE_QUALIFICATION_2026-12-14.md`: the English
> verb-table approach described here was replaced by the validated requirement ledger.

Base: `8d97a23c8aab9290a3e76a6fe7c154d329844cef`. No provider, authority, policy, budget or execution changes.

- Semantic proof requires full meaningful evidence coverage, the action's own target, and a relevant verified effect.
- Native window operations and typed UI primitives are checked explicitly. Unrecognized semantic effects remain incomplete instead of being assumed done.
- Structured typing requires matching material and, when actual UI step records are present, a later successful value verification of that material.
- Match distinct requirements in spoken order; ordered chords inside one UI plan have separate positions.
- Scope is deliberately conservative: unrecognized paraphrases, complex UI effects and alternative ordering may be under-reported. This is not a general natural-language proof engine.
- Added focused unit regressions; execute them and the inherited suite before Windows acceptance. No full-suite or Windows execution has been claimed by this change.
