"""Lab-only representation comparison over already released named evidence.

These are minimal linked owner excerpts, not independent archive retrieval.
No additional rows, permission, memory writes, inference or dispatch.
"""

from copy import deepcopy

from list_packet import wire_bytes


def representations(result):
    """Keep the same released facts and question clock across three arms."""
    if (
        result.get("status") != "selected"
        or not result.get("facts")
        or not result.get("paging", {}).get("complete")
        or result["paging"].get("omitted_items")
        or any("omitted" in fact for fact in result["facts"])
        or any(status != "selected" for status in result["scopes"].values())
        or any(
            target["status"] != "selected"
            for target in result.get("target_outcomes", ())
        )
        or not any(
            selection["purpose"] == "identify" and selection["identity_resolved"]
            for selection in result["selection"].values()
        )
    ):
        raise ValueError("A complete, resolved named release is required")

    common = {
        "status": "selected",
        "clock_context": deepcopy(result["clock_context"]),
        "scopes": deepcopy(result["scopes"]),
        "selection": deepcopy(result["selection"]),
        "target_outcomes": deepcopy(result.get("target_outcomes", [])),
        "scope": result["scope"],
    }
    structured = deepcopy(result["facts"])
    excerpts = []
    missing = []
    for fact in structured:
        evidence = []
        for field, relation in (
            ("told", "current_row_source"),
            ("first_told", "earlier_lineage_source"),
        ):
            provenance = fact.get(field)
            if provenance and "quote" in provenance:
                quote = provenance.pop("quote")
                evidence.append(
                    {
                        "relation": relation,
                        "how": provenance.get("how"),
                        "date": provenance.get("date"),
                        "quote": quote,
                    }
                )
        if not evidence:
            missing.append(fact["evidence_ref"])
        excerpts.append(
            {
                "evidence_ref": fact["evidence_ref"],
                "scope_key": fact["scope_key"],
                "excerpts": evidence,
            }
        )
    calendar = deepcopy(result.get("calendar_guidance", []))
    packets = {
        "structured": {
            **deepcopy(common),
            "facts": structured,
            "calendar_guidance": calendar,
        },
        "linked_sources": {
            **deepcopy(common),
            "sources": excerpts,
            "missing_source_refs": missing,
            "source_rule": (
                "These are retained excerpts, not a complete history. "
                "Earlier lineage may be superseded. A quote alone is not "
                "proof of a current decision or an absolute event date. "
                "The source date is when the statement was told."
            ),
        },
        "combined": {
            **deepcopy(common),
            "facts": deepcopy(result["facts"]),
            "calendar_guidance": deepcopy(calendar),
        },
    }
    return packets, {
        "selected_facts": len(structured),
        "facts_with_excerpts": len(structured) - len(missing),
        "source_excerpts": sum(len(item["excerpts"]) for item in excerpts),
        "bytes": {key: wire_bytes(packet) for key, packet in packets.items()},
    }
