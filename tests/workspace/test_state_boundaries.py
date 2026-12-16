"""任务时点截断参数的校验回归，不调用模型。"""

import pytest
from pydantic import ValidationError

from hastings.workspace.api import ContextInput
from hastings.workspace.chat.service import _same_materials
from hastings.workspace.context.materials import freeze_context
from hastings.workspace.files.workspace import Workspace

FIRST = "正文/0001 雨夜.md"
LATER = "正文/0009 揭晓.md"


def test_cutoff_input_is_validated_and_preserved(tmp_path):
    workspace = Workspace.create(tmp_path / "book")
    workspace.write(FIRST, "# 雨夜\n\n林静在书房。\n", expected_digest=None)
    workspace.write(LATER, "# 揭晓\n\n林静死在书房。\n", expected_digest=None)
    for invalid in (-1, True, "3"):
        with pytest.raises(ValidationError):
            ContextInput(state_chapter=invalid)
    request = ContextInput(state_chapter=1).to_request()
    snapshot = freeze_context(workspace, request)
    assert snapshot.to_dict()["state_chapter"] == 1
    assert _same_materials(snapshot.to_dict(), request, "chat", (), "chat", ())
    assert not _same_materials(
        snapshot.to_dict(),
        ContextInput(state_chapter=9).to_request(),
        "chat",
        (),
        "chat",
        (),
    )
