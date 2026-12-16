"""模块索引与按目标章确定性选择的回归测试。"""

from __future__ import annotations

from pathlib import Path

from hastings.library import EntryDraft, ModuleLibrary
from hastings.library.bindings import AssemblyService
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.modules.assembly import Assembly, AssemblyStore
from hastings.workspace.modules.retrieval import module_overview, relevant_module_note

FIRST = "正文/0001 雨夜.md"
EIGHTH = "正文/0008 阁楼.md"
_TEXT_FIRST = "# 雨夜\n\n林静在书房。\n"
_TEXT_EIGHTH = "# 阁楼\n\n管家承认那晚去过书房。\n"


def _library(tmp_path: Path) -> ModuleLibrary:
    return ModuleLibrary(tmp_path / "模块库", cache_file=tmp_path / "cache" / "catalog.json")


def _create(
    library: ModuleLibrary,
    *,
    name: str,
    kind: str = "characters",
    entries: list[EntryDraft],
    key: str,
) -> dict:
    return library.create_module(kind=kind, name=name, entries=entries, request_key=key)


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace.create(tmp_path / "雪山旅馆")
    workspace.write(FIRST, _TEXT_FIRST, expected_digest=None)
    workspace.write(EIGHTH, _TEXT_EIGHTH, expected_digest=None)
    return workspace


def _bind(workspace: Workspace, library: ModuleLibrary, created: dict) -> Assembly:
    module = created["module"]  # type: ignore[index]
    service = AssemblyService(library, workspace)
    service.bind(
        module_id=str(module["module_id"]),
        revision_id=str(module["head"]),
        label=str(module["name"]),
        expected_digest=None,
        request_key="bind-key",
    )
    return AssemblyStore(workspace.root).read()


def test_module_overview_discloses_uninstalled_library_summaries(tmp_path: Path) -> None:
    library = _library(tmp_path)
    library.create_module(
        kind="reference",
        name="故事背景：冷铁镇，1859",
        summary="记录冷铁镇的矿业、族群关系与案件背景。",
        entries=[EntryDraft("town", "reference", "冷铁镇", "边境银矿小镇。")],
        request_key="create-background",
    )

    text = module_overview(Assembly(), library)

    assert "故事背景：冷铁镇，1859" in text
    assert "记录冷铁镇的矿业、族群关系与案件背景" in text
    assert "冷铁镇" in text
    assert "未装入" in text


def test_relevant_module_note_selects_entries_covering_target_chapter(
    tmp_path: Path,
) -> None:
    """线索条目按「埋设章 ≤ 目标 ≤ 回收章」选择；不相关与过回收期的条目不进。"""
    library = _library(tmp_path)
    workspace = _workspace(tmp_path)
    created = _create(
        library,
        name="伏笔账",
        kind="clues",
        entries=[
            EntryDraft(
                "tongshao",
                "clue_plan",
                "铜哨",
                "挂在陈默脖子上的铜哨。",
                (),
                {"planned_plant_chapter": 2, "planned_resolve_chapter": 6},
            ),
            EntryDraft(
                "weituo",
                "clue_plan",
                "未出现的委托信",
                "只埋不收的对照项。",
                (),
                {"planned_plant_chapter": 7},
            ),
        ],
        key="create-clues",
    )
    assembly = _bind(workspace, library, created)

    note, module_ids = relevant_module_note(assembly, library, target_chapter=3)

    assert "铜哨" in note
    assert "埋设第 2 章、计划第 6 章回收" in note
    assert "未出现的委托信" not in note
    assert "`read`" in note
    assert module_ids == (str(created["module"]["module_id"]),)  # type: ignore[index]


def test_relevant_module_note_matches_planned_chapter_exactly(tmp_path: Path) -> None:
    """剧情/真相类按 planned_chapter 精确匹配目标章。"""
    library = _library(tmp_path)
    workspace = _workspace(tmp_path)
    created = _create(
        library,
        name="剧情安排",
        kind="plot",
        entries=[
            EntryDraft(
                "duizhi",
                "plot_plan",
                "阁楼对峙",
                "两人在阁楼摊牌。",
                (),
                {"planned_chapter": 4},
            ),
            EntryDraft(
                "qita",
                "plot_plan",
                "另一场戏",
                "安排在别处。",
                (),
                {"planned_chapter": 5},
            ),
        ],
        key="create-plot",
    )
    assembly = _bind(workspace, library, created)

    note, module_ids = relevant_module_note(assembly, library, target_chapter=4)

    assert "阁楼对峙" in note
    assert "计划第 4 章" in note
    assert "另一场戏" not in note
    assert module_ids == (str(created["module"]["module_id"]),)  # type: ignore[index]


def test_relevant_module_note_empty_when_nothing_targets_the_chapter(
    tmp_path: Path,
) -> None:
    library = _library(tmp_path)
    workspace = _workspace(tmp_path)
    created = _create(
        library,
        name="主角团",
        entries=[EntryDraft("lin", "character", "林静", "法医。", (), {})],
        key="create-1",
    )
    assembly = _bind(workspace, library, created)

    assert relevant_module_note(assembly, library, target_chapter=3) == ("", ())
    assert relevant_module_note(assembly, None, target_chapter=3) == ("", ())


def test_relevant_module_note_without_library_or_bindings_is_empty(tmp_path: Path) -> None:
    library = _library(tmp_path)

    empty_assembly = Assembly()
    assert relevant_module_note(empty_assembly, library, target_chapter=1) == ("", ())
