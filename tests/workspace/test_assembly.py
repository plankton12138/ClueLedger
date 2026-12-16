"""上下文装配（0.6 V06-E1）。

契约：装配按用途分区，每个分区带预算与稳定 key；必装分区超预算直接失败，可裁分区裁掉
后留下原因。装配结果要能回答「这一轮给了什么、没给什么」，不只是拼出一段字符串。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hastings.workspace.chat.state import workspace_state_root
from hastings.workspace.context.assembly import Exclusion, Partition, assemble
from hastings.workspace.context.builder import build_assembled_context
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import Workspace


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace.create(tmp_path / "雪山旅馆")
    workspace.write("正文/0001 雨夜.md", "第一章 雨夜\n\n雪压住了山路。", expected_digest=None)
    return workspace


def _part(key: str, size: int, budget: int, *, required: bool = False) -> Partition:
    return Partition(key=key, title=key, text="字" * size, budget=budget, required=required)


def test_partition_over_budget_fails_when_required() -> None:
    with pytest.raises(WorkspaceError) as excinfo:
        assemble("writer", [_part("instructions", 50, 10, required=True)])
    assert excinfo.value.code == "CONTEXT_ASSEMBLY_FAILED"


def test_partition_over_budget_is_skipped_when_optional() -> None:
    result = assemble(
        "writer",
        [_part("instructions", 5, 100, required=True), _part("index", 50, 10)],
    )
    assert [part.key for part in result.parts] == ["instructions"]
    assert [(skip.key, skip.reason) for skip in result.skipped] == [("index", "budget")]
    assert "字" * 50 not in result.text


def test_empty_partition_is_reported_not_rendered() -> None:
    result = assemble(
        "writer",
        [_part("instructions", 5, 100, required=True), Partition("settings", "设定", "  ", 100)],
    )
    assert [(skip.key, skip.reason) for skip in result.skipped] == [("settings", "empty")]
    assert "## 设定" not in result.text


def test_summary_reports_candidates_left_out_by_budget() -> None:
    excluded = Exclusion(
        id="clue:门锁",
        reason="budget",
        chars=42,
        location="read_state domain=clues",
    )
    result = assemble(
        "writer",
        [
            _part("instructions", 5, 100, required=True),
            Partition("clues", "未回收线索", "正文", 100, excluded=(excluded,)),
        ],
    )

    summary = result.summary()
    parts = summary["parts"]
    assert isinstance(parts, list)
    rows = {row["key"]: row for row in parts}
    assert rows["clues"]["excluded"] == [
        {
            "id": "clue:门锁",
            "reason": "budget",
            "chars": 42,
            "location": "read_state domain=clues",
        }
    ]
    assert "excluded" not in rows["instructions"]


def test_writer_prompt_keeps_partition_headers_and_order(tmp_path: Path) -> None:
    assembled = build_assembled_context(
        _workspace(tmp_path),
        profile="writer",
        materials="- 本轮材料：`正文/0001 雨夜.md`｜已提供全文（12 字符）",
    )
    assert [part.key for part in assembled.parts] == [
        "instructions",
        "catalog",
        "materials",
    ]
    assert assembled.text.startswith("## ")


def test_summary_reports_profile_and_usage(tmp_path: Path) -> None:
    assembled = build_assembled_context(_workspace(tmp_path), profile="review")
    summary = assembled.summary()
    assert summary["profile"] == "review"
    assert {item["key"] for item in summary["parts"]} >= {"instructions", "catalog"}
    assert summary["budget"]["used"] > 0  # type: ignore[index]
    assert summary["skipped"] == []


def test_workspace_state_root_keeps_previous_path(tmp_path: Path) -> None:
    assert workspace_state_root(tmp_path, "w1") == tmp_path / "workspaces" / "w1"
