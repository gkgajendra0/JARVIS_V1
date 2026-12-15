"""Strongly typed provider-facing contracts for JARVIS Hands planning.

The conversational model never gets arbitrary shell authority.  A dedicated Hands
planner is constrained to the semantic operations already registered by JARVIS, and
each operation has an explicit parameter model.  Dynamic planner response models are
built only from the small operation shortlist selected for the current user goal.
"""

from __future__ import annotations

import hashlib
import operator
from dataclasses import dataclass
from functools import reduce
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, create_model


class StrictContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EmptyParams(StrictContract):
    pass


class AppParams(StrictContract):
    app: str = Field(min_length=1, max_length=160)


class VolumeParams(StrictContract):
    # Realtime providers naturally emit either ``percent`` or ``volume_percent``.
    # Accept the semantic alias at validation time but always model_dump the canonical
    # ``percent`` key before grounding/Authority/execution.
    percent: float = Field(
        validation_alias=AliasChoices("percent", "volume_percent"),
        ge=0.0,
        le=100.0,
    )


class ClipboardTextParams(StrictContract):
    text: str = Field(min_length=1, max_length=10_000)


class ReadPathParams(StrictContract):
    root: str = Field(default="project", min_length=1, max_length=32)
    path: str = Field(min_length=1, max_length=1_000)


class ReadListParams(StrictContract):
    root: str = Field(default="project", min_length=1, max_length=32)
    path: str = Field(default="", max_length=1_000)
    max_results: int = Field(default=20, ge=1, le=50)


class SearchProjectParams(ReadListParams):
    query: str = Field(min_length=1, max_length=300)


class WritePathParams(StrictContract):
    root: str = Field(min_length=1, max_length=32)
    path: str = Field(min_length=1, max_length=1_000)


class WriteTextParams(WritePathParams):
    text: str = Field(min_length=1, max_length=100_000)


class CopyMoveParams(StrictContract):
    source_root: str = Field(min_length=1, max_length=32)
    source_path: str = Field(min_length=1, max_length=1_000)
    dest_root: str = Field(min_length=1, max_length=32)
    dest_path: str = Field(min_length=1, max_length=1_000)
    overwrite: bool = False


class RenameParams(WritePathParams):
    new_path: str = Field(min_length=1, max_length=1_000)
    overwrite: bool = False


class DocTextParams(WritePathParams):
    text: str = Field(min_length=1, max_length=100_000)


class XlsxCreateParams(WritePathParams):
    sheet: str = Field(default="Sheet1", min_length=1, max_length=120)


class XlsxCellParams(WritePathParams):
    sheet: str = Field(default="Sheet1", min_length=1, max_length=120)
    cell: str = Field(min_length=1, max_length=32)
    value: str | int | float | bool | None


class PptxParams(WritePathParams):
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=20_000)


class DisplayReadParams(StrictContract):
    display: str | None = Field(default=None, max_length=160)


class DisplaySetParams(DisplayReadParams):
    percent: int = Field(
        validation_alias=AliasChoices("percent", "brightness_percent"),
        ge=0,
        le=100,
    )


class BluetoothParams(StrictContract):
    name: str = Field(min_length=1, max_length=300)


class SoftwareQueryParams(StrictContract):
    query: str = Field(min_length=1, max_length=300)


class PackageParams(StrictContract):
    package_id: str = Field(min_length=1, max_length=300)


class RepoParams(StrictContract):
    repo: str = Field(min_length=1, max_length=120)


class RepoBranchParams(RepoParams):
    branch: str = Field(min_length=1, max_length=240)


class RepoPathsParams(RepoParams):
    paths: list[str] = Field(min_length=1, max_length=50)


class RepoCommitParams(RepoParams):
    message: str = Field(min_length=1, max_length=500)


BrowserSelectorKind = Literal["role", "text", "label", "placeholder", "testid"]


class BrowserNavigate(StrictContract):
    action: Literal["navigate"]
    url: str = Field(min_length=1, max_length=2_048)


class BrowserClick(StrictContract):
    action: Literal["click"]
    selector_kind: BrowserSelectorKind
    selector: str = Field(min_length=1, max_length=300)


class BrowserFill(BrowserClick):
    action: Literal["fill"]
    text: str = Field(min_length=1, max_length=10_000)


class BrowserReadText(BrowserClick):
    action: Literal["read_text"]


class BrowserWaitFor(BrowserClick):
    action: Literal["wait_for"]


class BrowserDownload(BrowserClick):
    action: Literal["download"]
    root: str = Field(min_length=1, max_length=32)
    path: str = Field(min_length=1, max_length=1_000)


class BrowserUpload(BrowserClick):
    action: Literal["upload"]
    root: str = Field(min_length=1, max_length=32)
    path: str = Field(min_length=1, max_length=1_000)


class BrowserReadPage(StrictContract):
    action: Literal["read_page"]


BrowserAction = (
    BrowserNavigate
    | BrowserClick
    | BrowserFill
    | BrowserReadText
    | BrowserWaitFor
    | BrowserDownload
    | BrowserUpload
    | BrowserReadPage
)


class BrowserPlanParams(StrictContract):
    plan: list[BrowserAction] = Field(min_length=1, max_length=12)


class WindowsInspect(StrictContract):
    action: Literal["inspect"]
    selector: str | None = Field(default=None, max_length=300)
    depth: int = Field(default=6, ge=1, le=8)
    interactive: bool = True


class WindowsSearch(StrictContract):
    action: Literal["search"]
    query: str = Field(min_length=1, max_length=300)
    max_results: int = Field(default=10, ge=1, le=25)


class WindowsSelectorAction(StrictContract):
    selector: str = Field(min_length=1, max_length=300)


class WindowsGetValue(WindowsSelectorAction):
    action: Literal["get_value"]


class WindowsVerifyValue(WindowsSelectorAction):
    action: Literal["verify_value"]
    expected: str = Field(min_length=1, max_length=500)
    comparison: Literal["equals", "contains"] = "equals"


class WindowsFocus(WindowsSelectorAction):
    action: Literal["focus"]


class WindowsClick(WindowsSelectorAction):
    action: Literal["click"]
    double: bool = False
    right: bool = False


class WindowsInvoke(WindowsSelectorAction):
    action: Literal["invoke"]


class WindowsSendText(StrictContract):
    action: Literal["send_text"]
    selector: str | None = Field(default=None, max_length=300)
    text: str = Field(min_length=1, max_length=500)


class WindowsPressKeys(StrictContract):
    """Keyboard chords, e.g. "ctrl+a delete" or "enter" (named keys + modifiers).

    Only when the user names the keys/command, or live UI evidence shows the
    accelerator. Text to type belongs to ``send_text``.
    """

    action: Literal["press_keys"]
    keys: str = Field(min_length=1, max_length=120)
    selector: str | None = Field(default=None, max_length=300)


class WindowsSetValue(WindowsSelectorAction):
    action: Literal["set_value"]
    text: str = Field(min_length=1, max_length=500)


class WindowsWaitFor(WindowsSelectorAction):
    action: Literal["wait_for"]
    timeout_seconds: float = Field(default=5.0, ge=0.1, le=15.0)
    gone: bool = False


class WindowsWaitUntilRunning(StrictContract):
    action: Literal["wait_until_running"]
    timeout_seconds: float = Field(default=6.0, ge=0.5, le=15.0)


WindowsAction = (
    WindowsInspect
    | WindowsSearch
    | WindowsGetValue
    | WindowsVerifyValue
    | WindowsFocus
    | WindowsClick
    | WindowsInvoke
    | WindowsSendText
    | WindowsPressKeys
    | WindowsSetValue
    | WindowsWaitFor
    | WindowsWaitUntilRunning
)


class WindowsPlanParams(AppParams):
    plan: list[WindowsAction] = Field(min_length=1, max_length=12)


_OPERATION_PARAMETER_MODELS: dict[str, type[BaseModel]] = {
    "system_status": EmptyParams,
    "list_processes": EmptyParams,
    "get_master_volume": EmptyParams,
    "set_master_volume": VolumeParams,
    "mute_master_volume": EmptyParams,
    "unmute_master_volume": EmptyParams,
    "get_current_media": EmptyParams,
    "play_media": EmptyParams,
    "pause_media": EmptyParams,
    "toggle_media_playback": EmptyParams,
    "next_media": EmptyParams,
    "previous_media": EmptyParams,
    "stop_media": EmptyParams,
    "get_clipboard_text": EmptyParams,
    "set_clipboard_text": ClipboardTextParams,
    "clear_clipboard": EmptyParams,
    "list_windows": EmptyParams,
    "focus_window": AppParams,
    "maximize_window": AppParams,
    "minimize_window": AppParams,
    "restore_window": AppParams,
    "move_window_to_next_monitor": AppParams,
    "open_app": AppParams,
    "close_app": AppParams,
    "execute_windows_plan": WindowsPlanParams,
    "execute_visual_desktop_task": AppParams,
    "file_info": ReadPathParams,
    "list_directory": ReadListParams,
    "list_project_files": ReadListParams,
    "read_file": ReadPathParams,
    "read_document": ReadPathParams,
    "search_project": SearchProjectParams,
    "create_text_file": WriteTextParams,
    "replace_text_file": WriteTextParams,
    "append_text_file": WriteTextParams,
    "make_directory": WritePathParams,
    "copy_path": CopyMoveParams,
    "move_path": CopyMoveParams,
    "rename_path": RenameParams,
    "trash_path": WritePathParams,
    "create_docx": DocTextParams,
    "append_docx_paragraph": DocTextParams,
    "create_xlsx": XlsxCreateParams,
    "set_xlsx_cell": XlsxCellParams,
    "create_pptx": PptxParams,
    "add_pptx_text_slide": PptxParams,
    "execute_browser_plan": BrowserPlanParams,
    "open_chrome_tab": EmptyParams,
    "list_displays": EmptyParams,
    "get_display_brightness": DisplayReadParams,
    "set_display_brightness": DisplaySetParams,
    "list_bluetooth_devices": EmptyParams,
    "pair_bluetooth_device": BluetoothParams,
    "unpair_bluetooth_device": BluetoothParams,
    "lock_workstation": EmptyParams,
    "sleep_workstation": EmptyParams,
    "sign_out": EmptyParams,
    "restart_workstation": EmptyParams,
    "shutdown_workstation": EmptyParams,
    "search_software": SoftwareQueryParams,
    "list_installed_software": SoftwareQueryParams,
    "install_package": PackageParams,
    "uninstall_package": PackageParams,
    "git_status": RepoParams,
    "git_active_branch": RepoParams,
    "git_create_branch": RepoBranchParams,
    "git_stage_paths": RepoPathsParams,
    "git_commit": RepoCommitParams,
    "git_push_current": RepoParams,
}


def parameter_model_for(operation: str) -> type[BaseModel]:
    try:
        return _OPERATION_PARAMETER_MODELS[str(operation).strip()]
    except KeyError as exc:
        raise ValueError(f"no typed Hands contract for operation: {operation}") from exc


def validate_contract_coverage(operation_names: set[str]) -> None:
    missing = sorted(operation_names - set(_OPERATION_PARAMETER_MODELS))
    extra = sorted(set(_OPERATION_PARAMETER_MODELS) - operation_names)
    if missing or extra:
        raise ValueError(f"Hands contract mismatch: missing={missing}; extra={extra}")


@dataclass(frozen=True, slots=True)
class PlannedAction:
    operation: str
    parameters: dict[str, Any]
    evidence: str


@dataclass(frozen=True, slots=True)
class PlannerTurn:
    action: PlannedAction | None = None
    goal_complete: bool = False
    clarification_question: str | None = None
    # The planner's decomposition of the latest USER goal (requirement ledger).
    # JARVIS validates it against the transcript and proves each requirement
    # from executed effects; the planner never decides completion by itself.
    requirements: tuple[dict[str, Any], ...] = ()


class PlannerResponseError(ValueError):
    """The planner's turn violates the response contract.

    ``code`` names the exact rejected condition (content-free, safe to log).
    """

    failure_kind = "invalid_response"

    def __init__(self, message: str, *, code: str = "invalid_turn") -> None:
        super().__init__(message)
        self.code = code


def build_action_response_model(
    operation_names: tuple[str, ...],
) -> type[BaseModel]:
    """Create a strict one-action planner schema from the current shortlist."""

    names = tuple(dict.fromkeys(str(item).strip() for item in operation_names if item))
    if not names:
        raise ValueError("Hands planner requires at least one candidate operation")

    call_models: list[type[BaseModel]] = []
    for operation in names:
        params_model = parameter_model_for(operation)
        literal_operation = Literal[operation]
        model_name = "HandsCall_" + "".join(
            part.capitalize() for part in operation.split("_")
        )
        call_models.append(
            create_model(
                model_name,
                __base__=StrictContract,
                operation=(literal_operation, ...),
                parameters=(params_model, ...),
                evidence=(
                    str,
                    Field(
                        min_length=1,
                        max_length=600,
                        description=(
                            "Short verbatim phrase copied from the accepted USER "
                            "conversation that supports this exact action."
                        ),
                    ),
                ),
            )
        )

    if len(call_models) == 1:
        action_type: Any = call_models[0]
    else:
        action_type = reduce(operator.or_, call_models)

    digest = hashlib.sha1("|".join(names).encode("utf-8")).hexdigest()[:10]
    # Internal model only (the provider sees HandsPlannerEnvelope). Fields not
    # stated by the planner are absent or null.
    requirement_model = create_model(
        f"HandsRequirement_{digest}",
        __base__=StrictContract,
        span=(str, Field(min_length=1, max_length=400)),
        operation=(Literal[names], ...),
        kind=(Literal["change", "read"], "change"),
        target=(str | None, Field(default=None, max_length=160)),
        text=(str | None, Field(default=None, max_length=2000)),
        keys=(str | None, Field(default=None, max_length=120)),
        order_free=(bool, False),
    )
    return create_model(
        f"HandsPlannerTurn_{digest}",
        __base__=StrictContract,
        goal_requirements=(
            list[requirement_model],
            Field(default_factory=list, max_length=8),
        ),
        actions=(list[action_type], Field(default_factory=list, max_length=1)),
        goal_complete=(bool, False),
        clarification_question=(
            str | None,
            Field(default=None, min_length=1, max_length=400),
        ),
    )


def materialize_planner_response(response: BaseModel) -> PlannerTurn:
    actions = getattr(response, "actions", None)
    clarification = getattr(response, "clarification_question", None)
    goal_complete = bool(getattr(response, "goal_complete", False))
    if not isinstance(actions, list):
        raise PlannerResponseError(
            "planner actions must be a list", code="actions_not_a_list"
        )
    requirements = tuple(
        item.model_dump(exclude_none=True)
        for item in (getattr(response, "goal_requirements", None) or ())
        if isinstance(item, BaseModel)
    )
    if clarification:
        if actions or goal_complete:
            raise PlannerResponseError(
                "planner clarification cannot be combined with action/completion",
                code="clarification_with_action_or_completion",
            )
        return PlannerTurn(clarification_question=str(clarification))
    if goal_complete and not actions:
        return PlannerTurn(goal_complete=True, requirements=requirements)
    # ``goal_complete`` together with ONE action means "this action finishes the
    # goal". Completion is never taken from the planner (JARVIS proves it from
    # executed, verified effects), so the claim is dropped and the action is
    # validated and executed like any other. (14 Dec g07: rejecting it wasted the
    # answer and the paid call.) Several actions remain invalid below.
    if len(actions) != 1:
        raise PlannerResponseError(
            "planner must return exactly one action, completion, or clarification",
            code="no_action_completion_or_clarification"
            if not actions
            else "multiple_actions",
        )
    action = actions[0]
    parameters_model = getattr(action, "parameters", None)
    if not isinstance(parameters_model, BaseModel):
        raise PlannerResponseError(
            "planner action parameters were not typed", code="untyped_parameters"
        )
    return PlannerTurn(
        action=PlannedAction(
            operation=str(action.operation),
            parameters=parameters_model.model_dump(exclude_none=True),
            evidence=str(action.evidence),
        ),
        requirements=requirements,
    )


# --- Provider-facing planner envelope (15 Dec 2026) ---------------------------
#
# The typed turn above is a union of every shortlisted operation's parameter
# model. Its constrained-decoding automaton grows with the shortlist, and Gemini
# rejected four production shortlists with HTTP 400 "too many states for
# serving" (Windows probe, 15 Dec). The provider therefore sees only this small
# envelope, identical for every shortlist; operation parameters and the
# requirement ledger travel as bounded JSON text. Everything is decoded locally,
# strictly, and then validated by the SAME typed contracts as before, so
# internal validation is unchanged.

PLANNER_DECISIONS = ("action", "clarification", "complete")
MAX_PARAMETERS_JSON_CHARS = 16_000
MAX_REQUIREMENTS_JSON_CHARS = 12_000
MAX_JSON_DEPTH = 8
MAX_REQUIREMENTS = 8


class HandsPlannerEnvelope(StrictContract):
    """Stable provider response schema. All fields required (null where unused)."""

    decision: Literal["action", "clarification", "complete"] = Field(
        description="action: run ONE operation now; clarification: ask the user; "
        "complete: no action is needed because the goal is already satisfied"
    )
    operation: str | None = Field(
        max_length=80,
        description="for decision=action: one operation name from candidate_operations; "
        "otherwise null",
    )
    parameters_json: str | None = Field(
        max_length=MAX_PARAMETERS_JSON_CHARS,
        description="for decision=action: a JSON object that matches that operation's "
        "parameter_schema exactly (no extra keys); otherwise null",
    )
    evidence: str | None = Field(
        max_length=600,
        description="for decision=action: short verbatim phrase from the accepted USER "
        "conversation that supports this exact action; otherwise null",
    )
    clarification_question: str | None = Field(
        max_length=400,
        description="for decision=clarification: the one question; otherwise null",
    )
    goal_requirements_json: str | None = Field(
        max_length=MAX_REQUIREMENTS_JSON_CHARS,
        description="JSON array (at most 8) of requirement objects with keys span, "
        "operation, kind, target, text, keys, order_free; null or [] when not declared",
    )


class _DuplicateKeyError(ValueError):
    pass


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKeyError(key)
        out[key] = value
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def _depth(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


def strict_json(text: str, *, field: str, max_chars: int, expect: type) -> Any:
    """Decode planner JSON text strictly (content-free error codes)."""

    import json

    if not isinstance(text, str):
        raise PlannerResponseError(
            f"{field} must be JSON text", code=f"{field}_not_text"
        )
    if len(text) > max_chars:
        raise PlannerResponseError(f"{field} is too large", code=f"{field}_too_large")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except _DuplicateKeyError as exc:
        raise PlannerResponseError(
            f"{field} has a duplicate key", code=f"{field}_duplicate_key"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise PlannerResponseError(
            f"{field} is not valid JSON", code=f"{field}_malformed"
        ) from exc
    if not isinstance(value, expect):
        raise PlannerResponseError(
            f"{field} has the wrong JSON type", code=f"{field}_wrong_type"
        )
    if _depth(value) > MAX_JSON_DEPTH:
        raise PlannerResponseError(
            f"{field} is nested too deeply", code=f"{field}_too_deep"
        )
    return value


def decode_planner_envelope(
    envelope: BaseModel, operation_names: tuple[str, ...]
) -> PlannerTurn:
    """Envelope -> typed turn -> PlannerTurn, with no weaker validation than before.

    Structural decision rules are checked here; operation membership, parameter
    names and types, UI primitives and the requirement ledger shape are then
    validated by ``build_action_response_model`` (the previous provider schema,
    now internal) and ``materialize_planner_response``.
    """

    from pydantic import ValidationError

    if not isinstance(envelope, HandsPlannerEnvelope):
        raise PlannerResponseError(
            "planner envelope was not typed", code="untyped_envelope"
        )
    names = tuple(dict.fromkeys(str(item).strip() for item in operation_names if item))
    decision = envelope.decision
    operation = envelope.operation or None
    has_parameters = envelope.parameters_json not in (None, "")
    question = (envelope.clarification_question or "").strip() or None
    if decision == "action":
        if operation is None or not has_parameters or question is not None:
            raise PlannerResponseError(
                "an action decision needs an operation and parameters and no question",
                code="contradictory_decision",
            )
        if operation not in names:
            raise PlannerResponseError(
                "planner chose an operation outside the candidates",
                code="unknown_operation",
            )
    elif decision == "clarification":
        if question is None or operation is not None or has_parameters:
            raise PlannerResponseError(
                "a clarification needs a question and no action",
                code="contradictory_decision",
            )
    elif operation is not None or has_parameters or question is not None:
        raise PlannerResponseError(
            "a completion cannot carry an action or a question",
            code="contradictory_decision",
        )

    requirements: list[Any] = []
    if envelope.goal_requirements_json not in (None, ""):
        requirements = strict_json(
            envelope.goal_requirements_json,
            field="goal_requirements_json",
            max_chars=MAX_REQUIREMENTS_JSON_CHARS,
            expect=list,
        )
        if len(requirements) > MAX_REQUIREMENTS:
            raise PlannerResponseError(
                "too many requirements", code="goal_requirements_json_too_many"
            )
        # null == not stated: drop null members so defaults apply. A null span or
        # operation therefore still fails the typed contract (both are required).
        requirements = [
            {key: value for key, value in item.items() if value is not None}
            if isinstance(item, dict)
            else item
            for item in requirements
        ]
    payload: dict[str, Any] = {
        "goal_requirements": requirements,
        "actions": [],
        "goal_complete": decision == "complete",
        "clarification_question": question,
    }
    if decision == "action":
        payload["actions"] = [
            {
                "operation": operation,
                "parameters": strict_json(
                    envelope.parameters_json,
                    field="parameters_json",
                    max_chars=MAX_PARAMETERS_JSON_CHARS,
                    expect=dict,
                ),
                "evidence": envelope.evidence,
            }
        ]
    typed_model = build_action_response_model(names)
    try:
        typed = typed_model.model_validate(payload, strict=False)
    except ValidationError as exc:
        locations = {
            str(error["loc"][0]) if error.get("loc") else "turn"
            for error in exc.errors()
        }
        code = (
            "invalid_requirements"
            if locations == {"goal_requirements"}
            else "invalid_action"
            if "actions" in locations
            else "invalid_turn"
        )
        raise PlannerResponseError(
            "planner turn failed the typed contract", code=code
        ) from exc
    return materialize_planner_response(typed)
