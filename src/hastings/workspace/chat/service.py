"""一轮请求的执行与记录。

作者发出一次修改请求，可能只讨论、可能写零个到多个文件，也可能中途停止或失败。
这一层负责把「这一轮实际发生了什么」翻译成三件事：

- **内容基线**：首次真正写文件之前才准备。受管文件已有未记录的外部改动时，先单独
  记一笔「外部修改」，让作者改动和模型改动不混在同一个提交里；只读讨论不准备基线，
  也不要求仓库可写。
- **结果记录**：结束时按磁盘上的实际变化提交一次；没有变化不提交。停止或失败时
  已写入的内容仍然记一笔并标明「部分完成」。Git 失败不掩盖文件已保存的事实，
  结果记为 ``unrecorded``，可以单独补记，不重跑模型。
- **会话事件**：一轮的启动、工具过程、回复与结果是可回读的事件，界面据此补齐；
  一个作品同时只允许一轮在写，阅读不受限。

执行状态（完成/部分/失败/停止/中断）与记录状态（已提交/无变化/未记录）是两条轴：
「文件写进去了但历史没记上」必须能同时表达，不能合并成一个成功/失败。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hastings.identity import current_user_id
from hastings.library.modules import ModuleLibrary
from hastings.prompts.sections import MATERIALS_ORIGINAL_PREFIX
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat import (
    turn_compaction,
    turn_control,
    turn_helpers,
    turn_review,
    turn_stream,
)
from hastings.workspace.chat.review import ReviewStore, target_digests
from hastings.workspace.chat.state import ConversationStore
from hastings.workspace.chat.stream import ChatStreamBridge
from hastings.workspace.chat.turn_helpers import (
    _PURPOSES,
    _append_event,
    _dedupe,
    _keep_recent_tokens,
    _operation_target,
    _tool_mode,
    _trace_loop,
)
from hastings.workspace.chat.turn_helpers import (
    ActiveState as ActiveState,
)
from hastings.workspace.chat.turn_helpers import (
    ActiveTurn as ActiveTurn,
)
from hastings.workspace.chat.turn_helpers import (
    TurnInfo as TurnInfo,
)
from hastings.workspace.chat.turn_helpers import (
    _same_materials as _same_materials,
)
from hastings.workspace.chat.turn_helpers import (
    _same_model_snapshot as _same_model_snapshot,
)
from hastings.workspace.chat.write_session import (
    EXTERNAL_CHANGE_MESSAGE as EXTERNAL_CHANGE_MESSAGE,
)
from hastings.workspace.chat.write_session import (
    ProviderFactory as ProviderFactory,
)
from hastings.workspace.chat.write_session import (
    Recording as Recording,
)
from hastings.workspace.chat.write_session import (
    RunResult as RunResult,
)
from hastings.workspace.chat.write_session import (
    RunStatus as RunStatus,
)
from hastings.workspace.chat.write_session import (
    WriteSession as WriteSession,
)
from hastings.workspace.chat.write_session import (
    _summary,
)
from hastings.workspace.context.builder import ideas_section, materials_section
from hastings.workspace.context.materials import (
    ContextRequest,
    IdeaReference,
    MaterialLedger,
    PreparedReference,
    Reference,
    freeze_context,
    prepare_references,
    verify_context,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.core.run_registry import RunRegistry
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.state_store import state_chapter
from hastings.workspace.files.style_io import read_style_state
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.modules.assembly import Assembly, AssemblyStore
from hastings.workspace.modules.retrieval import module_overview
from hastings.workspace.ops.activity import ActivityStore, redact
from hastings.workspace.ops.model_activity import RecordedProvider
from hastings.workspace.ops.operations import (
    Operation,
    OperationStore,
    context_refs_of,
    new_operation_id,
)
from hastings.workspace.revisions.memory import select_revision_memory
from hastings.workspace.revisions.store import RevisionStore
from tau_agent.harness import AgentHarness
from tau_agent.messages import UserMessage
from tau_agent.provider import CancellationToken

if TYPE_CHECKING:
    from hastings.workspace.chat.agent import RunContext
    from hastings.workspace.context.compaction import CompactionRecord
    from hastings.workspace.context.compaction_ops import CompactionRunner
    from hastings.workspace.context.structure_assembly import StructureSnapshot

__all__ = [
    "EXTERNAL_CHANGE_MESSAGE",
    "ActiveTurn",
    "ProviderFactory",
    "Recording",
    "RunResult",
    "RunStatus",
    "TurnInfo",
    "TurnService",
    "WriteSession",
]


class TurnService:
    """执行一轮对话：串行写入、事件记录、停止与中断。

    一个作品同一时刻只允许一轮——**包括已受理但还没开始执行的轮次**。受理锁覆盖
    「查重 → 忙碌判断 → 写初始记录 → 占用」，不能等后台任务拿到执行锁才算忙碌：
    否则两次几乎同时的发送都会通过检查，第二个在队列里等待，作者却以为它没被接受。

    停止在受理阶段就有效：还没调用模型的轮次直接收尾为「已停止」，不必先有一个 harness。
    """

    def __init__(
        self,
        workspace: Workspace,
        store: ConversationStore,
        provider_factory: ProviderFactory,
        *,
        max_turns: int = 24,
        library: ModuleLibrary | None = None,
        run_registry: RunRegistry | None = None,
        workspace_id: str = "",
        operations: OperationStore | None = None,
    ) -> None:
        self.workspace = workspace
        self.workspace_id = workspace_id
        self.store = store
        self.activity = ActivityStore(store.root)
        self.provider_factory = provider_factory
        self.max_turns = max_turns
        #: 库在本进程里的精确版本读取入口；为空时只读作品内容。
        self.library = library
        #: 与装配接口共享的占用登记；没传时仍用本服务内部的受理锁。
        self.run_registry = run_registry
        self._admission = asyncio.Lock()
        self._lock = asyncio.Lock()
        #: 控制请求的受理锁：暂停、继续、插话与代次收尾共用，避免检查后恰逢暂停。
        self._control = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._harnesses: dict[str, AgentHarness] = {}
        self._started: set[str] = set()
        self._stopped: set[str] = set()
        self._active: ActiveTurn | None = None
        self._request_ids: dict[str, str] = {}
        self._model_snapshots: dict[str, ModelSnapshot] = {}
        #: 已撤销写入资格的代次；解码在内存里，持久事实仍是操作文件里的 generation。
        self._revoked: set[tuple[str, int]] = set()
        #: 继续要用受理时冻结的请求身份；重启后重建不出来，所以只存在于本进程。
        self._infos: dict[str, TurnInfo] = {}
        #: 每个代次的执行任务，继续之前先等上一代真正收尾。
        self._attempts: dict[tuple[str, int], asyncio.Task[None]] = {}
        #: 「等上一代收尾再开新一代」的调度任务；被回收会让继续停在半路。
        self._resume_tasks: set[asyncio.Task[None]] = set()
        self.operations = operations or OperationStore(store.root)
        self.compactions: CompactionRunner | None = None
        self.auto_compaction = True

    def _record_activity(self, info: TurnInfo, kind: str, payload: dict[str, Any]) -> None:
        summary = payload.get("stage") == "compaction"
        if kind == "model_request_started" and not summary:
            self._request_ids[info.turn_id] = str(payload["operation_id"])
        parent = (
            None
            if kind == "model_request_started" or summary
            else self._request_ids.get(info.turn_id)
        )
        loop = _trace_loop.get()
        loop_fields = {"loop_id": loop[1]} if loop and loop[0] == info.turn_id else {}
        _append_event(
            self.store,
            info.conversation_id,
            info.turn_id,
            kind,
            redact({"parent_operation_id": parent, **loop_fields, **payload}),
        )

    @property
    def busy(self) -> bool:
        return self._active is not None or self._lock.locked()

    def active_turn(self) -> ActiveTurn | None:
        return self._active

    async def accept(
        self,
        text: str,
        request_key: str,
        *,
        conversation_id: str | None = None,
        context: ContextRequest | None = None,
        purpose: str = "chat",
        review_paths: Sequence[str] = (),
    ) -> TurnInfo:
        """受理一轮并立即返回；``conversation_id`` 为空表示「首次发送即建会话」。

        ``context`` 是作者这次的当前阅读位置与显式参考。受理时只冻结路径与服务端指纹；
        自然语言定位和后来发现的材料属于执行阶段记录，不回写这份请求身份。
        """
        if purpose not in _PURPOSES:
            raise WorkspaceError(
                code="TURN_PURPOSE_UNAVAILABLE",
                where="turns.accept",
                why=f"这个用途已经不再支持：{purpose}",
                fix="回到写作页继续创作",
                details={"purpose": purpose},
            )
        async with self._admission:
            previous = self.store.find_accepted(request_key)
            if previous is not None:
                if conversation_id is not None and previous.conversation_id != conversation_id:
                    raise WorkspaceError(
                        code="REQUEST_KEY_CONFLICT",
                        where="turns.accept",
                        why="这个请求标识已经属于另一个会话",
                        fix="换一个请求标识，或回到原会话继续",
                        details={"conversation": previous.conversation_id},
                    )
                if self.store.prompt_of(previous.conversation_id, previous.turn_id) != text.strip():
                    raise WorkspaceError(
                        code="REQUEST_KEY_CONFLICT",
                        where="turns.accept",
                        why="这个请求标识已经用在另一条要求上",
                        fix="要发新的要求就换一个请求标识；要重试上一次，请保持文字不变",
                        details={"conversation": previous.conversation_id},
                    )
                if not _same_materials(
                    previous.context,
                    context or ContextRequest(),
                    previous.purpose,
                    previous.review_paths,
                    purpose,
                    tuple(review_paths),
                ):
                    raise WorkspaceError(
                        code="REQUEST_KEY_CONFLICT",
                        where="turns.accept",
                        why="这个请求标识已经用在另一份材料上",
                        fix="参考或当前路径变了就换一个请求标识；重试请保持原来的选择",
                        details={"conversation": previous.conversation_id},
                    )
                return TurnInfo(
                    turn_id=previous.turn_id,
                    conversation_id=previous.conversation_id,
                    started_at=previous.started_at,
                    history_seq=previous.last_seq - 1,
                    title=previous.title,
                )
            if self._active is not None:
                raise WorkspaceError(
                    code="WORKSPACE_BUSY_CONFLICT",
                    where="turns.accept",
                    why="这个作品还有一轮正在写入",
                    fix="等当前这轮结束或停止它，再发送新的要求",
                    details={
                        "conversation": self._active.conversation_id,
                        "turn_id": self._active.turn_id,
                    },
                )
            if conversation_id is None:
                # 先做空提示校验，再决定是否生成会话 ID：拒绝时不留任何记录。
                clean = text.strip()
                if not clean:
                    raise WorkspaceError(
                        code="PROMPT_EMPTY",
                        where="turns.accept",
                        why="提示词是空的",
                        fix="写下要让模型做什么，再发送",
                    )
            # 冻结材料版本：缺失或超限在这里失败，此时还没有写任何记录。
            frozen = freeze_context(
                self.workspace,
                context or ContextRequest(),
                state_root=self.store.root,
                library=self.library,
            )
            prompt = text
            # 装配也属于这一轮的输入：受理后作者再装卸、库再发布都不改变本轮。
            assembly_store = AssemblyStore(self.workspace.root)
            assembly_snapshot = assembly_store.read()
            assembly_digest = assembly_store.digest()
            review_targets = self._purpose_targets(purpose, review_paths)
            history_seq = self._history_cursor(conversation_id)
            turn_id = f"t_{os.urandom(4).hex()}"
            # 受理时固定这一轮的模型事实：之后切换、编辑或删除连接都不影响它。
            snapshot: ModelSnapshot | None
            failure: Exception | None = None
            try:
                snapshot = self.provider_factory()
            except Exception as exc:  # 未配置模型等情况在受理时就已经知道
                snapshot, failure = None, exc
            model_facts = snapshot.describe() if snapshot is not None else {}
            # 受理时刻的作品身份：与写前 version_baseline 不同，未写入的轮次也要能还原。
            work_commit = GitRepo(self.workspace.root).head()
            work_facts = {
                "work_commit": work_commit or "",
                "story_revision": "",
            }
            if conversation_id is None:
                accepted = self.store.create_with_first_turn(
                    text=prompt,
                    request_key=request_key,
                    turn_id=turn_id,
                    facts={**model_facts, **work_facts},
                    context=frozen.to_dict(),
                    purpose=purpose,
                    review_paths=review_targets,
                    origin="writing",
                )
            else:
                accepted = self.store.accept_turn(
                    conversation_id,
                    text=prompt,
                    request_key=request_key,
                    turn_id=turn_id,
                    facts={**model_facts, **work_facts},
                    context=frozen.to_dict(),
                    purpose=purpose,
                    review_paths=review_targets,
                    origin="writing",
                )
            # 同键复用已受理轮次时上面会提前返回，不会走到这里；新受理才记一条。
            _append_event(
                self.store,
                accepted.conversation_id,
                turn_id,
                "work_revision_recorded",
                work_facts,
            )
            # 旧记录的占位标题在首次受理时补上；作者改过的标题不动。
            if accepted.title == "新的对话":
                with suppress(WorkspaceError):
                    self.store.rename(accepted.conversation_id, _summary(prompt) or "新的对话")
            selected_digest: str | None = None
            if frozen.selected_path:
                with suppress(WorkspaceError):
                    selected_digest = self.workspace.read(frozen.selected_path).digest
            operation = Operation(
                id=new_operation_id(),
                owner=f"workspace:{self.workspace_id or accepted.conversation_id}",
                owner_user_id=current_user_id() or "",
                workspace_id=self.workspace_id,
                conversation_id=accepted.conversation_id,
                turn_id=turn_id,
                purpose=purpose,
                target=_operation_target(purpose, (), review_targets),
                model=str(model_facts.get("model", "")),
                connection=str(model_facts.get("connection_name", "")),
                context_refs=context_refs_of(frozen),
                recovery_request={
                    "context": frozen.to_dict(),
                    "assembly_digest": assembly_digest,
                    "selected_digest": selected_digest,
                    "review_paths": list(review_targets),
                    "connection_id": snapshot.connection_id if snapshot is not None else "",
                    "model": snapshot.model if snapshot is not None else "",
                    "model_facts": snapshot.describe() if snapshot is not None else {},
                    "model_limits": (
                        snapshot.limits.as_dict() if snapshot and snapshot.limits else None
                    ),
                }
                if snapshot is not None and (not frozen.selected_path or selected_digest)
                else {},
            )
            operation.instruction(prompt.strip(), "author", request_key=request_key)
            try:
                self.operations.create(operation)
            except WorkspaceError as exc:
                # 操作登记失败时这一轮没有可追踪的任务：落一条终态，不留下假「进行中」。
                self._record_terminal(
                    accepted.conversation_id,
                    turn_id,
                    "failed",
                    note=f"这次操作没能登记，没有调用模型：{exc.why}",
                )
                raise
            info = TurnInfo(
                turn_id=turn_id,
                conversation_id=accepted.conversation_id,
                started_at=accepted.started_at,
                history_seq=history_seq,
                title=accepted.title,
                context=frozen,
                purpose=purpose,
                review_paths=review_targets,
                assembly=assembly_snapshot,
                assembly_digest=assembly_digest,
                operation_id=operation.id,
                generation=operation.generation,
            )
            self._infos[operation.id] = info
            self._active = ActiveTurn(
                conversation_id=accepted.conversation_id,
                turn_id=turn_id,
                state="accepted",
                model=str(model_facts.get("model", "")),
                connection=str(model_facts.get("connection_name", "")),
                started_at=accepted.started_at,
                operation_id=operation.id,
            )
            # 占用登记放在受理成功之后：写初始记录失败不会留下假忙碌。
            if self.run_registry is not None:
                self.run_registry.mark(self.workspace.root, turn_id)
            # 初始轮次事件里的模型字段由 store 与提示一起原子写入。
            task = asyncio.create_task(self._run(info, prompt, snapshot, failure))
            self._tasks[turn_id] = task
            self._attempts[(operation.id, operation.generation)] = task
            if snapshot is not None:
                self._model_snapshots[turn_id] = snapshot
            return info

    async def wait(self, turn_id: str) -> None:
        """测试与需要同步结果的调用方使用。"""
        task = self._tasks.get(turn_id)
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task

    # -- 统一操作：暂停、继续、插话 ----------------------------------------

    def operation(self, operation_id: str) -> Operation:
        """读取操作快照；不触发模型，也不改任何事件。"""
        return self.operations.read(operation_id)

    def _last_seq(self, conversation_id: str) -> int:
        events = self.store.events(conversation_id)
        return int(events[-1]["seq"]) if events else 0

    def _append_operation_event(self, info: TurnInfo, kind: str, payload: dict[str, Any]) -> None:
        turn_control.append_operation_event(self, info, kind, payload)

    def _begin_attempt(self, info: TurnInfo) -> None:
        turn_control.begin_attempt(self, info)

    def _finish_attempt(
        self,
        info: TurnInfo,
        status: str,
        *,
        result: RunResult | None = None,
        note: str = "",
    ) -> None:
        turn_control.finish_attempt(self, info, status, result=result, note=note)

    def _require_control(
        self,
        prior: Mapping[str, Any],
        kind: str,
        operation: Operation,
        *,
        request_action: str,
        expected_generation: int | None = None,
        text: str = "",
    ) -> None:
        turn_control.require_control(
            prior,
            kind,
            operation,
            request_action=request_action,
            expected_generation=expected_generation,
            text=text,
        )

    def _require_generation(self, operation: Operation, expected: int) -> None:
        turn_control.require_generation(operation, expected)

    def _revoke(self, operation: Operation) -> None:
        turn_control.revoke(self, operation)

    def _text_guard(self, info: TurnInfo) -> Callable[[], bool]:
        return turn_control.text_guard(self, info)

    def _write_guard(self, info: TurnInfo) -> Callable[[], None]:
        return turn_control.write_guard(self, info)

    async def pause_operation(self, operation_id: str, request_key: str) -> Operation:
        """暂停：先持久撤销代次资格，再取消远端请求；重复请求返回同一结果。"""
        return await turn_control.pause_operation(self, operation_id, request_key)

    def _restore_operation_info(self, operation: Operation) -> TurnInfo:
        return turn_control.restore_operation_info(self, operation)

    async def continue_operation(
        self,
        operation_id: str,
        request_key: str,
        *,
        expected_generation: int,
        text: str = "",
    ) -> Operation:
        """继续或插话：撤销旧代次并登记新代次，两个动作在同一个控制请求里完成。"""
        return await turn_control.continue_operation(
            self,
            operation_id,
            request_key,
            expected_generation=expected_generation,
            text=text,
        )

    async def interject_operation(
        self,
        operation_id: str,
        request_key: str,
        *,
        expected_generation: int,
        text: str,
    ) -> Operation:
        """生成中插话：撤销旧代次、登记作者要求与新代次，一次请求完成。"""
        return await turn_control.interject_operation(
            self,
            operation_id,
            request_key,
            expected_generation=expected_generation,
            text=text,
        )

    def _register_generation(
        self,
        operation: Operation,
        info: TurnInfo,
        kind: str,
        text: str,
        request_key: str,
        *,
        request_action: str,
    ) -> TurnInfo:
        return turn_control.register_generation(
            self,
            operation,
            info,
            kind,
            text,
            request_key,
            request_action=request_action,
        )

    def _spawn_attempt(self, operation: Operation, info: TurnInfo, text: str) -> None:
        turn_control.spawn_attempt(self, operation, info, text)

    def _record_author_interjection(self, info: TurnInfo, text: str) -> None:
        turn_control.record_author_interjection(self, info, text)

    async def compact(
        self, conversation_id: str, *, reason: str = "manual"
    ) -> CompactionRecord | None:
        return await turn_compaction.compact(self, conversation_id, reason=reason)

    async def _compact_locked(
        self,
        conversation_id: str,
        *,
        reason: str,
        snapshot: ModelSnapshot | None,
        events: tuple[dict[str, Any], ...] | None = None,
        signal: CancellationToken | None = None,
        instruction: str = "",
        operation_id: str = "",
    ) -> CompactionRecord | None:
        return await turn_compaction.compact_locked(
            self,
            conversation_id,
            reason=reason,
            snapshot=snapshot,
            events=events,
            signal=signal,
            instruction=instruction,
            operation_id=operation_id,
        )

    async def _summarize(
        self,
        snapshot: ModelSnapshot,
        conversation_id: str,
        system: str,
        prompt: str,
        *,
        signal: CancellationToken | None = None,
        operation_id: str = "",
    ) -> str:
        return await turn_compaction.summarize(
            self,
            snapshot,
            conversation_id,
            system,
            prompt,
            signal=signal,
            operation_id=operation_id,
        )

    def mark_interrupted(self) -> list[str]:
        """进程重启后把没有正常结束的轮次标为中断；不自动继续。"""
        return turn_compaction.mark_interrupted(self)

    def _purpose_targets(self, purpose: str, review_paths: Sequence[str]) -> tuple[str, ...]:
        """校验用途与目标：检查 1–20 个文件，普通对话不能带任何目标。"""
        if purpose == "review":
            return self._review_targets(review_paths)
        if _dedupe(tuple(review_paths)):
            raise WorkspaceError(
                code="REVIEW_SCOPE_INVALID",
                where="turns.accept",
                why="普通对话不接受检查目标",
                fix="要发起检查时使用检查用途，并选择目标",
            )
        return ()

    def _review_targets(self, review_paths: Sequence[str]) -> tuple[str, ...]:
        """检查目标：1–20 个存在的受管文件；检查本身只读。"""
        targets = _dedupe(tuple(review_paths))
        if not targets:
            raise WorkspaceError(
                code="REVIEW_SCOPE_INVALID",
                where="turns.accept",
                why="检查任务没有选择文件",
                fix="选择要核对的章节或设定文件后再发起",
            )
        if len(targets) > 20:
            raise WorkspaceError(
                code="REVIEW_SCOPE_INVALID",
                where="turns.accept",
                why="一次最多检查 20 个文件",
                fix="分几次检查，每次不超过 20 个文件",
                details={"count": len(targets)},
            )
        target_digests(self.workspace, targets)
        return targets

    def _history_cursor(self, conversation_id: str | None) -> int:
        if conversation_id is None:
            return 0
        events = self.store.events(conversation_id)
        return int(events[-1]["seq"]) if events else 0

    def _structure_injection(self, info: TurnInfo) -> tuple[str, str, StructureSnapshot]:
        """结构层注入文本与装配快照。

        目标章号只来自任务元数据（作者当前打开的正文路径、章节/选段焦点），
        不从对话原话解析——口头说「写第 3 章」不是系统可知的目标，不在装配层
        对账；那道保险由起草提示词的强制对账流程承担。缺章默认改派最早
        缺章，改派说明并入台账分区文本；作者明确跳过才放行（回执记录被跳章）。
        """
        from hastings.workspace.context.structure_assembly import (
            StructureSnapshot,
            ledger_section,
            reconcile_note,
            split_structure_layers,
            structure_section_text,
        )
        from hastings.workspace.files.prose_ledger import LEDGER_FILENAME, load_ledger, reconcile
        from hastings.workspace.files.structure_io import read_structure_state

        state = read_structure_state(self.workspace)
        if not state.exists:
            # 起步前结构不存在：第 1—3 层整体缺席（STYLE 占位也不单独注入），
            # 对账与台账照常执行——台账与结构文件互不依赖。
            structure_text = ""
            layers_rules = 0
            degraded = False
        else:
            layers = split_structure_layers(state.text)
            structure_text = structure_section_text(layers)
            layers_rules = len(layers.iron_rules)
            degraded = layers.degraded
        ledger = load_ledger(self.workspace.root / LEDGER_FILENAME)
        ledger_text = ledger_section(ledger)
        target = self._metadata_target_chapter(info)
        decision = reconcile(ledger, target) if target is not None else None
        note = reconcile_note(decision)
        if note:
            ledger_text = f"{ledger_text}\n\n{note}" if ledger_text else note
        snapshot = StructureSnapshot(
            structure_injected=bool(structure_text),
            iron_rules_count=layers_rules,
            iron_rules_degraded=degraded,
            ledger_injected=bool(ledger.chapters),
            ledger_chapters=tuple(sorted(ledger.chapters)),
            reconcile_action=decision.action if decision is not None else "",
            reconcile_target=decision.target if decision is not None else None,
            reconcile_redirected_to=(
                decision.target_to
                if decision is not None and decision.action == "redirect"
                else None
            ),
            skipped_chapters=decision.skipped if decision is not None else (),
        )
        return structure_text, ledger_text, snapshot

    def _metadata_target_chapter(self, info: TurnInfo) -> int | None:
        """任务元数据里的目标章：当前打开的正文路径或章节/选段焦点；都不是则未知。"""
        context = info.context
        if context is None:
            return None
        paths: list[str] = []
        if context.selected_path:
            paths.append(context.selected_path)
        focus = context.discussion_focus
        if focus is not None and focus.kind in ("chapter", "selection") and focus.path:
            paths.append(focus.path)
        from hastings.workspace.context.structure_assembly import chapter_number_of

        for path in paths:
            number = chapter_number_of(path)
            if number is not None:
                return number
        return None

    def _prepare_materials(
        self, info: TurnInfo
    ) -> tuple[MaterialLedger, tuple[PreparedReference, ...]]:
        """登记受理快照里的显式参考，并按预算预读。

        预读是「应用实际提供了多少原文」的记录：作者选择的参考默认为必需，写作品前要读完全文；
        这一轮先给开头一段，模型用 ``read_file`` 继续读剩下的部分。
        """
        ledger = MaterialLedger()
        snapshot = info.context
        if snapshot is None or (snapshot.selected_path is None and not snapshot.references):
            # 没有参考也没有当前阅读：不写空事件，事件流保持与只讨论时一致。
            return ledger, ()
        for ref in snapshot.references:
            ledger.register(Reference(ref=ref, kind="author_selected", required=True))
        prepared = prepare_references(self.workspace, ledger, snapshot.reference_paths)
        expected = {ref.path: ref.digest for ref in snapshot.references}
        if any(item.digest != expected[item.path] for item in prepared):
            raise WorkspaceError(
                code="CONTEXT_SOURCE_CHANGED_CONFLICT",
                where="materials.prepare",
                why="参考文件在预读时发生变化",
                fix="重新读取参考文件后发送",
            )
        self.store.append_batch(
            info.conversation_id,
            [
                {
                    "type": "context_prepared",
                    "turn_id": info.turn_id,
                    "selected_path": snapshot.selected_path,
                    "references": [
                        {"path": ref.path, "digest": ref.digest} for ref in snapshot.references
                    ],
                    "provided": [
                        {
                            "path": item.path,
                            "start": item.start,
                            "end": item.end,
                            "length": item.length,
                        }
                        for item in prepared
                    ],
                }
            ],
        )
        return ledger, prepared

    def _record_terminal(
        self, conversation_id: str, turn_id: str, status: RunStatus, *, note: str = ""
    ) -> None:
        self.store.append(
            conversation_id,
            {
                "type": "run_finished",
                "turn_id": turn_id,
                "status": status,
                "recording": "no_change",
                "changed_paths": [],
                "commit": None,
                "note": note,
            },
        )

    async def _run(
        self,
        info: TurnInfo,
        text: str,
        snapshot: ModelSnapshot | None = None,
        failure: Exception | None = None,
    ) -> None:
        # 局部导入：agent 依赖本模块的 WriteSession，顶层导入会成环。
        from hastings.prompts.minimal import MINIMAL_WRITING_INSTRUCTIONS
        from hastings.workspace.chat.agent import (
            RunContext,
            build_harness,
            build_turn_assembly,
        )
        from hastings.workspace.context.boundary import RequestBoundary
        from hastings.workspace.context.compaction import active_compaction
        from hastings.workspace.context.conversation_context import (
            execution_facts,
            replay_public_messages,
        )

        # _started 与 accept() 里的 _active 不是一回事：
        # 它表示后台任务已经真正开始执行，stop() 据此决定要不要等待收尾。
        self._started.add(info.turn_id)
        # 先落地这一代的状态，模型请求才有可能被追溯；旧代次不会改写当前状态。
        self._begin_attempt(info)
        conversation_id = info.conversation_id
        # 先假定正常完成，异常分支再改写；finally 用这个值决定终态。
        status: RunStatus = "completed"
        # 目标核对留下的说明：部分完成时告诉作者还缺什么，不把模块或文字当成全部完成。
        completion_note = ""
        # 一轮对应一个 WriteSession：Git 基线、外部改动和提交都在这里收口。
        # 「执行是否成功」和「内容是否入库」是两个独立维度，不要合并成一个状态。
        session = WriteSession(self.workspace, instruction=text, guard=self._write_guard(info))
        result: RunResult | None = None
        try:
            # stop() 可能发生在任务真正被调度之前，此时还没有发出任何模型请求。
            if info.turn_id in self._stopped:
                status = "stopped"
                return
            # snapshot 由 accept() 固定后传入；为 None 说明受理时模型就不可用。
            # 复用受理时保存的 failure，避免等到调用模型才暴露配置问题。
            if snapshot is None:
                raise failure or WorkspaceError(
                    code="MODEL_NOT_CONFIGURED",
                    where="turn.model",
                    why="当前没有可用的模型来源或模型名，这一轮不会调用模型",
                    fix="在模型设置里选择连接与模型，或补齐 config.yaml 的连接配置",
                )
            # 执行锁覆盖整轮模型运行，保证同一作品同时只有一轮在改文件。
            # 它与 accept()/stop() 用的受理锁分开，避免状态查询被长任务阻塞。
            async with self._lock:
                if self._active is not None and self._active.turn_id == info.turn_id:
                    # 把运行状态暴露给前端轮询；真正的中断由 stop() 调用 harness.cancel()。
                    self._active.state = (
                        "stop_requested" if info.turn_id in self._stopped else "running"
                    )
                repo = GitRepo(self.workspace.root)
                if repo.is_repository():
                    # 仓库已初始化时先确认可写：暂存区/冲突/分离头都在调用模型前挡住。
                    repo.require_ready()
                # 只回放到受理时的 history_seq：本轮新写入的事件不能被再次喂给模型。
                history_events = tuple(
                    event
                    for event in self.store.events(conversation_id)
                    if int(event["seq"]) <= info.history_seq
                    and not (
                        event.get("type") == "author_interjected"
                        and event.get("operation_id") == info.operation_id
                        and event.get("generation") == info.generation
                    )
                )
                # 受理之后参考文件被改动：这一轮直接失败，不按旧版本继续，也不偷偷换引用。
                if info.context is not None:
                    verify_context(self.workspace, info.context, state_root=self.store.root)
                ledger, prepared = self._prepare_materials(info)
                # RunContext 是工具层能看到的运行上下文；
                # 第一次写文件时它会调用 session.prepare()，只读讨论不会产生提交。
                # 作者消息只来自 turn_started：助手回复与作品内容都不能作为授权来源。
                author_messages = tuple(
                    (int(event["seq"]), str(event["text"]))
                    for event in self.store.events(conversation_id)
                    if event.get("type") in ("turn_started", "author_interjected")
                    and isinstance(event.get("text"), str)
                    and str(event["text"]).strip()
                )
                cutoff = state_chapter(
                    self.workspace,
                    selected_path=info.context.selected_path if info.context else None,
                    targets=info.review_paths,
                    explicit=info.context.state_chapter if info.context else None,
                )
                frozen_assembly = info.assembly or Assembly()
                modules = module_overview(frozen_assembly, self.library)
                run = RunContext(
                    state_chapter=cutoff
                    if cutoff or (info.context and info.context.state_chapter is not None)
                    else None,
                    workspace=self.workspace,
                    session=session,
                    materials=ledger,
                    author_messages=author_messages,
                    current_author_text=text,
                    turn_id=info.turn_id,
                    emit=lambda kind, payload: self._record_activity(info, kind, payload),
                    assembly=frozen_assembly,
                    library=self.library,
                    idea_references=info.context.ideas if info.context else (),
                    state_root=self.store.root,
                    conversation_id=info.conversation_id,
                    assembly_digest=info.assembly_digest or "",
                    request_context=info.context.to_dict() if info.context else {},
                    operation_id=info.operation_id,
                    generation=info.generation,
                )
                review_store = ReviewStore(self.store.root)
                if info.purpose == "review":
                    # 作者直接要求检查：先记下请求，再进入只读检查。
                    _append_event(
                        self.store,
                        conversation_id,
                        info.turn_id,
                        "review_requested",
                        {
                            "requirement": text.strip(),
                            "authorization": text.strip(),
                            "targets": list(info.review_paths),
                        },
                    )
                # 装配一次，记一次：事件里的注入内容与实际发给模型的内容必须是同一份结果。
                mode = _tool_mode(info.purpose)
                turn_materials = materials_section(info.context, ledger.summaries())
                turn_ideas = ideas_section(info.context)
                # 结构层注入与确定性对账：铁律/结构全文/写作约定 + 台账事实；
                # 目标章来自任务元数据时在这里对账，改派说明并入台账分区。
                structure_text, ledger_text, structure_snapshot = self._structure_injection(info)
                # 写作约定在 write 模式下始终装入；review 检查阶段不装。
                memory = None
                style_text = ""
                style_digest = ""
                if mode == "write":
                    memory = select_revision_memory(self.workspace, RevisionStore(self.store.root))
                    style_state = read_style_state(self.workspace)
                    style_text = style_state.text
                    style_digest = style_state.digest or ""
                # 模块按需选择：目标章已知（含对账改派后的章）时叠加「本轮相关」
                # 条目段；目标未知时模块分区保持纯索引，由模型在会话内按需检索。
                effective_target = (
                    structure_snapshot.reconcile_redirected_to
                    if structure_snapshot.reconcile_action == "redirect"
                    else (
                        structure_snapshot.reconcile_target
                        if structure_snapshot.reconcile_action == "write"
                        else None
                    )
                )
                modules_selected: tuple[str, ...] = ()
                if effective_target is not None and frozen_assembly.bindings:
                    from hastings.workspace.modules.retrieval import relevant_module_note

                    relevant_note, modules_selected = relevant_module_note(
                        frozen_assembly, self.library, target_chapter=effective_target
                    )
                    if relevant_note:
                        modules = (
                            f"{modules}\n\n{relevant_note}" if modules.strip() else relevant_note
                        )
                assembly = build_turn_assembly(
                    self.workspace,
                    as_of_chapter=run.state_chapter,
                    mode=mode,
                    history_facts=execution_facts(history_events),
                    materials=turn_materials,
                    ideas=turn_ideas,
                    modules=modules,
                    structure=structure_text,
                    style=style_text,
                    revision_memory=memory.rendered_text if memory else "",
                    revision_memory_excluded=memory.excluded if memory else (),
                    ledger=ledger_text,
                    instructions=MINIMAL_WRITING_INSTRUCTIONS if mode == "write" else "",
                )
                injected = assembly.summary()
                if memory is not None:
                    injected["revision_memory"] = memory.summary()
                if style_digest:
                    injected["style"] = {"digest": style_digest, "chars": len(style_text)}
                # 结构层快照：实际注入了哪些层、对账改派了哪章、按需选中了哪些模块，
                # 作者可核对。
                injected["structure"] = dataclasses.replace(
                    structure_snapshot, modules_selected=modules_selected
                ).to_dict()
                # 这一轮实际用的是受理时冻结的装配，不是现在界面上的绑定。
                injected["frozen"] = {
                    "digest": info.assembly_digest,
                    "bindings": [binding.view() for binding in frozen_assembly.bindings],
                }
                _append_event(
                    self.store,
                    conversation_id,
                    info.turn_id,
                    "state_injected",
                    injected,
                )
                # provider、model、system、工具清单和历史在这里合并成一次可执行配置。
                # 工具清单由 build_harness 内部调用 build_tools() 注入，_run 不直接持有。
                harness = build_harness(
                    provider=RecordedProvider(
                        snapshot.provider,
                        self.activity,
                        run.record,
                        stage=mode,
                        # 请求记录带上身份与容量，用量界面据此判断占比与预算；
                        # 装配摘要参与估算指纹，资料变了旧估算就失效。
                        identity=f"{snapshot.connection_id}:{snapshot.model}",
                        limits=snapshot.limits,
                        pricing=snapshot.pricing,
                        source_revisions=(
                            {"assembly": info.assembly_digest} if info.assembly_digest else {}
                        ),
                        # 超预算时丢弃较早的完整工具往返；窗口未知时不裁。
                        keep_recent_tokens=_keep_recent_tokens(
                            snapshot.limits.input_limit() if snapshot.limits else None
                        ),
                        before_request=RequestBoundary(self, info, snapshot, history_events),
                    ),
                    model=snapshot.model,
                    workspace=self.workspace,
                    run=run,
                    max_turns=self.max_turns,
                    # 已成立的压缩记录把较早轮次换成摘要；没有记录时这就是完整公开历史。
                    history=replay_public_messages(
                        history_events, compaction=active_compaction(history_events)
                    ),
                    history_facts=execution_facts(history_events),
                    materials=turn_materials,
                    modules=modules,
                    mode=mode,
                    assembly=assembly,
                    review_targets=info.review_paths,
                    review_store=review_store,
                )
                # 原文作为独立的应用材料消息提供，避免系统分区预算截断后仍算已读。
                # 只回放本轮冻结内容；公开历史仍只记录作者原话与助手回复。
                if prepared:
                    harness.append_message(
                        UserMessage(
                            content=(
                                MATERIALS_ORIGINAL_PREFIX
                                + json.dumps(
                                    [
                                        {
                                            "path": item.path,
                                            "digest": item.digest,
                                            "start": item.start,
                                            "end": item.end,
                                            "length": item.length,
                                            "text": item.text,
                                        }
                                        for item in prepared
                                    ],
                                    ensure_ascii=False,
                                )
                            )
                        )
                    )
                self._harnesses[info.turn_id] = harness
                if info.turn_id in self._stopped:
                    # 建 harness 期间收到了停止请求：停在发出模型请求之前。
                    status = "stopped"
                    return
                # 阻塞消费事件流，直到模型循环自然结束或被取消；
                # 模型调用和工具执行本身都在 harness 内部的 run_agent_loop 里完成。
                turns_used = [0]
                truncated = await self._consume(harness, info, text, turns_used=turns_used)
                # 正常返回也可能是停止：取消令牌会让模型循环正常收尾。
                if info.turn_id in self._stopped:
                    status = "stopped"
                elif truncated:
                    # 回复被输出上限截断：文字保留，但整轮不能算作全部成功。
                    status = "partial"
                else:
                    status = "completed"
                # 只读检查没有报告，就等于没有检查结论：记为部分完成并说明原因。
                if (
                    status == "completed"
                    and info.purpose == "review"
                    and not self._has_review_report(info)
                ):
                    self._append_review_incomplete(info, "这一轮没有生成检查报告")
                    status = "partial"
                if status == "completed" and run.review_request is not None:
                    # 作者在修改任务里明确要求「改完检查」：同一轮内进入只读检查阶段。
                    published = await self._review_after_write(
                        info, run, snapshot, turns_used=turns_used[0]
                    )
                    if not published:
                        status = "partial"
        except asyncio.CancelledError:
            # 任务被外部取消（进程关闭、测试清理）。harness 已补过中断的工具结果，
            # 这里只补终态并继续向上抛，让调用方知道任务确实被取消。
            status = "stopped"
            raise
        except WorkspaceError as exc:
            # 已知业务错误，自带稳定 code；作者主动停止时抛出的收尾错误不记为失败。
            status = "stopped" if info.turn_id in self._stopped else "failed"
            if status == "failed":
                if info.purpose == "review":
                    self._append_review_incomplete(info, exc.message)
                self.store.append(
                    conversation_id,
                    {
                        "type": "error",
                        "turn_id": info.turn_id,
                        "code": exc.code,
                        "message": exc.message,
                    },
                )
        except Exception as exc:  # 一轮的失败要落到事件里，不能吞掉进程
            status = "stopped" if info.turn_id in self._stopped else "failed"
            if status == "failed":
                # 未知异常也必须落成事件：否则前端只会看到一直「进行中」。
                # 配置类错误自带稳定 code 与可读文案，原样透传比包一层更有用。
                code = getattr(exc, "code", None) or "TURN_FAILED"
                message = getattr(exc, "message", None) or f"这一轮没有完成：{exc}"
                self.store.append(
                    conversation_id,
                    {
                        "type": "error",
                        "turn_id": info.turn_id,
                        "code": code,
                        "message": message,
                    },
                )
        finally:
            if self.compactions is not None:
                await self.compactions.finish_turn(
                    info.turn_id,
                    stopped=status in ("stopped", "failed", "interrupted"),
                )
            if snapshot is not None:
                # 完成、失败、停止都关闭本轮实例：下一轮重新构造，不复用可能已失效的连接。
                await snapshot.aclose()
            # 按磁盘实际变化提交：停止或失败时已写入的内容也会入库，
            # 是否成功由 status 标明，不在这一步丢弃作者已经得到的结果。
            self.store.append_batch(
                conversation_id,
                [{"type": "run_phase", "turn_id": info.turn_id, "phase": "record"}],
            )
            result = session.finish(status)
            notes = [part for part in (completion_note, result.note) if part]
            if notes:
                result = replace(result, note="；".join(notes))
            self.store.append_batch(
                conversation_id,
                [
                    {
                        "type": "version_finished",
                        "turn_id": info.turn_id,
                        "baseline_commit": session.baseline_head,
                        "external_commit": session.external_commit,
                        **result.to_dict(),
                        "status": "failed" if result.recording == "unrecorded" else "completed",
                    }
                ],
            )
            # 正文确实写进去了才登记「已采用」；登记失败只影响这条关联，不撤销正文。
            self._record_idea_applications(info, result)
            # 终态事件：前端据此结束「进行中」状态并刷新会话与工作区。
            self.store.append(
                conversation_id,
                {
                    "type": "run_finished",
                    "turn_id": info.turn_id,
                    "operation_id": info.operation_id,
                    "generation": info.generation,
                    **result.to_dict(),
                },
            )
            # 操作状态在释放占用之前写回：继续请求看到的一定是这一代的真实终态。
            self._finish_attempt(
                info,
                status,
                result=result,
                note=result.note,
            )
            # 已经被下一代接管的旧代次不能替新代次释放占用或清空当前任务。
            latest = self._infos.get(info.operation_id) if info.operation_id else None
            superseded = latest is not None and latest.generation != info.generation
            # 先释放占用：装配接口不必等到服务内部表格清完才恢复可用。
            if not superseded and self.run_registry is not None:
                self.run_registry.release(self.workspace.root, info.turn_id)
            # 新代次一定在旧代次收尾之后才启动，所以这些清理不会碰到它。
            self._harnesses.pop(info.turn_id, None)
            self._started.discard(info.turn_id)
            self._stopped.discard(info.turn_id)
            self._tasks.pop(info.turn_id, None)
            self._request_ids.pop(info.turn_id, None)
            self._model_snapshots.pop(info.turn_id, None)
            self._attempts.pop((info.operation_id, info.generation), None)
            # 只释放自己占用的那一轮：后面受理的新轮次不能被前一轮的收尾清掉。
            if not superseded and self._active is not None and self._active.turn_id == info.turn_id:
                self._active = None

    def _record_idea_applications(self, info: TurnInfo, result: RunResult) -> None:
        turn_helpers.record_idea_applications(self, info, result)

    def _defer_idea_application(
        self,
        idea: IdeaReference,
        path: str,
        body: str,
        info: TurnInfo,
        result: RunResult,
    ) -> None:
        turn_helpers.defer_idea_application(self, idea, path, body, info, result)

    async def _review_after_write(
        self,
        info: TurnInfo,
        run: RunContext,
        snapshot: ModelSnapshot,
        *,
        turns_used: int = 0,
    ) -> bool:
        return await turn_review.review_after_write(
            self, info, run, snapshot, turns_used=turns_used
        )

    def _has_review_report(self, info: TurnInfo) -> bool:
        return turn_review.has_review_report(self, info)

    def _append_review_incomplete(
        self, info: TurnInfo, note: str, *, targets: Sequence[str] | None = None
    ) -> None:
        turn_review.append_review_incomplete(self, info, note, targets=targets)

    async def _consume(
        self,
        harness: AgentHarness,
        info: TurnInfo,
        text: str,
        *,
        turns_used: list[int] | None = None,
    ) -> bool:
        return await turn_stream.consume(self, harness, info, text, turns_used=turns_used)

    def _handle_agent_event(
        self,
        event: Any,
        info: TurnInfo,
        bridge: ChatStreamBridge,
        tools: dict[str, tuple[dict[str, Any], float]],
        *,
        request_id: str | None,
        observed_at: float,
        occurred_at: str,
        loop_id: str | None = None,
        turns_used: list[int] | None = None,
    ) -> bool:
        return turn_stream.handle_agent_event(
            self,
            event,
            info,
            bridge,
            tools,
            request_id=request_id,
            observed_at=observed_at,
            occurred_at=occurred_at,
            loop_id=loop_id,
            turns_used=turns_used,
        )
