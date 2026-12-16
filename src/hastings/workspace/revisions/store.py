"""正文修订的持久化与可分析状态。

修订保存改动前后的完整文本，同一编辑会话内的改稿按章节合并。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from hastings.workspace.core.atomic_io import atomic_write_json, locked
from hastings.workspace.core.errors import WorkspaceError
from hastings.workspace.files.workspace import normalize_newlines
from hastings.workspace.revisions.diff import (
    ALGORITHM_VERSION,
    DiffHunk,
    active_hunk_ids,
    build_hunks,
)

__all__ = [
    "MemoryStatus",
    "normalize_memory",
    "RevisionDetail",
    "RevisionRecord",
    "RevisionSource",
    "RevisionStore",
    "chapter_id_for_path",
    "record_prose_revision",
    "record_tool_revision",
    "revision_id",
    "session_revision_id",
]

MemoryStatus = Literal["pinned", "auto", "archived"]


def normalize_memory(author_note: str, tags: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    normalized = tuple(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))
    if len(author_note) > 2000:
        raise _invalid("作者批注不能超过 2000 个字符")
    if len(normalized) > 8 or any(len(tag) > 32 for tag in normalized):
        raise _invalid("标签最多 8 个，每个不能超过 32 个字符")
    return author_note.strip(), normalized


def _invalid(why: str) -> WorkspaceError:
    return WorkspaceError(
        code="REVISION_MEMORY_INVALID",
        where="修订记忆",
        why=why,
        fix="请检查批注、标签和修订状态后重试",
        details={},
    )


RevisionSource = Literal["author", "model", "candidate", "author_after_model"]

_SOURCES = frozenset({"author", "model", "candidate", "author_after_model"})
_SCHEMA_VERSION = 1


def chapter_id_for_path(path: str) -> str:
    """按作品内相对路径生成稳定的章节标识。"""
    return "ch_" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class RevisionRecord:
    id: str
    chapter_id: str
    path: str
    change_id: str
    source: RevisionSource
    before_digest: str
    after_digest: str
    confirmed_at: str
    before_text: str
    after_text: str
    author_message: str = ""
    operation_id: str = ""
    candidate_ref: str = ""
    conversation_id: str = ""

    author_note: str = ""
    memory_status: MemoryStatus = "auto"
    selected_hunk_ids: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def memory_fields(self) -> dict[str, Any]:
        return {
            "author_note": self.author_note,
            "memory_status": self.memory_status,
            "selected_hunk_ids": list(self.selected_hunk_ids),
            "tags": list(self.tags),
        }

    @property
    def hunks(self) -> list[DiffHunk]:
        return build_hunks(self.before_text, self.after_text, scope=self.id)

    def summary(self, *, hunks: list[DiffHunk] | None = None) -> dict[str, Any]:
        if hunks is None:
            hunks = self.hunks
        changed = sum(len(h.after) for h in hunks if h.op != "delete")
        removed = sum(len(h.before) for h in hunks if h.op != "insert")
        return {
            "id": self.id,
            "chapter_id": self.chapter_id,
            "path": self.path,
            "change_id": self.change_id,
            "source": self.source,
            "before_digest": self.before_digest,
            "after_digest": self.after_digest,
            "confirmed_at": self.confirmed_at,
            "author_message": self.author_message,
            "operation_id": self.operation_id,
            "candidate_ref": self.candidate_ref,
            "conversation_id": self.conversation_id,
            **self.memory_fields(),
            "hunk_count": len(hunks),
            "added_chars": changed,
            "removed_chars": removed,
        }


@dataclass(frozen=True, slots=True)
class RevisionDetail:
    record: RevisionRecord
    hunks: list[DiffHunk]
    active_hunk_ids: set[str]

    @property
    def analyzable(self) -> bool:
        return bool(self.active_hunk_ids)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _has_body(text: str) -> bool:
    """只有标题行的骨架不算已有正文：首次起草不是修订。"""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return True
    return False


def _is_pure_append(before: str, after: str) -> bool:
    """整段追加属于续写，不是对已有正文的修改。"""
    return bool(before.strip()) and after.startswith(before)


def revision_id(*, change_id: str, chapter_id: str, after_digest: str) -> str:
    identity = "\n".join([change_id, chapter_id, after_digest])
    return "revision_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def session_revision_id(*, edit_session_id: str, chapter_id: str) -> str:
    identity = f"session:{edit_session_id}\n{chapter_id}"
    return "revision_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def _missing(value: str) -> WorkspaceError:
    return WorkspaceError(
        code="REVISION_NOT_FOUND",
        where=f"修订/{value}",
        why="没有这次修订记录",
        fix="刷新修订列表后重新选择",
        details={"revision_id": value},
    )


class RevisionStore:
    """作品状态目录下的一组修订记录；每份修订一份 JSON，写入按标识幂等。"""

    def __init__(self, state_root: Path) -> None:
        self.root = Path(state_root) / "story" / "prose-revisions"

    def path_of(self, revision_id_value: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", revision_id_value):
            raise _missing(revision_id_value)
        return self.root / f"{revision_id_value}.json"

    def get(self, revision_id_value: str) -> RevisionRecord | None:
        target = self.path_of(revision_id_value)
        if not target.is_file():
            return None
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return _decode(raw)

    def list(
        self,
        *,
        chapter_id: str | None = None,
        path: str | None = None,
        limit: int | None = 50,
    ) -> list[RevisionRecord]:
        if not self.root.is_dir():
            return []
        rows: list[RevisionRecord] = []
        for entry in self.root.glob("revision_*.json"):
            try:
                raw = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            record = _decode(raw)
            if record is None:
                continue
            if chapter_id is not None and record.chapter_id != chapter_id:
                continue
            if path is not None and record.path != path:
                continue
            rows.append(record)
        rows.sort(key=lambda item: (item.confirmed_at, item.id), reverse=True)
        return rows[:limit]

    def require(self, revision_id_value: str) -> RevisionRecord:
        record = self.get(revision_id_value)
        if record is None:
            raise _missing(revision_id_value)
        return record

    def update_memory(
        self,
        revision_id_value: str,
        *,
        author_note: str | None = None,
        memory_status: str | None = None,
        selected_hunk_ids: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> RevisionRecord:
        target = self.path_of(revision_id_value)
        if not target.is_file():
            raise _missing(revision_id_value)
        with locked(target.with_suffix(".lock")):
            record = self.require(revision_id_value)
            note, labels = normalize_memory(
                record.author_note if author_note is None else author_note,
                record.tags if tags is None else tags,
            )
            status = record.memory_status if memory_status is None else memory_status
            if status not in ("pinned", "auto", "archived"):
                raise _invalid("状态仅支持 pinned、auto 或 archived")
            ids = record.selected_hunk_ids
            if selected_hunk_ids is not None:
                ids = tuple(dict.fromkeys(selected_hunk_ids))
                missing = set(ids).difference(h.id for h in record.hunks)
                if missing:
                    raise WorkspaceError(
                        code="REVISION_HUNK_NOT_FOUND",
                        where=f"修订/{record.id}",
                        why="所选片段不属于该修订",
                        fix="刷新修订详情后重新选择片段",
                        details={"hunk_ids": sorted(missing)},
                    )
            updated = replace(
                record,
                author_note=note,
                tags=labels,
                selected_hunk_ids=ids,
                memory_status=cast(MemoryStatus, status),
            )
            atomic_write_json(target, _encode(updated), prefix=".revision-")
            return updated

    def ensure(self, record: RevisionRecord) -> RevisionRecord:
        """按标识幂等写入；已有记录不被后来的同标识写入覆盖。"""
        target = self.path_of(record.id)
        with locked(target.with_suffix(".lock")):
            existing = self.get(record.id)
            if existing is not None:
                return existing
            atomic_write_json(target, _encode(record), prefix=".revision-")
        return record

    def upsert_session_revision(self, record: RevisionRecord) -> RevisionRecord | None:
        """按会话首份修订的原文判断累计改动，保留作者对修订的整理。"""
        target = self.path_of(record.id)
        with locked(target.with_suffix(".lock")):
            existing = self.get(record.id)
            after = record.after_text
            if existing is None:
                before = record.before_text
                if before == after or not _has_body(before) or _is_pure_append(before, after):
                    return None
                updated = record
            else:
                if after == existing.before_text or _is_pure_append(existing.before_text, after):
                    target.unlink(missing_ok=True)
                    return None
                updated = replace(
                    existing,
                    after_text=after,
                    after_digest=record.after_digest,
                    confirmed_at=_now(),
                    change_id=record.change_id or existing.change_id,
                    author_note=record.author_note or existing.author_note,
                    tags=record.tags or existing.tags,
                )
                if existing.selected_hunk_ids:
                    valid_ids = {h.id for h in updated.hunks}
                    selected = tuple(i for i in existing.selected_hunk_ids if i in valid_ids)
                    updated = replace(updated, selected_hunk_ids=selected)
            atomic_write_json(target, _encode(updated), prefix=".revision-")
            return updated

    def detail(self, revision_id_value: str, current_text: str) -> RevisionDetail | None:
        record = self.get(revision_id_value)
        if record is None:
            return None
        hunks = record.hunks
        return RevisionDetail(
            record=record,
            hunks=hunks,
            active_hunk_ids=active_hunk_ids(hunks, current_text),
        )


def _encode(record: RevisionRecord) -> dict[str, Any]:
    return {
        **record.memory_fields(),
        "schema_version": _SCHEMA_VERSION,
        "algorithm": ALGORITHM_VERSION,
        "id": record.id,
        "chapter_id": record.chapter_id,
        "path": record.path,
        "change_id": record.change_id,
        "source": record.source,
        "before_digest": record.before_digest,
        "after_digest": record.after_digest,
        "confirmed_at": record.confirmed_at,
        "author_message": record.author_message,
        "operation_id": record.operation_id,
        "candidate_ref": record.candidate_ref,
        "conversation_id": record.conversation_id,
        "before_text": record.before_text,
        "after_text": record.after_text,
    }


def _decode(raw: object) -> RevisionRecord | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("schema_version") != _SCHEMA_VERSION:
        return None
    source = raw.get("source")
    if source not in _SOURCES:
        return None
    values = {
        key: raw.get(key)
        for key in (
            "id",
            "chapter_id",
            "path",
            "change_id",
            "before_digest",
            "after_digest",
            "confirmed_at",
            "before_text",
            "after_text",
        )
    }
    if not all(isinstance(value, str) for value in values.values()):
        return None
    text = {key: str(value) for key, value in values.items()}
    status = raw.get("memory_status", "auto")
    tags = raw.get("tags", [])
    ids = raw.get("selected_hunk_ids", [])
    if status not in ("pinned", "auto", "archived") or not all(
        isinstance(items, list) and all(isinstance(item, str) for item in items)
        for items in (tags, ids)
    ):
        return None
    try:
        note, labels = normalize_memory(str(raw.get("author_note") or ""), tags)
    except WorkspaceError:
        return None
    return RevisionRecord(
        author_note=note,
        tags=labels,
        memory_status=status,
        selected_hunk_ids=tuple(ids),
        id=text["id"],
        chapter_id=text["chapter_id"],
        path=text["path"],
        change_id=text["change_id"],
        source=source,
        before_digest=text["before_digest"],
        after_digest=text["after_digest"],
        confirmed_at=text["confirmed_at"],
        before_text=text["before_text"],
        after_text=text["after_text"],
        author_message=str(raw.get("author_message") or ""),
        operation_id=str(raw.get("operation_id") or ""),
        candidate_ref=str(raw.get("candidate_ref") or ""),
        conversation_id=str(raw.get("conversation_id") or ""),
    )


def record_prose_revision(
    revisions: RevisionStore,
    *,
    chapter_id: str,
    path: str,
    before_text: str,
    after_text: str,
    before_digest: str,
    after_digest: str,
    change_id: str = "",
    edit_session_id: str = "",
    source: RevisionSource = "author",
    author_note: str = "",
    tags: Sequence[str] = (),
    author_message: str = "",
    operation_id: str = "",
    conversation_id: str = "",
) -> RevisionRecord | None:
    """作者或应用保存正文后登记一次修订。"""
    before = normalize_newlines(before_text)
    after = normalize_newlines(after_text)
    if edit_session_id:
        rec_id = session_revision_id(edit_session_id=edit_session_id, chapter_id=chapter_id)
    else:
        if before == after or not _has_body(before) or _is_pure_append(before, after):
            return None
        rec_id = revision_id(
            change_id=change_id or operation_id or source,
            chapter_id=chapter_id,
            after_digest=after_digest,
        )
    note, labels = normalize_memory(author_note, tags)
    record = RevisionRecord(
        id=rec_id,
        author_note=note,
        tags=labels,
        chapter_id=chapter_id,
        path=path,
        change_id=change_id,
        source=source,
        before_digest=before_digest,
        after_digest=after_digest,
        confirmed_at=_now(),
        before_text=before,
        after_text=after,
        author_message=author_message[:4000],
        operation_id=operation_id,
        conversation_id=conversation_id,
    )
    if edit_session_id:
        return revisions.upsert_session_revision(record)
    return revisions.ensure(record)


def record_tool_revision(
    revisions: RevisionStore,
    *,
    path: str,
    before_text: str,
    after_text: str,
    before_digest: str,
    after_digest: str,
    operation_id: str = "",
    author_message: str = "",
    conversation_id: str = "",
) -> RevisionRecord | None:
    """模型经文件工具改稿后登记一次修订。"""
    before = normalize_newlines(before_text)
    after = normalize_newlines(after_text)
    if before == after or not _has_body(before) or _is_pure_append(before, after):
        return None
    identity = "\n".join([operation_id or "tool", path, before_digest, after_digest])
    value = "revision_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return revisions.ensure(
        RevisionRecord(
            id=value,
            chapter_id=chapter_id_for_path(path),
            path=path,
            change_id="",
            source="model",
            before_digest=before_digest,
            after_digest=after_digest,
            confirmed_at=_now(),
            before_text=before,
            after_text=after,
            author_message=author_message[:4000],
            operation_id=operation_id,
            conversation_id=conversation_id,
        )
    )
