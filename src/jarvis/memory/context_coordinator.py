"""Deterministic evidence preparation for the memory context coordinator.

This module orders already-authorized evidence; it never searches storage,
issues permits, expands a scope, or claims provider delivery. The existing
question-bound session owns authorization, paging and audio retirement.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set

from .assertions import SemanticAssertionRecord


def order_evidence(
    chosen: Mapping[str, tuple[SemanticAssertionRecord, str]],
    identified: Set[str],
    relevance_rank: Mapping[str, int],
    sort_label: Callable[[SemanticAssertionRecord, str], str],
) -> tuple[list[tuple[SemanticAssertionRecord, str]], int]:
    """Named, resolved evidence precedes ranked and supporting list evidence.

    The identity set contains actual uniquely matched assertion IDs, not
    whole scopes. Generic category requests do not become named evidence.
    Ordering is stable across pages and independent of request/row order.
    """
    required = identified & chosen.keys()

    def key(pair):
        row, scope = pair
        ident = row.assertion_id
        priority = 0 if ident in required else 1 if ident in relevance_rank else 2
        return (
            priority,
            relevance_rank.get(ident, 0) if priority == 1 else 0,
            scope,
            sort_label(row, scope),
            ident,
        )

    return sorted(chosen.values(), key=key), len(required)


def required_evidence_coverage(
    *,
    required: int,
    offset: int,
    page_size: int,
    omitted: int,
    can_continue: bool,
) -> dict[str, object] | None:
    """Describe prepared named evidence, not an actual provider receipt.

    Named evidence is a prefix of the immutable selection order. Omitted
    counts accumulate only for that prefix. No list or relevance subset
    is made exhaustive by satisfying named evidence.
    """
    if required == 0:
        return None
    through = min(required, offset + page_size)
    remaining = required - through
    if omitted:
        status = "incomplete"
    elif remaining:
        status = "continuation_required" if can_continue else "incomplete"
    else:
        status = "prepared"
    return {
        "status": status,
        "matched": required,
        "prepared_through": through - omitted,
        "remaining": remaining,
        "omitted": omitted,
    }
