"""Run-level telemetry aggregation and comparison for the benchmark workbench."""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from datetime import datetime
from typing import Any

JsonObject = dict[str, Any]

USAGE_KEYS = ("input", "output", "cache_read", "cache_write")
CONTEXT_ESTIMATE_KEYS = (
    "total_tokens",
    "system_tokens",
    "tool_tokens",
    "message_tokens",
    "protocol_tokens",
    "context_window_tokens",
    "input_limit_tokens",
)
CONTEXT_BREAKDOWN_KEYS = (
    "system_tokens",
    "tool_tokens",
    "message_tokens",
    "protocol_tokens",
)
GATE_ERROR_PREFIXES = (
    "TASK_SCOPE_",
    "REFERENCE_",
    "STORY_",
    "STRUCTURE_",
    "IDEA_",
    "MODULE_",
)
COMPARE_METRICS = (
    "duration_ms",
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "peak_context_tokens",
    "final_context_tokens",
    "peak_context_ratio",
    "turns",
    "tool_calls_total",
    "tool_retries",
    "model_retries",
    "tool_success_rate",
    "gate_blocked_count",
)
AGGREGATE_METRICS = COMPARE_METRICS + (
    "model_duration_ms",
    "tool_duration_ms",
    "cache_read_tokens",
    "context_trimmed_count",
)
_TOOL_SUCCEEDED = frozenset({"completed", "ok"})
_TOOL_FAILED = frozenset({"failed", "blocked", "error"})


def _nonneg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def sanitize_usage(raw: object, *, allow_partial: bool = False) -> JsonObject | None:
    """Keep only non-negative integer token counts (and optional top-level partial flag)."""
    if not isinstance(raw, dict):
        return None
    clean: JsonObject = {}
    for key in USAGE_KEYS:
        count = _nonneg_int(raw.get(key))
        if count is not None:
            clean[key] = count
    if allow_partial and type(raw.get("partial")) is bool:
        clean["partial"] = raw["partial"]
    return clean or None


def sanitize_context_estimate(raw: object) -> JsonObject | None:
    """Keep only whitelisted non-negative integer context estimate fields."""
    if not isinstance(raw, dict):
        return None
    clean: JsonObject = {}
    for key in CONTEXT_ESTIMATE_KEYS:
        count = _nonneg_int(raw.get(key))
        if count is not None:
            clean[key] = count
    return clean or None


def extract_context_requests(
    rows: Sequence[JsonObject] | None,
) -> tuple[list[JsonObject], int]:
    """Extract sanitized request context estimates and trim count from conversation events."""
    if not rows:
        return [], 0
    requests: list[JsonObject] = []
    trimmed_count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        event_type = row.get("type")
        if event_type not in ("model_request_started", "model_request_retried"):
            continue
        if bool(row.get("request_trim")) or (
            event_type == "model_request_retried" and row.get("reason") == "context_overflow"
        ):
            trimmed_count += 1
        estimate = sanitize_context_estimate(row.get("request_estimate"))
        if estimate is not None:
            requests.append(estimate)
    return requests, trimmed_count


def _duration_from_milestones(milestones: Sequence[JsonObject] | None) -> int | None:
    if not milestones:
        return None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    for row in milestones:
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        parsed = _parse_iso(row.get("at"))
        if parsed is None:
            continue
        if kind == "turn_started" and started_at is None:
            started_at = parsed
        elif kind == "turn_finished":
            finished_at = parsed
    if started_at is None or finished_at is None:
        return None
    delta_ms = round((finished_at - started_at).total_seconds() * 1000)
    return delta_ms if delta_ms >= 0 else None


def _duration_from_trace(events: Sequence[JsonObject]) -> int | None:
    ends = []
    for event in events:
        start = _nonneg_int(event.get("start_offset_ms"))
        duration = _nonneg_int(event.get("duration_ms"))
        if start is not None and duration is not None:
            ends.append(start + duration)
    return max(ends) if ends else None


def compute_run_metrics(
    trace_events: Sequence[JsonObject],
    *,
    turn_duration_ms: int | None = None,
    top_usage: JsonObject | None = None,
    milestones: Sequence[JsonObject] | None = None,
    context_requests: Sequence[JsonObject] | None = None,
    context_trimmed_count: int = 0,
) -> JsonObject:
    """Compute standardized run-level metrics from sanitized trace events and milestones."""
    events = [row for row in trace_events if isinstance(row, dict)]

    duration_ms = _nonneg_int(turn_duration_ms)
    if duration_ms is None:
        duration_ms = _duration_from_milestones(milestones)
    if duration_ms is None:
        duration_ms = _duration_from_trace(events)

    model_events = [row for row in events if row.get("kind") == "model"]
    tool_events = [row for row in events if row.get("kind") == "tool_call"]

    model_durations = [
        d for row in model_events if (d := _nonneg_int(row.get("duration_ms"))) is not None
    ]
    model_duration_ms = sum(model_durations) if model_durations else None

    tool_durations = [
        d for row in tool_events if (d := _nonneg_int(row.get("duration_ms"))) is not None
    ]
    tool_duration_ms = sum(tool_durations) if tool_durations else None

    clean_top = sanitize_usage(top_usage, allow_partial=True) or {}
    span_usages = [sanitize_usage(row.get("usage")) for row in model_events]
    span_inputs = [u["input"] for u in span_usages if u is not None and "input" in u]
    span_outputs = [u["output"] for u in span_usages if u is not None and "output" in u]
    span_cache_reads = [u["cache_read"] for u in span_usages if u is not None and "cache_read" in u]

    input_tokens = (
        clean_top["input"]
        if "input" in clean_top
        else (sum(span_inputs) if span_inputs else None)
    )
    output_tokens = (
        clean_top["output"]
        if "output" in clean_top
        else (sum(span_outputs) if span_outputs else None)
    )
    cache_read_tokens = (
        clean_top["cache_read"]
        if "cache_read" in clean_top
        else (sum(span_cache_reads) if span_cache_reads else None)
    )
    total_tokens = (
        input_tokens + output_tokens
        if input_tokens is not None and output_tokens is not None
        else None
    )
    span_partial = any(
        u is None or "input" not in u or "output" not in u for u in span_usages
    )
    usage_partial = bool(clean_top.get("partial")) or span_partial

    loop_count = sum(1 for row in events if row.get("kind") == "loop")
    model_requests = len(model_events)
    model_retries = sum(1 for row in model_events if bool(row.get("retry_of_span_id")))
    turns = (
        loop_count
        if loop_count > 0
        else (
            sum(1 for row in model_events if not row.get("retry_of_span_id"))
            if model_events
            else 0
        )
    )

    tool_calls_total = len(tool_events)
    tool_calls_succeeded = 0
    tool_calls_failed = 0
    tool_retries = 0
    failed_tools: set[str] = set()
    by_tool_map: dict[str, JsonObject] = {}
    tool_blocked_count = 0

    for row in tool_events:
        raw_name = row.get("name")
        name = raw_name if isinstance(raw_name, str) and raw_name else "unknown"
        status = row.get("status")
        is_succeeded = status in _TOOL_SUCCEEDED
        is_failed = status in _TOOL_FAILED
        if is_succeeded:
            tool_calls_succeeded += 1
        elif is_failed:
            tool_calls_failed += 1

        is_retry = bool(row.get("retry_of_span_id")) or (name in failed_tools)
        if is_retry:
            tool_retries += 1

        if is_failed:
            failed_tools.add(name)
        else:
            failed_tools.discard(name)

        error_code = row.get("error_code")
        if (
            is_failed
            and isinstance(error_code, str)
            and error_code.startswith(GATE_ERROR_PREFIXES)
        ):
            tool_blocked_count += 1

        bucket = by_tool_map.setdefault(
            name,
            {
                "name": name,
                "total": 0,
                "succeeded": 0,
                "failed": 0,
                "retries": 0,
                "error_codes": set(),
            },
        )
        bucket["total"] += 1
        if is_succeeded:
            bucket["succeeded"] += 1
        elif is_failed:
            bucket["failed"] += 1
        if is_retry:
            bucket["retries"] += 1
        if isinstance(error_code, str) and error_code:
            bucket["error_codes"].add(error_code)

    known = tool_calls_succeeded + tool_calls_failed
    tool_success_rate = round(tool_calls_succeeded / known, 4) if known > 0 else None

    gate_blocked_events = sum(
        1 for row in events if row.get("kind") == "gate" and row.get("status") == "blocked"
    )
    gate_blocked_count = gate_blocked_events + tool_blocked_count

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
            by_tool_map.values(),
            key=lambda item: (-item["total"], item["name"]),
        )
    ]

    sanitized_requests = [
        clean
        for row in (context_requests or ())
        if (clean := sanitize_context_estimate(row)) is not None
    ]
    req_totals = [req["total_tokens"] for req in sanitized_requests if "total_tokens" in req]
    span_final = next(
        (
            usage["input"] + usage.get("output", 0)
            for usage in reversed(span_usages)
            if usage is not None and "input" in usage
        ),
        None,
    )
    peak_context_tokens = (
        max(span_inputs)
        if span_inputs
        else (max(req_totals) if req_totals else None)
    )
    final_context_tokens = (
        span_final
        if span_final is not None
        else (req_totals[-1] if req_totals else None)
    )
    context_window_tokens = next(
        (
            req["context_window_tokens"]
            for req in reversed(sanitized_requests)
            if "context_window_tokens" in req
        ),
        None,
    )
    input_limit_tokens = next(
        (
            req["input_limit_tokens"]
            for req in reversed(sanitized_requests)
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
            (req for req in sanitized_requests if "total_tokens" in req),
            key=lambda req: req["total_tokens"],
        )
        if req_totals
        else (sanitized_requests[-1] if sanitized_requests else None)
    )
    context_breakdown: JsonObject | None = None
    if peak_estimate is not None and any(
        key in peak_estimate for key in ("system_tokens", "tool_tokens", "message_tokens")
    ):
        context_breakdown = {
            key: peak_estimate[key] for key in CONTEXT_BREAKDOWN_KEYS if key in peak_estimate
        }
    clean_trimmed_count = _nonneg_int(context_trimmed_count) or 0

    return {
        "duration_ms": duration_ms,
        "model_duration_ms": model_duration_ms,
        "tool_duration_ms": tool_duration_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cache_read_tokens": cache_read_tokens,
        "usage_partial": usage_partial,
        "peak_context_tokens": peak_context_tokens,
        "final_context_tokens": final_context_tokens,
        "context_window_tokens": context_window_tokens,
        "input_limit_tokens": input_limit_tokens,
        "peak_context_ratio": peak_context_ratio,
        "context_breakdown": context_breakdown,
        "context_trimmed_count": clean_trimmed_count,
        "turns": turns,
        "model_requests": model_requests,
        "model_retries": model_retries,
        "tool_calls_total": tool_calls_total,
        "tool_calls_succeeded": tool_calls_succeeded,
        "tool_calls_failed": tool_calls_failed,
        "tool_success_rate": tool_success_rate,
        "tool_retries": tool_retries,
        "gate_blocked_count": gate_blocked_count,
        "by_tool": by_tool,
    }


def compare_metrics(
    baseline_metrics: JsonObject | None, current_metrics: JsonObject | None
) -> list[JsonObject]:
    """Compare two run metrics dicts across key numeric indicators."""
    base = baseline_metrics if isinstance(baseline_metrics, dict) else {}
    curr = current_metrics if isinstance(current_metrics, dict) else {}
    diffs: list[JsonObject] = []
    for metric in COMPARE_METRICS:
        b = base.get(metric)
        c = curr.get(metric)
        if _is_number(b) and _is_number(c):
            raw_delta = c - b
            delta: int | float = (
                round(raw_delta, 4)
                if isinstance(b, float) or isinstance(c, float) or isinstance(raw_delta, float)
                else raw_delta
            )
        else:
            delta = None
        diffs.append(
            {
                "metric": metric,
                "baseline": b,
                "current": c,
                "delta": delta,
            }
        )
    return diffs


def aggregate_metrics(metrics_list: Sequence[JsonObject | None]) -> JsonObject:
    """Compute per-metric median across multiple runs for version aggregation."""
    valid = [item for item in metrics_list if isinstance(item, dict)]
    summary: JsonObject = {}
    for metric in AGGREGATE_METRICS:
        values = [item[metric] for item in valid if _is_number(item.get(metric))]
        if not values:
            summary[metric] = None
            continue
        med = statistics.median(values)
        if metric in ("tool_success_rate", "peak_context_ratio"):
            summary[metric] = round(float(med), 4)
        elif isinstance(med, float) and med.is_integer():
            summary[metric] = int(med)
        elif isinstance(med, float):
            summary[metric] = round(med, 4)
        else:
            summary[metric] = med
    return summary
