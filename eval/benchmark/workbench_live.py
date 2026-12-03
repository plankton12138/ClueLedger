"""In-memory live execution progress, SSE streaming, and safe log previews for the workbench."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from eval.benchmark.workbench_metrics import (
    CONTEXT_BREAKDOWN_KEYS,
    GATE_ERROR_PREFIXES,
    sanitize_context_estimate,
    sanitize_usage,
)

JsonObject = dict[str, Any]

PHASE_LABELS: dict[str, str] = {
    "preflight": "预检与初始化",
    "running": "执行模型与工具",
    "collecting": "采集证据与 Trace",
    "grading": "自动判分",
    "completed": "已完成",
    "failed": "执行失败",
    "cancelled": "已中止",
}

_LOCATING_ARG_KEYS = ("path", "source", "target", "query", "offset", "limit")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password)\s*[:=]\s*[\"']?[^\s\"',;]{4,}[\"']?"
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _nonneg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def redact_preview(text: object, limit: int = 200) -> str | None:
    """Return a single-line, secret-redacted, truncated preview string."""
    if not isinstance(text, str):
        return None
    masked = _BEARER_RE.sub("Bearer [REDACTED]", text)
    masked = _SK_RE.sub("sk-[REDACTED]", masked)
    masked = _SECRET_KV_RE.sub(r"\1=[REDACTED]", masked)
    collapsed = " ".join(masked.split())
    if not collapsed:
        return None
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(1, limit - 1)] + "…"


def _format_args_preview(raw_args: object) -> str | None:
    if not isinstance(raw_args, dict):
        return None
    parts: list[str] = []
    for key in _LOCATING_ARG_KEYS:
        if key not in raw_args:
            continue
        value = raw_args[key]
        if isinstance(value, (str, int, float, bool)):
            parts.append(f"{key}={value}")
    if not parts:
        return None
    return redact_preview(", ".join(parts), limit=160)


def _format_tokens(count: int) -> str:
    return f"{count:,}"


def format_sse(
    event_name: str, payload: JsonObject, event_id: int | None = None
) -> str:
    """Serialize one Server-Sent Events frame."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {json.dumps(payload, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


class LiveRunState:
    """Thread-safe in-memory progress, live metrics, and SSE stream state for one run."""

    def __init__(self, run_id: str, *, max_logs: int = 500) -> None:
        self.run_id = run_id
        self._max_logs = max_logs
        self._lock = threading.Lock()
        self.cancel_event = threading.Event()
        self._started_mono = time.monotonic()
        self._started_at: str | None = None
        self._phase = "preflight"
        self._current_activity = "正在校验配置并准备隔离副本…"
        self._cancel_requested = False
        self._done = False
        self._terminal_status: str | None = None
        self._seq = 0
        self._milestones: list[JsonObject] = []
        self._logs: list[JsonObject] = []
        self._subscribers: set[
            tuple[
                asyncio.AbstractEventLoop,
                asyncio.Queue[tuple[str, int | None, JsonObject] | None],
            ]
        ] = set()

        self._final_metrics: JsonObject | None = None
        self._turns = 0
        self._model_requests = 0
        self._model_retries = 0
        self._model_duration_ms = 0
        self._has_model_duration = False
        self._tool_duration_ms = 0
        self._has_tool_duration = False
        self._input_tokens = 0
        self._has_input = False
        self._output_tokens = 0
        self._has_output = False
        self._cache_read_tokens = 0
        self._has_cache = False
        self._usage_partial = False
        self._span_inputs: list[int] = []
        self._last_span_final: int | None = None
        self._context_requests: list[JsonObject] = []
        self._context_trimmed_count = 0
        self._tool_calls_total = 0
        self._tool_calls_succeeded = 0
        self._tool_calls_failed = 0
        self._tool_retries = 0
        self._gate_blocked_count = 0
        self._failed_tools: set[str] = set()
        self._by_tool: dict[str, JsonObject] = {}

    @property
    def done(self) -> bool:
        with self._lock:
            return self._done

    def _elapsed_ms_locked(self) -> int:
        return int(max(0.0, time.monotonic() - self._started_mono) * 1000)

    def _notify_locked(
        self,
        event_name: str,
        payload: JsonObject,
        event_id: int | None = None,
    ) -> None:
        stale: list[
            tuple[
                asyncio.AbstractEventLoop,
                asyncio.Queue[tuple[str, int | None, JsonObject] | None],
            ]
        ] = []
        for entry in list(self._subscribers):
            loop, queue = entry
            try:
                loop.call_soon_threadsafe(
                    queue.put_nowait, (event_name, event_id, payload)
                )
            except RuntimeError:
                stale.append(entry)
        for entry in stale:
            self._subscribers.discard(entry)

    def _append_log_locked(
        self,
        *,
        kind: str,
        title: str,
        level: str = "info",
        preview: str | None = None,
        meta: JsonObject | None = None,
        at: str | None = None,
    ) -> JsonObject:
        self._seq += 1
        entry: JsonObject = {
            "seq": self._seq,
            "at": at or _now_iso(),
            "elapsed_ms": self._elapsed_ms_locked(),
            "level": level,
            "kind": kind,
            "title": title,
            "preview": preview,
            "meta": meta or {},
        }
        self._logs.append(entry)
        if len(self._logs) > self._max_logs:
            del self._logs[: len(self._logs) - self._max_logs]
        self._notify_locked("log", entry, event_id=self._seq)
        return entry

    def _metrics_locked(self) -> JsonObject:
        if self._final_metrics is not None:
            return dict(self._final_metrics)

        input_tokens = self._input_tokens if self._has_input else None
        output_tokens = self._output_tokens if self._has_output else None
        total_tokens = (
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        )
        req_totals = [
            req["total_tokens"]
            for req in self._context_requests
            if "total_tokens" in req
        ]
        peak_context_tokens = (
            max(self._span_inputs)
            if self._span_inputs
            else (max(req_totals) if req_totals else None)
        )
        final_context_tokens = (
            self._last_span_final
            if self._last_span_final is not None
            else (req_totals[-1] if req_totals else None)
        )
        context_window_tokens = next(
            (
                req["context_window_tokens"]
                for req in reversed(self._context_requests)
                if "context_window_tokens" in req
            ),
            None,
        )
        input_limit_tokens = next(
            (
                req["input_limit_tokens"]
                for req in reversed(self._context_requests)
                if "input_limit_tokens" in req
            ),
            None,
        )
        peak_context_ratio = (
            round(peak_context_tokens / context_window_tokens, 4)
            if peak_context_tokens is not None
            and peak_context_tokens >= 0
            and context_window_tokens is not None
            and context_window_tokens > 0
            else None
        )
        peak_estimate = (
            max(
                (req for req in self._context_requests if "total_tokens" in req),
                key=lambda req: req["total_tokens"],
            )
            if req_totals
            else (self._context_requests[-1] if self._context_requests else None)
        )
        context_breakdown: JsonObject | None = None
        if peak_estimate is not None and any(
            key in peak_estimate
            for key in ("system_tokens", "tool_tokens", "message_tokens")
        ):
            context_breakdown = {
                key: peak_estimate[key]
                for key in CONTEXT_BREAKDOWN_KEYS
                if key in peak_estimate
            }

        known = self._tool_calls_succeeded + self._tool_calls_failed
        tool_success_rate = (
            round(self._tool_calls_succeeded / known, 4) if known > 0 else None
        )
        by_tool = [
            {
                "name": bucket["name"],
                "total": bucket["total"],
                "succeeded": bucket["succeeded"],
                "failed": bucket["failed"],
                "retries": bucket["retries"],
                "error_codes": sorted(bucket["error_codes"]),
            }
            for bucket in sorted(
                self._by_tool.values(),
                key=lambda item: (-item["total"], item["name"]),
            )
        ]

        return {
            "duration_ms": self._elapsed_ms_locked(),
            "model_duration_ms": (
                self._model_duration_ms if self._has_model_duration else None
            ),
            "tool_duration_ms": (
                self._tool_duration_ms if self._has_tool_duration else None
            ),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "cache_read_tokens": (
                self._cache_read_tokens if self._has_cache else None
            ),
            "usage_partial": self._usage_partial,
            "peak_context_tokens": peak_context_tokens,
            "final_context_tokens": final_context_tokens,
            "context_window_tokens": context_window_tokens,
            "input_limit_tokens": input_limit_tokens,
            "peak_context_ratio": peak_context_ratio,
            "context_breakdown": context_breakdown,
            "context_trimmed_count": self._context_trimmed_count,
            "turns": self._turns,
            "model_requests": self._model_requests,
            "model_retries": self._model_retries,
            "tool_calls_total": self._tool_calls_total,
            "tool_calls_succeeded": self._tool_calls_succeeded,
            "tool_calls_failed": self._tool_calls_failed,
            "tool_success_rate": tool_success_rate,
            "tool_retries": self._tool_retries,
            "gate_blocked_count": self._gate_blocked_count,
            "by_tool": by_tool,
        }

    def _summary_locked(self) -> JsonObject:
        return {
            "phase": self._phase,
            "phase_label": PHASE_LABELS.get(self._phase, self._phase),
            "current_activity": self._current_activity,
            "elapsed_ms": self._elapsed_ms_locked(),
            "started_at": self._started_at,
            "cancel_requested": self._cancel_requested,
            "log_count": len(self._logs),
            "last_seq": self._seq,
            "done": self._done,
        }

    def _state_payload_locked(self) -> JsonObject:
        return {
            "run_id": self.run_id,
            "live": self._summary_locked(),
            "metrics": self._metrics_locked(),
            "milestones": list(self._milestones),
        }

    def set_phase(self, phase: str, activity: str | None = None) -> None:
        with self._lock:
            self._phase = phase
            if activity:
                self._current_activity = activity
            elif phase in PHASE_LABELS:
                self._current_activity = PHASE_LABELS[phase]
            self._notify_locked("state", self._state_payload_locked())

    def record_milestone(self, milestone: JsonObject) -> None:
        with self._lock:
            entry = dict(milestone)
            self._milestones.append(entry)
            kind_type = str(entry.get("type") or "milestone")
            summary = str(entry.get("summary") or kind_type)
            level = (
                "error"
                if any(word in kind_type for word in ("error", "fail", "timed_out"))
                else (
                    "warn"
                    if any(word in kind_type for word in ("warn", "cancel", "pause", "partial"))
                    else "info"
                )
            )
            self._append_log_locked(
                kind="milestone",
                title=summary,
                level=level,
                meta={"type": kind_type},
                at=entry.get("at") if isinstance(entry.get("at"), str) else None,
            )
            self._notify_locked("state", self._state_payload_locked())

    def request_cancel(self) -> None:
        with self._lock:
            if self._done or self._cancel_requested:
                return
            self._cancel_requested = True
            self.cancel_event.set()
            self._current_activity = "已请求中止，正在停止产品回合…"
            self._append_log_locked(
                kind="milestone",
                title="用户请求中止本轮运行，正在发送暂停指令…",
                level="warn",
                meta={"type": "cancel_requested"},
            )
            self._notify_locked("state", self._state_payload_locked())

    def record_product_event(self, row: JsonObject) -> None:
        if not isinstance(row, dict):
            return
        event_type = row.get("type")
        if not isinstance(event_type, str):
            return
        at = row.get("at") if isinstance(row.get("at"), str) else None

        with self._lock:
            if event_type == "turn_started":
                if at and self._started_at is None:
                    self._started_at = at
                self._phase = "running"
                self._current_activity = "回合已启动，等待首次模型请求…"
                self._append_log_locked(
                    kind="milestone",
                    title="产品回合已启动",
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "model_request_started":
                self._model_requests += 1
                self._turns = max(self._turns, self._model_requests - self._model_retries)
                estimate = sanitize_context_estimate(row.get("request_estimate"))
                if estimate is not None:
                    self._context_requests.append(estimate)
                trimmed = bool(row.get("request_trim"))
                if trimmed:
                    self._context_trimmed_count += 1
                self._current_activity = f"等待模型响应（第 {self._model_requests} 次请求）"
                preview_parts: list[str] = []
                if estimate and "total_tokens" in estimate:
                    total = estimate["total_tokens"]
                    window = estimate.get("context_window_tokens")
                    if window and window > 0:
                        pct = round(total / window * 100, 1)
                        preview_parts.append(
                            f"估算上下文 {_format_tokens(total)} ({pct:g}%)"
                        )
                    else:
                        preview_parts.append(f"估算上下文 {_format_tokens(total)}")
                if trimmed:
                    preview_parts.append("已触发上下文裁剪")
                self._append_log_locked(
                    kind="model",
                    title=f"发起模型请求 #{self._model_requests}",
                    level="warn" if trimmed else "info",
                    preview=" · ".join(preview_parts) if preview_parts else None,
                    meta={"request_index": self._model_requests, "trimmed": trimmed},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "model_request_retried":
                self._model_retries += 1
                estimate = sanitize_context_estimate(row.get("request_estimate"))
                if estimate is not None:
                    self._context_requests.append(estimate)
                reason = row.get("reason")
                if bool(row.get("request_trim")) or reason == "context_overflow":
                    self._context_trimmed_count += 1
                reason_text = redact_preview(str(reason), limit=120) if reason else None
                self._current_activity = (
                    f"模型请求重试中（第 {self._model_retries} 次重试）"
                )
                self._append_log_locked(
                    kind="retry",
                    title=f"模型请求重试 #{self._model_retries}",
                    level="warn",
                    preview=f"原因：{reason_text}" if reason_text else None,
                    meta={"reason": reason_text},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "model_request_finished":
                duration = _nonneg_int(row.get("duration_ms"))
                if duration is not None:
                    self._model_duration_ms += duration
                    self._has_model_duration = True
                usage = sanitize_usage(row.get("usage"))
                if usage is not None:
                    if "input" in usage:
                        self._input_tokens += usage["input"]
                        self._has_input = True
                        self._span_inputs.append(usage["input"])
                        self._last_span_final = usage["input"] + usage.get("output", 0)
                    else:
                        self._usage_partial = True
                    if "output" in usage:
                        self._output_tokens += usage["output"]
                        self._has_output = True
                    else:
                        self._usage_partial = True
                    if "cache_read" in usage:
                        self._cache_read_tokens += usage["cache_read"]
                        self._has_cache = True
                else:
                    self._usage_partial = True

                status = str(row.get("status") or "completed")
                parts: list[str] = []
                if usage and "input" in usage:
                    out_text = (
                        _format_tokens(usage["output"]) if "output" in usage else "—"
                    )
                    parts.append(
                        f"入 {_format_tokens(usage['input'])} / 出 {out_text}"
                    )
                if duration is not None:
                    parts.append(f"{duration / 1000:.1f}s" if duration >= 1000 else f"{duration}ms")
                self._append_log_locked(
                    kind="model",
                    title=(
                        f"模型请求完成（{status}）"
                        if status != "completed"
                        else "模型请求完成"
                    ),
                    level="error" if status in ("failed", "error") else "info",
                    preview=" · ".join(parts) if parts else None,
                    meta={"status": status, "duration_ms": duration},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "tool_started":
                tool_name = str(row.get("tool") or "unknown")
                self._current_activity = f"正在执行工具 {tool_name}"
                args_preview = _format_args_preview(row.get("args"))
                self._append_log_locked(
                    kind="tool",
                    title=f"调用工具 {tool_name}",
                    preview=args_preview,
                    meta={"tool": tool_name},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "tool_finished":
                tool_name = str(row.get("tool") or "unknown")
                ok = row.get("ok") is not False
                code = row.get("code") or row.get("error_code")
                error_code = code if isinstance(code, str) and code else None
                duration = _nonneg_int(row.get("duration_ms"))
                if duration is not None:
                    self._tool_duration_ms += duration
                    self._has_tool_duration = True

                self._tool_calls_total += 1
                if ok:
                    self._tool_calls_succeeded += 1
                else:
                    self._tool_calls_failed += 1

                is_retry = tool_name in self._failed_tools
                if is_retry:
                    self._tool_retries += 1
                if not ok:
                    self._failed_tools.add(tool_name)
                else:
                    self._failed_tools.discard(tool_name)

                is_gate = bool(
                    not ok and error_code and error_code.startswith(GATE_ERROR_PREFIXES)
                )
                if is_gate:
                    self._gate_blocked_count += 1

                bucket = self._by_tool.setdefault(
                    tool_name,
                    {
                        "name": tool_name,
                        "total": 0,
                        "succeeded": 0,
                        "failed": 0,
                        "retries": 0,
                        "error_codes": set(),
                    },
                )
                bucket["total"] += 1
                if ok:
                    bucket["succeeded"] += 1
                else:
                    bucket["failed"] += 1
                if is_retry:
                    bucket["retries"] += 1
                if error_code:
                    bucket["error_codes"].add(error_code)

                self._current_activity = f"工具 {tool_name} 已返回，等待下一步…"
                summary_preview = redact_preview(row.get("summary"), limit=200)
                args_preview = _format_args_preview(row.get("args"))
                preview_parts = [p for p in (args_preview, summary_preview) if p]
                if duration is not None:
                    preview_parts.append(f"{duration}ms")
                title = f"{tool_name} {'成功' if ok else '失败'}"
                if error_code:
                    title += f" · {error_code}"
                self._append_log_locked(
                    kind="gate" if is_gate else "tool",
                    title=title,
                    level="warn" if is_gate else ("error" if not ok else "info"),
                    preview=" · ".join(preview_parts) if preview_parts else None,
                    meta={
                        "tool": tool_name,
                        "ok": ok,
                        "error_code": error_code,
                        "duration_ms": duration,
                    },
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "assistant_message":
                snippet = redact_preview(row.get("text"), limit=220)
                if snippet:
                    self._append_log_locked(
                        kind="reply",
                        title="Agent 输出内容",
                        preview=snippet,
                        at=at,
                    )
                    self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "error":
                code = row.get("code")
                detail = redact_preview(
                    row.get("why") or row.get("message") or row.get("error"), limit=200
                )
                title = f"产品报错 · {code}" if isinstance(code, str) and code else "产品报错"
                self._append_log_locked(
                    kind="error",
                    title=title,
                    level="error",
                    preview=detail,
                    meta={"code": code if isinstance(code, str) else None},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())
                return

            if event_type == "run_finished":
                status = str(row.get("status") or "unknown")
                self._current_activity = f"产品回合已结束（{status}），准备采集证据…"
                self._append_log_locked(
                    kind="milestone",
                    title=f"产品回合结束（{status}）",
                    level="info" if status == "completed" else "warn",
                    meta={"status": status},
                    at=at,
                )
                self._notify_locked("state", self._state_payload_locked())

    def finish(
        self,
        *,
        status: str,
        metrics: JsonObject | None = None,
        milestones: list[JsonObject] | None = None,
    ) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
            self._terminal_status = status
            self._phase = (
                status if status in PHASE_LABELS else "failed"
            )
            self._current_activity = PHASE_LABELS.get(self._phase, status)
            if metrics is not None:
                self._final_metrics = dict(metrics)
            if milestones is not None:
                self._milestones = [dict(item) for item in milestones]
            payload = {
                "run_id": self.run_id,
                "status": status,
                "live": self._summary_locked(),
                "metrics": self._metrics_locked(),
                "milestones": list(self._milestones),
            }
            self._notify_locked("done", payload)

    def summary_snapshot(self) -> JsonObject:
        with self._lock:
            return self._summary_locked()

    def metrics_snapshot(self) -> JsonObject:
        with self._lock:
            return self._metrics_locked()

    def milestones_snapshot(self) -> list[JsonObject]:
        with self._lock:
            return list(self._milestones)

    def logs_after(self, after: int = 0) -> list[JsonObject]:
        with self._lock:
            return [entry for entry in self._logs if entry["seq"] > after]

    async def subscribe(self, after: int = 0) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, int | None, JsonObject] | None] = (
            asyncio.Queue()
        )
        with self._lock:
            snapshot = self._state_payload_locked()
            missed = [entry for entry in self._logs if entry["seq"] > after]
            is_done = self._done
            terminal_status = self._terminal_status or self._phase
            if not is_done:
                self._subscribers.add((loop, queue))

        try:
            yield format_sse("snapshot", snapshot)
            for entry in missed:
                yield format_sse("log", entry, event_id=entry["seq"])
            if is_done:
                yield format_sse(
                    "done",
                    {
                        "run_id": self.run_id,
                        "status": terminal_status,
                        "live": snapshot["live"],
                        "metrics": snapshot["metrics"],
                        "milestones": snapshot["milestones"],
                    },
                )
                return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                event_name, event_id, payload = item
                yield format_sse(event_name, payload, event_id=event_id)
                if event_name == "done":
                    break
        finally:
            with self._lock:
                self._subscribers.discard((loop, queue))
