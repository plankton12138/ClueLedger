"""模块作品不注入旧文件结构；停止不依赖供应商继续返回数据。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.agent import RunContext, build_tools
from hastings.workspace.context import build_assembled_context, catalog_section
from hastings.workspace.files import Workspace
from hastings.workspace.service import TurnService, WriteSession
from hastings.workspace.state import ConversationStore
from tau_agent.messages import AssistantMessage, TextContent
from tau_agent.provider_events import AssistantStartEvent, TextDeltaEvent


@pytest.mark.parametrize("profile", ["writer", "review"])
def test_module_only_workspace_has_no_phantom_settings_partition(
    tmp_path: Path,
    profile: Any,
) -> None:
    workspace = Workspace.create(tmp_path / "book")
    assembled = build_assembled_context(
        workspace,
        profile=profile,
        modules="人物设定｜mod_test @ rev_test｜1 个条目",
    )

    assert "modules" in {part.key for part in assembled.parts}
    assert "settings" not in {part.key for part in assembled.parts}
    assert "设定集/" not in catalog_section(workspace)
    assert "尚无角色" not in assembled.text
    assert "目录创建一人一个" not in assembled.text
    if profile == "writer":
        assert "设定集/" not in assembled.text
        assert "模块人物没有对应的文件路径" in assembled.text

@pytest.mark.parametrize("partial", [False, True])
def test_stop_interrupts_silent_provider_without_waiting_for_another_event(
    tmp_path: Path,
    partial: bool,
) -> None:
    class SilentProvider:
        def __init__(self) -> None:
            self.waiting = asyncio.Event()
            self.stream_closed = False
            self.closed = False

        async def stream_response(self, **kwargs: Any) -> Any:
            try:
                if partial:
                    yield AssistantStartEvent(partial=AssistantMessage())
                    yield TextDeltaEvent(
                        content_index=0,
                        delta="已经读到的文字",
                        partial=AssistantMessage(content=[TextContent(text="已经读到的文字")]),
                    )
                self.waiting.set()
                # 模拟等响应头或流中途无数据；供应商不主动检查取消令牌。
                await asyncio.Event().wait()
            finally:
                self.stream_closed = True

        async def aclose(self) -> None:
            self.closed = True

    async def scenario() -> None:
        provider = SilentProvider()
        workspace = Workspace.create(tmp_path / "book")
        store = ConversationStore(tmp_path / "state")
        service = TurnService(
            workspace,
            store,
            lambda: ModelSnapshot(
                connection_id="c", display_name="测试", model="m", provider=provider
            ),
        )
        info = await service.accept("只讨论开篇", "stop-silent")
        await asyncio.wait_for(provider.waiting.wait(), timeout=1)
        started = time.monotonic()
        await service.pause_operation(info.operation_id, "pause")
        await service.pause_operation(info.operation_id, "pause")  # 重复停止不重复写事件。
        await asyncio.wait_for(service.wait(info.turn_id), timeout=1)
        assert time.monotonic() - started < 1
        events = store.events(info.conversation_id)
        runs = [event for event in events if event["type"] == "run_finished"]
        assert runs[-1]["status"] == "stopped"
        assert sum(event["type"] == "stop_requested" for event in events) == 1
        # 统一操作记录暂停，而不是把这一轮记成完成。
        assert service.operation(info.operation_id).status == "paused"
        finished = [event for event in events if event["type"] == "model_request_finished"]
        assert len(finished) == 1
        assert finished[0]["status"] == "stopped"
        assert finished[0]["stop_reason"] == "aborted"
        assert not [event for event in events if event["type"] == "error"]
        assert provider.closed and provider.stream_closed
        assert service.active_turn() is None
        if partial:
            blocks = [event for event in events if event["type"] == "assistant_block_finished"]
            assert blocks[-1]["text"] == "已经读到的文字"
            assert blocks[-1]["completion"] == "stopped"

    asyncio.run(scenario())
