"""正文保存生成修订、差异可回看、写作约定可读写。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hastings.server.file_app import create_workspace_app
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.state import RecentWorkspaces, workspace_state_root
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.revisions.store import (
    RevisionStore,
    chapter_id_for_path,
    record_prose_revision,
)
from hastings.workspace.revisions.writing_view import resolve_chapter


class _NoModel:
    def stream_response(self, **_: Any) -> Any:
        raise AssertionError("修订接口不应调用模型")


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    book = RecentWorkspaces(tmp_path / "state")
    app = create_workspace_app(
        workspaces=book,
        provider_factory=lambda: ModelSnapshot(
            connection_id="test", display_name="测试连接", model="fake", provider=_NoModel()
        ),
    )
    with TestClient(app) as opened:
        yield opened


def _seed(client: TestClient, tmp_path: Path) -> tuple[str, str, str, dict[str, Any]]:
    root = tmp_path / "book"
    opened = client.post(
        "/api/file-workspaces", json={"path": str(root), "create": not root.exists()}
    )
    workspace_id = opened.json()["id"]
    base = f"/api/file-workspaces/{workspace_id}/story"
    view = Workspace(root).create_chapter("第七章")
    chapter_id = chapter_id_for_path(view.path)
    draft = "# 第七章\n\n林岚很紧张，她害怕许砚继续追问。\n\n窗外的雨没有停。\n"
    saved = client.put(
        f"{base}/chapters/{chapter_id}/prose",
        json={
            "text": draft,
            "expected_digest": view.digest,
            "draft_revision": "draft:1",
            "request_key": "save:first",
        },
    )
    assert saved.status_code == 200, saved.text
    return workspace_id, base, chapter_id, saved.json()


def _save(
    client: TestClient,
    base: str,
    chapter_id: str,
    *,
    text: str,
    digest: str,
    key: str,
    edit_session_id: str = "",
) -> dict[str, Any]:
    response = client.put(
        f"{base}/chapters/{chapter_id}/prose",
        json={
            "text": text,
            "expected_digest": digest,
            "draft_revision": key,
            "request_key": key,
            "edit_session_id": edit_session_id,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_session_autosaves_keep_baseline_and_memory(client: TestClient, tmp_path: Path) -> None:
    workspace_id, base, chapter, saved = _seed(client, tmp_path)
    store = RevisionStore(workspace_state_root(tmp_path / "state", workspace_id))
    draft = Workspace(tmp_path / "book").read(saved["path"]).text
    first = draft.replace("很紧张", "握紧杯子")
    second = first.replace("她害怕许砚继续追问", "没有抬头")
    final = second + "\n许砚收起了笔。\n"
    digest = saved["prose_digest"]
    for index, text in enumerate((first, second, final)):
        result = _save(
            client,
            base,
            chapter,
            text=text,
            digest=digest,
            key=f"autosave:{index}",
            edit_session_id="edit:a_1-2",
        )
        digest = result["prose_digest"]
        if index == 0:
            rid = result["revision_id"]
            store.update_memory(rid, memory_status="pinned", author_note="写动作", tags=["动作"])
        assert result["revision_id"] == rid

    (record,) = store.list()
    assert record.before_text == draft and record.before_digest == saved["prose_digest"]
    assert record.after_text == final and record.after_digest == digest
    assert record.change_id == result["committed_change_id"]
    assert record.memory_status == "pinned" and record.author_note == "写动作"
    assert record.tags == ("动作",)

    next_save = _save(
        client, base, chapter, text=second, digest=digest, key="next", edit_session_id="edit:b"
    )
    assert next_save["revision_id"] != rid
    assert store.require(next_save["revision_id"]).before_text == final
    assert store.require(rid) == record
    assert len(store.list()) == 2


@pytest.mark.parametrize("suffix", ["", "\n天亮了。\n"])
def test_session_revert_removes_revision(client: TestClient, tmp_path: Path, suffix: str) -> None:
    workspace_id, base, chapter, saved = _seed(client, tmp_path)
    store = RevisionStore(workspace_state_root(tmp_path / "state", workspace_id))
    draft = Workspace(tmp_path / "book").read(saved["path"]).text
    edited = draft.replace("很紧张", "低下头")
    first = _save(
        client,
        base,
        chapter,
        text=edited,
        digest=saved["prose_digest"],
        key="edit",
        edit_session_id="a",
    )
    record = store.require(first["revision_id"])
    unchanged = _save(
        client,
        base,
        chapter,
        text=edited,
        digest=first["prose_digest"],
        key="same",
        edit_session_id="a",
    )
    assert unchanged["revision_id"] is None and unchanged["committed_change_id"] == ""
    assert store.require(record.id) == record
    reverted = _save(
        client,
        base,
        chapter,
        text=draft + suffix,
        digest=first["prose_digest"],
        key="undo",
        edit_session_id="a",
    )
    assert reverted["revision_id"] is None
    assert not store.path_of(record.id).exists()


def test_session_validation_and_request_replay(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter, saved = _seed(client, tmp_path)
    url = f"{base}/chapters/{chapter}/prose"
    body = {
        "text": "# 第七章\n\n雨停了。",
        "expected_digest": saved["prose_digest"],
        "request_key": "autosave",
        "edit_session_id": "a",
    }
    invalid = client.put(url, json={**body, "edit_session_id": "../a"})
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "PROSE_SAVE_INVALID"
    assert Workspace(tmp_path / "book").read(saved["path"]).digest == saved["prose_digest"]
    first = client.put(url, json=body)
    assert first.status_code == 200
    assert client.put(url, json=body).json() == first.json()
    conflict = client.put(url, json={**body, "edit_session_id": "b"})
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "PROSE_SAVE_REQUEST_CONFLICT"


def test_first_draft_is_not_a_revision(client: TestClient, tmp_path: Path) -> None:
    _, base, _, _ = _seed(client, tmp_path)
    view = Workspace(tmp_path / "book").create_chapter("第八章")
    chapter_id = chapter_id_for_path(view.path)
    revisions = client.get(f"{base}/chapters/{chapter_id}/revisions")

    assert revisions.status_code == 200, revisions.text
    assert revisions.json()["items"] == []


def test_revision_lists_match_legacy_chapter_by_path(client: TestClient, tmp_path: Path) -> None:
    workspace_id, base, chapter_id, _ = _seed(client, tmp_path)
    workspace = Workspace(tmp_path / "book")
    entry, _ = resolve_chapter(workspace, chapter_id)
    other = workspace.create_chapter("第八章")
    store = RevisionStore(workspace_state_root(tmp_path / "state", workspace_id))
    legacy_id = "ch_8e4a1dbe12345678"
    assert legacy_id != chapter_id
    for path, stored_id in [(entry.path, legacy_id), (other.path, chapter_id_for_path(other.path))]:
        record = record_prose_revision(
            store,
            chapter_id=stored_id,
            path=path,
            before_text="雨停了。",
            after_text="窗外的雨没有停。",
            before_digest="before",
            after_digest="after",
        )
        assert record is not None

    expected = store.list(chapter_id=legacy_id)
    assert len(expected) == 1
    for url in (
        f"{base}/chapters/{chapter_id}/revisions",
        f"{base}/revisions?chapter_id={chapter_id}",
        f"{base}/revisions?chapter_id={legacy_id}",
    ):
        response = client.get(url)
        assert response.status_code == 200, response.text
        assert [item["id"] for item in response.json()["items"]] == [expected[0].id]


def test_author_edit_creates_analyzable_revision(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter_id, saved = _seed(client, tmp_path)
    edited = "# 第七章\n\n林岚把杯沿转了半圈。「你刚才说到哪儿了？」\n\n窗外的雨没有停。\n"
    result = _save(
        client,
        base,
        chapter_id,
        text=edited,
        digest=saved["prose_digest"],
        key="save:edit-1",
    )

    assert result["revision_id"], result
    listed = client.get(f"{base}/chapters/{chapter_id}/revisions").json()
    assert [item["id"] for item in listed["items"]] == [result["revision_id"]]
    item = listed["items"][0]
    assert item["source"] == "author"
    assert item["analyzable"] is True
    assert item["active_hunk_count"] == 1
    assert item["hunk_count"] == 1

    detail = client.get(f"{base}/revisions/{result['revision_id']}").json()
    hunk = detail["hunks"][0]
    assert hunk["active"] is True
    assert hunk["before"].startswith("林岚很紧张")
    assert hunk["after"].startswith("林岚把杯沿转了半圈")
    assert any(span["kind"] == "insert" for span in hunk["inline"])


def test_revision_stays_analyzable_after_unrelated_edit(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter_id, saved = _seed(client, tmp_path)
    edited = "# 第七章\n\n林岚把杯沿转了半圈。「你刚才说到哪儿了？」\n\n窗外的雨没有停。\n"
    first = _save(client, base, chapter_id, text=edited, digest=saved["prose_digest"], key="save:a")
    second_text = edited.replace("窗外的雨没有停。", "窗外的雨小了些，檐口还在滴水。")
    second = _save(
        client, base, chapter_id, text=second_text, digest=first["prose_digest"], key="save:b"
    )

    items = client.get(f"{base}/chapters/{chapter_id}/revisions").json()["items"]
    by_id = {item["id"]: item for item in items}

    assert by_id[first["revision_id"]]["analyzable"] is True
    # 第二次只改环境描写，本身也是一次修订；但第一次的对话改写仍然可以分析。
    assert by_id[second["revision_id"]]["active_hunk_count"] == 1


def test_reverting_the_edit_leaves_history_only(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter_id, saved = _seed(client, tmp_path)
    original = (tmp_path / "book" / saved["path"]).read_text(encoding="utf-8")
    edited = "# 第七章\n\n林岚把杯沿转了半圈。「你刚才说到哪儿了？」\n\n窗外的雨没有停。\n"
    first = _save(client, base, chapter_id, text=edited, digest=saved["prose_digest"], key="save:a")
    _save(
        client,
        base,
        chapter_id,
        text=original,
        digest=first["prose_digest"],
        key="save:revert",
    )

    detail = client.get(f"{base}/revisions/{first['revision_id']}").json()

    assert detail["analyzable"] is False
    assert detail["hunks"][0]["active"] is False


def test_pure_append_is_not_a_revision(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter_id, saved = _seed(client, tmp_path)
    appended = (
        "# 第七章\n\n林岚很紧张，她害怕许砚继续追问。\n\n窗外的雨没有停。\n\n"
        "许砚合上笔记本，起身去关窗。\n"
    )
    result = _save(
        client,
        base,
        chapter_id,
        text=appended,
        digest=saved["prose_digest"],
        key="save:append",
    )

    assert result["revision_id"] is None
    assert client.get(f"{base}/chapters/{chapter_id}/revisions").json()["items"] == []


def test_saving_same_request_key_returns_same_revision(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter_id, saved = _seed(client, tmp_path)
    edited = "# 第七章\n\n林岚把杯沿转了半圈。「你刚才说到哪儿了？」\n\n窗外的雨没有停。\n"
    first = _save(
        client, base, chapter_id, text=edited, digest=saved["prose_digest"], key="save:same"
    )
    again = _save(
        client, base, chapter_id, text=edited, digest=saved["prose_digest"], key="save:same"
    )

    assert again["revision_id"] == first["revision_id"]
    assert len(client.get(f"{base}/chapters/{chapter_id}/revisions").json()["items"]) == 1


def test_style_document_round_trip_and_conflict(client: TestClient, tmp_path: Path) -> None:
    _, base, _, _ = _seed(client, tmp_path)
    empty = client.get(f"{base}/style").json()
    assert empty["exists"] is False
    assert empty["text"] == ""

    saved = client.put(
        f"{base}/style",
        json={
            "text": "写环境先写人物能感知的细节。\n",
            "expected_digest": None,
            "request_key": "style:1",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["digest"]
    assert (tmp_path / "book" / "STYLE.md").read_text(encoding="utf-8").startswith("写环境")

    replay = client.put(
        f"{base}/style",
        json={
            "text": "写环境先写人物能感知的细节。\n",
            "expected_digest": None,
            "request_key": "style:1",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True

    conflict = client.put(
        f"{base}/style",
        json={
            "text": "另一份约定。\n",
            "expected_digest": None,
            "request_key": "style:2",
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "STYLE_DIGEST_MISMATCH"

    stale = client.put(
        f"{base}/style",
        json={
            "text": "另一份约定。\n",
            "expected_digest": "stale",
            "request_key": "style:3",
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "STYLE_DIGEST_MISMATCH"


def test_tool_revision_records_model_edit(tmp_path: Path) -> None:
    from hastings.workspace.files.workspace import Workspace
    from hastings.workspace.revisions.chapter_writing import save_chapter_prose
    from hastings.workspace.revisions.store import RevisionStore, record_tool_revision

    workspace = Workspace.create(tmp_path / "book")
    state_root = tmp_path / "state"
    created = workspace.create_chapter("第七章")
    chapter_id = chapter_id_for_path(created.path)
    draft = "# 第七章\n\n林岚很紧张，她害怕许砚继续追问。\n"
    saved = save_chapter_prose(
        workspace,
        state_root,
        chapter_id=chapter_id,
        text=draft,
        expected_digest=created.digest,
        request_key="save:draft",
    )
    before = workspace.read(saved.path)
    edited = "# 第七章\n\n林岚把杯沿转了半圈。「你刚才说到哪儿了？」\n"
    after = workspace.write(saved.path, edited, expected_digest=before.digest)

    record = record_tool_revision(
        RevisionStore(state_root),
        path=after.path,
        before_text=before.text,
        after_text=after.text,
        before_digest=before.digest,
        after_digest=after.digest,
        operation_id="op_1",
        author_message="把这段改得更含蓄",
        conversation_id="conv_1",
    )

    assert record is not None
    assert record.source == "model"
    assert record.chapter_id == chapter_id
    assert record.author_message == "把这段改得更含蓄"
    detail = RevisionStore(state_root).detail(record.id, after.text)
    assert detail is not None
    assert detail.analyzable is True
    assert len(detail.hunks) == 1


def test_revision_memory_routes(client: TestClient, tmp_path: Path) -> None:
    _, base, chapter, saved = _seed(client, tmp_path)
    url = f"{base}/chapters/{chapter}/prose"
    body = {
        "text": "# 第七章\n\n杯子转了半圈。",
        "expected_digest": saved["prose_digest"],
        "request_key": "note",
        "author_note": "动作代替心理",
        "tags": [" 克制 ", "克制", "动作"],
    }
    assert client.put(url, json={**body, "tags": ["长" * 33]}).is_error
    result = client.put(url, json=body).json()
    rid = result["revision_id"]
    assert client.put(url, json=body).json()["revision_id"] == rid
    assert client.put(url, json={**body, "author_note": "另一条"}).is_error
    root = f"{base}/revisions"
    listed = client.get(root, params={"chapter_id": chapter, "status": "auto", "limit": 1}).json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["tags"] == ["克制", "动作"] and item["author_note"] == body["author_note"]
    assert item["active_hunk_count"] and item["analyzable"]
    assert client.get(root, params={"status": "other"}).status_code == 422
    assert client.get(root, params={"chapter_id": "missing"}).json()["total"] == 0
    hunk = client.get(f"{root}/{rid}").json()["hunks"][0]["id"]
    patch = f"{root}/{rid}/memory"
    assert client.patch(patch, json={"bad": 1}).status_code == 422
    updated = client.patch(
        patch,
        json={
            "memory_status": "pinned",
            "selected_hunk_ids": [hunk],
            "author_note": "用动作表现紧张",
        },
    ).json()
    assert updated["revision"]["memory_status"] == "pinned"
    assert hunk in updated["active_hunk_ids"] and updated["analyzable"]
    assert client.get(root, params={"status": "auto"}).json()["total"] == 0
    preview = client.get(root + "/memory-preview").json()
    assert preview["included"] == [rid]
    assert preview["included_items"] == [
        {
            "id": rid,
            "path": item["path"],
            "source": item["source"],
            "memory_status": "pinned",
            "author_note": "用动作表现紧张",
            "tags": ["克制", "动作"],
            "hunk_ids": [hunk],
            "chars": len(preview["rendered_text"].rsplit("\n\n", 1)[0]),
        }
    ]
    assert preview["partition_title"] == "作者修订示范"
    assert "用动作表现紧张" in preview["rendered_text"]
    assert f"修订/{rid}.md" in preview["vfs_index_text"]
    assert f"（有效 {item['active_hunk_count']}）" in preview["vfs_index_text"]
