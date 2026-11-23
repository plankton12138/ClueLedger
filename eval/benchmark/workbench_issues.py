"""Local issue log for the evaluation workbench closed loop."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

JsonObject = dict[str, Any]
IssueCategory = Literal["product", "evaluator", "env"]
IssueStatus = Literal["open", "fixed", "verified", "regraded"]
_LOCK = Lock()
_ISSUE_ID = re.compile(r"^ISS-\d{2,}$")


class IssueCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=240)
    category: IssueCategory
    decision: str = Field(default="", max_length=4000)
    found_run_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]+$")
    found_node: str = Field(default="", max_length=400)


class IssueUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: IssueStatus | None = None
    decision: str | None = Field(default=None, max_length=4000)
    verify_run_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]+$")
    verify_summary: str | None = Field(default=None, max_length=2000)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _read(path: Path) -> list[JsonObject]:
    if not path.is_file():
        return []
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        raise ValueError("Invalid issues archive.")
    return [row for row in data["issues"] if isinstance(row, dict)]


def _write(path: Path, rows: list[JsonObject]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        scratch.write_text(
            json.dumps({"issues": rows}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def _next_id(rows: list[JsonObject]) -> str:
    highest = 0
    for row in rows:
        issue_id = row.get("id")
        if isinstance(issue_id, str) and _ISSUE_ID.fullmatch(issue_id):
            highest = max(highest, int(issue_id.split("-", 1)[1]))
    return f"ISS-{highest + 1:02d}"


class IssueStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list(self) -> list[JsonObject]:
        with _LOCK:
            return list(_read(self.path))

    def create(self, body: IssueCreate) -> JsonObject:
        with _LOCK:
            rows = _read(self.path)
            row = {
                "id": _next_id(rows),
                "title": body.title.strip(),
                "category": body.category,
                "status": "open",
                "found_run_id": body.found_run_id,
                "found_node": body.found_node.strip(),
                "decision": body.decision.strip(),
                "verify_run_id": None,
                "verify_summary": "",
                "created_at": _now(),
                "updated_at": _now(),
            }
            rows.insert(0, row)
            _write(self.path, rows)
            return row

    def update(self, issue_id: str, body: IssueUpdate) -> JsonObject:
        with _LOCK:
            rows = _read(self.path)
            for index, row in enumerate(rows):
                if row.get("id") != issue_id:
                    continue
                patch = body.model_dump(exclude_none=True)
                if "decision" in patch:
                    patch["decision"] = patch["decision"].strip()
                if "verify_summary" in patch:
                    patch["verify_summary"] = patch["verify_summary"].strip()
                updated = {**row, **patch, "updated_at": _now()}
                rows[index] = updated
                _write(self.path, rows)
                return updated
        raise KeyError(issue_id)
