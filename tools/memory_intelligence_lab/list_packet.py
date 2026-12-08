"""Lab-only compact list packets from existing authorized page reads.

No new search, permits, database, model calls or native dispatch. Do not call
this helper on an advice, identity, relevance or ambiguous request. The
caller owns explicit list intent, permission and final delivery currentness.
"""

from __future__ import annotations

import json
from copy import deepcopy

from jarvis.memory.personal_context_projection import PAGE_BYTES, PAGE_ITEMS
from jarvis.memory.request_clock import personal_calendar_guidance
from jarvis.voice.personal_context_paging import MAX_EXTRA_PAGES


def wire_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def compact_list(pages, scope):
    """Preserve released facts and coverage; never promote a partial list."""
    if not 1 <= len(pages) <= 1 + MAX_EXTRA_PAGES:
        raise ValueError("Invalid number of authorized pages")
    facts, ranges = [], []
    total = None
    omitted = 0
    clock = pages[0]["clock_context"]
    for index, page in enumerate(pages):
        if (
            page["status"] != "selected"
            or page["clock_context"] != clock
            or page["scopes"] != {scope: "selected"}
            or page.get("target_outcomes")
            or page.get("generic_targets")
            or page.get("required_evidence")
        ):
            raise ValueError("Not a single explicit list result")
        selection = page["selection"][scope]
        paging = page["paging"]
        part = page["facts"]
        if total is None:
            total = paging["total"]
        start, end = len(facts) + 1, len(facts) + len(part)
        omitted += sum("omitted" in fact for fact in part)
        if (
            selection["purpose"] != "list"
            or paging.get("count_basis") is not None
            or paging["page"] != index
            or paging["total"] != total
            or not 0 < len(part) <= PAGE_ITEMS
            or wire_bytes(part) > PAGE_BYTES
            or end > total
            or paging["this_page"] != {"from": start, "to": end}
            or paging["scopes"][scope]["total"] != total
            or paging["scopes"][scope]["released_through"] != end
            or any(fact["scope_key"] != scope for fact in part)
            or [fact["evidence_ref"] for fact in part] != list(range(start, end + 1))
            or bool(paging.get("omitted_items")) != bool(omitted)
            or paging["complete"] != (end == total and not omitted)
            or bool(paging.get("next_page")) != (index < len(pages) - 1)
            or (index < len(pages) - 1 and end >= total)
            or bool(paging.get("more_remaining"))
            != (index == len(pages) - 1 and end < total)
        ):
            raise ValueError("Inconsistent list page or coverage")
        facts.extend(deepcopy(part))
        ranges.append({"from": start, "to": end})
    packet = {
        "status": "selected",
        "scope_key": scope,
        "facts": facts,
        "coverage": {
            "total": total,
            "enumerated": len(facts),
            "released": len(facts) - omitted,
            "omitted": omitted,
            "complete": len(facts) == total and not omitted,
            "more_remaining": len(facts) < total,
        },
        "scope": pages[-1]["scope"],
        "clock_context": deepcopy(clock),
    }
    guidance = personal_calendar_guidance(facts)
    if guidance:
        packet["calendar_guidance"] = guidance
    audit = {
        "prepared_pages": ranges,
        "page_fact_bytes": [wire_bytes(page["facts"]) for page in pages],
        "separate_page_bytes": sum(wire_bytes(page) for page in pages),
        "packet_bytes": wire_bytes(packet),
    }
    return packet, audit


async def collect_list(session, scope):
    """Use the existing question-bound signed-token path, not storage reads."""
    requests = [{"scope_key": scope, "purpose": "list"}]
    token = None
    pages = []
    for _ in range(1 + MAX_EXTRA_PAGES):
        result = await session.query_for_question(requests, token)
        if result["status"] != "selected":
            # Retire an incomplete batch; never return earlier private facts.
            session.close()
            return {"status": result["status"], "facts": []}, {}
        pages.append(result)
        token = result["paging"].get("next_page")
        if token is None:
            break
    try:
        return compact_list(pages, scope)
    except (KeyError, TypeError, ValueError):
        session.close()
        return {"status": "unavailable", "facts": []}, {}
