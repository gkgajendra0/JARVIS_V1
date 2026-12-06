"""Purpose is a read contract, never a new authorization surface."""

import pytest
from context_query_helpers import context_session
from test_plan_attribute_retrieval import seed_plan

from jarvis.memory.personal_context_projection import parse_context_requests
from jarvis.voice.personal_context import _QUESTION_QUERY_SCHEMA
from jarvis.voice.project_answer_provider import _ProjectPersonalRequest


@pytest.mark.parametrize("purpose", ["identify", "relevant", "list"])
def test_explicit_purpose_is_validated_and_carried(purpose):
    request = {"scope_key": "plan", "purpose": purpose}
    if purpose == "identify":
        request["target_quote"] = "Kyoto"
    (parsed,) = parse_context_requests([request], question="Kyoto trip")
    assert parsed.purpose == purpose


def test_legacy_defaults_are_identify_or_list():
    a, b = parse_context_requests(
        [
            {"scope_key": "plan", "target_quote": "Kyoto"},
            {"scope_key": "owned_item.vehicle"},
        ],
        question="Kyoto vehicles",
    )
    assert (a.purpose, b.purpose) == ("identify", "list")


@pytest.mark.parametrize(
    "spec",
    [
        {"scope_key": "plan", "purpose": "identify"},
        {"scope_key": "plan", "purpose": "relevant", "target_quote": "Kyoto"},
        {"scope_key": "plan", "purpose": "list", "target_quote": "Kyoto"},
        {"scope_key": "plan", "purpose": "history"},
        {"scope_key": "plan", "purpose": None},
        {"scope_key": "plan", "purpose": "relevant", "query": "invented query"},
    ],
)
def test_purpose_cannot_launder_query_or_identity(spec):
    with pytest.raises(ValueError):
        parse_context_requests([spec], question="Kyoto")


def test_same_scope_cannot_mix_relevance_and_listing():
    with pytest.raises(ValueError):
        parse_context_requests(
            [
                {"scope_key": "plan", "purpose": "relevant"},
                {"scope_key": "plan", "purpose": "list"},
            ],
            question="plans",
        )


def test_both_wire_schemas_expose_closed_purposes():
    properties = _QUESTION_QUERY_SCHEMA["parameters"]["properties"]["requests"][
        "items"
    ]["properties"]
    assert set(properties["purpose"]["enum"]) == {"identify", "relevant", "list"}
    schema = _ProjectPersonalRequest.model_json_schema()
    assert all("purpose" in branch["properties"] for branch in schema["anyOf"])
    for branch in schema["anyOf"]:
        expected = (
            {"identify"}
            if "target_quote" in branch["properties"]
            else {"relevant", "list"}
        )
        assert set(branch["properties"]["purpose"]["enum"]) == expected
    assert (
        _ProjectPersonalRequest(scope_key="plan", purpose="relevant").purpose
        == "relevant"
    )


def test_page_mac_binds_purpose():
    from jarvis.voice.personal_context_paging import issue_page_token, read_page_token

    a = parse_context_requests(
        [{"scope_key": "plan", "purpose": "list"}], question="plans"
    )
    b = parse_context_requests(
        [{"scope_key": "plan", "purpose": "relevant"}], question="plans"
    )
    token = issue_page_token(
        b"secret", ("session", "turn"), "permit", a, 8, 1, "signature"
    )
    assert (
        read_page_token(b"secret", ("session", "turn"), "permit", b, "signature", token)
        is None
    )


@pytest.mark.asyncio
async def test_identification_and_list_results_have_distinct_guarantees(learning):
    await seed_plan(learning, "holiday", "Kyoto")
    for purpose, target in [("identify", "Kyoto"), ("list", None)]:
        request = {"scope_key": "plan", "purpose": purpose}
        if target:
            request["target_quote"] = target
        async with context_session(learning, "Kyoto plans") as (s, _, _):
            result = await s.query_for_question([request])
            info = result["selection"]["plan"]
            assert info["purpose"] == purpose
            assert info["identity_resolved"] == (purpose == "identify")
            assert info["exhaustive"] == (purpose == "list")
            assert await s.allow_audio()


@pytest.mark.asyncio
async def test_purpose_cannot_expand_an_already_released_request(learning):
    await seed_plan(learning, "holiday", "Kyoto")
    async with context_session(learning, "Kyoto plans") as (s, _, _):
        first = await s.query_for_question(
            [{"scope_key": "plan", "target_quote": "Kyoto"}]
        )
        assert first["status"] == "selected"
        assert (
            await s.query_for_question([{"scope_key": "plan", "purpose": "relevant"}])
        )["status"] == "invalid_selection"


def test_generic_or_multiple_identifications_never_claim_unique_identity():
    from test_plan_attribute_retrieval import plan, project

    rows = [plan("alpha", "Kyoto", ident="a"), plan("beta", "Accra", ident="b")]
    generic = project(rows, "my trip")
    assert generic.status == "selected" and len(generic.facts) == 2
    assert generic.selection["plan"]["identity_resolved"] is False
    several = project(
        rows,
        "Kyoto",
        question="Kyoto Accra",
        extras=[{"scope_key": "plan", "target_quote": "Accra"}],
    )
    assert several.status == "selected" and len(several.facts) == 2
    assert several.selection["plan"]["identity_resolved"] is False
