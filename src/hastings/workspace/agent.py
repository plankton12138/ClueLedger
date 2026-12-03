"""极简写作 Agent 装配入口：4 工具写改与版本管理 + 只读检查。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from hastings.library.modules import ModuleLibrary
from hastings.prompts import tools as prompt_tools
from hastings.prompts.minimal import MINIMAL_WRITING_INSTRUCTIONS
from hastings.prompts.reviewing import REVIEW_INSTRUCTIONS
from hastings.prompts.tools import (
    SAVE_REVIEW_REPORT_GUIDELINES,
    save_review_report_description,
)
from hastings.workspace.assembly import AssembledContext, Profile
from hastings.workspace.clues import ClueStore
from hastings.workspace.context import build_assembled_context
from hastings.workspace.errors import WorkspaceError
from hastings.workspace.files import Workspace, managed_kind
from hastings.workspace.glossary import GlossaryStore
from hastings.workspace.materials import IdeaReference, MaterialLedger
from hastings.workspace.minimal_tools import build_minimal_tools
from hastings.workspace.module_assembly import Assembly
from hastings.workspace.review import (
    ReviewDraft,
    ReviewEvidence,
    ReviewFinding,
    ReviewRequest,
    ReviewStore,
    publish_report,
    target_digests,
    validate_review_targets,
)
from hastings.workspace.revision_store import RevisionStore, record_tool_revision
from hastings.workspace.story_context import StoryContextSnapshot
from hastings.workspace.story_store import StoryStore
from hastings.workspace.task_intent import TaskIntent
from hastings.workspace.timeline import TimelineStore
from tau_agent.harness import AgentHarness, AgentHarnessConfig
from tau_agent.messages import AgentMessage, TextContent
from tau_agent.provider import ModelProvider
from tau_agent.tools import AgentTool, AgentToolResult, ToolCancellationToken, ToolUpdateCallback
from tau_agent.types import JSONValue

if TYPE_CHECKING:
    from hastings.workspace.service import WriteSession

__all__ = [
    "MAX_TURNS",
    "RequestInputs",
    "RunContext",
    "ToolMode",
    "build_harness",
    "build_tools",
    "build_turn_assembly",
    "prepare_request_inputs",
]

ToolMode = Literal["write", "review"]
MAX_TURNS = 24

_PROFILE_BY_MODE: dict[ToolMode, Profile] = {
    "write": "writer",
    "review": "review",
}


@dataclass(slots=True)
class TurnBudget:
    """本轮可用的模型回合：一次请求算一轮，工具执行后的那次响应也占一轮。"""

    total: int
    used: int = 0

    @property
    def remaining(self) -> int:
        return max(0, self.total - self.used)


@dataclass
class RunContext:
    """一轮写入的共享状态：作品目录、Git 会话、材料账本与上下文状态。"""

    workspace: Workspace
    session: WriteSession
    materials: MaterialLedger = field(default_factory=MaterialLedger)
    author_messages: tuple[tuple[int, str], ...] = ()
    emit: Callable[[str, dict[str, Any]], None] | None = None
    turn_id: str = ""
    review_request: ReviewRequest | None = None
    state_chapter: int | None = None
    assembly: Assembly = field(default_factory=Assembly)
    library: ModuleLibrary | None = None
    idea_references: tuple[IdeaReference, ...] = ()
    idea_visible: set[tuple[str, str]] = field(default_factory=set)
    state_root: Path | None = None
    current_author_text: str | None = None
    finalizing: bool = False
    conversation_id: str = ""
    assembly_digest: str = ""
    request_context: Mapping[str, Any] = field(default_factory=dict)
    story: StoryContextSnapshot | None = None
    intent: TaskIntent | None = None
    guidance: Mapping[str, Any] = field(default_factory=dict)
    operation_id: str = ""
    generation: int = 0
    pending_question: dict[str, Any] | None = None

    def record(self, event_type: str, payload: Mapping[str, Any]) -> None:
        if self.emit is not None:
            self.emit(event_type, dict(payload))

    def require_writable(self, where: str) -> None:
        """检查本代次写入资格，并输出可追溯的门控记录。"""
        try:
            if self.session.guard is not None:
                self.session.guard()
            if self.pending_question is not None:
                raise WorkspaceError(
                    code="TASK_AWAITING_INPUT_CONFLICT",
                    where=where,
                    why="本轮正在等待作者回复",
                    fix="先回复作者确认的问题",
                )
            if self.finalizing:
                raise WorkspaceError(
                    code="TASK_FINALIZING_CONFLICT",
                    where=where,
                    why="本轮任务正在收尾",
                    fix="新的修改请由作者在下一轮提出",
                )
        except WorkspaceError as error:
            self.record(
                "gate_decided",
                {
                    "name": "写入资格",
                    "where": where,
                    "decision": "blocked",
                    "code": error.code,
                    "message": error.why,
                    "fix": error.fix,
                },
            )
            raise
        self.record("gate_decided", {"name": "写入资格", "where": where, "decision": "passed"})


@dataclass(frozen=True, slots=True)
class RequestInputs:
    """一次请求真正发给模型的系统提示与工具定义。"""

    system: str
    tools: list[AgentTool]


def _input_error(name: str, why: str) -> WorkspaceError:
    return WorkspaceError(
        code="TOOL_INPUT_INVALID",
        where=f"tools.{name}",
        why=f"参数 {name} {why}",
        fix="按工具说明修正参数后重试",
    )


def _json(payload: Mapping[str, Any]) -> AgentToolResult:
    return AgentToolResult(
        content=[TextContent(text=json.dumps(payload, ensure_ascii=False, indent=2))],
        details=dict(payload),
    )


def _text_argument(arguments: Mapping[str, JSONValue], name: str) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not value:
        raise _input_error(name, "必须是非空字符串")
    return value


def _string_list_argument(arguments: Mapping[str, JSONValue], name: str) -> tuple[str, ...]:
    value = arguments.get(name)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise _input_error(name, "必须是字符串数组")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise _input_error(name, "只能包含非空字符串")
        items.append(item)
    return tuple(items)


def _evidence_items(value: JSONValue, *, field: str) -> tuple[ReviewEvidence, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise _input_error(field, "evidence 必须是数组")
    evidence: list[ReviewEvidence] = []
    for item in value:
        if not isinstance(item, dict):
            raise _input_error(field, "evidence 每一项必须是对象")
        path = item.get("path")
        digest = item.get("digest")
        start = item.get("start")
        end = item.get("end")
        quote = item.get("quote")
        if not isinstance(path, str) or not isinstance(digest, str):
            raise _input_error(field, "证据要带 path 与 digest")
        if isinstance(start, bool) or not isinstance(start, int):
            raise _input_error(field, "证据的 start 必须是整数")
        if isinstance(end, bool) or not isinstance(end, int):
            raise _input_error(field, "证据的 end 必须是整数")
        if not isinstance(quote, str):
            raise _input_error(field, "证据的 quote 必须是字符串")
        evidence.append(ReviewEvidence(path=path, digest=digest, start=start, end=end, quote=quote))
    return tuple(evidence)


def _review_findings(value: JSONValue) -> tuple[ReviewFinding, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise _input_error("findings", "必须是数组")
    findings: list[ReviewFinding] = []
    for raw in value:
        if not isinstance(raw, dict):
            raise _input_error("findings", "每一项必须是对象")
        kind = raw.get("kind")
        certainty = raw.get("certainty")
        description = raw.get("description")
        suggestion = raw.get("suggestion")
        if not isinstance(kind, str) or not isinstance(certainty, str):
            raise _input_error("findings", "kind 与 certainty 必须是字符串")
        if not isinstance(description, str) or not isinstance(suggestion, str):
            raise _input_error("findings", "description 与 suggestion 必须是字符串")
        findings.append(
            ReviewFinding(
                kind=cast(Any, kind),
                certainty=cast(Any, certainty),
                description=description,
                evidence=_evidence_items(raw.get("evidence"), field="findings"),
                suggestion=suggestion,
            )
        )
    return tuple(findings)


def _build_review_tools(
    workspace: Workspace,
    run: RunContext,
    *,
    review_targets: Sequence[str] = (),
    review_store: ReviewStore | None = None,
) -> list[AgentTool]:
    read_only_tools = [
        tool for tool in build_minimal_tools(workspace, run) if tool.name == "read"
    ]

    async def save_review_report(
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        del tool_call_id, signal, on_update
        if review_store is None:
            raise _input_error("review_store", "本轮没有开启检查保存")
        targets = _string_list_argument(arguments, "target_paths")
        validate_review_targets(targets, allowed_targets=review_targets)
        status = _text_argument(arguments, "status")
        if status not in ("findings", "no_findings", "incomplete"):
            raise _input_error("status", "只能是 findings、no_findings 或 incomplete")
        draft = ReviewDraft(
            target_paths=targets,
            target_digests=target_digests(workspace, targets),
            requirement=_text_argument(arguments, "requirement"),
            status=cast(Any, status),
            findings=_review_findings(arguments.get("findings")),
            uncovered=_string_list_argument(arguments, "uncovered"),
        )
        report = publish_report(
            draft,
            workspace=workspace,
            ledger=run.materials,
            store=review_store,
            turn_id=run.turn_id,
            allowed_targets=review_targets,
        )
        run.record(
            "review_finished",
            {
                "report_id": report.report_id,
                "status": report.status,
                "targets": list(report.target_paths),
                "findings": [item.to_dict() for item in report.findings],
                "uncovered": list(report.uncovered),
            },
        )
        return _json(
            {
                "report_id": report.report_id,
                "status": report.status,
                "findings": len(report.findings),
                "uncovered": list(report.uncovered),
            }
        )

    review_parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "target_paths": {
                "type": "array",
                "items": {
                    "type": "string",
                    **({"enum": list(review_targets)} if review_targets else {}),
                },
                "description": prompt_tools.REVIEW_TARGET_PATHS_PARAM_DESCRIPTION,
            },
            "requirement": {
                "type": "string",
                "description": prompt_tools.REVIEW_PARAMETERS_REQUIREMENT_PARAM_DESCRIPTION,
            },
            "status": {
                "type": "string",
                "enum": ["findings", "no_findings", "incomplete"],
            },
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string"},
                        "certainty": {"type": "string", "enum": ["supported", "suspected"]},
                        "description": {"type": "string"},
                        "suggestion": {"type": "string"},
                        "clue_ids": {"type": "array", "items": {"type": "string"}},
                        "evidence": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "path": {"type": "string"},
                                    "digest": {"type": "string"},
                                    "start": {"type": "integer", "minimum": 0},
                                    "end": {"type": "integer", "minimum": 0},
                                    "quote": {"type": "string"},
                                },
                                "required": ["path", "digest", "start", "end", "quote"],
                            },
                        },
                    },
                    "required": ["kind", "certainty", "description", "evidence", "suggestion"],
                },
            },
            "uncovered": {
                "type": "array",
                "items": {"type": "string"},
                "description": prompt_tools.REVIEW_UNCOVERED_PARAM_DESCRIPTION,
            },
        },
        "required": ["target_paths", "requirement", "status"],
    }
    return [
        *read_only_tools,
        AgentTool(
            name="save_review_report",
            label="保存检查报告",
            description=save_review_report_description(review_targets),
            parameters=review_parameters,
            execute_fn=save_review_report,
            prompt_guidelines=SAVE_REVIEW_REPORT_GUIDELINES,
            execution_mode="sequential",
        ),
    ]


def build_tools(
    workspace: Workspace,
    run: RunContext,
    *,
    mode: ToolMode = "write",
    review_targets: Sequence[str] = (),
    review_store: ReviewStore | None = None,
    **ignored: Any,
) -> list[AgentTool]:
    """按用途返回最小工具集：write 用 4 个 Pi 工具，review 用只读检索 + 检查报告。"""
    del ignored
    if mode == "review":
        return _build_review_tools(
            workspace,
            run,
            review_targets=review_targets,
            review_store=review_store,
        )
    return build_minimal_tools(workspace, run)


def _instructions_for(mode: ToolMode) -> str:
    return REVIEW_INSTRUCTIONS if mode == "review" else MINIMAL_WRITING_INSTRUCTIONS


def build_turn_assembly(
    workspace: Workspace,
    *,
    mode: ToolMode = "write",
    selected_path: str | None = None,
    history_facts: str = "",
    materials: str = "",
    story: str = "",
    ideas: str = "",
    modules: str = "",
    structure: str = "",
    style: str = "",
    ledger: str = "",
    instructions: str = "",
    glossary_store: GlossaryStore | None = None,
    timeline_store: TimelineStore | None = None,
    clue_store: ClueStore | None = None,
    as_of_chapter: int | None = None,
) -> AssembledContext:
    """构造本轮的系统提示装配，确保日志记录与发给模型的是同一份结果。"""
    return build_assembled_context(
        workspace,
        as_of_chapter=as_of_chapter,
        profile=_PROFILE_BY_MODE[mode],
        selected_path=selected_path,
        history_facts=history_facts,
        materials=materials,
        story=story,
        ideas=ideas,
        modules=modules,
        structure=structure,
        style=style,
        ledger=ledger,
        instructions=instructions or _instructions_for(mode),
        glossary_store=glossary_store,
        timeline_store=timeline_store,
        clue_store=clue_store,
    )


def prepare_request_inputs(
    *,
    workspace: Workspace,
    run: RunContext,
    selected_path: str | None = None,
    history_facts: str = "",
    materials: str = "",
    ideas: str = "",
    modules: str = "",
    mode: ToolMode = "write",
    review_targets: Sequence[str] = (),
    review_store: ReviewStore | None = None,
    glossary_store: GlossaryStore | None = None,
    timeline_store: TimelineStore | None = None,
    clue_store: ClueStore | None = None,
    assembly: AssembledContext | None = None,
) -> RequestInputs:
    """构造本轮的系统提示与工具定义，不执行模型、不写会话事件。"""
    resolved = assembly or build_turn_assembly(
        workspace,
        as_of_chapter=run.state_chapter,
        mode=mode,
        selected_path=selected_path,
        history_facts=history_facts,
        materials=materials,
        ideas=ideas,
        modules=modules,
        instructions=_instructions_for(mode),
        glossary_store=glossary_store,
        timeline_store=timeline_store,
        clue_store=clue_store,
    )
    tools = build_tools(
        workspace,
        run,
        mode=mode,
        review_targets=review_targets,
        review_store=review_store,
    )
    return RequestInputs(system=resolved.text, tools=tools)


def build_harness(
    *,
    provider: ModelProvider,
    model: str,
    workspace: Workspace,
    run: RunContext,
    selected_path: str | None = None,
    max_turns: int = MAX_TURNS,
    history: Sequence[AgentMessage] = (),
    history_facts: str = "",
    materials: str = "",
    ideas: str = "",
    modules: str = "",
    mode: ToolMode = "write",
    review_targets: Sequence[str] = (),
    review_store: ReviewStore | None = None,
    glossary_store: GlossaryStore | None = None,
    timeline_store: TimelineStore | None = None,
    clue_store: ClueStore | None = None,
    assembly: AssembledContext | None = None,
) -> AgentHarness:
    """单个写作 Agent：系统提示 + 4 工具 + 回合预算。"""
    inputs = prepare_request_inputs(
        workspace=workspace,
        run=run,
        selected_path=selected_path,
        history_facts=history_facts,
        materials=materials,
        ideas=ideas,
        modules=modules,
        mode=mode,
        review_targets=review_targets,
        review_store=review_store,
        glossary_store=glossary_store,
        timeline_store=timeline_store,
        clue_store=clue_store,
        assembly=assembly,
    )
    harness = AgentHarness(
        AgentHarnessConfig(
            provider=provider,
            model=model,
            system=inputs.system,
            tools=inputs.tools,
            max_turns=max_turns,
        ),
        messages=history,
    )
    budget = TurnBudget(total=max_turns)

    class BudgetProvider:
        def stream_response(self, **kwargs: Any) -> Any:
            budget.used += 1
            return provider.stream_response(**kwargs)

    harness.config.provider = BudgetProvider()

    from hastings.workspace.tool_feedback import budget_feedback

    async def report_budget(
        call: Any, result: AgentToolResult, is_error: bool
    ) -> tuple[AgentToolResult, bool]:
        del call
        return budget_feedback(result, remaining=budget.remaining), is_error

    harness.config.after_tool_call = report_budget
    return harness


def _record_prose_revision(
    run: RunContext,
    *,
    workspace: Workspace,
    path: str,
    before: str,
    after: str,
    before_digest: str,
    after_digest: str,
) -> None:
    """模型改稿后登记一次修订；登记失败不影响已经落盘的正文。"""
    if run.state_root is None or managed_kind(path) != "chapter":
        return
    if not before.strip() or not before_digest or before_digest == after_digest:
        return
    try:
        record_tool_revision(
            RevisionStore(run.state_root),
            StoryStore(run.state_root, workspace),
            path=path,
            before_text=before,
            after_text=after,
            before_digest=before_digest,
            after_digest=after_digest,
            operation_id=run.operation_id,
            author_message="\n\n".join(text for _, text in run.author_messages),
            conversation_id=run.conversation_id,
        )
    except (OSError, WorkspaceError):
        return
