"""正文证据的数据表示与校验。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from hastings.workspace.errors import WorkspaceError
from hastings.workspace.files import Workspace
from hastings.workspace.materials import MaterialLedger, ReadRequirement

__all__ = ["EntryStatus", "ObservedEvidence", "check_evidence"]

EntryStatus = Literal["valid", "stale", "source_missing"]


@dataclass(frozen=True, slots=True)
class ObservedEvidence:
    """一处原文依据：版本、字符区间（左闭右开）与引文。"""

    path: str
    digest: str
    start: int
    end: int
    quote: str

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "digest": self.digest,
            "start": self.start,
            "end": self.end,
            "quote": self.quote,
        }


def check_evidence(
    workspace: Workspace,
    evidence: ObservedEvidence,
    *,
    chapter: int | None = None,
    ledger: MaterialLedger | None = None,
) -> None:
    """核对证据的来源、版本、字符区间与引文。"""
    source = next((e for e in workspace.catalog().chapters if e.path == evidence.path), None)
    if (
        source is None
        or source.chapter_number is None
        or (chapter is not None and source.chapter_number != chapter)
    ):
        raise WorkspaceError(
            code="STATE_EVIDENCE_INVALID",
            where=f"state.publish:{evidence.path}",
            why="证据必须来自所登记章号的正文文件",
            fix="读取对应章节，并使用该章的版本、区间与引文",
        )
    _require_digest(workspace, evidence.path, evidence.digest)
    text = workspace.read(evidence.path).text
    start, end, quote = evidence.start, evidence.end, evidence.quote
    if not 0 <= start < end <= len(text):
        raise WorkspaceError(
            code="STATE_EVIDENCE_INVALID",
            where=f"state.publish:{evidence.path}",
            why=f"区间 {start}-{end} 超出当前原文（共 {len(text)} 字符）",
            fix="按 read_file 返回的字符位置重新取区间",
        )
    if text[start:end] != quote:
        raise WorkspaceError(
            code="STATE_EVIDENCE_INVALID",
            where=f"state.publish:{evidence.path}",
            why="引文与该区间上的原文不一致",
            fix="用 read_file 重新读这段原文，引文要与区间完全对应",
            details={"path": evidence.path, "start": start, "end": end},
        )
    if ledger is not None:
        ledger.require_target_read(
            workspace,
            ReadRequirement(
                path=evidence.path,
                mode="range",
                start=start,
                end=end,
            ),
        )


def _require_digest(workspace: Workspace, path: str, digest: str) -> None:
    try:
        current = workspace.read(path).digest
    except WorkspaceError as exc:
        raise WorkspaceError(
            code="STATE_SOURCE_STALE_CONFLICT",
            where=f"state.publish:{path}",
            why="来源文件读不到，核对结果不能发布",
            fix="刷新目录，确认文件还在后重新读取",
            details={"path": path},
        ) from exc
    if current != digest:
        raise WorkspaceError(
            code="STATE_SOURCE_STALE_CONFLICT",
            where=f"state.publish:{path}",
            why="来源文件在本轮读取之后被改过",
            fix="重新读取该文件，按新版本重做这一条",
            details={"path": path},
        )
