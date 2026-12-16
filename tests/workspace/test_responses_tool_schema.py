"""Responses 必须保留作品工具的可选参数，不能要求模型用 0 或空串占位。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hastings.workspace.chat.agent import RunContext, build_tools
from hastings.workspace.chat.service import WriteSession
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.workspace import Workspace
from tau_ai.openai_codex import _tool_to_codex
from tau_ai.openai_compatible import _tool_to_responses


@pytest.mark.anyio
@pytest.mark.parametrize("serialize", [_tool_to_responses, _tool_to_codex])
async def test_minimal_tools_keep_optional_fields(tmp_path: Path, serialize) -> None:
    workspace = Workspace.create(tmp_path / "作品")
    GitRepo(workspace.root).init()
    run = RunContext(
        workspace,
        WriteSession(workspace, instruction="开始写第一章"),
        author_messages=((1, "开始写第一章"),),
    )
    tools = {tool.name: tool for tool in build_tools(workspace, run)}
    assert set(tools) == {"read", "write", "edit", "version"}
    for name, optional_fields in (
        ("read", ("offset", "limit", "query")),
        ("edit", ("old_text", "new_text", "edits")),
        ("version", ("commit", "path")),
    ):
        wire = serialize(tools[name])
        # strict 未指定或为 null 时，Responses 可能将可选参数转换为必填参数。
        assert wire["strict"] is False
        required = set(wire["parameters"].get("required", ()))
        for field in optional_fields:
            assert field not in required
    write_wire = serialize(tools["write"])
    assert write_wire["strict"] is False

    path = "正文/0001 最后一班车.md"
    text = "# 最后一班车\n\n小鸟游抵达了山上的旅馆。\n"
    result = await tools["write"].execute("write", {"path": path, "text": text})
    assert json.loads(result.text)["path"] == path
    assert (workspace.root / path).read_text(encoding="utf-8") == text
