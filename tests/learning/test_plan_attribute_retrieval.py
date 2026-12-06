"""Read identities are derived from current canonical decisions, not display names.

Fictional data; the D15 values reproduce release4-retest-20261205-185618,
acceptance-events.jsonl lines 86 and 100. No provider or live database is used.
"""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from context_query_helpers import context_session, seed_item
from test_context_projection import record

from jarvis.memory.personal_context_projection import (
    ScopedContextSnapshot,
    parse_context_requests,
    project_personal_context,
)


def slot(value, certainty="confirmed", options=None):
    return {"value": value, "certainty": certainty, "options": options or []}


def plan(label="trip", destination="winter Spiti", vehicle="Jimny", ident="p", **extra):
    base = record(label, ident)
    return replace(
        base,
        predicate="plan_" + ident,
        value={
            **base.value,
            "category": "plan",
            "kind": "other",
            "state": "planned",
            "plan_status": "planned",
            "certainty": "confirmed",
            "slots": {"destination": slot(destination), "vehicle": slot(vehicle)},
            **extra,
        },
    )


def project(rows, target, *, context=(), question=None, extras=()):
    snapshot = ScopedContextSnapshot(tuple((r, "plan") for r in rows), ())
    requests = parse_context_requests(
        [{"scope_key": "plan", "target_quote": target}, *extras],
        question=question or target,
        context=context,
    )
    return project_personal_context(snapshot, requests)


@pytest.mark.parametrize(
    "label,destination,query",
    [
        ("trip", "winter Spiti", "Spiti trip"),
        ("holiday", "coastal Kerala", "Kerala trip"),
        ("family break", "Kyoto", "Kyoto journey"),
        ("arbitrary label 42", "Manali", "Manali"),
        ("trip", "Ｃｏａｓｔａｌ Kerala", "kerala trip"),
        ("यात्रा", "मनाली", "मनाली"),
    ],
)
def test_destination_identifies_plan_independently_of_display_label(
    label, destination, query
):
    row = plan(label, destination)
    before = json.dumps(row.value, sort_keys=True)
    result = project([row], query)
    assert result.status == "selected", result.scope_results
    assert result.selected == (row,)
    assert result.facts[0]["slots"]["destination"]["value"] == destination
    assert json.dumps(row.value, sort_keys=True) == before  # no persisted alias


@pytest.mark.parametrize("label", ["Spiti trip", "Spiti", "winter Spiti trip"])
def test_label_and_other_plans_destination_are_ambiguous(label):
    rows = [plan(label, "Goa", ident="a"), plan("trip", ident="b")]
    result = project(rows, "Spiti trip")
    assert result.status == "clarification_required"
    assert result.reason == "ambiguous_target"
    assert not result.facts


def test_same_destination_on_two_canonical_plans_needs_clarification():
    result = project(
        [plan("family break", ident="a"), plan("work visit", ident="b")], "Spiti trip"
    )
    assert result.status == "clarification_required" and not result.facts


def test_label_and_destination_of_same_plan_are_one_identity():
    result = project([plan("winter Spiti trip")], "Spiti trip")
    assert result.status == "selected" and len(result.facts) == 1


@pytest.mark.parametrize("count", [1, 2])
def test_shared_attribute_alone_never_identifies_a_trip(count):
    rows = [
        plan("family break", "Kyoto", ident="a"),
        plan("work visit", "Goa", ident="b"),
    ][:count]
    result = project(rows, "Jimny trip")
    assert dict(result.scope_results)["plan"] == "no_named_match"
    assert not result.facts


def test_vehicle_can_qualify_destination_without_identifying_unrelated_plan():
    a = plan("trip", "winter Spiti", "Jimny", "a")
    b = plan("holiday", "winter Spiti", "Thar", "b")
    unrelated = plan("visit", "Goa", "Jimny", "c")
    result = project([a, b, unrelated], "Spiti Jimny trip")
    assert result.selected == (a,)
    assert not project([a, b, unrelated], "Spiti bicycle trip").facts


def test_vehicle_can_qualify_a_non_generic_name():
    a = plan("family break", "Kyoto", "Jimny", "a")
    b = plan("family break", "Goa", "Thar", "b")
    assert project([a, b], "family Jimny trip").selected == (a,)


@pytest.mark.parametrize("certainty", ["tentative", "uncertain", None])
def test_unconfirmed_destination_never_becomes_identity(certainty):
    row = plan(slots={"destination": slot("winter Spiti", certainty)})
    assert not project([row], "Spiti trip").facts


@pytest.mark.parametrize(
    "slots",
    [
        {"destination": slot(None, options=["Spiti", "Goa"])},
        {"destination": slot("Spiti", options=["Goa"])},
        {"destination": "Spiti"},
        {"destination": {"value": "Spiti"}},
        {"destination": slot(123)},
        {"other": slot("Spiti")},
        {"stay": slot("Spiti")},
        None,
    ],
)
def test_options_malformed_and_unregistered_fields_are_not_identities(slots):
    assert not project([plan(slots=slots)], "Spiti trip").facts


def test_tentative_plan_and_old_rejected_values_are_not_decisions():
    assert not project([plan(certainty="tentative")], "Spiti trip").facts
    row = plan(destination="Goa", value="winter Spiti", details="winter Spiti rejected")
    assert not project([row], "Spiti trip").facts
    assert project([row], "Goa trip").selected == (row,)


def test_whole_words_and_scope_isolation():
    row = plan(destination="Spitivalley")
    assert not project([row], "Spiti trip").facts
    snapshot = ScopedContextSnapshot(
        ((plan(), "plan"), (record("Spiti", "v"), "owned_item.vehicle")), ()
    )
    requests = parse_context_requests(
        [{"scope_key": "owned_item.vehicle", "target_quote": "Jimny"}], question="Jimny"
    )
    assert not project_personal_context(snapshot, requests).facts


def test_exact_names_aliases_and_pronoun_path_remain_available():
    a = plan("Family holiday", aliases=["annual break"])
    assert project([a], "Family holiday").selected == (a,)
    assert project([a], "annual break").selected == (a,)
    assert project(
        [a],
        "Family holiday",
        question="What about that one?",
        context=("Family holiday is our plan.",),
    ).selected == (a,)
    with pytest.raises(ValueError, match="current question"):
        project([a], "Spiti", question="What about holidays?")


def test_read_features_do_not_expand_mutation_target_names():
    from jarvis.memory.learning_catalog_page import unique_reference
    from jarvis.memory.learning_contracts import LearningCatalogEntry

    row = plan()
    entry = LearningCatalogEntry(
        assertion_id=row.assertion_id,
        predicate=row.predicate,
        category="plan",
        kind="other",
        text="trip",
        value=json.dumps(row.value),
    )
    assert project([row], "Spiti trip").selected == (row,)
    assert not unique_reference(entry, "Spiti", [entry])
    assert unique_reference(entry, "trip", [entry])


@pytest.mark.parametrize("label", ["X", "A", "!"])
def test_exact_names_without_search_tokens_remain_retrievable(label):
    row = plan(label, "Goa")
    assert project([row], label).selected == (row,)


@pytest.mark.parametrize("name", ["Spiti", "Spiti trip"])
def test_display_name_cannot_discard_a_conflicting_vehicle(name):
    row = plan(name, "Spiti", "Jimny")
    assert not project([row], "Spiti Thar trip").facts
    assert not project([row], "Spiti bicycle trip").facts


def test_conflicting_display_name_cannot_hide_a_fully_matching_plan():
    wrong = plan("Spiti", "Spiti", "Jimny", "a")
    right = plan("business visit", "Spiti", "Thar", "b")
    assert project([wrong, right], "Spiti Thar trip").selected == (right,)


@pytest.mark.parametrize(
    "vehicle",
    [slot("Jimny", "tentative"), slot(None, options=["Jimny", "Thar"]), slot("Thar")],
)
def test_name_or_alias_never_ignores_an_undecided_or_old_vehicle(vehicle):
    row = plan("Spiti", aliases=["family"], slots={"vehicle": vehicle})
    assert not project([row], "Spiti Jimny trip").facts
    assert not project([row], "family Jimny trip").facts


def test_retired_row_cannot_supply_a_destination_feature():
    row = plan()
    assert not project([replace(row, system_to=row.system_from)], "Spiti trip").facts


@pytest.mark.parametrize(
    "vehicle", [slot("Jimny", "tentative"), slot(None, options=["Jimny", "Thar"])]
)
def test_undecided_vehicle_cannot_qualify_a_destination(vehicle):
    row = plan(slots={"destination": slot("Spiti"), "vehicle": vehicle})
    assert project([row], "Spiti trip").selected == (row,)
    assert not project([row], "Spiti Jimny trip").facts


def test_conflicting_plan_scope_does_not_hide_matching_vehicle_scope():
    rows = [plan("Spiti", "Goa", ident="a"), plan(ident="b")]
    snapshot = ScopedContextSnapshot(
        tuple((r, "plan") for r in rows) + ((record("Jimny"), "owned_item.vehicle"),),
        (),
    )
    requests = parse_context_requests(
        [
            {"scope_key": "plan", "target_quote": "Spiti"},
            {"scope_key": "owned_item.vehicle", "target_quote": "Jimny"},
        ],
        question="Spiti Jimny",
    )
    result = project_personal_context(snapshot, requests)
    assert dict(result.scope_results) == {
        "plan": "clarification_required",
        "owned_item.vehicle": "selected",
    }
    assert (
        len(result.facts) == 1 and result.facts[0]["scope_key"] == "owned_item.vehicle"
    )


async def seed_plan(h, label="trip", destination="winter Spiti", vehicle="Jimny"):
    row = plan(label, destination, vehicle)
    template = h.plan.mutations[0]
    draft = replace(
        template.draft,
        predicate="plan_" + uuid4().hex,
        value=row.value,
        normalized_text=label,
    )
    source = replace(template.source, source_id=str(uuid4()), evidence_text=None)
    saved = await h.lifecycle.create(draft, source)
    return saved, draft, source


@pytest.mark.asyncio
async def test_recorded_d15_through_authorized_session(learning):
    saved, _, _ = await seed_plan(learning)
    await seed_plan(learning, "unrelated", "Goa")
    await seed_item(learning, "Jimny")
    question = "Which of my vehicles is best for a snowy Spiti trip?"
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(
            [
                {"scope_key": "owned_item.vehicle"},
                {"scope_key": "plan", "target_quote": "Spiti trip"},
            ]
        )
        assert result["scopes"]["plan"] == "selected"
        plans = [f for f in result["facts"] if f["scope_key"] == "plan"]
        assert len(plans) == 1 and plans[0]["slots"]["vehicle"]["value"] == "Jimny"
        assert plans[0]["slots"]["destination"]["value"] == "winter Spiti"
        assert await s.allow_audio()
    assert "aliases" not in saved.value


@pytest.mark.asyncio
async def test_correction_invalidates_old_release_and_old_destination(learning):
    saved, draft, source = await seed_plan(learning)
    requests = [{"scope_key": "plan", "target_quote": "Spiti trip"}]
    async with context_session(learning, "Spiti trip") as (s, _, _):
        assert (await s.query_for_question(requests))["status"] == "selected"
        changed = {
            **draft.value,
            "slots": {**draft.value["slots"], "destination": slot("Goa")},
        }
        await learning.lifecycle.correct(
            saved.assertion_id,
            replace(draft, value=changed),
            replace(source, source_id=str(uuid4())),
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Spiti trip") as (s, _, _):
        result = await s.query_for_question(requests)
        assert result["scopes"]["plan"] == "no_named_match" and not result["facts"]
    async with context_session(learning, "Goa trip") as (s, _, _):
        result = await s.query_for_question(
            [{"scope_key": "plan", "target_quote": "Goa trip"}]
        )
        assert result["status"] == "selected" and len(result["facts"]) == 1


@pytest.mark.asyncio
async def test_forget_invalidates_and_removes_attribute_identity(learning):
    saved, _, source = await seed_plan(learning)
    request = [{"scope_key": "plan", "target_quote": "Spiti trip"}]
    async with context_session(learning, "Spiti trip") as (s, _, _):
        assert (await s.query_for_question(request))["status"] == "selected"
        await learning.lifecycle.forget(
            saved.assertion_id, replace(source, source_id=str(uuid4()))
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Spiti trip") as (s, _, _):
        assert not (await s.query_for_question(request))["facts"]


@pytest.mark.asyncio
async def test_corrected_vehicle_is_not_recovered_from_old_rows_or_label_subset(
    learning,
):
    saved, draft, source = await seed_plan(learning, "Spiti", "Spiti", "Jimny")
    request = [{"scope_key": "plan", "target_quote": "Spiti Jimny trip"}]
    async with context_session(learning, "Spiti Jimny trip") as (s, _, _):
        assert (await s.query_for_question(request))["status"] == "selected"
        changed = {
            **draft.value,
            "slots": {**draft.value["slots"], "vehicle": slot("Thar")},
        }
        await learning.lifecycle.correct(
            saved.assertion_id,
            replace(draft, value=changed),
            replace(source, source_id=str(uuid4())),
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Spiti Jimny trip") as (s, _, _):
        assert not (await s.query_for_question(request))["facts"]
    async with context_session(learning, "Spiti Thar trip") as (s, _, _):
        result = await s.query_for_question(
            [{"scope_key": "plan", "target_quote": "Spiti Thar trip"}]
        )
        assert (
            len(result["facts"]) == 1
            and result["facts"][0]["slots"]["vehicle"]["value"] == "Thar"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "revoked"])
async def test_structured_match_never_bypasses_authorization(
    learning, authority_parts, mode
):
    await seed_plan(learning)
    async with context_session(learning, "Spiti trip", delegated=mode != "missing") as (
        s,
        _,
        _,
    ):
        if mode == "revoked":
            authority_parts.windows.lock_unlock()
        result = await s.query_for_question(
            [{"scope_key": "plan", "target_quote": "Spiti trip"}]
        )
        assert not result.get("facts")
        assert not await s.allow_audio()


@pytest.mark.asyncio
async def test_suppression_change_invalidates_structured_release(learning):
    await seed_plan(learning)
    async with context_session(learning, "Spiti trip") as (s, _, _):
        assert (
            await s.query_for_question(
                [{"scope_key": "plan", "target_quote": "Spiti trip"}]
            )
        )["status"] == "selected"

        def suppress(connection):
            with connection:
                connection.execute(
                    "INSERT INTO personal_learning_suppression VALUES ('plan',1,1,'fictional')"
                )

        await learning.writer.run(suppress)
        assert not await s.allow_audio()


@pytest.mark.asyncio
async def test_an_unselected_plan_becoming_a_match_invalidates_release(learning):
    await seed_plan(learning)
    other, draft, source = await seed_plan(learning, "business visit", "Goa")
    requests = [{"scope_key": "plan", "target_quote": "Spiti trip"}]
    async with context_session(learning, "Spiti trip") as (s, _, _):
        assert (await s.query_for_question(requests))["status"] == "selected"
        changed = {**draft.value, "slots": {"destination": slot("winter Spiti")}}
        await learning.lifecycle.correct(
            other.assertion_id,
            replace(draft, value=changed),
            replace(source, source_id=str(uuid4())),
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Spiti trip") as (s, _, _):
        result = await s.query_for_question(requests)
        assert result["status"] == "clarification_required" and not result["facts"]


@pytest.mark.asyncio
async def test_attribute_correction_invalidates_scope_page_token(learning):
    rows = [
        await seed_plan(learning, f"display {i}", f"destination {i}") for i in range(11)
    ]
    async with context_session(learning, "What plans are saved?") as (s, _, _):
        requests = [{"scope_key": "plan"}]
        first = await s.query_for_question(requests)
        token = first["paging"]["next_page"]
        saved, draft, source = rows[-1]
        changed = {**draft.value, "slots": {"destination": slot("Kyoto")}}
        await learning.lifecycle.correct(
            saved.assertion_id,
            replace(draft, value=changed),
            replace(source, source_id=str(uuid4())),
        )
        next_page = await s.query_for_question(requests, token)
        assert next_page["status"] in {"denied", "invalid_page_token"}
        assert not next_page.get("facts")
