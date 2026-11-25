"""状态发布、任务时点与写作视图的约束回归，不调用模型。"""

import pytest

from hastings.workspace.agent import RunContext, build_tools, build_turn_assembly
from hastings.workspace.clues import ClueEntry, ClueStore, publish_clues
from hastings.workspace.evidence import ObservedEvidence
from hastings.workspace.files import Workspace
from hastings.workspace.glossary import GlossaryStore
from hastings.workspace.service import WriteSession
from hastings.workspace.timeline import TimelineEntry, TimelineStore, publish_timeline

FIRST = "正文/0001 雨夜.md"
LATER = "正文/0009 揭晓.md"


@pytest.fixture
def setup(tmp_path):
    workspace = Workspace.create(tmp_path / "book")
    workspace.write(FIRST, "# 雨夜\n\n林静在书房。\n", expected_digest=None)
    workspace.write(LATER, "# 揭晓\n\n林静死在书房。\n", expected_digest=None)
    run = RunContext(workspace, WriteSession(workspace))
    stores = {
        "timeline_store": TimelineStore(tmp_path / "state"),
        "clue_store": ClueStore(tmp_path / "state"),
        "glossary_store": GlossaryStore(tmp_path / "state"),
    }
    tools = {t.name: t for t in build_tools(workspace, run, mode="state", **stores)}
    return workspace, run, stores, tools


def evidence(workspace, path=FIRST):
    src = workspace.read(path)
    start = src.text.index("\n\n") + 2
    return ObservedEvidence(path, src.digest, start, len(src.text), src.text[start:])




def test_selected_chapter_filters_all_state_domains(setup):
    workspace, _, stores, _ = setup
    ev = evidence(workspace, LATER)
    publish_timeline(
        workspace, stores["timeline_store"], (TimelineEntry(9, "第九章深夜", "", "书房", ev),)
    )
    publish_clues(
        workspace, stores["clue_store"], (ClueEntry("第九章脚印", 9, None, "open", "", ev),)
    )
    early = build_turn_assembly(workspace, selected_path=FIRST, **stores)
    for secret in ("第九章深夜", "第九章脚印"):
        assert secret not in early.text
    late = build_turn_assembly(workspace, as_of_chapter=9, **stores)
    assert {"timeline", "clues"} <= {p.key for p in late.parts}






def test_future_resolution_is_open_when_revising_early_chapter(setup):
    workspace, _, stores, _ = setup
    entry = ClueEntry(
        "门口脚印", 1, 9, "resolved", "", evidence(workspace), 9, evidence(workspace, LATER)
    )
    publish_clues(workspace, stores["clue_store"], (entry,))
    from hastings.workspace.clues import build_clues

    early = build_clues(workspace, stores["clue_store"], as_of_chapter=1)
    assert early.open[0].status == "open" and early.open[0].resolution_chapter is None
    assert stores["clue_store"].entries()[0].status == "resolved"


def test_cutoff_input_is_validated_and_preserved(setup):
    from pydantic import ValidationError

    from hastings.workspace.api import ContextInput
    from hastings.workspace.materials import freeze_context
    from hastings.workspace.service import _same_materials

    workspace, _, _, _ = setup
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
