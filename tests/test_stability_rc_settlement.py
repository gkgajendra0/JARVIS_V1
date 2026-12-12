"""C5-C6: execution settlement is separate from conversational publication.

C5: an executor that raises after its one-use permit was consumed has an
unknown outcome. It is audited as ``outcome_unknown`` (not ``failed``), the
caller still fails stop, and nothing retries it.

C6: an action that completed is never rewritten as "superseded" because newer
user activity arrived afterwards. The spoken response may be suppressed; the
execution outcome stays truthful and recoverable.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.local_reads import ApprovedRootPolicy, LocalProjectReadExecutor
from jarvis.capabilities.models import CapabilityResult, CapabilityStatus
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools
from jarvis.voice.hands_transaction import (
    HandsGoalSuperseded,
    LeaseAwareCapabilityRuntime,
)


class RecordingAuthority:
    def __init__(self) -> None:
        self.events: list[str] = []

    def authorize(self, prepared):
        self.events.append("authorize")
        return object()

    def consume(self, authorized) -> None:
        self.events.append("consume")

    def audit_result(self, *, session_id, authorized, result) -> None:
        self.events.append(f"audit:{result.status.value}")

    def close(self) -> None:
        pass


def runtime_for(tmp_path: Path):
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    executor = LocalProjectReadExecutor(ApprovedRootPolicy(project_root=tmp_path))
    authority = RecordingAuthority()
    runtime = CapabilityRuntime(
        executors=(executor,),
        resolver=CapabilityResolver((), builtins=(executor.descriptor,)),
        authority=authority,
    )
    return runtime, executor, authority


READ = {"operation": "read_file", "parameters": {"root": "project", "path": "note.txt"}}


# -- C5 -------------------------------------------------------------------------------


def test_c5_rejected_before_invocation_is_not_audited_as_executed(tmp_path):
    runtime, _executor, authority = runtime_for(tmp_path)
    result = runtime.execute_operation(
        session_id="s",
        operation="read_file",
        parameters={"root": "project", "path": "../escape.txt"},
    )
    assert result.status is CapabilityStatus.INVALID
    assert authority.events == []


@pytest.mark.parametrize("side_effect_first", [False, True])
def test_c5_exception_after_invocation_is_audited_as_unknown(
    tmp_path, side_effect_first
):
    runtime, executor, authority = runtime_for(tmp_path)
    effects: list[str] = []

    def raising(prepared):
        if side_effect_first:
            effects.append("done")
        raise OSError("native call failed")

    executor.execute = raising
    observed: list = []
    runtime._result_observer = observed.append
    with pytest.raises(RuntimeError) as raised:
        runtime.execute_operation(session_id="s", **READ)
    assert isinstance(raised.value.__cause__, OSError)  # fail-stop keeps the cause
    assert authority.events == ["authorize", "consume", "audit:outcome_unknown"]
    assert observed[-1].ok is False
    assert observed[-1].status.value == "outcome_unknown"
    assert effects == (["done"] if side_effect_first else [])


def test_c5_confirmed_success_and_confirmed_failure_keep_their_status(tmp_path):
    runtime, executor, authority = runtime_for(tmp_path)
    assert runtime.execute_operation(session_id="s", **READ).ok
    executor.execute = lambda prepared: CapabilityResult(
        status=CapabilityStatus.FAILED,
        capability_key=prepared.request.capability_key,
        operation=prepared.request.operation,
        data={},
        reason="executor verified it failed",
    )
    assert runtime.execute_operation(session_id="s", **READ).status is (
        CapabilityStatus.FAILED
    )
    assert authority.events == [
        "authorize",
        "consume",
        "audit:succeeded",
        "authorize",
        "consume",
        "audit:failed",
    ]


def test_c5_persisted_audit_record_says_outcome_unknown():
    from jarvis.capabilities.authority_bridge import CapabilityAuthorityBroker

    events = []
    broker = CapabilityAuthorityBroker.__new__(CapabilityAuthorityBroker)
    broker._audit = SimpleNamespace(append=events.append)
    status = getattr(CapabilityStatus, "OUTCOME_UNKNOWN", CapabilityStatus.FAILED)
    broker.audit_result(
        session_id="s",
        authorized=SimpleNamespace(
            proposal=SimpleNamespace(proposal_id="p", fingerprint="f")
        ),
        result=CapabilityResult(
            status=status,
            capability_key="local:project_read",
            operation="read_file",
            data={},
            reason="outcome unknown",
        ),
    )
    assert json.loads(events[0].metadata_json)["status"] == "outcome_unknown"


class LeasedOrchestratorTools(HandsGoalAgentTools):
    """Production Hands tool; the orchestrator executes through the real lease
    runtime and capability runtime, then the planner observes supersession."""

    def __init__(self, *args, plan, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = plan

    def _build_orchestrator(self, is_current, **kwargs):
        lease = LeaseAwareCapabilityRuntime(self._runtime, is_current, **kwargs)
        plan = self.plan

        class Orchestrator:
            async def execute_goal(self, **goal):
                return await plan(lease, goal)

        return Orchestrator()


def _conversation(text="Read my note"):
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, text)
    return conversation


@pytest.mark.asyncio
async def test_c5_unknown_outcome_is_reported_and_never_retried(tmp_path):
    runtime, executor, authority = runtime_for(tmp_path)
    attempts: list[str] = []

    def raising(prepared):
        attempts.append("ran")
        raise OSError("lost the native result")

    executor.execute = raising

    async def plan(lease, goal):
        return {"ok": True, "result": lease.execute_operation(session_id="s", **READ)}

    conversation = _conversation()
    tools = LeasedOrchestratorTools(runtime, conversation, plan=plan)
    first = await tools.execute_goal()
    assert first["status"] == "outcome_unknown"
    assert first["ok"] is False
    again = await tools.execute_goal()  # the model retries the same utterance
    assert again["ok"] is False
    assert attempts == ["ran"]
    assert authority.events.count("audit:outcome_unknown") == 1


# -- C6 -------------------------------------------------------------------------------


def test_c6_completed_action_is_returned_after_supersession(tmp_path):
    runtime, _executor, authority = runtime_for(tmp_path)
    current = {"value": True}
    lease = LeaseAwareCapabilityRuntime(runtime, lambda: current["value"])
    original = runtime.execute

    def execute(request, **kwargs):
        result = original(request, **kwargs)
        current["value"] = False  # the owner spoke while the action ran
        return result

    runtime.execute = execute
    result = lease.execute_operation(session_id="s", **READ)
    assert result.ok
    assert authority.events[-1] == "audit:succeeded"
    with pytest.raises(HandsGoalSuperseded):  # but no further action starts
        lease.execute_operation(session_id="s", **READ)


@pytest.mark.asyncio
async def test_c6_superseded_planner_reports_actions_that_already_ran(tmp_path):
    runtime, _executor, authority = runtime_for(tmp_path)
    conversation = _conversation()

    async def plan(lease, goal):
        lease.execute_operation(session_id="s", **READ)
        conversation.begin_user_activity()  # newer request while planning step 2
        raise HandsGoalSuperseded("newer activity")

    tools = LeasedOrchestratorTools(runtime, conversation, plan=plan)
    result = await tools.execute_goal()
    assert result["superseded_by_newer_request"] is True
    assert result["execution_outcome"] == "succeeded"
    assert result["completed_steps"] == 1
    assert authority.events == ["authorize", "consume", "audit:succeeded"]


@pytest.mark.asyncio
async def test_c6_superseded_before_any_action_reports_not_started(tmp_path):
    runtime, _executor, authority = runtime_for(tmp_path)
    conversation = _conversation()

    async def plan(lease, goal):
        conversation.begin_user_activity()
        lease.execute_operation(session_id="s", **READ)  # refused at its start

    tools = LeasedOrchestratorTools(runtime, conversation, plan=plan)
    result = await tools.execute_goal()
    assert result["status"] == "superseded"
    assert result["execution_outcome"] == "not_started"
    assert authority.events == []


@pytest.mark.asyncio
async def test_c6_unknown_outcome_followed_by_supersession_stays_unknown(tmp_path):
    runtime, executor, _authority = runtime_for(tmp_path)
    conversation = _conversation()

    def raising(prepared):
        conversation.begin_user_activity()
        raise OSError("lost the native result")

    executor.execute = raising

    async def plan(lease, goal):
        lease.execute_operation(session_id="s", **READ)

    tools = LeasedOrchestratorTools(runtime, conversation, plan=plan)
    result = await tools.execute_goal()
    assert result["execution_outcome"] == "unknown"
    assert result["superseded_by_newer_request"] is True


@pytest.mark.asyncio
async def test_c6_completed_fast_result_is_not_rewritten_and_next_command_runs():
    from test_hands_goal_tools import FakeOrchestrator, runtime

    conversation = _conversation("Open Notepad")

    class CompletesThenSuperseded(FakeOrchestrator):
        async def execute_goal(self, **kwargs):
            result = await super().execute_goal(**kwargs)
            conversation.begin_user_activity()
            return result

    orchestrator = CompletesThenSuperseded()
    tools = HandsGoalAgentTools(runtime(), conversation, orchestrator=orchestrator)
    result = await tools.execute_goal()
    assert result["ok"] is True
    assert result["status"] == "succeeded"
    assert result["superseded_by_newer_request"] is True
    conversation.accept_turn(ConversationRole.USER, "Open Calculator")
    second = await tools.execute_goal()
    assert second["ok"] is True
    assert [call["goal"] for call in orchestrator.calls] == [
        "Open Notepad",
        "Open Calculator",
    ]


@pytest.mark.asyncio
async def test_c6_superseded_planning_failure_reports_nothing_ran(tmp_path):
    from jarvis.hands.planner import HandsPlanningError

    runtime, _executor, authority = runtime_for(tmp_path)
    conversation = _conversation()

    async def plan(lease, goal):
        conversation.begin_user_activity()
        raise HandsPlanningError("planner timed out")

    tools = LeasedOrchestratorTools(runtime, conversation, plan=plan)
    result = await tools.execute_goal()
    assert result["execution_outcome"] == "not_started"
    assert "superseded_by_newer_request" not in result
    assert authority.events == []
