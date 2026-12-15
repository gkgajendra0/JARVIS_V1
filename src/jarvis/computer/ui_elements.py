"""Executable UI element references from winapp observations (generic, bounded).

winapp's selector grammar (learn.microsoft.com/windows/apps/dev-tools/winapp-cli/
ui-automation): a selector is the element's AutomationId when it is unique in
the tree, otherwise a generated slug (``prefix-name-hash``); both are shown as
each element's ``selector``. A control's TYPE ("Document", "Button") is never a
selector, and a NAME is only a fuzzy plain-text search.

On 15 Dec a physical run typed into selector ``Document`` (the editor's control
type, found as a substring of the raw observation JSON) and failed with
``element_not_found``. JARVIS therefore lifts the actual executable selectors
out of every observation into a bounded element list; only those (or words the
USER said) ground a UI target.
"""

from __future__ import annotations

from typing import Any

MAX_ELEMENTS = 80
_MAX_WALK_DEPTH = 30
_MAX_FIELD_CHARS = 120

# winapp error codes documented to fail BEFORE acting on the target (selector
# resolution / desktop preconditions): no input was injected.
NO_EFFECT_ERROR_CODES = frozenset(
    {
        "element_not_found",
        "stale_element",
        "ambiguous_selector",
        "invalid_arguments",
        "no_interactive_desktop",
    }
)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:_MAX_FIELD_CHARS] if text else None


def _element(node: dict[str, Any], selector: str) -> dict[str, Any]:
    element: dict[str, Any] = {"selector": selector}
    for key, out in (
        ("type", "type"),
        ("name", "name"),
        ("automationId", "automation_id"),
    ):
        value = _text(node.get(key))
        if value is not None:
            element[out] = value
    for key, out in (("isEnabled", "enabled"), ("isOffscreen", "offscreen")):
        if isinstance(node.get(key), bool):
            element[out] = node[key]
    return element


def extract_elements(
    payload: Any, *, limit: int = MAX_ELEMENTS
) -> list[dict[str, Any]]:
    """Elements carrying an executable selector, in tree order, deduplicated.

    Primary source: each element's ``selector``. If an observation carries no
    selector field at all, an ``automationId`` that is unique within it is used
    (winapp shows a unique AutomationId as the selector). Names and types never
    become selectors.
    """

    nodes: list[dict[str, Any]] = []

    def walk(value: Any, depth: int) -> None:
        if depth > _MAX_WALK_DEPTH or len(nodes) > 2000:
            return
        if isinstance(value, dict):
            nodes.append(value)
            for child in value.values():
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)

    walk(payload, 0)
    with_selector = [n for n in nodes if _text(n.get("selector"))]
    chosen: list[tuple[dict[str, Any], str]]
    if with_selector:
        chosen = [(n, _text(n["selector"]) or "") for n in with_selector]
    else:
        ids = [_text(n.get("automationId")) for n in nodes]
        unique = {i for i in ids if i and ids.count(i) == 1}
        chosen = [
            (n, _text(n.get("automationId")) or "")
            for n in nodes
            if _text(n.get("automationId")) in unique
        ]
    # Visible elements first (stable within each group): a large tree must not
    # push the controls the user can act on past the bound.
    chosen.sort(key=lambda pair: pair[0].get("isOffscreen") is True)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node, selector in chosen:
        if not selector or selector in seen:
            continue
        seen.add(selector)
        out.append(_element(node, selector))
        if len(out) >= limit:
            break
    return out


def elements_of(result_data: Any) -> list[dict[str, Any]]:
    """Elements recorded on the steps of one executed UI plan."""

    if not isinstance(result_data, dict):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in result_data.get("steps") or ():
        if not isinstance(record, dict):
            continue
        for element in record.get("elements") or ():
            selector = element.get("selector") if isinstance(element, dict) else None
            if isinstance(selector, str) and selector not in seen:
                seen.add(selector)
                out.append(element)
    return out[:MAX_ELEMENTS]
