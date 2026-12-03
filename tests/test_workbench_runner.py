import asyncio
import hashlib
import json
import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from eval.benchmark import workbench_api, workbench_runner
from eval.benchmark.evaluate import TASK_PATH, evaluate, read_json, validate_evidence
from fastapi.testclient import TestClient

from hastings.infrastructure.credentials import InMemoryCredentialStore
from hastings.server.provider_runtime import ModelSnapshot
from tau_agent.messages import AssistantMessage, TextContent, ThinkingContent, ToolCall, UserMessage
from tau_agent.provider_events import AssistantDoneEvent, AssistantErrorEvent, AssistantStartEvent

_MANUSCRIPT = "## 铁律\n第三人称限制视角。\n\n## 路线\n1. 暴雪封山。\n2. 老板失踪。\n"
_REPLY = "第一版全书结构已保存，真相和结局待定。"
_INTENT = {"X-Workbench-Intent": "local"}
_SELECTION = {"library_id": "writing", "task_id": "T01", "revision": 1}


@pytest.fixture
def model_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    credentials = InMemoryCredentialStore()
    credentials.save("hastings:provider:fixture", "unrelated-current-key")
    monkeypatch.setattr(
        workbench_runner, "build_credential_store", lambda: credentials, raising=False
    )
    config = tmp_path / "models.yaml"
    config.write_text(
        "providers:\n"
        "  - name: fixture\n"
        "    base_url: https://example.invalid/private-endpoint\n"
        "    api_key: config-test-secret\n"
        "    default_model: fixture-model\n",
        encoding="utf-8",
    )
    return config


def test_prepare_checks_real_product_fixture_without_sending_or_migrating_credentials(
    model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = model_config.read_bytes()

    def unexpected_provider_call(*args, **kwargs):
        pytest.fail("preflight must not construct a provider")

    monkeypatch.setattr(
        workbench_runner,
        "configured_provider_factory",
        lambda book: unexpected_provider_call,
        raising=False,
    )
    result = workbench_runner.prepare(read_json(TASK_PATH), model_config)
    assert result == {"valid": True, "connection_id": "fixture", "model": "fixture-model"}
    assert model_config.read_bytes() == before
    assert workbench_runner.build_credential_store().load("hastings:provider:fixture") == (
        "unrelated-current-key"
    )


def test_unsupported_content_fails_preflight_without_touching_run_directory(tmp_path: Path):
    task = deepcopy(read_json(TASK_PATH))
    task["scenario"]["cases"]["main"]["fixture"]["files"] = {"../STYLE.md": {"text": "draft"}}
    run_dir = tmp_path / "trial"
    result = workbench_runner.execute(task, tmp_path / "missing.yaml", run_dir)

    validate_evidence(task, result["evidence"])
    assert result["evidence"]["preflight"]["valid"] is False
    assert "受管路径" in result["evidence"]["preflight"]["reason"]
    assert result["started_at"] is None
    assert result["trace"] == []
    assert not run_dir.exists()
    assert workbench_runner.prepare(task, None)["valid"] is False


@pytest.mark.parametrize("read_only", [False, True])
def test_cli_uses_the_products_config_by_default_without_sending(
    tmp_path, model_config, monkeypatch, read_only
):
    import uvicorn

    def no_provider(book):
        return lambda: pytest.fail("preflight must not send")

    def check_app(app, **kwargs):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            selection = {**_SELECTION, "task_id": "T02"}
            result = client.post("/api/preflight", json=selection, headers=_INTENT).json()
            assert result["valid"] is not read_only, result
            if not read_only:
                assert result["connection_id"] == "fixture"
                assert result["model"] == "fixture-model"

    monkeypatch.setattr(workbench_runner, "configured_provider_factory", no_provider)
    monkeypatch.setattr(uvicorn, "run", check_app)
    monkeypatch.chdir(model_config.parent)
    model_config.rename(model_config.with_name("config.yaml"))
    args = ["workbench", "--state", str(tmp_path / "test-state")]
    monkeypatch.setattr(sys, "argv", args + (["--read-only"] if read_only else []))
    workbench_api.main()


@pytest.mark.parametrize(
    ("after", "verdict"),
    [(None, "unknown"), ({}, "pass"), ({"STRUCTURE.md": "0" * 64}, "fail")],
)
def test_t02_workspace_unchanged_rule_checks_both_snapshots(after, verdict):
    task = read_json(TASK_PATH.with_name("t02.json"))
    evidence = {"preflight": {"valid": True}, "workspace_before": {}}
    if after is not None:
        evidence["workspace_after"] = after
    report = evaluate(task, evidence, {}, None)
    outcome = next(c for c in report["checks"] if c["check_id"] == "workspace_unchanged")
    assert outcome["verdict"] == verdict
    if verdict == "fail":
        assert "STRUCTURE.md" in outcome["reason"]


def install_provider(monkeypatch: pytest.MonkeyPatch, provider: Any) -> None:
    def factory(book):
        selection = book.selection()
        return lambda: ModelSnapshot(selection.connection_id, "Fixture", selection.model, provider)

    monkeypatch.setattr(workbench_runner, "configured_provider_factory", factory)


@pytest.mark.parametrize("task_id", ["T02", "T03"])
def test_single_turn_task_uses_its_own_ids_and_publishes_a_reviewable_report(
    tmp_path, model_config, monkeypatch, task_id
):
    task = read_json(TASK_PATH.with_name("t02.json"))
    libraries = None
    case, step, message = "main", "draft_cast", "request"
    if task_id == "T03":
        case, step, message = "independent", "deliver", "prompt"
        scenario = task["scenario"]
        scenario["id"] = task_id
        scenario["cases"][case] = scenario["cases"].pop("main")
        scenario["cases"][case]["fixture"] = {
            "files": {
                "STRUCTURE.md": {"text": _MANUSCRIPT},
                "正文/0001 雪夜.md": {"text": "暴雪把来路封住了。"},
            },
            "focus": {"kind": "file", "path": "STRUCTURE.md"},
        }
        scenario["cases"][case]["steps"] = [{"id": step, "message": message}]
        scenario["messages"][message] = scenario["messages"].pop("request")
        for group in ("code_graders", "llm_graders"):
            for check in task[group].values():
                check["checkpoint"] = {"case": case, "step": step}
        task["code_graders"]["first_chapter_saved"] = {
            "checkpoint": {"case": case, "step": step},
            "role": "diagnostic",
            "evidence": ["workspace_after"],
            "rule": {"type": "chapter_saved", "chapter": 1},
        }
        library = tmp_path / "library"
        library.mkdir()
        (library / "task.json").write_text(json.dumps(task), encoding="utf-8")
        libraries = {"writing": library}
    prompt = task["scenario"]["messages"][message]
    reply = "受控测试：这是只返回给作者的草稿。"
    calls = []

    class ReplyProvider:
        async def stream_response(self, *, messages, **kwargs):
            calls.extend(m.content for m in messages if isinstance(m, UserMessage))
            yield AssistantStartEvent(partial=AssistantMessage())
            yield AssistantDoneEvent(
                reason="stop",
                message=AssistantMessage(content=[TextContent(text=reply)], stop_reason="stop"),
            )

    install_provider(monkeypatch, ReplyProvider())
    selection = {**_SELECTION, "task_id": task_id}
    app = workbench_api.create_app(tmp_path / "state", config=model_config, libraries=libraries)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get(f"/api/tasks/writing/{task_id}/1").json()["runnable"] is True
        preview = client.post("/api/preflight", json=selection, headers=_INTENT).json()
        assert preview["valid"], preview
        assert not calls
        run = client.post(
            "/api/runs",
            json={**selection, "approval_token": preview["approval_token"]},
            headers=_INTENT,
        )
        assert run.status_code == 202, run.text
        url = f"/api/runs/{run.json()['run_id']}"
        deadline = time.monotonic() + 20
        while (detail := client.get(url).json())["run"]["execution_status"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert detail["run"]["execution_status"] == "completed", detail
        assert detail["report"]["verdict"] == "inconclusive"
        assert [c["verdict"] for c in detail["report"]["checks"]] == ["pass"] * (
            2 + (task_id == "T03")
        ) + ["unknown"] * 4
        assert {(c["case_id"], c["step_id"]) for c in detail["report"]["checks"]} == {(case, step)}
        evidence = client.get(f"{url}/evidence").json()
        assert evidence["assistant_reply"] == reply
        assert evidence["author_message"] == prompt
        assert evidence["workspace_before"] == evidence["workspace_after"]
        if task_id == "T03":
            assert (
                evidence["workspace_before"]["STRUCTURE.md"]
                == hashlib.sha256(_MANUSCRIPT.encode()).hexdigest()
            )
        assert calls == [prompt]
        review = {
            "evidence_sha256": detail["evidence_sha256"],
            "checks": {
                key: {"verdict": "pass", "reason": "integration fixture"}
                for key in task["llm_graders"]
            },
        }
        assert client.post(f"{url}/review", json=review, headers=_INTENT).status_code == 200
        assert client.get(url).json()["report"]["verdict"] == "pass"


class WritingProvider:
    """Double only the inference boundary; product owns tools and persistence."""

    def __init__(self, author_text: str) -> None:
        self.author_text = author_text
        self.writes = 0

    async def stream_response(self, *, tools=(), **kwargs):
        yield AssistantStartEvent(partial=AssistantMessage())
        names = {tool.name for tool in tools}
        if self.writes == 0:
            assert names == {"read", "write", "edit", "version"}
            assert self.author_text in str(kwargs["messages"])
            self.writes += 1
            # Keep this turn observably asynchronous so the runner must await the terminal event.
            await asyncio.sleep(0.1)
            chunk = ToolCall(
                id="raw-provider-write-id-private",
                name="write",
                arguments={"path": "STRUCTURE.md", "text": _MANUSCRIPT},
            )
        else:
            yield AssistantDoneEvent(
                reason="stop",
                message=AssistantMessage(
                    content=[
                        ThinkingContent(thinking="inner-thinking-private"),
                        TextContent(text=_REPLY),
                    ],
                    stop_reason="stop",
                ),
            )
            return
        yield AssistantDoneEvent(
            reason="toolUse", message=AssistantMessage(content=[chunk], stop_reason="toolUse")
        )


@pytest.mark.parametrize(
    ("original", "changed"),
    [
        ("fixture-model", "other-model"),
        ("private-endpoint", "other-endpoint"),
        ("openai-completions", "openai-responses"),
        ("config-test-secret", "changed-credential"),
    ],
)
def test_launch_requires_approval_for_current_model_route(
    tmp_path, model_config, monkeypatch, original, changed
):
    config = model_config.read_text(encoding="utf-8") + "    api: openai-completions\n"
    model_config.write_text(config, encoding="utf-8")
    monkeypatch.setattr(
        workbench_runner, "configured_provider_factory", lambda book: lambda: pytest.fail("sent")
    )
    with TestClient(
        workbench_api.create_app(tmp_path / "state", config=model_config),
        base_url="http://127.0.0.1",
    ) as client:
        preview = client.post("/api/preflight", json=_SELECTION, headers=_INTENT).json()
        assert preview["valid"]
        assert isinstance(preview.get("approval_token"), str) and preview["approval_token"]
        assert "config-test-secret" not in json.dumps(preview)
        assert "private-endpoint" not in json.dumps(preview)
        assert client.post("/api/runs", json=_SELECTION, headers=_INTENT).status_code == 409
        assert (
            client.post(
                "/api/runs", json={**_SELECTION, "approval_token": "fake"}, headers=_INTENT
            ).status_code
            == 409
        )
        model_config.write_text(config.replace(original, changed), encoding="utf-8")
        assert (
            client.post(
                "/api/runs",
                json={**_SELECTION, "approval_token": preview["approval_token"]},
                headers=_INTENT,
            ).status_code
            == 409
        )
    assert not (tmp_path / "state" / "runs").exists()


@pytest.mark.parametrize("change", ["model", "code"])
def test_worker_rejects_configuration_drift_before_model_send(
    tmp_path, model_config, monkeypatch, change
):
    execute = workbench_api.Workbench.execute

    def after_acceptance(self, *args, **kwargs):
        if change == "model":
            model_config.write_text(
                model_config.read_text(encoding="utf-8").replace("fixture-model", "other-model"),
                encoding="utf-8",
            )
        else:
            monkeypatch.setattr(workbench_api, "_product_version", lambda: "changed-code")
        execute(self, *args, **kwargs)

    monkeypatch.setattr(workbench_api.Workbench, "execute", after_acceptance)

    def send():
        pytest.fail("changed model configuration must not send")

    monkeypatch.setattr(workbench_runner, "configured_provider_factory", lambda book: send)
    app = workbench_api.create_app(tmp_path / "state", config=model_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        preview = client.post("/api/preflight", json=_SELECTION, headers=_INTENT).json()
        response = client.post(
            "/api/runs",
            json={**_SELECTION, "approval_token": preview.get("approval_token")},
            headers=_INTENT,
        )
        assert response.status_code == 202
    with TestClient(app, base_url="http://127.0.0.1") as client:
        detail = client.get(f"/api/runs/{response.json()['run_id']}").json()
        assert detail["run"]["execution_status"] == "not_started"
        assert not detail["run"].get("model")
        assert not detail["run"].get("turn_id")
        assert detail["report"]["verdict"] == "invalid"


def test_api_runs_product_and_preserves_report_versions(tmp_path, model_config, monkeypatch):
    task = read_json(TASK_PATH)
    install_provider(monkeypatch, WritingProvider(task["scenario"]["messages"]["request"]))
    state = tmp_path / "state"
    headers = {"X-Workbench-Intent": "local"}
    selection = {"library_id": "writing", "task_id": "T01", "revision": 1}
    with TestClient(
        workbench_api.create_app(state, config=model_config), base_url="http://127.0.0.1"
    ) as client:
        preview = client.post("/api/preflight", json=selection, headers=headers).json()
        assert preview["valid"]
        response = client.post(
            "/api/runs",
            json={**selection, "approval_token": preview.get("approval_token")},
            headers=headers,
        )
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        url = f"/api/runs/{run_id}"
        deadline = time.monotonic() + 20
        while True:
            detail = client.get(url).json()
            if detail["run"]["execution_status"] != "running":
                break
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert detail["report"]["verdict"] == "inconclusive", detail["milestones"]
        start = detail["run"]["started_at"]
        assert start
        assert detail["run"]["model"] == "fixture-model"
        summary = read_json(state / "runs" / run_id / "summary.json")
        assert summary["connection_id"] == "fixture"
        assert preview["approval_token"] not in json.dumps(summary)
        capture = client.get(f"{url}/evidence").json()
        assert capture["structure_text"] == _MANUSCRIPT
        assert capture["author_message"] == task["scenario"]["messages"]["request"]
        submitted = {
            "evidence_sha256": detail["evidence_sha256"],
            "checks": {
                key: {"verdict": "pass", "reason": "Controlled API integration fixture."}
                for key in task["llm_graders"]
            },
        }
        assert client.post(f"{url}/review", json=submitted, headers=headers).status_code == 200
        assert client.get(url).json()["report"]["verdict"] == "pass"
        old = client.get(url, params={"report_version": detail["report_version"]}).json()
        assert old["report"]["verdict"] == "inconclusive"
        assert old["evidence_version"] == detail["evidence_version"]
        assert old["report_version"] == detail["report_version"]
        assert (
            client.post(
                f"{url}/regrade",
                json={"evidence_version": detail["evidence_version"]},
                headers=headers,
            ).status_code
            == 200
        )
        assert client.get(url).json()["run"]["started_at"] == start
        assert len(client.get("/api/runs").json()["items"]) == 1
        assert summary["metrics"]["turns"] >= 1
        assert detail["metrics"] == summary["metrics"]
        assert detail["product_version"] == summary["product_version"]
        runs_item = client.get("/api/runs").json()["items"][0]
        assert runs_item["metrics"] == summary["metrics"]
        assert runs_item["product_version"] == summary["product_version"]
    assert not (state / "runs" / run_id / "isolation").exists()


def test_execute_waits_then_grades_real_saved_artifacts(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = read_json(TASK_PATH)
    author_text = task["scenario"]["messages"]["request"]
    runs = []
    for run_dir in (tmp_path / "trial-a", tmp_path / "trial-b"):
        install_provider(monkeypatch, WritingProvider(author_text))
        result = workbench_runner.execute(task, model_config, run_dir, timeout=8)
        evidence = result["evidence"]
        validate_evidence(task, evidence)
        report = evaluate(task, evidence, {}, None)
        assert report["verdict"] == "inconclusive", evidence
        assert [check["verdict"] for check in report["checks"]] == ["pass", "pass"] + [
            "unknown"
        ] * 3
        assert evidence["run"]["status"] == "completed"
        assert evidence["run"]["model"] == "fixture-model"
        assert (
            evidence["workspace_after"]["STRUCTURE.md"]
            == hashlib.sha256(_MANUSCRIPT.encode("utf-8")).hexdigest()
        )
        assert evidence["structure_text"] == _MANUSCRIPT
        assert evidence["assistant_reply"] == _REPLY
        assert evidence["author_message"] == author_text
        assert result["started_at"] and all(
            set(stage) == {"at", "type", "summary"} for stage in result["milestones"]
        )
        assert any(event["kind"] == "tool_call" for event in result["trace"])
        trace = json.dumps(result["trace"], ensure_ascii=False)
        for private in (
            "raw-provider-",
            "inner-thinking-private",
            "raw-arguments-private",
            "fixture-model",
            "config-test-secret",
            "private-endpoint",
            _REPLY,
            author_text,
        ):
            assert private not in trace
        assert (run_dir / "isolation" / workbench_runner._BOOK / "STRUCTURE.md").is_file()
        assert not (run_dir / "evidence.json").exists()
        runs.append(evidence["run"])
    assert all(
        runs[0][key] != runs[1][key] for key in ("workspace_id", "conversation_id", "turn_id")
    )


def test_unavailable_config_prevents_any_product_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_provider():
        pytest.fail("no provider may be constructed after failed preflight")

    monkeypatch.setattr(
        workbench_runner, "configured_provider_factory", lambda book: unexpected_provider
    )
    task = read_json(TASK_PATH)
    run_dir = tmp_path / "trial"
    result = workbench_runner.execute(task, tmp_path / "missing.yaml", run_dir)
    evidence = result["evidence"]
    validate_evidence(task, evidence)
    assert evaluate(task, evidence, {}, None)["verdict"] == "invalid"
    assert "没有可用模型" in evidence["preflight"]["reason"]
    assert result["started_at"] is None
    assert "run" not in evidence


def test_provider_failure_invalidates_without_archiving_raw_error(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenProvider:
        async def stream_response(self, **kwargs):
            yield AssistantErrorEvent(
                reason="error",
                error=AssistantMessage(
                    stop_reason="error", error_message="raw-provider-error-private"
                ),
            )

    install_provider(monkeypatch, BrokenProvider())
    task = read_json(TASK_PATH)
    result = workbench_runner.execute(task, model_config, tmp_path / "trial", timeout=8)
    evidence = result["evidence"]
    validate_evidence(task, evidence)
    assert evidence["run"]["status"] == "failed"
    assert evidence["execution_error"] == "MODEL_CALL_FAILED"
    assert evaluate(task, evidence, {}, None)["verdict"] == "invalid"
    assert "raw-provider-error-private" not in json.dumps(result)


def test_timeout_pauses_without_grading_a_partial_turn(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class WaitingProvider:
        cancelled = False

        async def stream_response(self, **kwargs):
            try:
                yield AssistantStartEvent(partial=AssistantMessage())
                await asyncio.sleep(90)
            finally:
                self.cancelled = True

    provider = WaitingProvider()
    install_provider(monkeypatch, provider)
    task = read_json(TASK_PATH)
    result = workbench_runner.execute(task, model_config, tmp_path / "trial", timeout=0.5)
    evidence = result["evidence"]
    validate_evidence(task, evidence)
    assert evaluate(task, evidence, {}, None)["verdict"] == "inconclusive"
    assert {"workspace_after", "modules_after", "assistant_reply"}.isdisjoint(evidence)
    events = [stage["type"] for stage in result["milestones"]]
    assert (
        events.index("turn_started") < events.index("timed_out") < events.index("pause_requested")
    )
    assert provider.cancelled


def test_unreadable_module_state_stays_unknown_without_losing_workspace_evidence(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = read_json(TASK_PATH)
    run_dir = tmp_path / "trial"

    class CorruptingProvider(WritingProvider):
        async def stream_response(self, **kwargs):
            async for event in super().stream_response(**kwargs):
                if isinstance(event, AssistantDoneEvent) and event.reason == "stop":
                    library = run_dir / "isolation" / "modules-library"
                    assert library.is_dir()
                    (library / "modules").write_text("not a module directory", encoding="utf-8")
                yield event

    install_provider(monkeypatch, CorruptingProvider(task["scenario"]["messages"]["request"]))
    result = workbench_runner.execute(task, model_config, run_dir, timeout=8)
    evidence = result["evidence"]
    validate_evidence(task, evidence)
    assert evidence["modules_after"] == {"binding_ids": []}
    report = evaluate(task, evidence, {}, None)
    assert [check["verdict"] for check in report["checks"][:2]] == ["pass", "unknown"]


def test_needs_input_is_terminal_and_runner_does_not_answer_for_the_author(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hastings.workspace import agent as workspace_agent
    from tau_agent.tools import AgentTool

    orig_build_tools = workspace_agent.build_tools

    def fake_build_tools(workspace, run, **kwargs):
        tools = list(orig_build_tools(workspace, run, **kwargs))

        async def trigger_needs_input(tool_call_id, arguments, signal=None, on_update=None):
            del tool_call_id, signal, on_update
            run.pending_question = {"id": "q1", "question": arguments.get("question", "")}
            return AgentToolResult(content=[TextContent(text="等待作者确认")])

        from tau_agent.tools import AgentToolResult

        tools.append(
            AgentTool(
                name="ask_author",
                label="待确认",
                description="test stub",
                parameters={"type": "object", "properties": {"question": {"type": "string"}}},
                execute_fn=trigger_needs_input,
            )
        )
        return tools

    monkeypatch.setattr(workspace_agent, "build_tools", fake_build_tools)

    class QuestioningProvider:
        asked = False

        async def stream_response(self, *, tools=(), **kwargs):
            yield AssistantStartEvent(partial=AssistantMessage())
            if not self.asked:
                assert "ask_author" in {tool.name for tool in tools}
                self.asked = True
                yield AssistantDoneEvent(
                    reason="toolUse",
                    message=AssistantMessage(
                        content=[
                            ToolCall(
                                id="private-question-call",
                                name="ask_author",
                                arguments={
                                    "question": "请选择最终结局",
                                    "options": ["开放", "封闭"],
                                },
                            )
                        ],
                        stop_reason="toolUse",
                    ),
                )
            else:
                yield AssistantDoneEvent(
                    reason="stop",
                    message=AssistantMessage(content=[TextContent(text="请先选择结局。")]),
                )

    install_provider(monkeypatch, QuestioningProvider())
    task = read_json(TASK_PATH)
    run_dir = tmp_path / "trial"
    result = workbench_runner.execute(task, model_config, run_dir, timeout=8)
    evidence = result["evidence"]
    validate_evidence(task, evidence)
    assert evidence["run"]["status"] == "needs_input"
    assert evaluate(task, evidence, {}, None)["verdict"] == "fail"
    assert not any(stage["type"] == "timed_out" for stage in result["milestones"])
    conversation = evidence["run"]["conversation_id"]
    (log,) = (run_dir / "isolation" / "state").rglob(f"{conversation}.jsonl")
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [row["turn_id"] for row in rows if row["type"] == "turn_started"] == [
        evidence["run"]["turn_id"]
    ]


def test_malformed_model_endpoint_is_a_preflight_failure(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_config.write_text(
        model_config.read_text(encoding="utf-8").replace(
            "https://example.invalid/private-endpoint", "bogus-endpoint"
        ),
        encoding="utf-8",
    )

    def unexpected_provider():
        pytest.fail("malformed endpoint must be rejected before product send")

    monkeypatch.setattr(
        workbench_runner, "configured_provider_factory", lambda book: unexpected_provider
    )
    task = read_json(TASK_PATH)
    assert workbench_runner.prepare(task, model_config)["valid"] is False
    result = workbench_runner.execute(task, model_config, tmp_path / "trial")
    assert result["started_at"] is None
    assert "HTTP(S)" in result["evidence"]["preflight"]["reason"]
    assert "bogus-endpoint" not in json.dumps(result)


def test_compute_run_metrics_and_compare_metrics() -> None:
    from eval.benchmark.workbench_metrics import compare_metrics, compute_run_metrics

    trace = [
        {
            "span_id": "span-1",
            "parent_span_id": None,
            "retry_of_span_id": None,
            "kind": "loop",
            "name": "模型回合",
            "status": "completed",
            "start_offset_ms": 0,
            "duration_ms": 900,
        },
        {
            "span_id": "span-2",
            "parent_span_id": "span-1",
            "retry_of_span_id": None,
            "kind": "model",
            "name": "模型请求",
            "status": "failed",
            "start_offset_ms": 10,
            "duration_ms": 120,
            "usage": {"input": 100, "output": 20, "cache_read": 30},
        },
        {
            "span_id": "span-3",
            "parent_span_id": "span-1",
            "retry_of_span_id": "span-2",
            "kind": "model",
            "name": "模型请求",
            "status": "completed",
            "start_offset_ms": 140,
            "duration_ms": 200,
            "usage": {"input": 110, "output": 40, "cache_read": 50},
        },
        {
            "span_id": "span-4",
            "parent_span_id": "span-1",
            "retry_of_span_id": None,
            "kind": "tool_call",
            "name": "write_structure",
            "status": "failed",
            "start_offset_ms": 350,
            "duration_ms": 30,
            "error_code": "STRUCTURE_MARKER_REQUIRED",
        },
        {
            "span_id": "span-5",
            "parent_span_id": None,
            "retry_of_span_id": "span-4",
            "kind": "tool_call",
            "name": "write_structure",
            "status": "completed",
            "start_offset_ms": 400,
            "duration_ms": 45,
            "error_code": None,
        },
        {
            "span_id": "span-6",
            "parent_span_id": None,
            "retry_of_span_id": None,
            "kind": "tool_call",
            "name": "read_structure",
            "status": "ok",
            "start_offset_ms": 460,
            "duration_ms": 15,
        },
        {
            "span_id": "span-7",
            "parent_span_id": None,
            "retry_of_span_id": None,
            "kind": "gate",
            "name": "规则检查",
            "status": "blocked",
            "start_offset_ms": 480,
            "duration_ms": None,
        },
    ]
    milestones = [
        {"type": "turn_started", "at": "2026-11-28T10:00:00+08:00", "summary": "start"},
        {"type": "turn_finished", "at": "2026-11-28T10:00:01.250000+08:00", "summary": "done"},
    ]
    metrics = compute_run_metrics(trace, milestones=milestones)
    assert metrics["duration_ms"] == 1250
    assert metrics["model_duration_ms"] == 320
    assert metrics["tool_duration_ms"] == 90
    assert metrics["input_tokens"] == 210
    assert metrics["output_tokens"] == 60
    assert metrics["total_tokens"] == 270
    assert metrics["cache_read_tokens"] == 80
    assert metrics["usage_partial"] is False
    assert metrics["turns"] == 1
    assert metrics["model_requests"] == 2
    assert metrics["model_retries"] == 1
    assert metrics["tool_calls_total"] == 3
    assert metrics["tool_calls_succeeded"] == 2
    assert metrics["tool_calls_failed"] == 1
    assert metrics["tool_success_rate"] == round(2 / 3, 4)
    # span-5 has both retry_of_span_id and follows failed write_structure -> counted once.
    assert metrics["tool_retries"] == 1
    assert metrics["gate_blocked_count"] == 2
    assert metrics["by_tool"] == [
        {
            "name": "write_structure",
            "total": 2,
            "succeeded": 1,
            "failed": 1,
            "retries": 1,
            "error_codes": ["STRUCTURE_MARKER_REQUIRED"],
        },
        {
            "name": "read_structure",
            "total": 1,
            "succeeded": 1,
            "failed": 0,
            "retries": 0,
            "error_codes": [],
        },
    ]

    # Fallback duration from trace, cross-loop implicit retry, partial usage.
    fallback = compute_run_metrics(
        [
            {"kind": "model", "status": "completed", "start_offset_ms": 0, "duration_ms": 100},
            {
                "kind": "tool_call",
                "name": "write_chapter",
                "status": "failed",
                "start_offset_ms": 120,
                "duration_ms": 30,
                "error_code": "TASK_SCOPE_DENIED",
            },
            {
                "kind": "tool_call",
                "name": "write_chapter",
                "status": "completed",
                "start_offset_ms": 200,
                "duration_ms": 50,
            },
        ],
        top_usage={"input": 50, "output": 10, "partial": True},
    )
    assert fallback["duration_ms"] == 250
    assert fallback["turns"] == 1
    assert fallback["tool_retries"] == 1
    assert fallback["gate_blocked_count"] == 1
    assert fallback["usage_partial"] is True
    assert fallback["total_tokens"] == 60

    diffs = {item["metric"]: item for item in compare_metrics(fallback, metrics)}
    assert diffs["duration_ms"] == {
        "metric": "duration_ms",
        "baseline": 250,
        "current": 1250,
        "delta": 1000,
    }
    assert diffs["tool_success_rate"]["delta"] == round(round(2 / 3, 4) - 0.5, 4)
    assert compare_metrics(None, None)[0]["delta"] is None


def test_context_occupancy_metrics_and_privacy() -> None:
    from eval.benchmark.workbench_metrics import (
        aggregate_metrics,
        compare_metrics,
        compute_run_metrics,
        extract_context_requests,
    )

    raw_rows = [
        {"type": "turn_started", "at": "2026-11-28T10:00:00+08:00"},
        {
            "type": "model_request_started",
            "model": "secret-model-name",
            "model_identity": {"id": "secret"},
            "request_trim": {"dropped": 2},
            "request_estimate": {
                "total_tokens": 1600,
                "system_tokens": 500,
                "tool_tokens": 400,
                "message_tokens": 650,
                "protocol_tokens": 50,
                "context_window_tokens": 8000,
                "input_limit_tokens": 6000,
                "raw_prompt": "must be stripped",
                "bad_negative": -1,
            },
        },
        {
            "type": "model_request_retried",
            "reason": "context_overflow",
            "request_estimate": {
                "total_tokens": 2400,
                "system_tokens": 500,
                "tool_tokens": 400,
                "message_tokens": 1450,
                "protocol_tokens": 50,
                "context_window_tokens": 8000,
                "input_limit_tokens": 6000,
                "message": "secret text",
            },
        },
    ]
    requests, trimmed_count = extract_context_requests(raw_rows)
    assert trimmed_count == 2
    assert len(requests) == 2
    serialized = json.dumps(requests, ensure_ascii=False)
    for forbidden in (
        "secret-model-name",
        "model_identity",
        "must be stripped",
        "secret text",
        "bad_negative",
    ):
        assert forbidden not in serialized

    trace = [
        {
            "span_id": "m1",
            "kind": "model",
            "status": "completed",
            "start_offset_ms": 0,
            "duration_ms": 100,
            "usage": {"input": 1500, "output": 120},
        },
        {
            "span_id": "m2",
            "kind": "model",
            "status": "completed",
            "start_offset_ms": 120,
            "duration_ms": 150,
            "usage": {"input": 2200, "output": 200},
        },
    ]
    metrics = compute_run_metrics(
        trace,
        context_requests=requests,
        context_trimmed_count=trimmed_count,
    )
    assert metrics["peak_context_tokens"] == 2200
    assert metrics["final_context_tokens"] == 2400
    assert metrics["context_window_tokens"] == 8000
    assert metrics["input_limit_tokens"] == 6000
    assert metrics["peak_context_ratio"] == round(2200 / 8000, 4)
    assert metrics["context_breakdown"] == {
        "system_tokens": 500,
        "tool_tokens": 400,
        "message_tokens": 1450,
        "protocol_tokens": 50,
    }
    assert metrics["context_trimmed_count"] == 2

    # Fallback when trace model spans lack usage: uses request_estimate.total_tokens.
    no_usage_metrics = compute_run_metrics(
        [{"span_id": "m1", "kind": "model", "status": "completed", "duration_ms": 50}],
        context_requests=requests,
        context_trimmed_count=1,
    )
    assert no_usage_metrics["peak_context_tokens"] == 2400
    assert no_usage_metrics["final_context_tokens"] == 2400
    assert no_usage_metrics["peak_context_ratio"] == round(2400 / 8000, 4)

    diffs = {item["metric"]: item for item in compare_metrics(no_usage_metrics, metrics)}
    assert diffs["peak_context_tokens"]["delta"] == -200
    assert diffs["peak_context_ratio"]["delta"] == round(2200 / 8000 - 2400 / 8000, 4)

    agg = aggregate_metrics([metrics, no_usage_metrics])
    assert agg["peak_context_tokens"] == 2300
    assert agg["context_trimmed_count"] == 1.5


def test_trace_sanitization_whitelist_and_privacy() -> None:
    payload = {
        "turn": {"turn_id": "turn-1", "duration_ms": 420},
        "usage": {
            "input": 100,
            "output": 45,
            "cache_read": 20,
            "partial": False,
            "cost": {"total": 0.99},
            "raw-provider-field": "secret",
        },
        "events": [
            {
                "span_id": "raw-call-1",
                "parent_span_id": None,
                "retry_of_span_id": None,
                "kind": "tool_call",
                "name": "write_chapter",
                "status": "failed",
                "point": False,
                "start_offset_ms": 10,
                "duration_ms": 50,
                "error_code": "CHAPTER_LOCKED",
                "summary": "inner-thinking-private raw-arguments-private",
                "usage": None,
            },
            {
                "span_id": "raw-call-2",
                "parent_span_id": None,
                "retry_of_span_id": None,
                "kind": "tool_call",
                "name": "Bad-Tool-Name",
                "status": "completed",
                "point": False,
                "start_offset_ms": 70,
                "duration_ms": 30,
                "error_code": "bad-error",
                "summary": "fixture-model config-test-secret",
                "usage": {"input": 10, "output": -1, "cost": 1.2, "reasoning": 5},
            },
        ],
    }
    events, top_usage, turn_duration_ms = workbench_runner._trace(payload, "turn-1")
    assert turn_duration_ms == 420
    assert top_usage == {"input": 100, "output": 45, "cache_read": 20, "partial": False}
    assert events[0]["name"] == "write_chapter"
    assert events[0]["error_code"] == "CHAPTER_LOCKED"
    assert events[0]["summary"] == ""
    assert events[1]["name"] == "工具调用"
    assert events[1]["error_code"] is None
    assert events[1]["usage"] == {"input": 10}
    dumped = json.dumps({"events": events, "top_usage": top_usage}, ensure_ascii=False)
    for forbidden in (
        "raw-call-",
        "raw-provider-field",
        "Bad-Tool-Name",
        "bad-error",
        "inner-thinking-private",
        "raw-arguments-private",
        "fixture-model",
        "config-test-secret",
        "cost",
        "reasoning",
    ):
        assert forbidden not in dumped


def test_runner_supports_style_fixture_and_multi_file_workspace_texts(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapter_path = "正文/0001 雪夜抵达.md"
    initial_chapter = "# 第1章 雪夜抵达\n\n风雪扑面而来。"
    updated_chapter = "# 第1章 雪夜抵达\n\n风雪扑面而来。暖气管突然咔哒一响。"
    style_text = "第三人称限制视角，克制白描。"
    task = {
        "schema_version": 1,
        "scenario": {
            "id": "T04",
            "revision": 1,
            "title": "局部改稿",
            "description": "修改第一章并保留其余文件。",
            "risks": ["越界修改"],
            "provenance": {"kind": "workflow", "references": ["test"]},
            "environment": {"entrypoint": "workspace_chat", "model": "online"},
            "messages": {"request": "只修改第一章结尾。"},
            "cases": {
                "main": {
                    "title": "局部改稿",
                    "fixture": {
                        "files": {
                            "STRUCTURE.md": {"text": _MANUSCRIPT},
                            "STYLE.md": {"text": style_text},
                            chapter_path: {"text": initial_chapter},
                        },
                        "focus": {"kind": "file", "path": chapter_path},
                    },
                    "steps": [{"id": "revise", "message": "request"}],
                }
            },
        },
        "code_graders": {
            "only_chapter1_modified": {
                "checkpoint": {"case": "main", "step": "revise"},
                "role": "required",
                "evidence": ["workspace_before", "workspace_after"],
                "rule": {
                    "type": "workspace_diff",
                    "required": {chapter_path: "modified"},
                    "allow_other_changes": False,
                },
            }
        },
        "llm_graders": {
            "targeted_revision": {
                "checkpoint": {"case": "main", "step": "revise"},
                "role": "required",
                "evidence": ["workspace_after"],
                "rule": {"criterion": "结尾加入暖气管咔哒声。"},
            }
        },
    }
    assert workbench_runner.unsupported_reason(task) is None
    assert workbench_runner.prepare(task, model_config)["valid"] is True

    class ChapterProvider:
        called = False

        async def stream_response(self, *, tools=(), **kwargs):
            yield AssistantStartEvent(partial=AssistantMessage())
            names = {tool.name for tool in tools}
            if not self.called:
                assert names == {"read", "write", "edit", "version"}
                self.called = True
                # Write directly via product boundary only if needed; here simulate a model turn.
            yield AssistantDoneEvent(
                reason="stop",
                message=AssistantMessage(
                    content=[TextContent(text="已修改第一章结尾。")], stop_reason="stop"
                ),
            )

    # Simulate the modified chapter via _collect directly as well as execute metrics wiring.
    install_provider(monkeypatch, ChapterProvider())
    run_dir = tmp_path / "trial"
    result = workbench_runner.execute(task, model_config, run_dir, timeout=8)
    assert result["metrics"] is not None
    assert result["metrics"]["turns"] >= 1
    assert isinstance(result["metrics"]["peak_context_tokens"], int)
    assert result["metrics"]["peak_context_tokens"] > 0
    assert result["metrics"]["final_context_tokens"] == result["metrics"]["peak_context_tokens"]
    assert result["metrics"]["context_window_tokens"] is None
    assert result["metrics"]["peak_context_ratio"] is None
    assert isinstance(result["metrics"]["context_breakdown"], dict)
    assert result["metrics"]["context_breakdown"]["message_tokens"] > 0
    assert result["metrics"]["context_trimmed_count"] == 0

    book = run_dir / "isolation" / workbench_runner._BOOK
    (book / chapter_path).write_bytes(updated_chapter.encode("utf-8"))
    evidence = {
        "task_id": "T04",
        "task_revision": 1,
        "preflight": {"valid": True},
        "workspace_before": result["evidence"]["workspace_before"],
        "run": {"status": "completed"},
    }
    missing = workbench_runner._collect(
        run_dir / "isolation",
        evidence,
        [{"type": "assistant_message", "text": "已修改第一章结尾。"}],
        {"status": "completed"},
    )
    assert not missing
    assert evidence["structure_text"] == _MANUSCRIPT
    assert evidence["workspace_texts"] == {chapter_path: updated_chapter}
    assert evidence["prose_text"] == updated_chapter


def test_live_run_state_previews_redaction_and_runner_cancel(
    tmp_path: Path, model_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from eval.benchmark.workbench_live import LiveRunState, redact_preview

    masked = redact_preview(
        "Bearer secret_token_123456 sk-abc123456789 api_key=my_secret_value\n\t多行\n内容",
        limit=120,
    )
    assert masked is not None
    assert "secret_token_123456" not in masked
    assert "sk-abc123456789" not in masked
    assert "my_secret_value" not in masked
    assert "[REDACTED]" in masked
    assert "\n" not in masked

    live = LiveRunState("live-unit")
    live.record_product_event({"type": "turn_started", "at": "2026-11-28T10:00:00Z"})
    live.record_product_event(
        {
            "type": "model_request_started",
            "request_estimate": {
                "total_tokens": 1400,
                "system_tokens": 500,
                "tool_tokens": 300,
                "message_tokens": 600,
                "context_window_tokens": 8000,
            },
        }
    )
    live.record_product_event(
        {
            "type": "model_request_retried",
            "reason": "context_overflow",
            "request_estimate": {"total_tokens": 1200, "context_window_tokens": 8000},
        }
    )
    live.record_product_event(
        {
            "type": "model_request_finished",
            "status": "completed",
            "duration_ms": 850,
            "usage": {"input": 1350, "output": 150, "cache_read": 200},
        }
    )
    live.record_product_event(
        {
            "type": "tool_started",
            "tool": "write_structure",
            "args": {"path": "STRUCTURE.md", "secret_extra": "must-not-show"},
        }
    )
    live.record_product_event(
        {
            "type": "tool_finished",
            "tool": "write_structure",
            "args": {"path": "STRUCTURE.md"},
            "ok": False,
            "code": "STRUCTURE_MARKER_REQUIRED",
            "summary": "缺少标题标记，请补充 Bearer mysecret999999",
            "duration_ms": 42,
        }
    )
    live.record_product_event(
        {
            "type": "assistant_message",
            "text": "第一版结构已经起草完毕，以下是简短内容预览。",
        }
    )

    logs = live.logs_after(0)
    assert len(logs) == 7
    assert any(
        entry["kind"] == "tool" and "path=STRUCTURE.md" in (entry["preview"] or "")
        for entry in logs
    )
    assert all("must-not-show" not in (entry["preview"] or "") for entry in logs)
    assert all("mysecret999999" not in (entry["preview"] or "") for entry in logs)
    assert any(
        entry["kind"] == "gate" and entry["level"] == "warn" for entry in logs
    )
    assert any(
        entry["kind"] == "reply" and "简短内容预览" in (entry["preview"] or "")
        for entry in logs
    )

    live_metrics = live.metrics_snapshot()
    assert live_metrics["total_tokens"] == 1500
    assert live_metrics["peak_context_tokens"] == 1350
    assert live_metrics["peak_context_ratio"] == round(1350 / 8000, 4)
    assert live_metrics["context_trimmed_count"] == 1
    assert live_metrics["gate_blocked_count"] == 1
    assert live_metrics["model_retries"] == 1

    # End-to-end runner cancellation triggers product pause quickly and returns cancelled=True.
    started_streaming = threading.Event()

    class SlowProvider:
        async def stream_response(self, **kwargs):
            yield AssistantStartEvent(partial=AssistantMessage())
            started_streaming.set()
            await asyncio.sleep(10)
            yield AssistantDoneEvent(
                reason="stop",
                message=AssistantMessage(
                    content=[TextContent(text="should not finish")], stop_reason="stop"
                ),
            )

    install_provider(monkeypatch, SlowProvider())
    observer = LiveRunState("cancel-e2e")

    def trigger_cancel() -> None:
        if started_streaming.wait(timeout=5):
            observer.request_cancel()

    canceller = threading.Thread(target=trigger_cancel, daemon=True)
    canceller.start()
    task = read_json(TASK_PATH)
    result = workbench_runner.execute(
        task,
        model_config,
        tmp_path / "cancel-trial",
        timeout=10,
        observer=observer,
        cancel_event=observer.cancel_event,
    )
    canceller.join(timeout=2)
    assert result["cancelled"] is True
    assert result["evidence"]["run"]["status"] in ("stopped", "interrupted", "unknown")
    assert any(entry["type"] == "cancel_requested" for entry in result["milestones"])
    assert len(observer.logs_after(0)) >= 2
    assert "should not finish" not in json.dumps(result["trace"], ensure_ascii=False)
