"""串行执行，在单轮作用域内切换产品装配参数。"""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import patch

from hastings.library.modules import ModuleLibrary
from hastings.prompts import minimal
from hastings.workspace.chat import minimal_tools, service
from hastings.workspace.chat.state import ConversationStore
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.style_io import write_style_document
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.modules.assembly import AssemblyStore
from hastings.workspace.modules.vfs import list_module_vfs_entries, read_module_vfs
from hastings.workspace.revisions.memory import select_revision_memory
from hastings.workspace.revisions.store import RevisionStore

from .scenarios import FIRST, KEY_ID, OPENING, STRUCTURE, STYLE, history


@dataclass(frozen=True)
class Arm:
    style: bool
    examples: bool
    full: bool


ARMS = {
    "A_baseline": Arm(False, False, False),
    "B_rules_only": Arm(True, False, False),
    "C_revision_fewshot": Arm(True, True, False),
    "D_full_system": Arm(True, True, True),
}


def seed(root: Path, arm: Arm, scenario: str):
    workspace = Workspace.create(root / "雨夜存衣处")
    workspace.write("STRUCTURE.md", STRUCTURE, expected_digest=None)
    workspace.write(FIRST, OPENING, expected_digest=None)
    if arm.style:
        write_style_document(workspace, text=STYLE, expected_digest=None)
    store = ConversationStore(root / "state")
    if arm.examples:
        revisions = RevisionStore(store.root)
        for record in history(scenario):
            revisions.ensure(record)
    GitRepo(workspace.root).init()
    return workspace, store, ModuleLibrary(root / "library")


def files(workspace: Workspace, library: ModuleLibrary) -> dict[str, str]:
    paths = [entry.path for entry in workspace.catalog().chapters]
    paths.extend(["STRUCTURE.md", "STYLE.md"])
    result = {
        p: (workspace.root / p).read_text("utf8") for p in paths if (workspace.root / p).is_file()
    }
    assembly = AssemblyStore(workspace.root).read()
    for entry in list_module_vfs_entries(workspace, library, assembly):
        path = entry["path"]
        result[path] = read_module_vfs(workspace, library, assembly, path)[0]
    return result


@contextmanager
def controls(arm: Arm, scenario: str):
    selection = {}

    def select(workspace, revisions):
        memory = select_revision_memory(workspace, revisions)
        if (
            arm.examples
            and scenario == "vfs_history_recall"
            and KEY_ID not in {item.id for item in memory.excluded}
        ):
            raise RuntimeError("关键修订未被预算排除")
        if not arm.full and memory.rendered_text:
            body, guide = memory.rendered_text.rsplit("\n\n", 1)
            if "修订/INDEX.md" not in guide:
                raise RuntimeError("修订示范指引已变化")
            memory = replace(
                memory, rendered_text=body, used_chars=memory.used_chars - len(guide) - 2
            )
        selection.update(memory.summary())
        return memory

    with ExitStack() as stack:
        stack.enter_context(patch.object(service, "select_revision_memory", select))
        if not arm.full:
            original = minimal.MINIMAL_WRITING_INSTRUCTIONS
            start = original.index("- 用 `read` 查阅或搜索只读")
            instructions = original[:start] + "\n"
            if arm.examples:
                examples = original.index("## 遵循作者修订示范")
                sync = original.index("## 全局文档同步")
                instructions += original[examples:sync].replace("或 `修订/`", "")
            instructions += original[original.index("## 创作与边界") :]
            stack.enter_context(patch.object(minimal, "MINIMAL_WRITING_INSTRUCTIONS", instructions))
            # 只关闭 read 的目录、搜索和详情入口。写稿仍向真正的 RevisionStore 记账。
            stack.enter_context(patch.object(minimal_tools, "RevisionStore", lambda root: None))
        yield selection
