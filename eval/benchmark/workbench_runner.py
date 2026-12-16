"""Run supported single-turn tasks through the isolated product workspace chat API."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import stat
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from eval.benchmark.evaluate import SUPPORTED_CODE_RULES, JsonObject
from eval.benchmark.workbench_metrics import (
    compute_run_metrics,
    extract_context_requests,
    sanitize_usage,
)

if TYPE_CHECKING:
    from eval.benchmark.workbench_live import LiveRunState
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import URL, InvalidURL, Response

from hastings.application.ports.credentials import CredentialStore
from hastings.infrastructure.credentials import build_credential_store
from hastings.library.modules import ModuleLibrary
from hastings.library.storage import LibraryStorage
from hastings.server.__main__ import load_provider_book
from hastings.server.file_app import (
    configured_limits_factory,
    configured_provider_factory,
    create_workspace_app,
)
from hastings.server.model_connections import ModelConnectionService
from hastings.server.provider_config import DEFAULT_CONFIG_PATH
from hastings.workspace.chat.state import RecentWorkspaces
from hastings.workspace.files.style_io import STYLE_PATH
from hastings.workspace.files.workspace import (
    BODY_DIR,
    STRUCTURE_PATH,
    has_chapter_content,
    is_managed_path,
)
from hastings.workspace.modules.assembly import ASSEMBLY_PATH, AssemblyStore

_WORKSPACES = "/api/file-workspaces"
_BOOK = "work"
_ASSETS = Path(__file__).resolve().parent
_BAD_PATH = re.compile(r'[\\:<>"|?*\x00-\x1f]')
_PROVIDER_ERRORS = ("MODEL_CALL_FAILED", "MODEL_NOT_CONFIGURED")
_TERMINAL = ("completed", "failed", "interrupted", "stopped", "partial", "needs_input")
_TRACE_LABELS = {
    "loop": "模型回合",
    "model": "模型请求",
    "tool_call": "工具调用",
    "gate": "规则检查",
    "retrieval": "装配写作上下文",
    "write": "文件变更",
    "reply": "助手回复",
}
_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
_MAX_WORKSPACE_TEXTS = 20
_MAX_TEXT_BYTES = 512 * 1024
_TRACE_STATUSES = _TERMINAL + (
    "running",
    "recovered",
    "completed_with_errors",
    "passed",
    "blocked",
    "truncated",
)


class _Unavailable(RuntimeError):
    """Only static, archive-safe runner messages may be put in this exception."""


class _ReadOnlyCredentials:
    """Allow configured keyring references without product plaintext-key migration."""

    def __init__(self, store: CredentialStore) -> None:
        self.store = store

    def load(self, ref: str) -> str | None:
        return self.store.load(ref)

    def save(self, ref: str, secret: str) -> None:
        raise PermissionError("Benchmark credentials are read-only.")

    def delete(self, ref: str) -> None:
        raise PermissionError("Benchmark credentials are read-only.")


def _is_allowed_workspace_path(path: str) -> bool:
    return is_managed_path(path) or path == STYLE_PATH


def _opening_step(task: JsonObject) -> tuple[str, str, str]:
    """Resolve supported execution capabilities before touching a fixture or model."""
    try:
        scenario = task["scenario"]
        if task["schema_version"] != 1 or scenario["environment"] != {
            "entrypoint": "workspace_chat",
            "model": "online",
        }:
            raise _Unavailable("Runner 只支持 Schema v1 的写作台在线对话。")
        cases = scenario["cases"]
        if len(cases) != 1:
            raise _Unavailable("Runner 目前只支持一个独立副本。")
        case_id, case = next(iter(cases.items()))
        if "selection" in case["fixture"]["focus"]:
            raise _Unavailable("Runner 目前支持作品主页和文件焦点，暂不支持引用选段。")
        if len(case["steps"]) != 1:
            raise _Unavailable("Runner 目前只支持一轮对话。")
        step = case["steps"][0]
        checkpoint = {"case": case_id, "step": step["id"]}
        code_checks = task["code_graders"].values()
        workspace_available = False
        for check in code_checks:
            rule = check["rule"]
            kind = rule["type"]
            if kind not in SUPPORTED_CODE_RULES:
                raise _Unavailable(f"评测器尚不支持自动判据 {kind}。")
            if kind == "workspace_diff":
                workspace_available |= any(
                    change in ("created", "modified") for change in rule["required"].values()
                )
            elif kind == "chapter_saved":
                workspace_available = True
        checks = [*code_checks, *task["llm_graders"].values()]
        if not any(check["role"] == "required" for check in checks) or any(
            check["checkpoint"] != checkpoint for check in checks
        ):
            raise _Unavailable("判据必须对应唯一的运行步骤，且至少有一条必过项。")
        if any("turn_trace" in check["evidence"] for check in checks):
            raise _Unavailable("Runner 可归档 Trace，但评测器尚不能把它用作判据证据。")
        if not workspace_available and any(
            "workspace_after" in check["evidence"] for check in task["llm_graders"].values()
        ):
            raise _Unavailable("文件语义判定目前仅支持已声明写入的受管文件。")
        author_text = scenario["messages"][step["message"]]
        if not isinstance(author_text, str) or not author_text.strip():
            raise ValueError("empty message")
        return case_id, step["id"], author_text
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise _Unavailable("任务定义或消息引用无效。") from exc


def _fixture(task: JsonObject, case_id: str) -> tuple[dict[str, bytes], str | None]:
    definition = task["scenario"]["cases"][case_id]["fixture"]
    files = {}
    seen = set()
    try:
        for path, source in definition["files"].items():
            parts = path.split("/")
            if (
                not _is_allowed_workspace_path(path)
                or _BAD_PATH.search(path)
                or any(
                    part in ("", ".", "..")
                    or part.endswith((".", " "))
                    or PureWindowsPath(part).is_reserved()
                    for part in parts
                )
                or path.casefold() in seen
            ):
                raise _Unavailable("预置文件必须使用不同的作品受管路径。")
            seen.add(path.casefold())
            if "text" in source:
                files[path] = source["text"].encode("utf-8")
                continue
            relative = Path(source["asset"])
            asset = (_ASSETS / relative).resolve(strict=True)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or not asset.is_relative_to(_ASSETS)
            ):
                raise _Unavailable("预置素材必须位于评测素材目录内。")
            data = asset.read_bytes()
            data.decode("utf-8")
            if hashlib.sha256(data).hexdigest() != source["sha256"]:
                raise _Unavailable("预置素材摘要与任务定义不一致。")
            files[path] = data
        focus = definition["focus"]
        selected_path = focus.get("path")
        if focus["kind"] == "file" and selected_path not in files:
            raise _Unavailable("文件焦点必须指向本轮预置的文件。")
    except (OSError, ValueError, TypeError, KeyError):
        raise _Unavailable("无法读取任务定义中的预置文件或素材。") from None
    return files, selected_path


def unsupported_reason(task: JsonObject) -> str | None:
    try:
        case_id, _, _ = _opening_step(task)
        _fixture(task, case_id)
    except _Unavailable as exc:
        return str(exc)
    return None


def _invalid(reason: str) -> JsonObject:
    return {"valid": False, "reason": reason}


def _app(config: Path | None, root: Path, approval_key: bytes | None) -> tuple[FastAPI, str | None]:
    config_path = (config if config is not None else DEFAULT_CONFIG_PATH).expanduser()
    try:
        credentials = _ReadOnlyCredentials(build_credential_store())
        book, _, _ = load_provider_book(config_path, None, credentials)
    except Exception:
        raise _Unavailable("无法读取模型配置或凭据，请检查启动时使用的配置文件。") from None
    chosen = book.selection()
    profile = book.profile(chosen.connection_id) if chosen.connection_id else None
    if profile is not None and profile.auth_method == "subscription":
        # Refresh can rotate a shared refresh token on the provider, even without local writes.
        raise _Unavailable(
            "当前模型使用订阅登录。请选择可用的 API Key 连接，或用 --config 指定评测配置。"
        )
    if profile is not None and chosen.available:
        try:
            endpoint = URL(profile.base_url)
        except InvalidURL:
            endpoint = URL("")
        if not endpoint.is_absolute_url or endpoint.scheme not in ("http", "https"):
            raise _Unavailable("模型连接地址必须是有效的 HTTP(S) URL。")
    token = None
    if approval_key is not None and profile is not None and chosen.available:
        # Only the process-keyed MAC leaves this function, never raw route
        # settings or an unkeyed digest of the materialized credentials.
        payload = json.dumps(
            [
                profile.model_dump(mode="json", exclude={"api_key"}),
                profile.resolved_api_key(),
                chosen.model,
                chosen.thinking_level,
                book.project_input_limit,
            ],
            sort_keys=True,
        )
        token = hmac.digest(approval_key, payload.encode(), "sha256").hex()
    state = root / "state"
    library = root / "modules-library"
    library.mkdir()
    app = create_workspace_app(
        workspaces=RecentWorkspaces(state),
        provider_factory=configured_provider_factory(book),
        limits_factory=configured_limits_factory(book),
        model_service=ModelConnectionService(
            book=book, config_path=config_path, credentials=credentials
        ),
        library=ModuleLibrary(library, cache_file=state / "library-catalog.json"),
    )
    return app, token


def _json(response: Response) -> JsonObject:
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("Expected a product response object.")
    return body


def _raise_walk_error(error: OSError) -> None:
    raise error


def _snapshot(book: Path) -> tuple[dict[str, str], bytes | None]:
    # The navigation catalog is not a complete inventory (e.g. it omits STYLE.md).
    # Ignore Git internals and the assembly manifest/lock (captured separately).
    if not book.is_dir() or book.is_symlink() or book.is_junction():
        raise OSError("Invalid workspace root.")
    digests: dict[str, str] = {}
    structure = None
    for directory, dirs, files in book.walk(on_error=_raise_walk_error):
        if directory == book and ".git" in dirs:
            dirs.remove(".git")
        if any((directory / name).is_junction() for name in dirs):
            raise OSError("Unexpected workspace junction.")
        for name in files:
            path = directory / name
            relative = path.relative_to(book).as_posix()
            if relative in (ASSEMBLY_PATH, ".clueledger/.assembly.lock"):
                continue
            if _BAD_PATH.search(relative) or not stat.S_ISREG(path.lstat().st_mode):
                raise OSError("Cannot snapshot non-regular or unsupported workspace path.")
            data = path.read_bytes()
            digests[relative] = hashlib.sha256(data).hexdigest()
            if relative == STRUCTURE_PATH:
                structure = data
    return dict(sorted(digests.items())), structure


def _library_ids(library: Path) -> list[str]:
    if not stat.S_ISDIR(library.lstat().st_mode) or library.is_junction():
        raise OSError("Invalid workspace library.")
    base = library / "modules"
    try:
        mode = base.lstat().st_mode
    except FileNotFoundError:
        return []  # The product creates the store lazily.
    if not stat.S_ISDIR(mode) or base.is_junction():
        raise OSError("Invalid workspace library.")
    return list(LibraryStorage(library).module_ids())


def _binding_ids(book: Path) -> list[str]:
    manifest = book / ASSEMBLY_PATH
    for path in (manifest.parent, manifest):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return []  # No assembly is a valid empty state.
        expected = stat.S_ISREG if path == manifest else stat.S_ISDIR
        if not expected(mode) or path.is_junction():
            raise OSError("Invalid workspace assembly.")
    return [binding.id for binding in AssemblyStore(book).read().bindings]


def _preflight(
    client: TestClient, root: Path, files: dict[str, bytes], selected_path: str | None
) -> tuple[JsonObject, str, dict[str, str]]:
    try:
        selected = _json(client.get("/api/model-connections"))["selection"]
        connection_id, model = selected["connection_id"], selected["model"]
    except Exception:
        raise _Unavailable("无法读取线簿的模型选择。") from None
    if selected.get("available") is not True or not all(
        isinstance(value, str) and value.strip() for value in (connection_id, model)
    ):
        raise _Unavailable("没有可用模型，请在线簿模型设置中选择已配置 API Key 的连接与模型。")

    book = root / _BOOK
    try:
        workspace = _json(client.post(_WORKSPACES, json={"path": str(book), "create": True}))
        workspace_id = workspace["id"]
        base = f"{_WORKSPACES}/{workspace_id}"
        for path, data in files.items():
            destination = book / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(data)
        _json(client.get(base + "/files"))
        if selected_path is not None:
            _json(client.get(base + "/file", params={"path": selected_path}))
        history = _json(client.get(base + "/conversations"))
        before, _ = _snapshot(book)
        if (
            {path: digest for path, digest in before.items() if path != ".gitignore"}
            != {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
            or history["items"] != []
            or history["active_turn"] is not None
            or _library_ids(root / "modules-library")
            or _binding_ids(book)
        ):
            raise _Unavailable("作品文件、会话或模块初态与任务定义不一致。")
    except _Unavailable:
        raise
    except Exception:
        raise _Unavailable("无法建立或核对任务定义的隔离初态。") from None
    return {"valid": True, "connection_id": connection_id, "model": model}, workspace_id, before


def prepare(
    task: JsonObject, config: Path | None, *, approval_key: bytes | None = None
) -> JsonObject:
    """Check an expendable product fixture without starting a conversation or model probe."""
    try:
        case_id, _, _ = _opening_step(task)
        files, selected_path = _fixture(task, case_id)
        with TemporaryDirectory(prefix="clueledger-preflight-") as temporary:
            root = Path(temporary)
            app, token = _app(config, root, approval_key)
            with TestClient(app) as client:
                selection, _, _ = _preflight(client, root, files, selected_path)
                if token is not None:
                    selection["approval_token"] = token
                return selection
    except _Unavailable as exc:
        return _invalid(str(exc))
    except Exception:
        return _invalid("无法创建或清理评测预检使用的临时作品。")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _iso(value: object) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[\dT:Z+.-]{19,40}", value, re.ASCII):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return value if parsed.utcoffset() is not None else None
    except ValueError:
        return None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _event_id(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) else None


def _sanitize_usage(raw: object, *, allow_partial: bool = False) -> JsonObject | None:
    return sanitize_usage(raw, allow_partial=allow_partial)


def _trace(
    payload: JsonObject, turn_id: str
) -> tuple[list[JsonObject], JsonObject | None, int | None]:
    if payload["turn"]["turn_id"] != turn_id:
        raise ValueError("Unexpected product trace turn.")
    events = [row for row in payload["events"] if row.get("kind") in _TRACE_LABELS]
    # Product span IDs can contain provider-supplied tool call IDs. Keep linkage, not those IDs.
    ids = {row["span_id"]: f"span-{index}" for index, row in enumerate(events, 1)}
    sanitized = [
        {
            "span_id": ids[row["span_id"]],
            "parent_span_id": ids.get(row.get("parent_span_id")),
            "retry_of_span_id": ids.get(row.get("retry_of_span_id")),
            "kind": row["kind"],
            "name": (
                row["name"]
                if row["kind"] == "tool_call"
                and isinstance(row.get("name"), str)
                and _TOOL_NAME.fullmatch(row["name"])
                else _TRACE_LABELS[row["kind"]]
            ),
            "status": row["status"] if row.get("status") in _TRACE_STATUSES else "unknown",
            "point": row.get("point") is True,
            "start_offset_ms": _count(row.get("start_offset_ms")),
            "duration_ms": _count(row.get("duration_ms")),
            "started_at": _iso(row.get("started_at")),
            "finished_at": _iso(row.get("finished_at")),
            "start_event_id": _event_id(row.get("start_event_id")),
            "finish_event_id": _event_id(row.get("finish_event_id")),
            "error_code": (
                row["error_code"]
                if isinstance(row.get("error_code"), str)
                and _ERROR_CODE.fullmatch(row["error_code"])
                else None
            ),
            "summary": "",
            "usage": _sanitize_usage(row.get("usage")),
        }
        for row in events
    ]
    top_usage = _sanitize_usage(payload.get("usage"), allow_partial=True)
    turn_duration_ms = _count(payload["turn"].get("duration_ms"))
    return sanitized, top_usage, turn_duration_ms


def _await_terminal(
    client: TestClient,
    conversation: str,
    turn_id: str,
    deadline: float,
    *,
    on_event: Callable[[JsonObject], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[list[JsonObject], JsonObject] | None:
    rows: list[JsonObject] = []
    seen_seqs: set[int] = set()
    last_seq: int | None = None
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return None
        params = {"after": last_seq} if last_seq is not None else None
        payload = _json(client.get(conversation + "/messages", params=params))
        raw_events = payload.get("events") or []
        if isinstance(payload.get("last_seq"), int):
            last_seq = payload["last_seq"]
        for row in raw_events:
            if not isinstance(row, dict):
                continue
            seq = row.get("seq")
            if isinstance(seq, int):
                if seq in seen_seqs:
                    continue
                seen_seqs.add(seq)
                if last_seq is None or seq > last_seq:
                    last_seq = seq
            if row.get("turn_id") != turn_id:
                continue
            rows.append(row)
            if on_event is not None:
                with suppress(Exception):
                    on_event(row)
        terminal = next((row for row in reversed(rows) if row.get("type") == "run_finished"), None)
        if terminal is not None and terminal.get("status") in _TERMINAL:
            return rows, terminal
        if cancel_event is not None and cancel_event.is_set():
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        if cancel_event is not None:
            if cancel_event.wait(min(0.1, remaining)):
                return None
        else:
            time.sleep(min(0.1, remaining))


def _start_turn(
    client: TestClient, base: str, author_text: str, run: JsonObject, selected_path: str | None
) -> tuple[str, str, str | None]:
    response = client.post(
        base + "/conversations",
        json={
            "text": author_text,
            "request_key": "opening-request",
            "purpose": "chat",
            "context": {"selected_path": selected_path},
        },
    )
    accepted = _json(response)
    if response.status_code != 202:
        raise ValueError("Expected product turn acceptance.")
    conversation_id, turn_id, operation_id = (
        accepted["conversation_id"],
        accepted["turn_id"],
        accepted["operation_id"],
    )
    run.update(conversation_id=conversation_id, turn_id=turn_id, operation_id=operation_id)
    return (
        base + f"/conversations/{conversation_id}",
        operation_id,
        _iso(accepted.get("started_at")),
    )


def _collect(
    root: Path, evidence: JsonObject, rows: list[JsonObject], terminal: JsonObject
) -> list[str]:
    run = evidence["run"]
    run["status"] = terminal["status"]
    if started := next((row for row in rows if row.get("type") == "turn_started"), None):
        for key in ("connection_id", "model"):
            if isinstance(started.get(key), str) and started[key].strip():
                run[key] = started[key]
    if run["status"] == "failed":
        for error in _PROVIDER_ERRORS:
            if any(row.get("type") == "error" and row.get("code") == error for row in rows):
                evidence["execution_error"] = error
                break

    book = root / _BOOK
    missing = []
    try:
        after, structure = _snapshot(book)
        evidence["workspace_after"] = after
    except Exception:
        missing.append("workspace_after")
    else:
        if structure is not None:
            try:
                evidence["structure_text"] = structure.decode("utf-8")
            except UnicodeError:
                missing.append("structure_text")
        before = evidence.get("workspace_before")
        before_map = before if isinstance(before, dict) else {}
        workspace_texts: dict[str, str] = {}
        for path, digest in after.items():
            if len(workspace_texts) >= _MAX_WORKSPACE_TEXTS:
                break
            if not _is_allowed_workspace_path(path):
                continue
            previous = before_map.get(path)
            if isinstance(previous, str) and previous.lower() == digest.lower():
                continue
            try:
                data = (book / path).read_bytes()
                if len(data) > _MAX_TEXT_BYTES:
                    continue
                if hashlib.sha256(data).hexdigest() != digest.lower():
                    continue
                workspace_texts[path] = data.decode("utf-8")
            except (OSError, UnicodeError):
                continue
        if workspace_texts:
            evidence["workspace_texts"] = workspace_texts
            prose_prefix = f"{BODY_DIR}/"
            first_prose = next(
                (text for path, text in workspace_texts.items() if path.startswith(prose_prefix)),
                None,
            )
            if first_prose is not None:
                evidence["prose_text"] = first_prose

    modules = {}
    readers: tuple[tuple[str, Callable[[], list[str]]], ...] = (
        ("library_module_ids", lambda: _library_ids(root / "modules-library")),
        ("binding_ids", lambda: _binding_ids(book)),
    )
    for key, read in readers:
        try:
            modules[key] = read()
        except Exception:
            missing.append(key)
    if modules:
        evidence["modules_after"] = modules

    replies = [row.get("text") for row in rows if row.get("type") == "assistant_message"]
    public = [text for text in replies if isinstance(text, str)]
    if public and len(public) == len(replies):
        evidence["assistant_reply"] = "\n\n".join(public)
    else:
        missing.append("assistant_reply")
    return missing


def _capture_chapters(
    client: TestClient, base: str, task: JsonObject, evidence: JsonObject
) -> None:
    numbers = {
        check["rule"]["chapter"]
        for check in task["code_graders"].values()
        if check["rule"]["type"] == "chapter_saved"
    }
    if not numbers or "workspace_after" not in evidence:
        return
    catalog = _json(client.get(base + "/files"))["chapters"]
    results = {}
    for number in sorted(numbers):
        observations: list[bool | None] = []
        for entry in catalog:
            if entry["chapter_number"] != number or entry["chapter_type"] != "regular":
                continue
            path = entry["path"]
            try:
                file = _json(client.get(base + "/file", params={"path": path}))
                if file["digest"] != evidence["workspace_after"].get(path):
                    raise ValueError("Chapter changed after snapshot.")
                observations.append(has_chapter_content(file["text"]))
            except Exception:
                observations.append(None)
        results[str(number)] = (
            True if True in observations else None if None in observations else False
        )
    evidence["chapters_after"] = results


def execute(
    task: JsonObject,
    config: Path | None,
    run_dir: Path,
    *,
    timeout: float = 170,
    approval: tuple[bytes, str] | None = None,
    observer: LiveRunState | None = None,
    cancel_event: threading.Event | None = None,
) -> JsonObject:
    """Execute one turn and return the capture without writing an evidence archive.

    ``run_dir/isolation`` is exclusive and private to this trial. It retains the
    product's raw conversation logs, attachments, work, and module state, even on
    failure. Keep it out of exports/version control and delete the entire subtree
    after the client closes when raw reinspection is no longer required.
    """
    scenario = task.get("scenario")
    identity = (
        {"task_id": scenario.get("id"), "task_revision": scenario.get("revision")}
        if isinstance(scenario, dict)
        else {}
    )
    evidence: JsonObject = {**identity}
    milestones: list[JsonObject] = []
    result: JsonObject = {
        "evidence": evidence,
        "trace": [],
        "milestones": milestones,
        "started_at": None,
        "metrics": None,
        "cancelled": False,
    }

    def mark(kind: str, summary: str, at: str | None = None) -> None:
        entry = {"at": at or _now(), "type": kind, "summary": summary}
        milestones.append(entry)
        if observer is not None:
            observer.record_milestone(entry)

    if observer is not None:
        observer.set_phase("preflight", "正在校验任务初态、模型配置与隔离目录…")
    mark("preflight_started", "Checking task, model selection, and isolated work fixture.")
    approved = False
    try:
        case_id, step_id, author_text = _opening_step(task)
        files, selected_path = _fixture(task, case_id)
        if not math.isfinite(timeout) or timeout <= 0:
            raise _Unavailable("Timeout must be a finite positive number.")
        root = run_dir.expanduser().resolve() / "isolation"
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=False)
        except OSError:
            raise _Unavailable("Cannot reserve a fresh isolation directory for this run.") from None
        app, token = _app(config, root, approval[0] if approval else None)
        # The same app/book verified here builds the product's per-turn model
        # snapshot. Nothing reloads the configuration after this check.
        if approval is not None and (token is None or not hmac.compare_digest(token, approval[1])):
            raise _Unavailable("Model configuration changed after approval; run preflight again.")
        with TestClient(app) as client:
            selection, workspace_id, before = _preflight(client, root, files, selected_path)
            approved = True
            evidence.update(preflight={"valid": True}, workspace_before=before)
            run = evidence["run"] = {
                "workspace_id": workspace_id,
                "model": selection["model"],
                "connection_id": selection["connection_id"],
                "case_id": case_id,
                "step_id": step_id,
            }
            mark(
                "preflight_passed",
                "Verified task fixture, empty conversation, and empty module library.",
            )
            if cancel_event is not None and cancel_event.is_set():
                result["cancelled"] = True
                run["status"] = "stopped"
                mark("cancelled", "Run cancelled before starting the product turn.")
                return result
            try:
                conversation, operation_id, started_at = _start_turn(
                    client,
                    f"{_WORKSPACES}/{workspace_id}",
                    author_text,
                    run,
                    selected_path,
                )
            except Exception:
                evidence["execution_error"] = "TURN_NOT_ACCEPTED"
                mark("turn_not_accepted", "Product did not confirm acceptance of the opening turn.")
                return result

            evidence["author_message"] = author_text
            result["started_at"] = started_at
            mark("turn_started", "Product accepted the single author message.", started_at)
            if observer is not None:
                observer.set_phase("running", "产品回合已受理，等待模型与工具响应…")
            turn_id = run["turn_id"]
            on_event = observer.record_product_event if observer is not None else None
            try:
                capture = _await_terminal(
                    client,
                    conversation,
                    turn_id,
                    time.monotonic() + timeout,
                    on_event=on_event,
                    cancel_event=cancel_event,
                )
            except Exception:
                capture = None
                mark("terminal_unavailable", "Cannot read terminal conversation evidence.")
            else:
                if capture is None:
                    if cancel_event is not None and cancel_event.is_set():
                        result["cancelled"] = True
                        mark("cancel_requested", "Cancellation requested; stopping product turn.")
                    else:
                        mark("timed_out", "Timed out waiting for the product turn terminal event.")

            if capture is None:
                run["status"] = "stopped" if result["cancelled"] else "unknown"
                # Revoke writes and cancel the provider using the product control route.
                with suppress(Exception):
                    _json(
                        client.post(
                            f"/api/operations/{operation_id}/pause",
                            json={
                                "request_key": (
                                    "benchmark-cancel-run"
                                    if result["cancelled"]
                                    else "benchmark-stop-incomplete"
                                ),
                            },
                        )
                    )
                    if not result["cancelled"]:
                        mark(
                            "pause_requested",
                            "Requested product pause after losing terminal evidence.",
                        )
                    drained = _await_terminal(
                        client,
                        conversation,
                        turn_id,
                        time.monotonic() + 2,
                        on_event=on_event,
                    )
                    if drained is not None:
                        rows, terminal = drained
                        if not result["cancelled"] and terminal["status"] not in (
                            "stopped",
                            "interrupted",
                        ):
                            capture = rows, terminal
                        else:
                            run["status"] = terminal["status"]
                            mark(
                                "turn_finished",
                                f"Product terminal status: {terminal['status']}.",
                                _iso(terminal.get("at")),
                            )

            if observer is not None:
                observer.set_phase("collecting", "正在采集作品快照、证据与 Trace…")
            context_requests: list[JsonObject] = []
            context_trimmed_count = 0
            if capture is not None:
                rows, terminal = capture
                context_requests, context_trimmed_count = extract_context_requests(rows)
                started = next((row for row in rows if row.get("type") == "turn_started"), {})
                result["started_at"] = _iso(started.get("at")) or started_at
                mark(
                    "turn_finished",
                    f"Product terminal status: {terminal['status']}.",
                    _iso(terminal.get("at")),
                )
                missing = _collect(root, evidence, rows, terminal)
                try:
                    _capture_chapters(client, f"{_WORKSPACES}/{workspace_id}", task, evidence)
                except Exception:
                    missing.append("chapters_after")
                mark(
                    "evidence_partial" if missing else "evidence_collected",
                    "Unavailable evidence: " + ", ".join(missing) + "."
                    if missing
                    else "Captured saved work, module state, and public reply.",
                )
            elif result["cancelled"]:
                with suppress(Exception):
                    all_rows = [
                        row
                        for row in _json(client.get(conversation + "/messages")).get("events", [])
                        if isinstance(row, dict) and row.get("turn_id") == turn_id
                    ]
                    context_requests, context_trimmed_count = extract_context_requests(all_rows)
                    _collect(root, evidence, all_rows, {"status": run["status"]})
            top_usage: JsonObject | None = None
            turn_duration_ms: int | None = None
            try:
                events, top_usage, turn_duration_ms = _trace(
                    _json(client.get(f"{conversation}/turns/{turn_id}/trace")), turn_id
                )
                result["trace"] = events
            except Exception:
                mark("trace_unavailable", "Product Turn Trace could not be captured.")
            result["metrics"] = compute_run_metrics(
                result["trace"],
                turn_duration_ms=turn_duration_ms,
                top_usage=top_usage,
                milestones=milestones,
                context_requests=context_requests,
                context_trimmed_count=context_trimmed_count,
            )
    except _Unavailable as exc:
        evidence["preflight"] = _invalid(str(exc))
        mark("preflight_failed", str(exc))
    except Exception:
        if not approved:
            reason = "Cannot initialize isolated product execution."
            evidence["preflight"] = _invalid(reason)
            mark("preflight_failed", reason)
        else:
            mark("capture_interrupted", "Product execution or capture ended unexpectedly.")
    return result
