"""轮次调度辅助类型、材料比对、事件记录与灵感采用回写。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.state import ConversationStore
from hastings.workspace.chat.write_session import RunResult
from hastings.workspace.context.materials import (
    ContextRequest,
    ContextSnapshot,
    DiscussionFocus,
    IdeaReference,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.modules.assembly import Assembly

if TYPE_CHECKING:
    from hastings.workspace.chat.agent import RunContext
    from hastings.workspace.chat.service import TurnService


#: 追踪一次工具/模型循环的上下文标记。
_trace_loop: ContextVar[tuple[str, str] | None] = ContextVar("trace_loop", default=None)

#: 操作结束时给作者看的一句话；空字符串表示不需要额外说明。
_OPERATION_NOTE: dict[str, str] = {
    "completed": "这一轮已经完成。",
    "paused": "已暂停；已写出的内容与已记录的改动都保留。",
    "awaiting_answer": "等你回答对话里的问题，这一轮才会继续。",
    "needs_attention": "这一轮没有全部完成；可以查看结果后继续或重新发起。",
    "failed": "这一轮失败了；已写出的内容保留。",
}

#: 受理时认识的用途；旧版本的总览、索引与资料整理不在这里。
_PURPOSES = frozenset({"chat", "review"})

#: 近期原样保留的上下限；跨轮整理不能把最近几轮也压掉。
_MIN_KEEP_TOKENS = 2_000
_DEFAULT_KEEP_TOKENS = 6_000


def _operation_target(
    purpose: str,
    targets: Sequence[str],
    review_targets: Sequence[str],
) -> str:
    """任务对象只说明「在做什么」，不从当前界面选中项推导。"""
    if purpose == "review":
        return f"核对 {len(review_targets)} 个文件" if review_targets else "核对"
    first = targets[0].rsplit("/", 1)[-1] if targets else ""
    return f"写作 · {first}" if first else "写作对话"


def _same_model_snapshot(snapshot: ModelSnapshot, raw: Mapping[str, Any]) -> bool:
    return (
        snapshot.connection_id == raw.get("connection_id")
        and snapshot.model == raw.get("model")
        and snapshot.describe() == raw.get("model_facts")
        and (snapshot.limits.as_dict() if snapshot.limits else None) == raw.get("model_limits")
    )


def _tool_mode(purpose: str) -> Literal["write", "review"]:
    return "review" if purpose == "review" else "write"


def _written_targets(run: RunContext) -> tuple[str, ...]:
    """这一轮实际写过的路径：没有显式指定检查目标时按本轮工作区改动推断。"""
    if not run.session.prepared:
        return ()
    return tuple(sorted({change.path for change in run.session.repo.changes()}))


def _append_event(
    store: ConversationStore,
    conversation_id: str,
    turn_id: str,
    kind: str,
    payload: dict[str, Any],
) -> None:
    """材料与范围事件先落盘再推送；返回值不参与判断。"""
    store.append_batch(conversation_id, [{"type": kind, "turn_id": turn_id, **payload}])


def _keep_recent_tokens(input_limit: int | None) -> int:
    """跨轮整理时近期原样保留的规模。

    按可用输入的四分之一取，上下限兜住极端容量：太小会把刚说的话压进摘要，
    太大则整理不出空间。容量未知时用默认值——它只是保留量，不是预算承诺。
    """
    if input_limit is None:
        return _DEFAULT_KEEP_TOKENS
    return max(_MIN_KEEP_TOKENS, min(input_limit // 4, _DEFAULT_KEEP_TOKENS * 4))


def _context_from_snapshot(snapshot: Mapping[str, Any]) -> ContextRequest:
    """从已持久化的上下文快照还原请求；客户端当时看到的版本不跨轮沿用。"""
    raw_pairs = snapshot.get("idea_references")
    ideas: list[tuple[str, str]] = []
    if isinstance(raw_pairs, list):
        for item in raw_pairs:
            if isinstance(item, list) and len(item) == 2:
                ideas.append((str(item[0]), str(item[1])))
    raw_paths = snapshot.get("reference_paths")
    chapter = snapshot.get("state_chapter")
    focus_raw = snapshot.get("discussion_focus")
    focus = DiscussionFocus.from_dict(focus_raw) if isinstance(focus_raw, dict) else None
    return ContextRequest(
        discussion_focus=focus,
        selected_path=str(snapshot.get("selected_path") or "") or None,
        reference_paths=(
            tuple(str(path) for path in raw_paths) if isinstance(raw_paths, list) else ()
        ),
        idea_references=tuple(ideas),
        state_chapter=(
            chapter if isinstance(chapter, int) and not isinstance(chapter, bool) else None
        ),
    )


def _dedupe(paths: Sequence[str]) -> tuple[str, ...]:
    ordered: list[str] = []
    for path in paths:
        if path not in ordered:
            ordered.append(path)
    return tuple(ordered)


def _same_materials(
    previous: dict[str, object] | None,
    request: ContextRequest,
    previous_purpose: str,
    previous_review: Sequence[str],
    purpose: str,
    review: Sequence[str],
) -> bool:
    """同键重试必须带同一份材料与用途；旧日志没有新字段时按空材料与 chat 处理。"""
    paths = _dedupe(request.reference_paths)
    observed = dict(sorted(request.observed_digests.items()))
    if previous_purpose != purpose:
        return False
    if tuple(previous_review) != tuple(review):
        return False
    if previous is None:
        return (
            not paths
            and request.selected_path is None
            and not observed
            and request.state_chapter is None
        )
    requested_ideas = [[idea_id, revision_id] for idea_id, revision_id in request.idea_references]
    return (
        previous.get("state_chapter") == request.state_chapter
        and previous.get("selected_path") == request.selected_path
        and previous.get("reference_paths") == list(paths)
        and previous.get("observed_digests") == observed
        # 灵感修订是请求身份的一部分：同键换了灵感或版本就是另一次展开。
        and list(cast(list[object], previous.get("idea_references") or [])) == requested_ideas
    )


def _short_args(arguments: dict[str, Any]) -> dict[str, Any]:
    """工具参数只保留定位信息，不把整章正文写进事件日志。"""
    kept: dict[str, Any] = {}
    for key in ("path", "source", "target", "query", "offset", "limit"):
        if key in arguments:
            kept[key] = arguments[key]
    return kept


def _excerpt(text: str, limit: int = 240) -> str:
    collapsed = " ".join(text.split())
    return collapsed[:limit]


@dataclass(frozen=True, slots=True)
class TurnInfo:
    turn_id: str
    conversation_id: str
    started_at: str
    #: 这一轮受理前的历史位置：恢复范围止于此，当前提示不会重复进入模型上下文。
    history_seq: int = 0
    title: str = ""
    #: 受理时冻结的材料身份；执行阶段按它复核版本，不反读当前界面。
    context: ContextSnapshot | None = None
    #: 本轮用途：普通对话或只读检查。
    purpose: str = "chat"
    review_paths: tuple[str, ...] = ()
    #: 受理时冻结的装配；执行阶段不再反读界面或库的新状态。
    assembly: Assembly | None = None
    assembly_digest: str | None = None
    #: 这次轮次所属的统一操作与代次；没有登记操作的旧调用为空与 1。
    operation_id: str = ""
    generation: int = 1


ActiveState = Literal["accepted", "running", "stop_requested"]


@dataclass
class ActiveTurn:
    """本作品当前被占用的那一轮；只放公开信息，不含实例与凭据。"""

    conversation_id: str
    turn_id: str
    state: ActiveState
    model: str
    connection: str
    started_at: str
    #: 这一轮所属的统一操作：任务控件用它暂停与插话，不靠界面上最后一条消息找任务。
    operation_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "conversation_id": self.conversation_id,
            "turn_id": self.turn_id,
            "state": self.state,
            "model": self.model,
            "connection": self.connection,
            "started_at": self.started_at,
            "operation_id": self.operation_id,
        }


def record_idea_applications(service: TurnService, info: TurnInfo, result: RunResult) -> None:
    """把「灵感原文确实出现在改动后的正文里」登记为已采用。

    依据是文件内容与区间，不是模型说「我用了」。找不到原文就只保留引用事实，
    不制造虚假的「已写入」。重复轮次由请求键与同位置去重，不重复登记。
    """
    if info.context is None or not info.context.ideas:
        return
    if result.recording != "committed" or not result.changed_paths:
        return
    from hastings.workspace.ideas.store import IdeaStore, IdeaUseDraft

    store = IdeaStore(service.workspace)
    for idea in info.context.ideas:
        body = idea.body.strip()
        if not body:
            continue
        for path in result.changed_paths:
            try:
                view = service.workspace.read(path)
            except WorkspaceError:
                continue
            start = view.text.find(body)
            if start < 0:
                continue
            try:
                current = store.get(idea.idea_id)
                store.add_use(
                    idea.idea_id,
                    expected_digest=str(current["digest"]),
                    use=IdeaUseDraft(
                        idea_revision_id=idea.revision_id,
                        kind="applied",
                        target_path=path,
                        target_digest=view.digest,
                        quote=body,
                        start=start,
                        end=start + len(body),
                        turn_id=info.turn_id,
                        commit=str(result.commit or ""),
                    ),
                    request_key=f"{info.turn_id}:idea-apply:{idea.idea_id}:{path}",
                )
            except WorkspaceError:
                # 关联补记失败不重跑正文：留一条待补记录，下次读取时再核对。
                defer_idea_application(service, idea, path, body, info, result)
                continue
            break


def defer_idea_application(
    service: TurnService,
    idea: IdeaReference,
    path: str,
    body: str,
    info: TurnInfo,
    result: RunResult,
) -> None:
    """正文已改好但关联没记上：留痕，不重复写入，也不假装成功。"""
    from hastings.workspace.ideas.activity import IdeaActivityIndex

    try:
        IdeaActivityIndex(service.workspace, service.store.root).defer(
            idea.idea_id,
            revision_id=idea.revision_id,
            target_path=path,
            quote=body,
            commit=str(result.commit or ""),
            turn_id=info.turn_id,
        )
    except WorkspaceError:
        # 连留痕都失败时只能放弃这次关联；本轮结果照旧。
        return
