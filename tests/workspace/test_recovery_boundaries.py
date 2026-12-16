"""切作品、改名、删除与重启的边界。

只走真实文件、会话与状态目录；禁止调用模型。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hastings.server.file_app import create_workspace_app
from hastings.workspace.chat.state import ConversationStore, RecentWorkspaces, workspace_state_root
from hastings.workspace.files.workspace import Workspace

FIRST = "正文/0001 遗书.md"
SECOND = "正文/0002 照片.md"


def _no_model() -> object:
    raise AssertionError("这个动作不应该调用模型")


def _book(root: Path) -> Workspace:
    workspace = Workspace.create(root)
    workspace.write(FIRST, "# 遗书\n\n信封背面有字。\n", expected_digest=None)
    workspace.write(SECOND, "# 照片\n\n照片证明林岚看过背面。\n", expected_digest=None)
    return workspace


def _conversation(root: Path) -> str:
    store = ConversationStore(root)
    accepted = store.create_with_first_turn(
        text="核对第一章细节。", request_key="boundary-chat", turn_id="boundary-chat-turn"
    )
    store.append(
        accepted.conversation_id,
        {"type": "run_finished", "turn_id": "boundary-chat-turn", "status": "completed"},
    )
    return accepted.conversation_id


@pytest.fixture
def registry(tmp_path: Path) -> RecentWorkspaces:
    return RecentWorkspaces(tmp_path / "state")


def test_rename_moves_conversation_state(registry: RecentWorkspaces, tmp_path: Path) -> None:
    client = TestClient(
        create_workspace_app(workspaces=registry, provider_factory=_no_model)  # type: ignore[arg-type]
    )
    root = tmp_path / "书架" / "旧名"
    root.parent.mkdir()
    created = client.post("/api/file-workspaces", json={"path": str(root), "create": True}).json()
    workspace_id = str(created["id"])
    _book(root)
    cid = _conversation(workspace_state_root(registry.root, workspace_id))

    renamed = client.patch(f"/api/file-workspaces/{workspace_id}", json={"name": "新名"})
    assert renamed.status_code == 200, renamed.text
    new_id = str(renamed.json()["workspace"]["id"])
    assert new_id != workspace_id
    assert not workspace_state_root(registry.root, workspace_id).exists()

    moved = client.get(f"/api/file-workspaces/{new_id}/conversations/{cid}/messages")
    assert moved.status_code == 200, moved.text
    assert client.get(f"/api/file-workspaces/{workspace_id}/conversations").status_code == 404


def test_delete_removes_state_and_read_does_not_recreate(
    registry: RecentWorkspaces, tmp_path: Path
) -> None:
    client = TestClient(
        create_workspace_app(workspaces=registry, provider_factory=_no_model)  # type: ignore[arg-type]
    )
    root = tmp_path / "雪山旅馆"
    created = client.post("/api/file-workspaces", json={"path": str(root), "create": True}).json()
    workspace_id = str(created["id"])
    _book(root)
    state_root = workspace_state_root(registry.root, workspace_id)
    _conversation(state_root)

    removed = client.request(
        "DELETE", f"/api/file-workspaces/{workspace_id}", json={"confirmed_path": str(root)}
    )
    assert removed.status_code == 200, removed.text
    assert not state_root.exists()

    assert ConversationStore(state_root).conversations() == ()
    assert not state_root.exists()
    assert client.get(f"/api/file-workspaces/{workspace_id}/conversations").status_code == 404


def test_rename_and_delete_reject_running_turn(registry: RecentWorkspaces, tmp_path: Path) -> None:
    client = TestClient(
        create_workspace_app(workspaces=registry, provider_factory=_no_model)  # type: ignore[arg-type]
    )
    root = tmp_path / "雪山旅馆"
    created = client.post("/api/file-workspaces", json={"path": str(root), "create": True}).json()
    workspace_id = str(created["id"])
    _book(root)
    client.app.state.run_registry.mark(root, "t1")  # type: ignore[attr-defined]

    renamed = client.patch(f"/api/file-workspaces/{workspace_id}", json={"name": "新名"})
    assert renamed.status_code == 409
    assert renamed.json()["error"]["code"] == "WORKSPACE_BUSY_CONFLICT"
    removed = client.request(
        "DELETE", f"/api/file-workspaces/{workspace_id}", json={"confirmed_path": str(root)}
    )
    assert removed.status_code == 409
    assert root.exists()
    assert client.get(f"/api/file-workspaces/{workspace_id}/files").status_code == 200
