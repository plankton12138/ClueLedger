"""纯文件写作工作台接口测试。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hastings.server.file_app import create_workspace_app
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.state import RecentWorkspaces
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.revisions.store import chapter_id_for_path


class _NoModel:
    def stream_response(self, **_: Any) -> Any:
        raise AssertionError("写作工作台接口不应调用模型")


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


def open_workspace(client: TestClient, tmp_path: Path) -> tuple[str, Path]:
    root = tmp_path / "book"
    response = client.post(
        "/api/file-workspaces", json={"path": str(root), "create": not root.exists()}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return body["id"], Path(body["path"])


def _seed_chapter(root: Path, title: str) -> dict[str, str]:
    view = Workspace(root).create_chapter(title)
    return {
        "chapter_id": chapter_id_for_path(view.path),
        "path": view.path,
        "prose_digest": view.digest,
    }


def test_author_chapter_create_route_is_removed(client: TestClient, tmp_path: Path) -> None:
    workspace_id, _ = open_workspace(client, tmp_path)
    response = client.post(
        f"/api/file-workspaces/{workspace_id}/story/chapters",
        json={
            "title": None,
            "after_chapter_id": None,
            "expected_plan_revision": "empty",
            "request_key": "chapter:before-intent",
        },
    )

    assert response.status_code in (404, 405), response.text


def test_writing_flow_through_http(client: TestClient, tmp_path: Path) -> None:
    workspace_id, root = open_workspace(client, tmp_path)
    base = f"/api/file-workspaces/{workspace_id}/story"

    book = client.get(f"{base}/workbench")
    assert book.status_code == 200, book.text
    assert book.json()["plan_revision"] is None
    assert book.json()["book"]["chapters"] == []

    created_body = _seed_chapter(root, "第一章")
    chapter_id = created_body["chapter_id"]
    assert (root / created_body["path"]).exists()

    chapter = client.get(f"{base}/workbench", params={"chapter_id": chapter_id}).json()
    assert chapter["chapter"]["plan"]["moves"] == []
    assert "can_start" not in chapter["chapter"]
    assert chapter["chapter"]["prose"]["editable"] is False
    assert "blocked_reason" not in chapter["chapter"]["prose"]
    assert chapter["chapter"]["index"] is None

    saved = client.put(
        f"{base}/chapters/{chapter_id}/prose",
        json={
            "text": "# 第一章\n\n林砚走进旅馆，柜台上有一双仍在滴水的手套。\n",
            "expected_digest": created_body["prose_digest"],
            "draft_revision": "local_1",
            "request_key": "save:1",
        },
    )
    assert saved.status_code == 200, saved.text
    saved_body = saved.json()
    assert saved_body["index"] is None
    assert (root / saved_body["path"]).exists()

    conflict = client.put(
        f"{base}/chapters/{chapter_id}/prose",
        json={
            "text": "# 第一章\n\n另一版正文。\n",
            "expected_digest": created_body["prose_digest"],
            "draft_revision": "local_2",
            "request_key": "save:2",
        },
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "PROSE_DIGEST_MISMATCH"

    started = client.post(
        f"{base}/chapters/{chapter_id}/start",
        json={"request_key": "start:gone"},
    )
    assert started.status_code in (404, 405), started.text
    plan_route = client.put(
        f"{base}/chapters/{chapter_id}/plan",
        json={"request_key": "plan:gone"},
    )
    assert plan_route.status_code in (404, 405), plan_route.text


def test_rename_chapter_through_http(client: TestClient, tmp_path: Path) -> None:
    workspace_id, root = open_workspace(client, tmp_path)
    base = f"/api/file-workspaces/{workspace_id}/story"
    created_body = _seed_chapter(root, "第一章")
    book_before = client.get(f"{base}/workbench").json()

    renamed = client.put(
        f"{base}/chapters/{created_body['chapter_id']}",
        json={
            "title": "雨夜",
            "expected_plan_revision": book_before["plan_revision"],
            "request_key": "chapter:rename",
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "雨夜"

    chapter = client.get(
        f"{base}/workbench", params={"chapter_id": created_body["chapter_id"]}
    ).json()
    assert chapter["chapter"]["plan"]["title"] == "雨夜"
    assert chapter["chapter"]["prose"]["text"].startswith("# 雨夜")
    assert (root / created_body["path"]).read_text(encoding="utf-8").startswith("# 雨夜")


def test_direct_markdown_file_appears_as_chapter_and_renames_title(
    client: TestClient, tmp_path: Path
) -> None:
    workspace_id, root = open_workspace(client, tmp_path)
    (root / "正文").mkdir(exist_ok=True)
    path = "正文/0001 旧稿.md"
    (root / path).write_text("# 旧稿\n\n原有正文。\n", encoding="utf-8")
    base = f"/api/file-workspaces/{workspace_id}/story"

    book = client.get(f"{base}/workbench").json()["book"]
    assert [row["prose_path"] for row in book["chapters"]] == [path]
    digest = Workspace(root).read(path).digest

    renamed = client.put(
        f"{base}/prose-title",
        json={"path": path, "title": "新稿", "expected_digest": digest},
    )
    assert renamed.status_code == 200, renamed.text
    assert (root / path).read_text(encoding="utf-8") == "# 新稿\n\n原有正文。\n"
    updated_book = client.get(f"{base}/workbench").json()["book"]
    assert updated_book["chapters"][0]["title"] == "新稿"
