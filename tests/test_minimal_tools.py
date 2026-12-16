"""Tests for the Pi-style minimal 4-tool harness (read / write / edit / version)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from hastings.workspace.chat.agent import RunContext, prepare_request_inputs
from hastings.workspace.chat.minimal_tools import MINIMAL_TOOL_NAMES, build_minimal_tools
from hastings.workspace.chat.service import WriteSession
from hastings.workspace.context.materials import MaterialLedger
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.style_io import write_style_document
from hastings.workspace.files.workspace import Workspace

_STRUCTURE_V1 = """# 雪见馆 · 全书结构

## 铁律
1. 第三人称有限视角。

## 章节骨架
- **第1章 雪见峠**：搭末班车上山。
"""


def _make_run(workspace: Workspace, *, turn_id: str = "turn-1") -> tuple[RunContext, list[tuple]]:
    events: list[tuple] = []
    repo = GitRepo(workspace.root)
    repo.init()
    session = WriteSession(workspace, instruction="作者请求")
    run = RunContext(
        workspace=workspace,
        session=session,
        materials=MaterialLedger(),
        author_messages=((1, "作者请求"),),
        current_author_text="作者请求",
        turn_id=turn_id,
        emit=lambda kind, payload: events.append((kind, payload)),
        state_root=workspace.root / ".state",
    )
    return run, events


def _tool_map(workspace: Workspace, run: RunContext) -> dict:
    return {tool.name: tool for tool in build_minimal_tools(workspace, run)}


def test_prepare_request_inputs_uses_minimal_4_tools_and_prompt(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    run, _ = _make_run(workspace)
    inputs = prepare_request_inputs(workspace=workspace, run=run, mode="write")
    assert {tool.name for tool in inputs.tools} == MINIMAL_TOOL_NAMES
    assert sorted(MINIMAL_TOOL_NAMES) == ["edit", "read", "version", "write"]
    assert "可用工具（仅 4 个）" in inputs.system
    assert "set_task_scope" not in inputs.system


def test_minimal_read_write_edit_and_guardrails(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    write_style_document(workspace, text="# 写作约定\n\n- 禁止心理全知。\n", expected_digest=None)
    run, events = _make_run(workspace)
    tools = _tool_map(workspace, run)

    async def scenario() -> None:
        # 1. read() lists STYLE.md initially (STRUCTURE.md appears once written)
        listing = await tools["read"].execute("c1", {})
        paths = {item["path"] for item in listing.details["files"]}
        assert paths == {"STYLE.md"}

        # 2. read(path="STYLE.md") works (readonly=True)
        style = await tools["read"].execute("c2", {"path": "STYLE.md"})
        assert style.details["readonly"] is True
        assert "禁止心理全知" in style.details["text"]

        # 3. write/edit on STYLE.md rejected with STYLE_READONLY
        with pytest.raises(WorkspaceError) as exc_write_style:
            await tools["write"].execute("c3", {"path": "STYLE.md", "text": "hack"})
        assert exc_write_style.value.code == "STYLE_READONLY"

        with pytest.raises(WorkspaceError) as exc_edit_style:
            await tools["edit"].execute(
                "c4", {"path": "STYLE.md", "old_text": "禁止心理全知", "new_text": "允许"}
            )
        assert exc_edit_style.value.code == "STYLE_READONLY"

        # 4. write(path) on unmanaged path rejected with PATH_NOT_MANAGED
        with pytest.raises(WorkspaceError) as exc_unmanaged:
            await tools["write"].execute("c5", {"path": "../escape.md", "text": "nope"})
        assert exc_unmanaged.value.code == "PATH_NOT_MANAGED"

        # 5. Direct write without set_task_scope/digest creates chapter 1 and prepares git baseline
        created = await tools["write"].execute(
            "c6",
            {
                "path": "正文/0001 雪见峠.md",
                "text": "# 第一章 雪见峠\n\n候车棚只有一盏灯。\n\n门厅暖和起来。",
            },
        )
        assert created.details["action"] == "create"
        assert (workspace.root / "正文/0001 雪见峠.md").is_file()

        # 6. edit supports single and batch replacements, and rejects missing/ambiguous
        edited_one = await tools["edit"].execute(
            "c7",
            {
                "path": "正文/0001 雪见峠.md",
                "old_text": "候车棚只有一盏灯。",
                "new_text": "候车棚只有一盏灰暗的灯。",
            },
        )
        assert edited_one.details["edits"] == 1

        edited_batch = await tools["edit"].execute(
            "c8",
            {
                "path": "正文/0001 雪见峠.md",
                "edits": [
                    {"old_text": "门厅暖和起来。", "new_text": "门厅烧着炭火。"},
                ],
            },
        )
        assert edited_batch.details["edits"] == 1

        with pytest.raises(WorkspaceError) as exc_missing:
            await tools["edit"].execute(
                "c9",
                {"path": "正文/0001 雪见峠.md", "old_text": "不存在的句子", "new_text": "x"},
            )
        assert exc_missing.value.code == "EDIT_MATCH_NOT_FOUND"

        # 7. read(query=...) searches across both 正文 and STYLE.md
        hits = await tools["read"].execute("c10", {"query": "灰暗"})
        assert any(row["path"] == "正文/0001 雪见峠.md" for row in hits.details["hits"])
        style_hits = await tools["read"].execute("c11", {"query": "心理全知"})
        assert any(row["path"] == "STYLE.md" for row in style_hits.details["hits"])

        # 8. write/edit on STRUCTURE.md works directly and then appears in read()
        struct_res = await tools["write"].execute(
            "c12", {"path": "STRUCTURE.md", "text": _STRUCTURE_V1}
        )
        assert struct_res.details["path"] == "STRUCTURE.md"
        listing_after = await tools["read"].execute("c13", {})
        assert "STRUCTURE.md" in {item["path"] for item in listing_after.details["files"]}

    asyncio.run(scenario())
    assert any(kind == "version_baseline" for kind, _ in events)
    assert any(kind == "file_changed" for kind, _ in events)


def test_minimal_version_log_diff_show_and_non_destructive_restore(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    run1, _ = _make_run(workspace, turn_id="t1")
    tools1 = _tool_map(workspace, run1)

    async def step1() -> str:
        await tools1["write"].execute(
            "c1",
            {
                "path": "正文/0001 雪见峠.md",
                "text": "# 第一章 雪见峠\n\n第一版正文。",
            },
        )
        await tools1["write"].execute(
            "c2",
            {"path": "STRUCTURE.md", "text": _STRUCTURE_V1},
        )
        res = run1.session.finish("completed")
        assert res.commit is not None
        return res.commit

    v1_commit = asyncio.run(step1())

    # Turn 2 modifies chapter 1 and adds chapter 2
    run2, _ = _make_run(workspace, turn_id="t2")
    tools2 = _tool_map(workspace, run2)

    async def step2() -> str:
        await tools2["edit"].execute(
            "c3",
            {
                "path": "正文/0001 雪见峠.md",
                "old_text": "第一版正文。",
                "new_text": "第二版误改内容。",
            },
        )
        await tools2["write"].execute(
            "c4",
            {"path": "正文/0002 晚饭.md", "text": "# 第二章 晚饭\n\n多余章节。"},
        )
        res = run2.session.finish("completed")
        assert res.commit is not None
        return res.commit

    v2_commit = asyncio.run(step2())
    assert v2_commit != v1_commit

    # Turn 3 inspects log, diff, show, and restores v1 non-destructively
    run3, _ = _make_run(workspace, turn_id="t3")
    tools3 = _tool_map(workspace, run3)

    async def step3() -> None:
        log_res = await tools3["version"].execute("c5", {"action": "log", "limit": 5})
        shas = [c["commit"] for c in log_res.details["commits"]]
        assert v2_commit in shas
        assert v1_commit in shas

        diff_res = await tools3["version"].execute("c6", {"action": "diff", "commit": v2_commit})
        assert "第二版误改内容" in diff_res.details["diff"]

        show_res = await tools3["version"].execute(
            "c7",
            {"action": "show", "commit": v1_commit, "path": "正文/0001 雪见峠.md"},
        )
        assert "第一版正文" in show_res.details["text"]

        # Full workspace restore to v1 removes chapter 2 and restores chapter 1
        restored = await tools3["version"].execute("c8", {"action": "restore", "commit": v1_commit})
        assert restored.details["restored_commit"] == v1_commit
        assert "正文/0001 雪见峠.md" in restored.details["paths"]
        assert "正文/0002 晚饭.md" in restored.details["paths"]
        assert "第一版正文" in workspace.read("正文/0001 雪见峠.md").text
        assert not (workspace.root / "正文/0002 晚饭.md").exists()

        finish = run3.session.finish("completed")
        assert finish.commit is not None
        assert finish.commit != v1_commit

    asyncio.run(step3())
    # Git history stays linear/non-destructive (v2_commit is still in git log)
    history = [c.sha for c in GitRepo(workspace.root).log(limit=10)]
    assert v2_commit in history
    assert v1_commit in history


def test_readonly_revision_tools(tmp_path: Path) -> None:
    from hastings.workspace.revisions.store import RevisionStore, record_prose_revision

    workspace = Workspace.create(tmp_path / "book")
    run, _ = _make_run(workspace)
    assert run.state_root
    record = record_prose_revision(
        RevisionStore(run.state_root),
        path="正文/0001 雪.md",
        chapter_id="ch",
        before_text="风停了",
        after_text="雪落了",
        before_digest="a",
        after_digest="b",
        author_note="直接写景",
        tags=["节奏"],
    )
    assert record
    tools = _tool_map(workspace, run)
    path = f"修订/{record.id}.md"

    async def scenario() -> None:
        read = tools["read"].execute
        listing = await read("list", {})
        assert "修订/INDEX.md" in {row["path"] for row in listing.details["files"]}
        index = await read("index", {"path": "./修订/INDEX.md"})
        assert index.details["readonly"] and path in index.details["text"]
        assert "1 个片段（有效 0）" in index.details["text"]
        (workspace.root / record.path).write_text(record.after_text, encoding="utf8")
        index = await read("updated", {"path": "修订/INDEX.md"})
        assert "1 个片段（有效 1）" in index.details["text"]
        found = await read("search", {"path": "修订/INDEX.md", "query": "有效 1"})
        assert found.details["hits"][0]["path"] == "修订/INDEX.md"
        first = await read("first", {"path": path, "limit": 1})
        assert first.details["readonly"] and first.details["truncated"]
        second = await read("next", {"path": path, "cursor": first.details["next_cursor"]})
        assert "雪落了" in second.details["text"]
        for query, scope in [
            ("直接写景", ""),
            ("雪落了", path),
            ("风停了", "修订/"),
            ("节奏", "/"),
        ]:
            found = await read("search", {"path": scope, "query": query})
            assert found.details["hits"][0]["path"] == path
        for tool in ("edit", "write"):
            for target in (path, "/修订/../a", "修订"):
                with pytest.raises(WorkspaceError) as exc:
                    await tools[tool].execute("fail", {"path": target})
                assert exc.value.code == "REVISION_VFS_READONLY"
        for target in ("修订/../a", "修订//a.md", "修订/./a.md", "修订/a/b.md"):
            with pytest.raises(WorkspaceError) as exc:
                await read("bad", {"path": target})
            assert exc.value.code == "PATH_NOT_MANAGED"

    asyncio.run(scenario())
