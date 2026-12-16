"""正文台账随正文保存自动维护（事实层契约）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from hastings.workspace.files.prose_ledger import (
    LEDGER_FILENAME,
    load_ledger,
    record_chapter,
    save_ledger,
)
from hastings.workspace.files.workspace import FileView, Workspace
from hastings.workspace.revisions.chapter_writing import ProseSaveResult, save_chapter_prose
from hastings.workspace.revisions.store import chapter_id_for_path


@pytest.fixture
def env(tmp_path: Path) -> tuple[Workspace, Path]:
    workspace = Workspace.create(tmp_path / "书")
    state_root = tmp_path / "state"
    return workspace, state_root


def _seed_chapter(workspace: Workspace) -> FileView:
    """建一章只有标题骨架的正文文件。"""
    return workspace.create_chapter("第一章")


def _save(
    workspace: Workspace,
    state_root: Path,
    chapter: FileView,
    *,
    key: str,
    text: str,
    expected_digest: str | None = None,
) -> ProseSaveResult:
    return save_chapter_prose(
        workspace,
        state_root,
        chapter_id=chapter_id_for_path(chapter.path),
        text=text,
        expected_digest=expected_digest or chapter.digest,
        request_key=key,
    )


def test_commit_records_chapter_in_ledger(env: tuple[Workspace, Path]) -> None:
    workspace, state_root = env
    chapter = _seed_chapter(workspace)
    ledger_path = workspace.root / LEDGER_FILENAME
    assert load_ledger(ledger_path).chapters == {}

    _save(workspace, state_root, chapter, key="prose:a", text="# 第一章\n\n林砚推开了旅馆的门。\n")

    ledger = load_ledger(ledger_path)
    assert set(ledger.chapters) == {1}
    assert ledger.chapters[1]


def test_recommit_overwrites_revision(env: tuple[Workspace, Path]) -> None:
    """重复入档按覆盖处理，指纹取最新。"""
    workspace, state_root = env
    chapter = _seed_chapter(workspace)
    ledger_path = workspace.root / LEDGER_FILENAME
    first = _save(workspace, state_root, chapter, key="prose:c1", text="# 第一章\n\n第一版。\n")
    recorded_first = load_ledger(ledger_path).chapters[1]

    second = _save(
        workspace,
        state_root,
        chapter,
        key="prose:c2",
        text="# 第一章\n\n第二版。\n",
        expected_digest=first.prose_digest,
    )

    assert first.committed_change_id != second.committed_change_id
    ledger = load_ledger(ledger_path)
    assert ledger.chapters == {1: second.prose_digest}
    assert ledger.chapters[1] != recorded_first


def test_ledger_survives_recovery_replay(env: tuple[Workspace, Path]) -> None:
    """恢复路径重放登记：同章同指纹幂等。"""
    workspace, state_root = env
    chapter = _seed_chapter(workspace)
    _save(workspace, state_root, chapter, key="prose:d", text="# 第一章\n\n林砚推开了旅馆的门。\n")
    ledger_path = workspace.root / LEDGER_FILENAME
    recorded = load_ledger(ledger_path).chapters[1]

    save_ledger(ledger_path, record_chapter(load_ledger(ledger_path), 1, recorded))
    assert load_ledger(ledger_path).chapters == {1: recorded}


def test_reverting_to_skeleton_removes_entry(env: tuple[Workspace, Path]) -> None:
    """章节被改回只剩骨架时撤除登记。"""
    workspace, state_root = env
    chapter = _seed_chapter(workspace)
    ledger_path = workspace.root / LEDGER_FILENAME
    saved = _save(workspace, state_root, chapter, key="prose:e", text="# 第一章\n\n有正文。\n")
    assert set(load_ledger(ledger_path).chapters) == {1}

    _save(
        workspace,
        state_root,
        chapter,
        key="prose:e2",
        text="# 第一章\n",
        expected_digest=saved.prose_digest,
    )

    assert load_ledger(ledger_path).chapters == {}
