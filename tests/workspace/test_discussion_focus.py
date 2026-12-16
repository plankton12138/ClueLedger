"""讨论焦点的受理与复核。

焦点只用于定位材料：章节与选段焦点绑定正文摘要；执行前版本变化整轮失败。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hastings.server.file_app import create_workspace_app
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.state import RecentWorkspaces, workspace_state_root
from hastings.workspace.context.builder import materials_section
from hastings.workspace.context.materials import (
    ContextRequest,
    DiscussionFocus,
    freeze_context,
    verify_context,
)
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import Workspace


class _NoModel:
    def stream_response(self, **_: Any) -> Any:
        raise AssertionError("焦点受理不应调用模型")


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


def open_workspace(client: TestClient, tmp_path: Path) -> str:
    root = tmp_path / "book"
    response = client.post(
        "/api/file-workspaces", json={"path": str(root), "create": not root.exists()}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def write_chapter(tmp_path: Path, text: str) -> tuple[str, str]:
    path = "正文/0001 雨夜.md"
    target = tmp_path / "book" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return path, text


def test_chapter_focus_freezes_digest_and_renders_note(tmp_path: Path) -> None:
    workspace_id = "w_focus_chapter"
    path, _ = write_chapter(tmp_path, "# 第一章\n\n侦探到达。\n")
    root = workspace_state_root(tmp_path / "state", workspace_id)
    workspace = Workspace(tmp_path / "book")
    digest = workspace.read(path).digest

    snapshot = freeze_context(
        workspace,
        ContextRequest(
            selected_path=path,
            discussion_focus=DiscussionFocus(kind="chapter", path=path, digest=digest),
        ),
        state_root=root,
    )

    assert snapshot.discussion_focus is not None
    assert snapshot.discussion_focus.digest == digest
    assert "本轮讨论范围" in materials_section(snapshot, ())
    verify_context(workspace, snapshot, state_root=root)


def test_selection_focus_is_rechecked_before_run(tmp_path: Path) -> None:
    workspace_id = "w_focus_selection"
    path, text = write_chapter(tmp_path, "# 第一章\n\n木板没有响。\n")
    root = workspace_state_root(tmp_path / "state", workspace_id)
    workspace = Workspace(tmp_path / "book")
    quote = "木板没有响"
    start = text.find(quote)
    digest = workspace.read(path).digest

    snapshot = freeze_context(
        workspace,
        ContextRequest(
            selected_path=path,
            discussion_focus=DiscussionFocus(
                kind="selection",
                path=path,
                digest=digest,
                start=start,
                end=start + len(quote),
                quote=quote,
            ),
        ),
        state_root=root,
    )
    assert "本轮讨论选段" in materials_section(snapshot, ())
    verify_context(workspace, snapshot, state_root=root)

    (tmp_path / "book" / path).write_text("# 第一章\n\n木板响了一声。\n", encoding="utf-8")
    with pytest.raises(WorkspaceError) as raised:
        verify_context(workspace, snapshot, state_root=root)
    assert raised.value.code == "PROSE_SOURCE_STALE"


def test_stale_chapter_focus_is_rejected_at_accept(tmp_path: Path) -> None:
    workspace_id = "w_focus_stale"
    path, _ = write_chapter(tmp_path, "# 第一章\n\n内容。\n")
    root = workspace_state_root(tmp_path / "state", workspace_id)
    workspace = Workspace(tmp_path / "book")

    with pytest.raises(WorkspaceError) as raised:
        freeze_context(
            workspace,
            ContextRequest(
                discussion_focus=DiscussionFocus(kind="chapter", path=path, digest="0" * 64),
            ),
            state_root=root,
        )
    assert raised.value.code == "PROSE_SOURCE_STALE"


def test_focus_shape_is_validated_at_the_http_boundary(client: TestClient, tmp_path: Path) -> None:
    workspace_id = open_workspace(client, tmp_path)
    response = client.post(
        f"/api/file-workspaces/{workspace_id}/conversations",
        json={
            "text": "讨论这段正文",
            "request_key": "focus-shape",
            "context": {"discussion_focus": {"kind": "selection", "path": "正文/0001.md"}},
        },
    )

    assert response.status_code == 422, response.text
