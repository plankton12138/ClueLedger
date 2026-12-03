"""Loopback-only evaluation workbench; separate from the author-facing service."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import secrets
import shutil
import stat
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Annotated, Any
from uuid import uuid4

from eval.benchmark import evaluate as grader
from eval.benchmark.workbench_dimensions import task_dimensions
from eval.benchmark.workbench_history import (
    evidence_view,
    trace_view,
)
from eval.benchmark.workbench_index import (
    BENCHMARK,
    Archive,
    Catalog,
    RunKind,
    RunSummary,
    RunTiming,
    TaskRef,
)
from eval.benchmark.workbench_issues import IssueCreate, IssueStore, IssueUpdate
from eval.benchmark.workbench_live import LiveRunState, format_sse
from eval.benchmark.workbench_metrics import aggregate_metrics, compare_metrics, compute_run_metrics
from eval.benchmark.workbench_store import Store
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from hastings.server.provider_config import DEFAULT_CONFIG_PATH

JsonObject = dict[str, Any]
REPO = BENCHMARK.parents[1]
HISTORY = BENCHMARK.parent / "data/runs/T01/2026-11-21/index.json"
STATE = BENCHMARK.parent / "data/workbench"
EVALUATOR_VERSION = "single-turn-v3"
READ_ONLY_REASON = "服务以仅浏览模式启动。"
ISOLATION_WARNING = "临时隔离目录未能清理；不要导出该目录。"
PAGE_OFFSET = Annotated[int, Query(ge=0)]
PAGE_LIMIT = Annotated[int, Query(ge=1, le=100)]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    library_id: str
    task_id: str
    revision: int
    baseline_id: str | None = None

    def ref(self) -> TaskRef:
        return TaskRef(self.library_id, self.task_id, self.revision)


class Launch(Selection):
    approval_token: str | None = None


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_sha256: str
    checks: dict[str, JsonObject]


class Regrade(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_version: str


def _json(path: Path) -> JsonObject:
    return json.loads(path.read_bytes())  # type: ignore[no-any-return]


def _write(path: Path, data: JsonObject) -> None:
    scratch = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        scratch.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def _product_version() -> str:
    digest = hashlib.sha256()
    for path in sorted((REPO / "src").rglob("*.py")):
        digest.update(path.relative_to(REPO).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _retry_readonly_removal(remove: Callable[[str], Any], name: str, exc: BaseException) -> None:
    path = Path(name)
    if not isinstance(exc, PermissionError) or path.is_symlink():
        raise exc
    path.chmod(path.stat().st_mode | stat.S_IWRITE)
    remove(name)


def _permit(request: Request) -> None:
    origin = request.headers.get("origin")
    if request.headers.get("x-workbench-intent") != "local" or (
        origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}"
    ):
        raise HTTPException(403, "工作台写操作只允许同源请求。")


def _preflight(task: JsonObject, config: Path | None, approval_key: bytes) -> JsonObject:
    if config is None:
        return {"valid": False, "reason": READ_ONLY_REASON}
    from eval.benchmark.workbench_runner import prepare

    return {
        **prepare(task, config, approval_key=approval_key),
        "evaluator_version": EVALUATOR_VERSION,
    }


class Workbench:
    def __init__(
        self, state: Path, history: Path | None, libraries: dict[str, Path], config: Path | None
    ) -> None:
        self.state = state.resolve()
        self.history = history.resolve() if history else None
        self.libraries = libraries
        self.catalog = Catalog.load(libraries)
        self.config = config
        self.product_version = _product_version() if config is not None else None
        self._approval_secret = secrets.token_bytes(32)
        self.lock = Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="evaluation")
        self.active: str | None = None
        self.live: dict[str, LiveRunState] = {}
        self._live_order: list[str] = []

    def _register_live(self, run_id: str) -> LiveRunState:
        state = LiveRunState(run_id)
        self.live[run_id] = state
        self._live_order.append(run_id)
        while len(self._live_order) > 6:
            oldest = self._live_order[0]
            if oldest == self.active:
                break
            self._live_order.pop(0)
            self.live.pop(oldest, None)
        return state

    def approval_key(self, selection: Selection, task: JsonObject, product_version: str) -> bytes:
        subject = json.dumps(
            [
                asdict(selection.ref()),
                grader.evidence_sha256(task),
                selection.baseline_id,
                EVALUATOR_VERSION,
                product_version,
            ]
        )
        return hmac.digest(self._approval_secret, subject.encode(), "sha256")

    def task(self, ref: TaskRef) -> JsonObject:
        try:
            return self.catalog.detail(ref.library_id, ref.task_id, ref.revision)
        except KeyError as exc:
            raise HTTPException(404, "任务或修订不存在。") from exc

    def _meta_path(self, run_id: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise HTTPException(404, "运行不存在。")
        path = self.state / "runs" / run_id / "summary.json"
        if not path.resolve().is_relative_to(self.state):
            raise HTTPException(404, "运行不存在。")
        return path

    def _history(self) -> Archive:
        return Archive.load(self.history) if self.history else Archive([])

    def meta(self, run_id: str) -> JsonObject:
        path = self._meta_path(run_id)
        if path.is_file():
            return self._local_meta(run_id, path)
        try:
            row = self._history().detail(run_id)
        except KeyError as exc:
            raise HTTPException(404, "运行不存在。") from exc
        return {
            "run": row.model_dump(mode="json"),
        }

    def _local_meta(self, run_id: str, path: Path) -> JsonObject:
        data = _json(path)
        if data["run"]["execution_status"] != "running":
            return data
        # Recover from the original publication, not a later repair or report.
        recovered = self.store().terminal_summary(run_id)
        if recovered is None:
            return data
        # The secondary summary may have failed after evidence publication and cleanup.
        # Use the actual directory state so recovery does not silently hide retained data.
        if (path.parent / "isolation").exists():
            if self.active == run_id:
                return data
            recovered.setdefault("milestones", []).append(
                {"type": "warning", "summary": ISOLATION_WARNING}
            )
        return recovered

    def archive(self) -> Archive:
        history = self._history()
        rows = [
            row
            for timing in ("started", "not_started", "unknown")
            for row in self._all(history, timing)
        ]
        for path in (self.state / "runs").glob("*/summary.json"):
            run_id = path.parent.name
            if self._meta_path(run_id) == path:
                rows.append(RunSummary.model_validate(self._local_meta(run_id, path)["run"]))
        return Archive(rows)

    @staticmethod
    def _all(archive: Archive, timing: RunTiming) -> list[RunSummary]:
        return list(archive.list(timing=timing, limit=2**31))

    def store(self) -> Store:
        return Store(self.state / "revisions")

    def issues(self) -> IssueStore:
        return IssueStore(self.state / "issues.json")

    def detail(self, run_id: str, report_version: str | None = None) -> JsonObject:
        data = self.meta(run_id)
        run = data["run"]
        evidence = None
        result: JsonObject = {
            "run": run,
            "report": None,
            "review_status": "not_applicable",
            "review_inputs": {},
            "baseline_id": data.get("baseline_id"),
            "product_version": data.get("product_version"),
            "metrics": _run_metrics(data),
            "milestones": data.get("milestones", []),
            "evidence_versions": [],
            "report_versions": [],
        }
        live = self.live.get(run_id)
        if run["execution_status"] == "running" and live is not None:
            result["live"] = live.summary_snapshot()
            result["metrics"] = live.metrics_snapshot()
            result["milestones"] = live.milestones_snapshot()
        elif live is not None:
            result["live"] = live.summary_snapshot()
        store = self.store()
        selected = (
            store.current(run_id)
            if report_version is None
            else store.report(run_id, report_version)
        )
        if selected is not None:
            evidence = store.evidence(run_id, selected["evidence_version"])
        if selected is not None:
            for key in (
                "report",
                "review_status",
                "evidence_sha256",
                "evidence_version",
                "report_version",
            ):
                result[key] = selected[key]
            result["review_inputs"] = _review_inputs(selected["review_inputs"]["inputs"])
            run["verdict"] = selected["report"]["verdict"]
        elif run.get("task"):
            run["verdict"] = None
        for key, versions in store.versions(run_id).items():
            result[key].extend(versions)
        result["available_evidence"] = list(evidence_view(evidence or {}))
        return result

    def execute(
        self,
        run_id: str,
        task: JsonObject,
        approval: tuple[bytes, str] | None = None,
        live: LiveRunState | None = None,
    ) -> None:
        path = self._meta_path(run_id)
        data = _json(path)
        run = data["run"]
        published = False
        try:
            from eval.benchmark.workbench_runner import execute

            result: JsonObject
            current_version = _product_version()
            if approval is not None and current_version != data.get("product_version"):
                evidence = {
                    **grader.task_identity(task),
                    "preflight": {
                        "valid": False,
                        "reason": "被测代码已变化，请重启工作台后再执行。",
                    },
                }
                result = {
                    "evidence": evidence,
                    "milestones": [
                        {"type": "preflight_failed", "summary": evidence["preflight"]["reason"]}
                    ],
                }
            else:
                data["product_version"] = current_version
                result = execute(
                    task,
                    self.config,
                    path.parent,
                    approval=approval,
                    observer=live,
                    cancel_event=live.cancel_event if live is not None else None,
                )
            evidence = result["evidence"]
            started = result.get("started_at")
            turn = evidence.get("run", {})
            turn_id = turn.get("turn_id")
            if result.get("cancelled"):
                execution_status = "cancelled"
            elif turn_id:
                execution_status = "completed" if turn.get("status") == "completed" else "failed"
            else:
                execution_status = "not_started"
            run.update(
                execution_status=execution_status,
                started_at=started,
                turn_id=turn_id,
                model=turn.get("model") if turn_id else None,
            )
            data["connection_id"] = turn.get("connection_id") if turn_id else None
            data.update(
                milestones=result.get("milestones", []),
                trace=result.get("trace", []),
                metrics=result.get("metrics"),
            )
            data["initial_sha256"] = (
                grader.evidence_sha256({"workspace_before": evidence.get("workspace_before")})
                if "workspace_before" in evidence
                else None
            )
            if live is not None:
                live.set_phase("grading", "正在执行自动判分与归档证据…")
            packet = self.store().append(run_id, task, evidence, terminal_summary=data)
            run["verdict"] = packet["report"]["verdict"]
            published = True
        except Exception as exc:
            if run["execution_status"] == "running":
                run["execution_status"] = "failed"
            run["verdict"] = "invalid"
            data["milestones"] = [
                *data.get("milestones", []),
                {"type": "error", "summary": f"运行档案未完成（{type(exc).__name__}）。"},
            ]
        finally:
            try:
                if published:
                    try:
                        shutil.rmtree(path.parent / "isolation", onexc=_retry_readonly_removal)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        data.setdefault("milestones", []).append(
                            {"type": "warning", "summary": ISOLATION_WARNING}
                        )
                _write(path, data)
            finally:
                with self.lock:
                    self.active = None
                if live is not None:
                    live.finish(
                        status=run["execution_status"],
                        metrics=data.get("metrics"),
                        milestones=data.get("milestones", []),
                    )

    def repair(self, run_id: str, replacement: JsonObject) -> JsonObject:
        """Import corrected evidence for an existing turn; never launch a new one."""
        data = self.meta(run_id)
        run = data["run"]
        if run["execution_status"] == "running" or not run.get("task"):
            raise ValueError("只能补证已有终态的任务运行。")
        task = self.task(TaskRef(**run["task"]))
        grader.validate_evidence(task, replacement)
        capture_run = replacement.get("run")
        turn = capture_run.get("turn_id") if isinstance(capture_run, dict) else None
        if not isinstance(turn, str) or not turn or turn != run.get("turn_id"):
            raise ValueError("补证的轮次 ID 不属于此运行。")
        store = self.store()
        return store.append(run_id, task, replacement)


def _review_inputs(inputs: JsonObject) -> JsonObject:
    return {
        key: {name: item[name] for name in ("rule", "evidence_refs") if name in item}
        for key, item in inputs.items()
    }


def _run_metrics(meta: JsonObject) -> JsonObject | None:
    metrics = meta.get("metrics")
    if isinstance(metrics, dict):
        return metrics
    if "trace" in meta or "milestones" in meta:
        raw_trace = meta.get("trace")
        events: list[JsonObject] = []
        if isinstance(raw_trace, list) and raw_trace:
            events = trace_view(raw_trace)["events"]
        milestones = meta.get("milestones")
        return compute_run_metrics(
            events,
            milestones=milestones if isinstance(milestones, list) else [],
        )
    return None


def _parse_iso_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _local_runs(book: Workbench) -> list[tuple[str, JsonObject]]:
    rows: list[tuple[str, JsonObject]] = []
    runs_dir = book.state / "runs"
    if not runs_dir.is_dir():
        return rows
    for path in sorted(runs_dir.glob("*/summary.json")):
        run_id = path.parent.name
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id) or book._meta_path(run_id) != path:
            continue
        try:
            meta = book._local_meta(run_id, path)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(meta, dict) and isinstance(meta.get("run"), dict):
            rows.append((run_id, meta))
    return rows


def _task_key(task_info: object) -> tuple[str, str, int] | None:
    if not isinstance(task_info, dict):
        return None
    library_id = task_info.get("library_id")
    task_id = task_info.get("task_id")
    revision = task_info.get("revision")
    if (
        isinstance(library_id, str)
        and library_id
        and isinstance(task_id, str)
        and task_id
        and type(revision) is int
        and revision >= 1
    ):
        return (library_id, task_id, revision)
    return None


def _aggregate_version_side(entries: list[JsonObject]) -> JsonObject:
    counts = {"pass": 0, "fail": 0, "inconclusive": 0, "invalid": 0}
    pending_review = 0
    run_ids: list[str] = []
    metrics_list: list[JsonObject | None] = []
    for entry in entries:
        run_ids.append(entry["run_id"])
        verdict = entry.get("verdict")
        if isinstance(verdict, str) and verdict in counts:
            counts[verdict] += 1
        if entry.get("review_status") in ("pending", "partial"):
            pending_review += 1
        metrics_list.append(entry.get("metrics"))
    return {
        "total": len(entries),
        **counts,
        "pending_review": pending_review,
        "run_ids": run_ids,
        "metrics": aggregate_metrics(metrics_list),
    }


def _build_check_summary(
    baseline_entries: list[JsonObject], current_entries: list[JsonObject]
) -> list[JsonObject]:
    verdicts = ("pass", "fail", "unknown", "not_run")
    summary_map: dict[str, dict[str, dict[str, int]]] = {}
    for side_key, entries in (("baseline", baseline_entries), ("current", current_entries)):
        for entry in entries:
            for check in entry.get("checks") or []:
                if not isinstance(check, dict):
                    continue
                check_id = check.get("check_id")
                verdict = check.get("verdict")
                if not isinstance(check_id, str) or not check_id:
                    continue
                bucket = summary_map.setdefault(
                    check_id,
                    {
                        "baseline": {v: 0 for v in verdicts},
                        "current": {v: 0 for v in verdicts},
                    },
                )
                if isinstance(verdict, str) and verdict in bucket[side_key]:
                    bucket[side_key][verdict] += 1
    return [{"check_id": check_id, **sides} for check_id, sides in summary_map.items()]


def create_app(
    state: Path = STATE,
    *,
    history: Path | None = None,
    libraries: dict[str, Path] | None = None,
    config: Path | None = None,
    web: Path | None = None,
) -> FastAPI:
    book = Workbench(state, history, libraries or {"writing": BENCHMARK / "tasks"}, config)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            book.executor.shutdown(wait=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.workbench = book
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/tasks")
    def tasks(
        library_id: str | None = None,
        query: str = "",
        offset: PAGE_OFFSET = 0,
        limit: PAGE_LIMIT = 20,
    ) -> JsonObject:
        rows = book.catalog.list(library_id=library_id, query=query, offset=offset, limit=limit + 1)
        return {
            "items": [asdict(row) for row in rows[:limit]],
            "libraries": sorted(book.libraries),
            "has_more": len(rows) > limit,
        }

    @app.get("/api/tasks/{library_id}/{task_id}/{revision}")
    def task_detail(library_id: str, task_id: str, revision: int) -> JsonObject:
        from eval.benchmark.workbench_runner import unsupported_reason

        ref = TaskRef(library_id, task_id, revision)
        task = book.task(ref)
        reason = unsupported_reason(task)
        if reason is None and book.config is None:
            reason = READ_ONLY_REASON
        return {
            "task": task,
            "evaluation_dimensions": task_dimensions(ref, task),
            "revisions": book.catalog.revisions(library_id, task_id),
            "runnable": reason is None,
            "reason": reason,
        }

    @app.get("/api/runs")
    def runs(
        library_id: str | None = None,
        task_id: str | None = None,
        revision: int | None = None,
        kind: RunKind | None = None,
        timing: RunTiming = "started",
        newest_first: bool = False,
        offset: PAGE_OFFSET = 0,
        limit: PAGE_LIMIT = 20,
    ) -> JsonObject:
        ref = None
        if library_id is not None or task_id is not None or revision is not None:
            if library_id is None or task_id is None or revision is None:
                raise HTTPException(422, "按任务筛选需要库、任务和修订。")
            ref = TaskRef(library_id, task_id, revision)
        rows = book.archive().list(
            task=ref,
            kind=kind,
            timing=timing,
            newest_first=newest_first,
            offset=offset,
            limit=limit + 1,
        )
        items = []
        store = book.store()
        for row in rows[:limit]:
            item = row.model_dump(mode="json")
            current = store.current(row.run_id)
            if not current and row.task:
                item["verdict"] = None
            if current:
                item.update(
                    verdict=current["report"]["verdict"], review_status=current["review_status"]
                )
            path = book._meta_path(row.run_id)
            if path.is_file():
                meta = book._local_meta(row.run_id, path)
                item["product_version"] = meta.get("product_version")
                live = book.live.get(row.run_id)
                if row.execution_status == "running" and live is not None:
                    item["metrics"] = live.metrics_snapshot()
                    item["live"] = live.summary_snapshot()
                else:
                    item["metrics"] = _run_metrics(meta)
            else:
                item["product_version"] = None
                item["metrics"] = None
            items.append(item)
        return {
            "items": items,
            "has_more": len(rows) > limit,
            "default_run_id": None,
        }

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str, report_version: str | None = None) -> JsonObject:
        try:
            return book.detail(run_id, report_version)
        except (ValueError, KeyError, FileNotFoundError) as exc:
            raise HTTPException(404, "报告版本不可用。") from exc

    @app.get("/api/runs/{run_id}/evidence")
    def evidence(run_id: str, version: str | None = None) -> JsonObject:
        book.meta(run_id)
        try:
            return evidence_view(book.store().evidence(run_id, version))
        except (FileNotFoundError, KeyError, ValueError) as exc:
            raise HTTPException(404, "证据版本不可用。") from exc

    @app.get("/api/runs/{run_id}/trace")
    def trace(run_id: str) -> JsonObject:
        meta = book.meta(run_id)
        return trace_view(meta.get("trace", []))

    @app.get("/api/runs/{run_id}/stream")
    async def run_stream(
        run_id: str,
        after: int = Query(default=0, ge=0),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        meta = book.meta(run_id)
        cursor = after
        if last_event_id and last_event_id.isdigit():
            cursor = max(cursor, int(last_event_id))
        live = book.live.get(run_id)

        async def event_generator() -> AsyncIterator[str]:
            if live is not None:
                async for chunk in live.subscribe(after=cursor):
                    yield chunk
                return
            yield format_sse(
                "done",
                {
                    "run_id": run_id,
                    "status": meta["run"]["execution_status"],
                    "live": None,
                    "metrics": _run_metrics(meta),
                    "milestones": meta.get("milestones", []),
                },
            )

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str, request: Request) -> JsonObject:
        _permit(request)
        with book.lock:
            live = book.live.get(run_id)
            if book.active != run_id or live is None or live.done:
                raise HTTPException(409, "当前运行未处于执行中，无法中止。")
            live.request_cancel()
        return {"run_id": run_id, "cancel_requested": True}

    @app.get("/api/runs/{run_id}/compare")
    def compare(run_id: str, baseline_id: str) -> JsonObject:
        current_meta, baseline_meta = book.meta(run_id), book.meta(baseline_id)
        current_detail = book.detail(run_id)
        baseline_detail = book.detail(baseline_id)
        control: list[JsonObject] = []
        expected: list[JsonObject] = []
        for field in (
            "task",
            "model",
            "connection_id",
            "initial_sha256",
            "evaluator_version",
            "product_version",
        ):
            a = baseline_meta["run"].get(field, baseline_meta.get(field))
            b = current_meta["run"].get(field, current_meta.get(field))
            if a == b and a is not None:
                continue
            row = {"field": field, "baseline": a, "current": b}
            if field == "product_version":
                expected.append(row)
            else:
                control.append(row)
        baseline_checks = {
            check["check_id"]: check
            for check in (baseline_detail.get("report") or {}).get("checks") or []
            if isinstance(check, dict) and isinstance(check.get("check_id"), str)
        }
        check_diffs = []
        for check in (current_detail.get("report") or {}).get("checks") or []:
            if not isinstance(check, dict) or not isinstance(check.get("check_id"), str):
                continue
            previous = baseline_checks.get(check["check_id"])
            check_diffs.append(
                {
                    "check_id": check["check_id"],
                    "baseline": None if previous is None else previous.get("verdict"),
                    "current": check.get("verdict"),
                    "role": check.get("role") or (previous or {}).get("role"),
                }
            )
        return {
            "baseline": baseline_detail["run"],
            "current": current_detail["run"],
            "differences": control,
            "expected_changes": expected,
            "check_diffs": check_diffs,
            "metric_diffs": compare_metrics(
                _run_metrics(baseline_meta),
                _run_metrics(current_meta),
            ),
            "comparable": not control,
        }

    @app.get("/api/versions")
    def versions() -> JsonObject:
        groups: dict[str, JsonObject] = {}
        for _, meta in _local_runs(book):
            version = meta.get("product_version")
            if not isinstance(version, str) or not version.strip():
                continue
            run = meta["run"]
            group = groups.setdefault(
                version,
                {
                    "version": version,
                    "short_version": version[:12],
                    "run_count": 0,
                    "tasks": set(),
                    "models": set(),
                    "latest_dt": None,
                    "latest_at": None,
                },
            )
            group["run_count"] += 1
            if (task_key := _task_key(run.get("task"))) is not None:
                group["tasks"].add(task_key)
            model_name = run.get("model")
            if isinstance(model_name, str) and model_name.strip():
                group["models"].add(model_name)
            started_at = run.get("started_at")
            if (parsed := _parse_iso_dt(started_at)) is not None:
                latest_dt = group["latest_dt"]
                if latest_dt is None or parsed > latest_dt:
                    group["latest_dt"] = parsed
                    group["latest_at"] = started_at
        items = [
            {
                "version": group["version"],
                "short_version": group["short_version"],
                "run_count": group["run_count"],
                "task_count": len(group["tasks"]),
                "models": sorted(group["models"]),
                "latest_at": group["latest_at"],
            }
            for group in sorted(
                groups.values(),
                key=lambda item: (
                    item["latest_dt"] or datetime.min.replace(tzinfo=UTC),
                    item["version"],
                ),
                reverse=True,
            )
        ]
        return {"items": items}

    @app.get("/api/versions/compare")
    def compare_versions(
        baseline_version: str,
        current_version: str,
        model: str | None = None,
    ) -> JsonObject:
        model_filter = model.strip() if isinstance(model, str) and model.strip() else None
        store = book.store()
        by_task: dict[tuple[str, str, int], JsonObject] = {}
        all_baseline: list[JsonObject] = []
        all_current: list[JsonObject] = []

        for run_id, meta in _local_runs(book):
            version = meta.get("product_version")
            if not isinstance(version, str) or version not in (baseline_version, current_version):
                continue
            run = meta["run"]
            task_key = _task_key(run.get("task"))
            if task_key is None:
                continue
            if model_filter is not None and run.get("model") != model_filter:
                continue

            current_packet = None
            try:
                current_packet = store.current(run_id)
            except (OSError, ValueError):
                current_packet = None
            if current_packet is not None:
                verdict = current_packet["report"]["verdict"]
                review_status = current_packet["review_status"]
                checks = current_packet["report"].get("checks") or []
            else:
                verdict = run.get("verdict")
                review_status = None
                checks = []

            entry: JsonObject = {
                "run_id": run_id,
                "verdict": verdict,
                "review_status": review_status,
                "checks": checks,
                "metrics": _run_metrics(meta),
            }
            group = by_task.get(task_key)
            if group is None:
                library_id, task_id, revision = task_key
                try:
                    title = book.task(TaskRef(library_id, task_id, revision))["scenario"]["title"]
                except HTTPException:
                    run_title = run.get("title")
                    title = run_title if isinstance(run_title, str) and run_title else task_id
                group = {
                    "task": {
                        "library_id": library_id,
                        "task_id": task_id,
                        "revision": revision,
                    },
                    "title": title,
                    "baseline": [],
                    "current": [],
                }
                by_task[task_key] = group
            if version == baseline_version:
                group["baseline"].append(entry)
                all_baseline.append(entry)
            if version == current_version:
                group["current"].append(entry)
                all_current.append(entry)

        task_rows: list[JsonObject] = []
        for task_key in sorted(by_task):
            group = by_task[task_key]
            baseline_side = _aggregate_version_side(group["baseline"])
            current_side = _aggregate_version_side(group["current"])
            task_rows.append(
                {
                    "task": group["task"],
                    "title": group["title"],
                    "baseline": baseline_side,
                    "current": current_side,
                    "metric_diffs": compare_metrics(
                        baseline_side["metrics"], current_side["metrics"]
                    ),
                    "check_summary": _build_check_summary(group["baseline"], group["current"]),
                }
            )

        summary_baseline = _aggregate_version_side(all_baseline)
        summary_current = _aggregate_version_side(all_current)
        return {
            "baseline_version": baseline_version,
            "current_version": current_version,
            "model": model_filter,
            "summary": {
                "task_count": len(task_rows),
                "baseline": summary_baseline,
                "current": summary_current,
                "metric_diffs": compare_metrics(
                    summary_baseline["metrics"], summary_current["metrics"]
                ),
            },
            "tasks": task_rows,
        }

    @app.get("/api/issues")
    def list_issues() -> JsonObject:
        return {"items": book.issues().list()}

    @app.post("/api/issues", status_code=201)
    def create_issue(body: IssueCreate, request: Request) -> JsonObject:
        _permit(request)
        if body.found_run_id is not None:
            book.meta(body.found_run_id)
        return book.issues().create(body)

    @app.patch("/api/issues/{issue_id}")
    def update_issue(issue_id: str, body: IssueUpdate, request: Request) -> JsonObject:
        _permit(request)
        if body.verify_run_id is not None:
            book.meta(body.verify_run_id)
        try:
            return book.issues().update(issue_id, body)
        except KeyError as exc:
            raise HTTPException(404, "问题单不存在。") from exc

    @app.post("/api/preflight")
    def preflight(selection: Selection, request: Request) -> JsonObject:
        _permit(request)
        task = book.task(selection.ref())
        if book.product_version is None:
            return {"valid": False, "reason": READ_ONLY_REASON}
        version = _product_version()
        if version != book.product_version:
            return {"valid": False, "reason": "被测代码已变化，请重启工作台后再执行。"}
        return {
            **_preflight(task, book.config, book.approval_key(selection, task, version)),
            "product_version": version,
        }

    @app.post("/api/runs", status_code=202)
    def start(selection: Launch, request: Request) -> JsonObject:
        _permit(request)
        ref = selection.ref()
        task = book.task(ref)
        token = selection.approval_token
        if token is None or not re.fullmatch(r"[0-9a-f]{64}", token):
            raise HTTPException(409, "请先通过预检并确认运行设置。")
        if book.product_version is None:
            raise HTTPException(409, READ_ONLY_REASON)
        version = _product_version()
        if version != book.product_version:
            raise HTTPException(409, "被测代码已变化，请重启工作台后再执行。")
        approval_key = book.approval_key(selection, task, version)
        preview = _preflight(task, book.config, approval_key)
        if not preview["valid"]:
            raise HTTPException(409, preview["reason"])
        if not hmac.compare_digest(preview.get("approval_token", ""), token):
            raise HTTPException(409, "模型设置或被测代码已变化，请重新预检。")
        if selection.baseline_id is not None and book.meta(selection.baseline_id)["run"][
            "task"
        ] != asdict(ref):
            raise HTTPException(409, "基线必须属于同一任务修订。")
        with book.lock:
            if book.active is not None:
                raise HTTPException(409, "已有评测正在运行。")
            run_id = uuid4().hex
            path = book._meta_path(run_id)
            path.parent.mkdir(parents=True, exist_ok=False)
            _write(
                path,
                {
                    "run": dict(
                        run_id=run_id,
                        kind="task",
                        title=task["scenario"]["title"],
                        task=asdict(ref),
                        execution_status="running",
                        model=preview.get("model"),
                    ),
                    "baseline_id": selection.baseline_id,
                    "product_version": version,
                    "evaluator_version": EVALUATOR_VERSION,
                    "milestones": [
                        {
                            "type": "preflight",
                            "summary": "连接与任务配置校验通过；开始准备隔离副本。",
                        }
                    ],
                },
            )
            book.active = run_id
            live = book._register_live(run_id)
            live.record_milestone(
                {
                    "type": "preflight",
                    "summary": "连接与任务配置校验通过；开始准备隔离副本。",
                }
            )
            book.executor.submit(book.execute, run_id, task, (approval_key, token), live)
        return {"run_id": run_id}

    def editable(run_id: str) -> tuple[Store, JsonObject]:
        run = book.meta(run_id)["run"]
        if not run.get("task") or run["execution_status"] == "running":
            raise HTTPException(409, "独立回归或运行中记录不能修改判定。")
        return book.store(), book.task(TaskRef(**run["task"]))

    @app.post("/api/runs/{run_id}/review")
    def review(run_id: str, body: Review, request: Request) -> JsonObject:
        _permit(request)
        with book.lock:
            store, task = editable(run_id)
            try:
                current = book.detail(run_id)
                if current.get("evidence_sha256") != body.evidence_sha256 or not body.checks:
                    raise ValueError("证据版本已变化，或没有提交检查项。")
                if any(
                    key not in current["review_inputs"] or not grader.valid_annotation(item)
                    for key, item in body.checks.items()
                ):
                    raise ValueError("检查项不适用，或标注没有有效结论。")
                store.review(run_id, task, body.evidence_sha256, body.checks)
            except (ValueError, KeyError) as exc:
                raise HTTPException(409, str(exc)) from exc
            except OSError as exc:
                raise HTTPException(409, "无法发布复核报告；未更改现有档案。") from exc
        return book.detail(run_id)

    @app.post("/api/runs/{run_id}/regrade")
    def regrade(run_id: str, body: Regrade, request: Request) -> JsonObject:
        _permit(request)
        with book.lock:
            store, task = editable(run_id)
            try:
                if store.current(run_id) is None:
                    raise ValueError("没有可重判的证据。")
                store.regrade(run_id, task, body.evidence_version)
            except (ValueError, KeyError) as exc:
                raise HTTPException(409, str(exc)) from exc
            except OSError as exc:
                raise HTTPException(409, "无法发布重判报告；未更改现有档案。") from exc
        return book.detail(run_id)

    if web is not None and (web / "workbench.html").is_file():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="workbench-assets")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(web / "workbench.html")

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--history", type=Path, default=HISTORY if HISTORY.is_file() else None)
    model_source = parser.add_mutually_exclusive_group()
    model_source.add_argument("--config", type=Path, help="override the product model config path")
    model_source.add_argument("--read-only", action="store_true", help="disable online trials")
    parser.add_argument("--web", type=Path, default=REPO / "frontend/dist-workbench")
    parser.add_argument("--library", action="append", default=[], metavar="ID=DIRECTORY")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--repair", metavar="RUN_ID", help="offline evidence repair")
    parser.add_argument("--evidence", type=Path, help="corrected evidence for --repair")
    args = parser.parse_args()
    libraries = {}
    for entry in args.library:
        library_id, sep, root = entry.partition("=")
        if not sep or not root or library_id in libraries:
            parser.error("--library expects unique ID=DIRECTORY entries")
        libraries[library_id] = Path(root)
    if bool(args.repair) != bool(args.evidence):
        parser.error("--repair and --evidence must be used together")
    if args.repair:
        book = Workbench(
            args.state, args.history, libraries or {"writing": BENCHMARK / "tasks"}, None
        )
        try:
            packet = book.repair(args.repair, _json(args.evidence))
        except (HTTPException, OSError, ValueError) as exc:
            parser.error(str(exc))
        print(
            json.dumps(
                {k: packet[k] for k in ("evidence_version", "report_version", "evidence_sha256")}
            )
        )
        return
    config = None if args.read_only else (args.config or DEFAULT_CONFIG_PATH).expanduser().resolve()
    app = create_app(
        args.state, history=args.history, config=config, web=args.web, libraries=libraries
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
