"""An explicitly saved standard fact can be read back, corrected and forgotten.

Live voice acceptance, 27 Nov 2026: "Remember that my home city is Jaipur."
was approved and committed as a plain-text "home_city" record (receipt
"Saved: home_city."), and every later read missed it: in a learning session
owner-memory reads see only registered personal-learning records
(personal_learning_scope.record_scope), and a plain "home_city" record has
no registered scope. It also could not be targeted for correction or
deletion through those reads.

In such a session an explicit standard fact outside the registered facets is
stored as a personal_fact in the registered shape, with owner-explicit
provenance: it is in read scope, correction keeps its shape, forgetting
removes it, and the personal_fact suppression applies. Nothing is added to an
allowlist: a plain record stays out of scope.
"""

from types import SimpleNamespace

import pytest
from test_runtime import conversation

from jarvis.conversation import ConversationRole
from jarvis.memory.explicit import build_owner_explicit_source
from jarvis.memory.learning_contracts import (
    AcceptedLearningSource,
    EvidenceSpan,
    LearningBatch,
    LearningCandidate,
    LearningCatalog,
    LearningResolution,
    LearningResolutionBatch,
)
from jarvis.memory.learning_reconciliation import LearningReconciler
from jarvis.memory.personal_context_projection import (
    parse_context_requests,
    project_personal_context,
)
from jarvis.memory.retrieval import SemanticRetrievalService
from jarvis.memory.types import MemorySourceClass, Sensitivity


def _source(c, text):
    turn = c.accept_turn(ConversationRole.USER, text)
    return build_owner_explicit_source(
        conversation=c, turn=turn, sensitivity=Sensitivity.STANDARD
    )


async def _scoped(learning):
    return {
        (record.predicate, scope): record
        for record, scope in await learning.service.canonical_reader.learning_current_scoped()
    }


async def _read_named(learning, scope, label):
    snapshot = await learning.service.canonical_reader.learning_context_snapshot(
        (scope,)
    )
    return project_personal_context(
        snapshot,
        parse_context_requests(
            [{"scope_key": scope, "target_quote": label}],
            question=f"What do you remember about {label}?",
        ),
    )


@pytest.mark.asyncio
async def test_the_recorded_plain_home_city_record_is_out_of_read_scope(learning):
    c = conversation()
    await learning.service.remember_text(
        predicate="home_city",
        value="Jaipur",
        source=_source(c, "Remember that my home city is Jaipur."),
    )
    assert not any(p == "home_city" for p, _ in await _scoped(learning))


@pytest.mark.asyncio
async def test_an_explicit_personal_fact_is_read_corrected_and_forgotten(learning):
    c = conversation()
    saved = await learning.service.remember_personal_fact(
        label="home city",
        value="Jaipur",
        source=_source(c, "Remember that my home city is Jaipur."),
    )
    scoped = await _scoped(learning)
    record = scoped[(saved.predicate, "personal_fact")]
    assert record.value["label"] == "home city"
    assert record.value["value"] == "Jaipur"
    # The learning session's facet catalog (what correct/forget target) has it.
    retrieval = SemanticRetrievalService(learning.reader)
    catalog = await retrieval.learning_facet_catalog()
    assert any(f.predicate == saved.predicate for f in catalog.facets)
    assert await retrieval.learning_record_in_scope(record.assertion_id)

    corrected = await learning.service.correct_text(
        predicate=saved.predicate,
        value="Udaipur",
        source=_source(c, "Correction, my home city is Udaipur."),
        expected_assertion_id=record.assertion_id,
    )
    after = (await _scoped(learning))[(saved.predicate, "personal_fact")]
    assert after.assertion_id == corrected.record.assertion_id
    assert after.value == {**record.value, "value": "Udaipur"}

    await learning.service.forget_exact(
        predicate=saved.predicate,
        source=_source(c, "Forget my home city."),
        expected_assertion_id=after.assertion_id,
    )
    assert (saved.predicate, "personal_fact") not in await _scoped(learning)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,old_text,fields",
    [
        (
            "event",
            "My design review was completed yesterday at Atlas Hall due to the deadline.",
            {"state": "completed", "time_expression": "yesterday"},
        ),
        (
            "plan",
            "I am considering a design review tomorrow at Atlas Hall due to the deadline.",
            {
                "plan_status": "considering",
                "time_expression": "tomorrow",
                "slots": {"when": {"value": "tomorrow"}},
            },
        ),
    ],
    ids=["event", "plan"],
)
async def test_history_correction_releases_replacement_without_stale_metadata(
    learning, scope, old_text, fields
):
    c = conversation()
    turn = c.accept_turn(ConversationRole.USER, old_text)
    source = AcceptedLearningSource.from_turn("runtime", c, turn, now=100)
    learning.authority.register_source(learning.grant, source.receipt_id, source=source)
    label = "design review"
    candidate = LearningCandidate(
        category=scope,
        intent="new",
        label=label,
        value=old_text,
        evidence=[EvidenceSpan(turn_id=turn.turn_id, start=0, end=len(old_text))],
        location="Atlas Hall",
        reason="the deadline",
        **fields,
    )
    plan = LearningReconciler(None, None).plan(
        source,
        LearningBatch(candidates=[candidate]),
        LearningCatalog(),
        LearningResolutionBatch(
            resolutions=[LearningResolution(candidate_index=0, decision="new")]
        ),
    )
    result = await learning.service.admit_learning(plan, learning.new_permit(plan))
    assert result.status == "committed"
    original = await _read_named(learning, scope, label)
    assert original.status == "selected"
    assert original.facts[0]["temporal"]["expression"] == fields["time_expression"]
    assert original.facts[0]["location"] == "Atlas Hall"
    assert original.facts[0]["reason"] == "the deadline"
    if scope == "plan":
        assert original.facts[0]["plan_status"] == "considering"
        assert original.facts[0]["slots"]["when"]["value"] == "tomorrow"

    record = original.selected[0]
    new_text = "The design review was cancelled before a date was agreed."
    corrected = await learning.service.correct_text(
        predicate=record.predicate,
        value=new_text,
        source=_source(c, f"Correction: {new_text}"),
        expected_assertion_id=record.assertion_id,
    )
    updated = await _read_named(learning, scope, label)
    assert updated.status == "selected"
    assert updated.selected[0].assertion_id == corrected.record.assertion_id
    assert updated.selected[0].value["value"] == new_text
    fact = updated.facts[0]
    assert new_text in fact["text"]
    assert fact["state"] == "active"
    assert {"temporal", "location", "reason", "plan_status", "slots"}.isdisjoint(fact)
    assert fact["certainty"] == original.facts[0]["certainty"]

    await learning.service.forget_exact(
        predicate=record.predicate,
        source=_source(c, "Forget my design review."),
        expected_assertion_id=corrected.record.assertion_id,
    )
    assert (await _read_named(learning, scope, label)).status == "no_match"


@pytest.mark.asyncio
async def test_explicit_split_item_correction_remains_readable_by_name(learning):
    c = conversation()
    item, other = await learning.service.remember_owned_items(
        kind="device",
        items=("Dell XPS", "iPad Air"),
        source=_source(c, "Remember my devices are a Dell XPS and an iPad Air."),
    )
    assert await learning.count("personal_learning_receipt") == 0
    scope = "owned_item.device"
    original = await _read_named(learning, scope, "Dell XPS")
    assert original.selected[0].assertion_id == item.assertion_id
    assert original.facts[0]["state"] == "owned"

    new_text = "The Dell XPS was sold last week."
    corrected = await learning.service.correct_text(
        predicate=item.predicate,
        value=new_text,
        source=_source(c, f"Correction: {new_text}"),
        expected_assertion_id=item.assertion_id,
    )
    updated = await _read_named(learning, scope, "Dell XPS")
    assert updated.status == "selected"
    assert updated.selected[0].assertion_id == corrected.record.assertion_id
    assert updated.selected[0].value["label"] == "Dell XPS"
    assert updated.selected[0].value["value"] == new_text
    assert updated.facts[0]["state"] == "active"
    assert new_text in updated.facts[0]["text"]

    await learning.service.forget_exact(
        predicate=item.predicate,
        source=_source(c, "Forget my Dell XPS."),
        expected_assertion_id=corrected.record.assertion_id,
    )
    scoped = await _scoped(learning)
    assert (item.predicate, scope) not in scoped
    assert scoped[(other.predicate, scope)].assertion_id == other.assertion_id


@pytest.mark.asyncio
async def test_the_same_label_twice_asks_for_a_correction(learning):
    from jarvis.memory.service import MemoryAlreadyExistsError

    c = conversation()
    await learning.service.remember_personal_fact(
        label="home city", value="Jaipur", source=_source(c, "My home city is Jaipur.")
    )
    with pytest.raises(MemoryAlreadyExistsError):
        await learning.service.remember_personal_fact(
            label="Home City",
            value="Udaipur",
            source=_source(c, "My home city is Udaipur."),
        )


@pytest.mark.asyncio
async def test_provenance_stays_owner_explicit(learning):
    c = conversation()
    saved = await learning.service.remember_personal_fact(
        label="home city", value="Jaipur", source=_source(c, "My home city is Jaipur.")
    )
    classes = await learning.reader.run(
        lambda connection: connection.execute(
            "SELECT s.source_class FROM memory_source s JOIN semantic_assertion a "
            "ON a.source_id = s.source_id WHERE a.assertion_id=?",
            (saved.record.assertion_id,),
        ).fetchall()
    )
    assert classes == [(MemorySourceClass.OWNER_EXPLICIT.value,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped_reads", [True, False])
async def test_remember_memory_picks_the_readable_shape_for_the_session(
    learning, scoped_reads
):
    from jarvis.voice.memory_tools import MemoryAgentTools

    c = conversation()
    c.accept_turn(ConversationRole.USER, "Remember that my home city is Jaipur.")
    tools = MemoryAgentTools(learning.service, c)
    tools._personal_context = SimpleNamespace(learning_scoped_reads=scoped_reads)
    assert (
        tools._readable_only_as_personal_fact("home_city", Sensitivity.STANDARD)
        is scoped_reads
    )
    # Registered facets and sensitive facts keep their existing paths.
    assert not tools._readable_only_as_personal_fact(
        "diet_preference", Sensitivity.STANDARD
    )
    assert not tools._readable_only_as_personal_fact("home_city", Sensitivity.PRIVATE)


def test_the_receipt_names_the_fact_in_words():
    from jarvis.voice.memory_tools import _receipt_label

    assert _receipt_label({"predicate": "home_city"}) == "home city"
    assert (
        _receipt_label({"predicate": "personal_fact_ab12", "label": "home city"})
        == "home city"
    )


def test_memory_status_is_never_an_answer_about_stored_facts():
    import inspect

    from jarvis.memory.memory_receipts import MemoryReceipts
    from jarvis.voice.memory_tools import MemoryAgentTools

    doc = inspect.getsource(MemoryAgentTools)
    assert "not an answer about stored facts" in doc
    rule = MemoryReceipts().view("s", [])["rule"]
    assert "never answers what a stored fact is" in rule
