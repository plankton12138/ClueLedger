"""修改完成后的只读检查阶段：装配检查范围、调用检查工具集与生成兜底报告。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING

from hastings.prompts.reviewing import REVIEW_INSTRUCTIONS, review_task_prompt
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.review import ReviewStore
from hastings.workspace.chat.turn_helpers import (
    TurnInfo,
    _append_event,
    _keep_recent_tokens,
    _written_targets,
)
from hastings.workspace.files.state_store import state_chapter
from hastings.workspace.ops.model_activity import RecordedProvider

if TYPE_CHECKING:
    from hastings.workspace.chat.agent import RunContext
    from hastings.workspace.chat.service import TurnService


async def review_after_write(
    service: TurnService,
    info: TurnInfo,
    run: RunContext,
    snapshot: ModelSnapshot,
    *,
    turns_used: int = 0,
) -> bool:
    """修改完成后的只读检查：同一轮、同一模型连接，工具换成检查工具集。

    修改已经落盘，检查失败不能把它撤掉：这里只决定整轮状态与报告内容。检查是同一轮
    的第二阶段，回合上限要接着写作阶段已用的部分算，不能重新拿满。
    """
    from hastings.workspace.chat.agent import build_harness, build_turn_assembly

    request = run.review_request
    if request is None:
        return False
    targets = request.targets or _written_targets(run)
    remaining = max(service.max_turns - turns_used, 0)
    if remaining <= 0:
        append_review_incomplete(
            service, info, "写作阶段已用完本轮的回合上限，没有进入检查阶段", targets=targets
        )
        return False
    if not targets:
        append_review_incomplete(service, info, "没有可检查的目标")
        return False
    try:
        cutoff = state_chapter(
            service.workspace,
            targets=targets,
            explicit=info.context.state_chapter if info.context else None,
        )
        # 检查阶段同样注入结构层（铁律是检查依据之一）与台账事实，不做对账——
        # 检查不改写目标章，缺章拦截只在写作装配发生。
        structure_text, ledger_text, structure_snapshot = service._structure_injection(info)
        assembly = build_turn_assembly(
            service.workspace,
            mode="review",
            as_of_chapter=cutoff,
            instructions=REVIEW_INSTRUCTIONS,
            structure=structure_text,
            ledger=ledger_text,
        )
        _append_event(
            service.store,
            info.conversation_id,
            info.turn_id,
            "state_injected",
            {**assembly.summary(), "structure": structure_snapshot.to_dict()},
        )
        harness = build_harness(
            provider=RecordedProvider(
                snapshot.provider,
                service.activity,
                run.record,
                stage="review",
                identity=f"{snapshot.connection_id}:{snapshot.model}",
                limits=snapshot.limits,
                pricing=snapshot.pricing,
                keep_recent_tokens=_keep_recent_tokens(
                    snapshot.limits.input_limit() if snapshot.limits else None
                ),
                enforce_budget=True,
            ),
            model=snapshot.model,
            workspace=service.workspace,
            run=run,
            max_turns=remaining,
            # 本轮已读覆盖必须对应检查模型实际获得的原文和工具结果。
            history=list(service._harnesses[info.turn_id].messages),
            mode="review",
            assembly=assembly,
            review_targets=targets,
            review_store=ReviewStore(service.store.root),
        )
        service._harnesses[info.turn_id] = harness
        prompt = review_task_prompt(request.requirement, "、".join(targets))
        await service._consume(harness, info, prompt)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # 检查失败不能吞掉已完成的修改
        append_review_incomplete(service, info, f"检查没有完成：{exc}", targets=targets)
        return False
    if not has_review_report(service, info):
        append_review_incomplete(service, info, "检查阶段没有生成报告", targets=targets)
        return False
    return True


def has_review_report(service: TurnService, info: TurnInfo) -> bool:
    for event in service.store.events(info.conversation_id):
        if event.get("type") != "review_finished" or event.get("turn_id") != info.turn_id:
            continue
        if event.get("status") != "incomplete":
            return True
    return False


def append_review_incomplete(
    service: TurnService,
    info: TurnInfo,
    note: str,
    *,
    targets: Sequence[str] | None = None,
) -> None:
    """没有报告也要留下记录：界面据此说明「检查未完成」，不冒充通过。"""
    payload: dict[str, object] = {
        "report_id": None,
        "status": "incomplete",
        "targets": list(info.review_paths if targets is None else targets),
        "findings": [],
        "uncovered": [note],
    }
    _append_event(service.store, info.conversation_id, info.turn_id, "review_finished", payload)
