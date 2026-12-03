"""评测证据与运行追踪的公开视图。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from eval.benchmark.workbench_metrics import sanitize_usage

JsonObject = dict[str, Any]
EVIDENCE_KEYS = {
    "task_id",
    "task_revision",
    "preflight",
    "workspace_before",
    "workspace_after",
    "workspace_texts",
    "chapters_after",
    "modules_after",
    "structure_text",
    "assistant_reply",
    "execution_error",
    "author_message",
    "prose_text",
}
TRACE_KEYS = {
    "seq",
    "event_id",
    "type",
    "at",
    "status",
    "tool",
    "ok",
    "path",
    "action",
    "code",
    "error_code",
    "size",
    "after_digest",
    "changed",
    "tool_call_id",
}


def evidence_view(data: JsonObject) -> JsonObject:
    return {key: value for key, value in data.items() if key in EVIDENCE_KEYS}


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result if result.tzinfo else None


def trace_view(rows: list[JsonObject]) -> JsonObject:
    """Adapt observed events to the product timeline component's input."""
    if rows and all("span_id" in row for row in rows):
        keys = {
            "span_id",
            "parent_span_id",
            "kind",
            "name",
            "start_offset_ms",
            "duration_ms",
            "point",
            "started_at",
            "finished_at",
            "status",
            "summary",
            "error_code",
            "tool_calls",
            "usage",
            "start_event_id",
            "finish_event_id",
            "retry_of_span_id",
        }
        events: list[JsonObject] = []
        for row in rows:
            item = {k: v for k, v in row.items() if k in keys}
            if "usage" in item:
                item["usage"] = sanitize_usage(item["usage"])
            events.append(item)
        return {
            "events": events,
            "details": {},
        }
    ordered = sorted(
        (row for row in rows if isinstance(row, dict) and _instant(row.get("at"))),
        key=lambda row: (_instant(row["at"]).timestamp(), row.get("seq") or 0),  # type: ignore[union-attr]
    )
    started = next(
        (_instant(row["at"]) for row in ordered if row.get("type") == "turn_started"), None
    )
    opening = {"tool_started": "tool_call", "model_request_started": "model"}
    closing = {"tool_finished": "tool_call", "model_request_finished": "model"}
    points = {
        "file_changed": "write",
        "error": "gate",
        "task_scope_set": "gate",
        "assistant_message": "reply",
        "run_finished": "gate",
        "turn_started": "gate",
    }
    spans: list[JsonObject] = []
    waiting: dict[tuple[str, str], list[JsonObject]] = {}
    details: dict[str, JsonObject] = {}
    previous_failed: dict[str, str] = {}
    for position, raw in enumerate(ordered):
        event_type = raw.get("type")
        if not isinstance(event_type, str):
            continue
        kind = opening.get(event_type) or closing.get(event_type) or points.get(event_type)
        if not kind:
            continue
        event_id = str(raw.get("event_id") or raw.get("seq") or position)
        current_at = _instant(raw["at"])
        delay = (
            round((current_at - started).total_seconds() * 1000)
            if current_at and started
            else None
        )
        name = str(
            raw.get("tool") or raw.get("path") or ("模型请求" if kind == "model" else event_type)
        )
        code = raw.get("code") or raw.get("error_code")
        status = (
            "failed"
            if raw.get("ok") is False or event_type == "error"
            else (raw.get("status") or "ok")
        )
        key = (kind, str(raw.get("tool_call_id") or name))
        details[event_id] = {k: v for k, v in raw.items() if k in TRACE_KEYS}
        if event_type in closing and waiting.get(key):
            first = waiting[key].pop(0)
            begin = _instant(first["started_at"])
            first.update(
                finish_event_id=event_id,
                finished_at=raw["at"],
                duration_ms=round((current_at - begin).total_seconds() * 1000)
                if current_at and begin
                else None,
                status=status,
                error_code=code,
                summary=str(code or ""),
                usage=sanitize_usage(raw.get("usage")) if kind == "model" else None,
            )
            if status == "failed" and kind == "tool_call":
                previous_failed[name] = first["span_id"]
            continue
        span = dict(
            span_id=event_id,
            parent_span_id=None,
            kind=kind,
            name=name,
            start_offset_ms=delay,
            duration_ms=None,
            point=event_type not in opening,
            started_at=raw["at"],
            finished_at=None,
            status=status,
            summary=str(code or ""),
            error_code=code,
            usage=None,
            start_event_id=event_id,
            finish_event_id=None,
            retry_of_span_id=previous_failed.pop(name, None)
            if event_type == "tool_started"
            else None,
        )
        spans.append(span)
        if event_type in opening:
            span["status"] = "running"
            waiting.setdefault(key, []).append(span)
    return {"events": spans, "details": details}
