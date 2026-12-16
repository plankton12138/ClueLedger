"""从作者修订中整条选取写作示范。"""

from dataclasses import dataclass
from typing import Any

from hastings.prompts.sections import PARTITION_TITLES
from hastings.workspace.context.assembly import REVISION_MEMORY_BUDGET, Exclusion, body_budget
from hastings.workspace.files.workspace import Workspace
from hastings.workspace.revisions.store import RevisionRecord, RevisionStore

__all__ = [
    "REVISION_MEMORY_BUDGET",
    "IncludedRevisionMemory",
    "RevisionMemorySelection",
    "select_revision_memory",
]

_TITLE = PARTITION_TITLES["revision_memory"]
_GUIDE = '更多修订见 read("修订/INDEX.md")。'


@dataclass(frozen=True, slots=True)
class IncludedRevisionMemory:
    id: str
    path: str
    source: str
    memory_status: str
    author_note: str
    tags: tuple[str, ...]
    hunk_ids: tuple[str, ...]
    chars: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "source": self.source,
            "memory_status": self.memory_status,
            "author_note": self.author_note,
            "tags": list(self.tags),
            "hunk_ids": list(self.hunk_ids),
            "chars": self.chars,
        }


@dataclass(frozen=True, slots=True)
class RevisionMemorySelection:
    rendered_text: str
    used_chars: int
    included: tuple[str, ...]
    excluded: tuple[Exclusion, ...]
    total_revisions: int
    budget_chars: int = REVISION_MEMORY_BUDGET
    included_items: tuple[IncludedRevisionMemory, ...] = ()

    def summary(self) -> dict[str, Any]:
        return {
            "included": list(self.included),
            "excluded": [e.to_dict() for e in self.excluded],
            "used_chars": self.used_chars,
            "budget_chars": self.budget_chars,
            "total_revisions": self.total_revisions,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.summary(),
            "partition_title": _TITLE,
            "rendered_text": self.rendered_text,
            "included_items": [item.to_dict() for item in self.included_items],
        }


def _excerpt(text: str) -> str:
    return (text[:359] + "…" if len(text) > 360 else text) or "（空）"


def _example(record: RevisionRecord) -> tuple[str, tuple[str, ...]]:
    hunks = record.hunks
    if record.selected_hunk_ids:
        by_id = {h.id: h for h in hunks}
        hunks = [by_id[key] for key in record.selected_hunk_ids if key in by_id]
    if not hunks and not record.author_note:
        return "", ()
    hunks = hunks[:3]
    lines = [f"### {record.path} · {record.source} / {record.memory_status} · {record.id}"]
    if record.tags:
        lines.append("标签：" + "、".join(record.tags))
    if record.author_note:
        lines.append("作者批注：" + record.author_note)
    for hunk in hunks:
        lines.extend([f"改前：{_excerpt(hunk.before)}", f"改后：{_excerpt(hunk.after)}"])
    return "\n".join(lines), tuple(hunk.id for hunk in hunks)


def select_revision_memory(
    workspace: Workspace, revisions: RevisionStore | None = None
) -> RevisionMemorySelection:
    """按确认时的历史差异展示，章节后续改动不改变示范。"""
    records = revisions.list(limit=None) if revisions else []
    candidates = [
        rev
        for rev in records
        if rev.memory_status == "pinned"
        or (rev.memory_status == "auto" and rev.source in ("author", "author_after_model"))
    ]
    # list 已按确认时间和 ID 倒序，稳定排序保留组内顺序。
    candidates.sort(key=lambda rev: rev.memory_status != "pinned")
    max_body = body_budget(_TITLE, REVISION_MEMORY_BUDGET) - len(_GUIDE)
    remaining = max_body
    blocks: list[str] = []
    included_items: list[IncludedRevisionMemory] = []
    excluded: list[Exclusion] = []
    for rev in candidates:
        block, hunk_ids = _example(rev)
        if not block:
            continue
        cost = len(block) + 2
        if cost > remaining:
            excluded.append(
                Exclusion(
                    id=rev.id,
                    reason="limit" if cost > max_body else "budget",
                    chars=len(block),
                    location=f"修订/{rev.id}.md",
                )
            )
            continue
        remaining -= cost
        blocks.append(block)
        included_items.append(
            IncludedRevisionMemory(
                id=rev.id,
                path=rev.path,
                source=rev.source,
                memory_status=rev.memory_status,
                author_note=rev.author_note,
                tags=rev.tags,
                hunk_ids=hunk_ids,
                chars=len(block),
            )
        )
    text = "\n\n".join([*blocks, _GUIDE]) if blocks else ""
    used = len(f"## {_TITLE}\n\n{text}") if text else 0
    return RevisionMemorySelection(
        rendered_text=text,
        used_chars=used,
        included=tuple(item.id for item in included_items),
        excluded=tuple(excluded),
        total_revisions=len(records),
        included_items=tuple(included_items),
    )
