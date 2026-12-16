"""Tests for module VFS (模块/) integrated into the 4-tool minimal harness."""

from __future__ import annotations

import asyncio
from pathlib import Path

from hastings.library.modules import ModuleLibrary
from hastings.library.records import EntryDraft
from hastings.workspace.chat.agent import RunContext, prepare_request_inputs
from hastings.workspace.chat.minimal_tools import MINIMAL_TOOL_NAMES, build_minimal_tools
from hastings.workspace.chat.service import WriteSession
from hastings.workspace.context.materials import MaterialLedger
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.modules.assembly import AssemblyStore


def _make_run(
    workspace: Workspace,
    library: ModuleLibrary,
    *,
    turn_id: str = "turn-vfs-1",
) -> tuple[RunContext, list[tuple]]:
    events: list[tuple] = []
    GitRepo(workspace.root).init()
    session = WriteSession(workspace, instruction="整理人物与资料")
    assembly = AssemblyStore(workspace.root).read()
    run = RunContext(
        workspace=workspace,
        session=session,
        materials=MaterialLedger(),
        author_messages=((1, "整理人物与资料"),),
        current_author_text="整理人物与资料",
        turn_id=turn_id,
        emit=lambda kind, payload: events.append((kind, payload)),
        assembly=assembly,
        library=library,
        state_root=workspace.root / ".state",
    )
    return run, events


def _tool_map(workspace: Workspace, run: RunContext) -> dict:
    return {tool.name: tool for tool in build_minimal_tools(workspace, run)}


def test_prepare_request_inputs_keeps_strict_4_tools_with_library(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    library = ModuleLibrary(tmp_path / "library")
    run, _ = _make_run(workspace, library)

    inputs = prepare_request_inputs(workspace=workspace, run=run, mode="write")
    assert {tool.name for tool in inputs.tools} == MINIMAL_TOOL_NAMES
    assert sorted(MINIMAL_TOOL_NAMES) == ["edit", "read", "version", "write"]
    assert "模块/ASSEMBLY.md" in inputs.system


def test_module_vfs_list_assembly_bind_and_unbind(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    library = ModuleLibrary(tmp_path / "library")
    created = library.create_module(
        kind="characters",
        name="老宅侦探组",
        entries=[
            EntryDraft(
                entry_id="detective",
                kind="character",
                title="沈砚",
                body="受邀前来调查旧案的私家侦探。",
                fields={"roles": ["侦探"], "surface": "冷静克制"},
            )
        ],
        request_key="seed-module-1",
    )
    mod_id = str(created["module"]["module_id"])
    rev_id = str(created["revision"]["revision_id"])

    run, _ = _make_run(workspace, library)
    tools = _tool_map(workspace, run)

    async def scenario() -> None:
        listing = await tools["read"].execute("c1", {})
        paths = {item["path"] for item in listing.details["files"]}
        assert "模块/ASSEMBLY.md" in paths

        before = await tools["read"].execute("c2", {"path": "模块/ASSEMBLY.md"})
        assert "## 已装入\n（空）" in before.details["text"]
        assert f"- `{mod_id}` | characters | 老宅侦探组 | head={rev_id}" in before.details["text"]

        # Edit ASSEMBLY.md to mount the existing module
        mounted = await tools["edit"].execute(
            "c3",
            {
                "path": "模块/ASSEMBLY.md",
                "old_text": "## 已装入\n（空）",
                "new_text": f"## 已装入\n- `{mod_id}` | characters | 老宅侦探组 | rev={rev_id}",
            },
        )
        assert mounted.details["bound"] == [mod_id]
        assert mounted.details["total_bindings"] == 1
        assert len(AssemblyStore(workspace.root).read().bindings) == 1

        # Directory listing now includes the mounted module entry
        after_listing = await tools["read"].execute("c4", {})
        after_paths = {item["path"] for item in after_listing.details["files"]}
        assert f"模块/{mod_id}/detective.md" in after_paths

        # Search finds text inside mounted module
        hits = await tools["read"].execute("c5", {"query": "私家侦探"})
        hit_paths = {row["path"] for row in hits.details["hits"]}
        assert f"模块/{mod_id}/detective.md" in hit_paths

        # Write ASSEMBLY.md with empty mounted section to unbind
        unmounted = await tools["write"].execute(
            "c6",
            {
                "path": "模块/ASSEMBLY.md",
                "text": "## 已装入\n（空）\n",
            },
        )
        assert unmounted.details["unbound"] == [mod_id]
        assert unmounted.details["total_bindings"] == 0
        assert len(AssemblyStore(workspace.root).read().bindings) == 0

    asyncio.run(scenario())


def test_module_vfs_write_edit_and_immutable_revisions(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    library = ModuleLibrary(tmp_path / "library")
    run, events = _make_run(workspace, library)
    tools = _tool_map(workspace, run)

    async def scenario() -> None:
        # 1. Create a module via 4-segment VFS path with YAML frontmatter
        created_butler = await tools["write"].execute(
            "c1",
            {
                "path": "模块/characters/暴雪山庄人物/butler.md",
                "text": (
                    "---\n"
                    "id: butler\n"
                    "schema_version: 1\n"
                    "kind: character\n"
                    "title: 周管家\n"
                    "fields:\n"
                    "  roles: [管家]\n"
                    "  surface: 恭敬周到，对老宅地形了如指掌\n"
                    "  revealed: 九点曾在酒窖外出现\n"
                    "  planned: 秘密掩盖了后院密道钥匙\n"
                    "---\n"
                    "在暴雪山庄服务二十年的老管家。"
                ),
            },
        )
        mod_id = created_butler.details["module_id"]
        rev1 = created_butler.details["revision_id"]
        assert created_butler.details["action"] == "create"
        assert created_butler.details["bound"] is True

        # 2. Add a second character using plain Markdown (without YAML frontmatter)
        created_detective = await tools["write"].execute(
            "c2",
            {
                "path": "模块/characters/暴雪山庄人物/detective.md",
                "text": "# 沈砚\n\n从城里赶来的刑侦顾问，擅长物证推理。",
            },
        )
        rev2 = created_detective.details["revision_id"]
        assert created_detective.details["module_id"] == mod_id
        assert rev2 != rev1

        # 3. Edit butler entry via 3-segment VFS path -> publishes immutable rev3 & upgrades binding
        edited = await tools["edit"].execute(
            "c3",
            {
                "path": f"模块/{mod_id}/butler.md",
                "old_text": "在暴雪山庄服务二十年的老管家。",
                "new_text": "在暴雪山庄服务二十年的老管家，左袖口沾着泥点。",
            },
        )
        rev3 = edited.details["revision_id"]
        assert rev3 != rev2
        assert edited.details["edits"] == 1

        # Old revision rev1 remains immutable
        old_entry = library.read_entry(module_id=mod_id, revision_id=rev1, entry_id="butler")
        assert "左袖口沾着泥点" not in old_entry["text"]

        # Current workspace binding points to rev3 and reading records material_read
        bindings = AssemblyStore(workspace.root).read().bindings
        assert len(bindings) == 1
        assert bindings[0].module.revision_id == rev3

        latest = await tools["read"].execute("c4", {"path": f"模块/{mod_id}/butler.md"})
        assert "左袖口沾着泥点" in latest.details["text"]
        assert any(kind == "material_read" for kind, _ in events)

    asyncio.run(scenario())
