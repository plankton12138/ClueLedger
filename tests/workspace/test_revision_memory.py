import json
from dataclasses import replace
from pathlib import Path

import pytest

from hastings.prompts.minimal import MINIMAL_WRITING_INSTRUCTIONS
from hastings.workspace.context.builder import build_assembled_context
from hastings.workspace.core.atomic_io import atomic_write_json
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.revisions.memory import select_revision_memory
from hastings.workspace.revisions.store import RevisionRecord, RevisionStore, record_prose_revision


def _record(num: int) -> RevisionRecord:
    return RevisionRecord(
        id=f"revision_{num}",
        chapter_id="ch",
        path="正文/0001 山.md",
        change_id="c",
        source="author",
        before_digest="a",
        after_digest="b",
        confirmed_at=f"2026-01-{num:02}",
        before_text="旧开头\n\n中间\n\n旧结尾",
        after_text="新开头\n\n中间\n\n新结尾",
    )


def test_session_merge_revalidates_selected_hunks(tmp_path: Path) -> None:
    store = RevisionStore(tmp_path)
    draft = _record(1)

    def save(before: str, after: str, note: str = "") -> RevisionRecord | None:
        return record_prose_revision(
            store,
            chapter_id=draft.chapter_id,
            path=draft.path,
            before_text=before,
            after_text=after,
            before_digest=draft.before_digest,
            after_digest=draft.after_digest,
            edit_session_id="session",
            author_note=note,
            tags=[note] if note else (),
        )

    assert save("# 山", draft.before_text) is None
    assert save(draft.before_text, draft.before_text + "续写") is None
    record = save(draft.before_text, draft.after_text, "初稿")
    assert record is not None
    first, last = record.hunks
    store.update_memory(record.id, selected_hunk_ids=[last.id, first.id])
    revised = draft.after_text + "\n\n补充"
    appended = save(draft.after_text, revised)
    assert appended is not None
    assert appended.selected_hunk_ids == (last.id, first.id)
    updated = save(revised, draft.after_text.replace("新结尾", "旧结尾"), "定稿")
    assert updated is not None
    assert updated.author_note == "定稿" and updated.tags == ("定稿",)
    assert updated.selected_hunk_ids == (first.id,)
    assert store.require(record.id) == updated


def test_old_record_and_atomic_update(tmp_path: Path) -> None:
    store = RevisionStore(tmp_path)
    rev = store.ensure(_record(1))
    path = store.path_of(rev.id)
    raw = json.loads(path.read_text("utf8"))
    for key in ("author_note", "tags", "memory_status", "selected_hunk_ids"):
        del raw[key]
    atomic_write_json(path, raw, prefix=".revision-")
    assert store.get(rev.id) == rev
    first, last = rev.hunks
    updated = store.update_memory(
        rev.id,
        author_note="留白",
        memory_status="pinned",
        tags=[" a ", "a", "", "b"],
        selected_hunk_ids=[last.id, first.id, last.id],
    )
    assert store.get(rev.id) == updated
    assert updated.tags == ("a", "b") and updated.selected_hunk_ids == (last.id, first.id)
    for kwargs in (
        {"tags": ["x" * 33]},
        {"tags": list("123456789")},
        {"author_note": "x" * 2001},
        {"memory_status": "unknown"},
    ):
        with pytest.raises(WorkspaceError) as exc:
            store.update_memory(rev.id, **kwargs)
        assert exc.value.code == "REVISION_MEMORY_INVALID"
    with pytest.raises(WorkspaceError) as exc:
        store.update_memory(rev.id, selected_hunk_ids=["missing"])
    assert exc.value.code == "REVISION_HUNK_NOT_FOUND"
    assert store.get(rev.id) == updated
    with pytest.raises(WorkspaceError) as exc:
        store.update_memory("missing")
    assert exc.value.code == "REVISION_NOT_FOUND"
    assert not store.path_of("missing").with_suffix(".lock").exists()


def test_selection_and_writer_only(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    store = RevisionStore(tmp_path)
    assert not select_revision_memory(workspace).rendered_text
    pinned = store.ensure(replace(_record(1), source="model", memory_status="pinned"))
    store.update_memory(pinned.id, selected_hunk_ids=[pinned.hunks[-1].id])
    store.ensure(replace(_record(2), source="model"))
    store.ensure(replace(_record(3), memory_status="archived"))
    result = select_revision_memory(workspace, store)
    assert result.included == (pinned.id,)
    assert "旧开头" not in result.rendered_text and "改后：新结尾" in result.rendered_text
    small = store.ensure(_record(0))
    store.ensure(replace(_record(4), source="author_after_model", author_note="字" * 2000))
    store.ensure(replace(_record(5), author_note="字" * 2000))
    result = select_revision_memory(workspace, store)
    assert result.included == (pinned.id, "revision_5", small.id)
    assert result.excluded[0].reason == "budget"
    assert result.excluded[0].location == "修订/revision_4.md"
    assert result.used_chars == len("## 作者修订示范\n\n" + result.rendered_text) <= 4000
    writer = build_assembled_context(
        workspace, revision_memory=result.rendered_text, revision_memory_excluded=result.excluded
    )
    assert next(p for p in writer.parts if p.key == "revision_memory").excluded == result.excluded
    review = build_assembled_context(
        workspace, profile="review", revision_memory=result.rendered_text
    )
    assert all(p.key != "revision_memory" for p in review.parts)
    assert "全局文档同步" in MINIMAL_WRITING_INSTRUCTIONS
    assert (
        "修订/INDEX.md" in MINIMAL_WRITING_INSTRUCTIONS and "只读" in MINIMAL_WRITING_INSTRUCTIONS
    )


def test_oversized_pin(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    store = RevisionStore(tmp_path)
    store.ensure(
        replace(
            _record(1),
            memory_status="pinned",
            author_note="批" * 2000,
            before_text="\n\n间隔\n\n".join(["甲" * 400] * 3),
            after_text="\n\n间隔\n\n".join(["乙" * 400] * 3),
        )
    )
    result = select_revision_memory(workspace, store)
    assert result.used_chars == 0 and not result.rendered_text
    assert result.excluded[0].reason == "limit"
    pinned = store.ensure(replace(_record(0), memory_status="pinned"))
    auto = store.ensure(_record(2))
    result = select_revision_memory(workspace, store)
    assert result.included == (pinned.id, auto.id)
    assert result.excluded[0].reason == "limit"
    assert [item.id for item in result.included_items] == [pinned.id, auto.id]
    assert pinned.id in result.rendered_text and auto.id in result.rendered_text


def test_preview_matches_rendered_hunks(tmp_path: Path) -> None:
    workspace = Workspace.create(tmp_path / "book")
    store = RevisionStore(tmp_path)
    rev = store.ensure(
        replace(
            _record(1),
            before_text="\n\n间隔\n\n".join("甲乙丙丁"),
            after_text="\n\n间隔\n\n".join("春夏秋冬"),
            author_note="留白",
            tags=("节奏",),
        )
    )
    selected = [h.id for h in reversed(rev.hunks)]
    assert len(selected) == 4
    store.update_memory(rev.id, selected_hunk_ids=selected)
    result = select_revision_memory(workspace, store)
    assert "改后：春" not in result.rendered_text
    assert "included_items" not in result.summary()
    assert result.to_dict()["included_items"] == [
        {
            "id": rev.id,
            "path": rev.path,
            "source": "author",
            "memory_status": "auto",
            "author_note": "留白",
            "tags": ["节奏"],
            "hunk_ids": selected[:3],
            "chars": len(result.rendered_text.rsplit("\n\n", 1)[0]),
        }
    ]
