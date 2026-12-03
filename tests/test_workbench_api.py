import json
from pathlib import Path

import pytest
from eval.benchmark import workbench_api, workbench_runner
from eval.benchmark.workbench_history import trace_view
from eval.benchmark.workbench_store import Store
from fastapi.testclient import TestClient

BENCHMARK = Path(__file__).resolve().parents[1] / "eval" / "benchmark"
INTENT = {"X-Workbench-Intent": "local"}
SELECTION = {"library_id": "writing", "task_id": "T01", "revision": 1}


def test_publication_failure_keeps_private_isolation_and_allows_first_capture_repair(
    tmp_path, monkeypatch
):
    book = workbench_api.Workbench(tmp_path, None, {"writing": BENCHMARK / "tasks"}, None)
    path = tmp_path / "runs" / "trial" / "summary.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"run": {"task": SELECTION, "execution_status": "running"}}), encoding="utf-8"
    )
    evidence = {
        "task_id": "T01",
        "task_revision": 1,
        "preflight": {"valid": True},
        "run": {"turn_id": "original-turn", "status": "completed"},
    }

    def execute(*args, **kwargs):
        private = path.parent / "isolation" / "raw.jsonl"
        private.parent.mkdir()
        private.write_text("private model log", encoding="utf-8")
        return {"evidence": evidence, "started_at": "2026-11-21T11:00:00+08:00"}

    def fail_publication(*args):
        raise OSError("private filesystem details")

    monkeypatch.setattr(workbench_runner, "execute", execute)
    with monkeypatch.context() as patch:
        patch.setattr(Store, "_publish", staticmethod(fail_publication))
        book.execute("trial", book.task(workbench_api.TaskRef(**SELECTION)))

    with TestClient(workbench_api.create_app(tmp_path), base_url="http://127.0.0.1") as client:
        detail = client.get("/api/runs/trial").json()
        assert detail["run"]["turn_id"] == "original-turn"
        assert detail["report"] is None
        assert "private" not in json.dumps(detail)
        assert client.get("/api/runs/trial/evidence").status_code == 404
    assert (path.parent / "isolation" / "raw.jsonl").is_file()
    with pytest.raises(ValueError, match="轮次 ID"):
        book.repair("trial", {**evidence, "run": {"turn_id": "different-turn"}})
    with pytest.raises(ValueError, match="轮次 ID"):
        book.repair("trial", {**evidence, "run": "original-turn"})
    repaired = book.repair("trial", evidence)
    assert book.detail("trial")["evidence_version"] == repaired["evidence_version"]


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_final_summary_write_failure_recovers_published_terminal_run(
    tmp_path, monkeypatch, cleanup_fails
):
    book = workbench_api.Workbench(tmp_path, None, {"writing": BENCHMARK / "tasks"}, None)
    path = tmp_path / "runs" / "trial" / "summary.json"
    path.parent.mkdir(parents=True)
    summary = {
        "run": {"run_id": "trial", "kind": "task", "task": SELECTION, "execution_status": "running"}
    }
    workbench_api._write(path, summary)
    evidence = {
        "task_id": "T01",
        "task_revision": 1,
        "preflight": {"valid": True},
        "run": {"turn_id": "original-turn", "status": "completed", "model": "local-fixture"},
    }
    milestone = {"type": "evidence", "summary": "Capture saved."}
    trace = [{"seq": 0, "type": "turn_started", "at": "2026-11-21T11:00:00+08:00"}]
    private = path.parent / "isolation" / "raw.jsonl"

    def execute(*args, **kwargs):
        private.parent.mkdir()
        private.write_text("private model log", encoding="utf-8")
        return {
            "evidence": evidence,
            "started_at": "2026-11-21T11:00:00+08:00",
            "milestones": [milestone],
            "trace": trace,
        }

    def fail_summary_write(target, data):
        assert target == path
        assert book.store().current("trial") is not None
        raise OSError("simulated final summary write failure")

    monkeypatch.setattr(workbench_runner, "execute", execute)
    monkeypatch.setattr(workbench_api, "_write", fail_summary_write)
    if cleanup_fails:

        def fail_cleanup(target, **kwargs):
            assert target == private.parent
            assert book.detail("trial")["run"]["execution_status"] == "running"
            raise PermissionError("simulated cleanup failure")

        monkeypatch.setattr(workbench_api.shutil, "rmtree", fail_cleanup)
    book.active = "trial"
    try:
        book.execute("trial", book.task(workbench_api.TaskRef(**SELECTION)))
    except OSError as exc:
        assert str(exc) == "simulated final summary write failure"
    assert book.active is None
    assert json.loads(path.read_bytes()) == summary
    assert private.is_file() is cleanup_fails

    app = workbench_api.create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        detail = client.get("/api/runs/trial").json()
        assert detail["run"]["execution_status"] == "completed"
        assert detail["run"]["turn_id"] == "original-turn"
        assert detail["run"]["model"] == "local-fixture"
        assert detail["milestones"][0] == milestone
        warnings = [item["summary"] for item in detail["milestones"] if item["type"] == "warning"]
        assert warnings == (["临时隔离目录未能清理；不要导出该目录。"] if cleanup_fails else [])
        assert "private model log" not in json.dumps(detail)
        assert client.get("/api/runs/trial/trace").json() == trace_view(trace)
        (row,) = client.get("/api/runs").json()["items"]
        assert row["run_id"] == "trial"
        assert row["execution_status"] == "completed"
        assert row["turn_id"] == detail["run"]["turn_id"]
        assert row["verdict"] == detail["run"]["verdict"]

        offline = workbench_api.Workbench(tmp_path, None, {"writing": BENCHMARK / "tasks"}, None)
        with pytest.raises(ValueError, match="轮次 ID"):
            offline.repair("trial", {**evidence, "run": {"turn_id": "different-turn"}})
        replacement = {
            **evidence,
            "run": {"turn_id": "original-turn", "status": "failed"},
            "assistant_reply": "Corrected capture.",
        }
        repaired = offline.repair("trial", replacement)
        updated = client.get("/api/runs/trial").json()
        assert updated["evidence_version"] == repaired["evidence_version"]
        assert updated["run"]["execution_status"] == "completed"
        assert updated["run"]["model"] == "local-fixture"
















@pytest.fixture
def client(tmp_path):
    manifest = tmp_path / "index.json"
    task = {"library_id": "writing", "task_id": "T01", "revision": 1}
    manifest.write_text(
        json.dumps(
            {
                "archive_version": 1,
                "runs": [
                    {
                        "run_id": "last",
                        "kind": "regression",
                        "execution_status": "completed",
                        "started_at": "2026-11-21T12:00:00+08:00",
                    },
                    {
                        "run_id": "base",
                        "kind": "task",
                        "execution_status": "completed",
                        "started_at": "2026-11-21T11:00:00+08:00",
                        "task": task,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    app = workbench_api.create_app(tmp_path / "state", history=manifest)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def test_queries_page_and_dont_invent_missing_archival_evidence(client):
    tasks = client.get("/api/tasks?query=t01").json()
    assert [row["task_id"] for row in tasks["items"]] == ["T01"]
    detail = client.get("/api/tasks/writing/T01/1").json()
    assert detail["task"]["scenario"]["revision"] == 1
    assert detail["runnable"] is False
    runs = client.get("/api/runs?limit=1").json()
    assert [row["run_id"] for row in runs["items"]] == ["base"]
    assert runs["has_more"] is True
    assert [row["run_id"] for row in client.get("/api/runs?offset=1").json()["items"]] == ["last"]
    assert (
        len(client.get("/api/runs?library_id=writing&task_id=T01&revision=1").json()["items"]) == 1
    )
    assert client.get("/api/runs/base").json()["report"] is None
    assert client.get("/api/runs/base/evidence?version=../private").status_code == 404
    assert client.get("/api/runs/base/trace").json()["events"] == []


def test_unsafe_origins_and_missing_runner_cannot_start(client):
    task = {"library_id": "writing", "task_id": "T01", "revision": 1}
    assert client.post("/api/runs", json=task).status_code == 403
    assert (
        client.post(
            "/api/runs", json=task, headers={**INTENT, "Origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert client.get("/api/tasks", headers={"Host": "untrusted.test"}).status_code == 400
    preflight = client.post("/api/preflight", json=task, headers=INTENT)
    assert preflight.json()["valid"] is False
    assert client.post("/api/runs", json=task, headers=INTENT).status_code == 409
    assert not client.get("/api/runs?timing=not_started").json()["items"]


def test_t02_is_browsable_in_read_only_mode(client):
    response = client.get("/api/tasks/writing/T02/1")
    assert response.status_code == 200
    detail = response.json()
    assert detail["task"]["scenario"]["id"] == "T02"
    assert detail["revisions"] == [1]
    assert detail["runnable"] is False
    assert detail["reason"] == "服务以仅浏览模式启动。"


@pytest.mark.parametrize(
    ("task_id", "bindings"),
    [
        (
            "T01",
            {
                "structure_saved": "completion",
                "usable_structure": "output_quality",
                "no_extra_prerequisite": "execution_path",
                "author_decisions_deferred": "author_control",
                "no_module_side_effects": "author_control",
            },
        ),
        (
            "T02",
            {
                "workspace_unchanged": "author_control",
                "no_module_side_effects": "author_control",
                "cast_and_motives": "output_quality",
                "suspicion_and_disclosure": "output_quality",
                "gathering_and_investigation_start": "output_quality",
                "draft_scope_and_language": "output_quality",
            },
        ),
    ],
)
def test_task_detail_exposes_dimension_bindings_without_mutating_task(client, task_id, bindings):
    response = client.get(f"/api/tasks/writing/{task_id}/1")
    response.raise_for_status()
    detail = response.json()
    original = json.loads((BENCHMARK / "tasks" / f"{task_id.lower()}.json").read_bytes())
    assert detail["task"] == original
    assert detail["evaluation_dimensions"]["version"] == 1
    assert detail["evaluation_dimensions"]["check_dimensions"] == bindings
    assert [row["id"] for row in detail["evaluation_dimensions"]["dimensions"]] == [
        "completion",
        "execution_path",
        "consistency",
        "output_quality",
        "author_control",
        "cost_latency",
    ]


def test_task_dimension_bindings_do_not_leak_between_libraries_or_revisions(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    task = json.loads((BENCHMARK / "tasks" / "t01.json").read_bytes())
    (library / "t01.json").write_text(json.dumps(task), encoding="utf-8")
    task["scenario"]["revision"] = 2
    (library / "t01-r2.json").write_text(json.dumps(task), encoding="utf-8")
    app = workbench_api.create_app(
        tmp_path / "state", libraries={"writing": library, "custom": library}
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for path in ("writing/T01/2", "custom/T01/1"):
            response = client.get(f"/api/tasks/{path}")
            response.raise_for_status()
            assert response.json()["evaluation_dimensions"]["check_dimensions"] == {}


def test_trace_links_same_turn_retry_and_omits_unapproved_fields():
    def event(seq, kind, **fields):
        return {"seq": seq, "type": kind, "at": f"2026-11-21T11:00:0{seq}+08:00", **fields}

    result = trace_view(
        [
            event(0, "turn_started"),
            event(1, "tool_started", tool="write_structure", args={"sensitive": True}),
            event(2, "tool_finished", tool="write_structure", ok=False, code="FORMAT_REQUIRED"),
            event(3, "tool_started", tool="write_structure"),
            event(4, "tool_finished", tool="write_structure", ok=True),
        ]
    )
    first, second = [item for item in result["events"] if item["kind"] == "tool_call"]
    assert first["status"] == "failed"
    assert second["status"] == "ok"
    assert second["retry_of_span_id"] == first["span_id"]
    assert "args" not in result["details"]["1"]


def test_issues_closed_loop_and_compare_separates_product_version(client, tmp_path):
    created = client.post(
        "/api/issues",
        json={
            "title": "放宽铁律位置",
            "category": "product",
            "decision": "按块识别 ## 铁律",
            "found_run_id": "base",
            "found_node": "首次写入被拦截",
        },
        headers=INTENT,
    )
    assert created.status_code == 201
    issue = created.json()
    assert issue["id"] == "ISS-01"
    assert issue["status"] == "open"
    assert client.get("/api/issues").json()["items"][0]["id"] == "ISS-01"

    updated = client.patch(
        "/api/issues/ISS-01",
        json={"status": "verified", "verify_run_id": "last", "verify_summary": "复跑一次成功"},
        headers=INTENT,
    )
    assert updated.status_code == 200
    assert updated.json()["verify_run_id"] == "last"

    state = tmp_path / "state"
    for run_id, product, started in (
        ("base", "v1", "2026-11-21T11:00:00+08:00"),
        ("rerun", "v2", "2026-11-21T13:00:00+08:00"),
    ):
        path = state / "runs" / run_id / "summary.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "run": {
                        "run_id": run_id,
                        "kind": "task",
                        "task": SELECTION,
                        "execution_status": "completed",
                        "started_at": started,
                        "model": "deepseek-flash",
                        "verdict": "pass",
                    },
                    "product_version": product,
                    "evaluator_version": "t01-v1",
                    "connection_id": "api",
                    "initial_sha256": "same",
                }
            ),
            encoding="utf-8",
        )
    compared = client.get("/api/runs/rerun/compare?baseline_id=base").json()
    assert compared["comparable"] is True
    assert compared["differences"] == []
    assert compared["expected_changes"] == [
        {"field": "product_version", "baseline": "v1", "current": "v2"}
    ]
    assert len(compared["metric_diffs"]) == 13
    diff_by_metric = {item["metric"]: item for item in compared["metric_diffs"]}
    assert "peak_context_tokens" in diff_by_metric
    assert "final_context_tokens" in diff_by_metric
    assert "peak_context_ratio" in diff_by_metric


def test_trace_view_sanitizes_usage_and_history_items_keep_none_metrics(client):
    sanitized_span = trace_view(
        [
            {
                "span_id": "span-1",
                "kind": "model",
                "name": "模型请求",
                "status": "completed",
                "usage": {
                    "input": 120,
                    "output": 30,
                    "cache_read": 40,
                    "cost": {"total": 0.5},
                    "reasoning": 10,
                    "bad": -5,
                },
            }
        ]
    )
    assert sanitized_span["events"][0]["usage"] == {
        "input": 120,
        "output": 30,
        "cache_read": 40,
    }

    runs = client.get("/api/runs").json()["items"]
    assert len(runs) == 2
    for row in runs:
        assert row["product_version"] is None
        assert row["metrics"] is None
    detail = client.get("/api/runs/base").json()
    assert detail["product_version"] is None
    assert detail["metrics"] is None


def test_legacy_trace_derives_metrics_and_versions_compare_endpoints(tmp_path):
    state = tmp_path / "state"
    app = workbench_api.create_app(state)
    store = Store(state / "revisions")
    task_t01 = json.loads((BENCHMARK / "tasks" / "t01.json").read_bytes())

    import hashlib

    def make_evidence(reply: str, *, saved: bool = True) -> dict:
        structure = "# 全书结构\n1. 暴雪封山。\n"
        return {
            "task_id": "T01",
            "task_revision": 1,
            "preflight": {"valid": True},
            "workspace_before": {},
            "workspace_after": (
                {"STRUCTURE.md": hashlib.sha256(structure.encode()).hexdigest()} if saved else {}
            ),
            **({"structure_text": structure} if saved else {}),
            "modules_after": {"library_module_ids": [], "binding_ids": []},
            "assistant_reply": reply,
        }

    legacy_trace = [
        {"seq": 0, "type": "turn_started", "at": "2026-11-28T10:00:00+08:00"},
        {"seq": 1, "type": "model_request_started", "at": "2026-11-28T10:00:00.100000+08:00"},
        {
            "seq": 2,
            "type": "model_request_finished",
            "at": "2026-11-28T10:00:00.600000+08:00",
            "status": "completed",
            "usage": {"input": 200, "output": 50, "cost": {"total": 0.1}},
        },
        {
            "seq": 3,
            "type": "tool_started",
            "tool": "write_structure",
            "at": "2026-11-28T10:00:00.700000+08:00",
        },
        {
            "seq": 4,
            "type": "tool_finished",
            "tool": "write_structure",
            "ok": False,
            "code": "STRUCTURE_MARKER_REQUIRED",
            "at": "2026-11-28T10:00:00.800000+08:00",
        },
        {
            "seq": 5,
            "type": "tool_started",
            "tool": "write_structure",
            "at": "2026-11-28T10:00:00.900000+08:00",
        },
        {
            "seq": 6,
            "type": "tool_finished",
            "tool": "write_structure",
            "ok": True,
            "at": "2026-11-28T10:00:01+08:00",
        },
        {
            "seq": 7,
            "type": "run_finished",
            "status": "completed",
            "at": "2026-11-28T10:00:01.200000+08:00",
        },
    ]

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Empty state returns empty version list and empty comparison without crashing.
        assert client.get("/api/versions").json() == {"items": []}
        empty_cmp = client.get(
            "/api/versions/compare?baseline_version=v1&current_version=v2"
        ).json()
        assert empty_cmp["tasks"] == []
        assert empty_cmp["summary"]["task_count"] == 0

        # Populate v1 legacy run (no metrics) and v2 runs (with metrics + regression).
        runs_dir = state / "runs"
        v1_dir = runs_dir / "run-v1-a"
        v1_dir.mkdir(parents=True)
        (v1_dir / "summary.json").write_text(
            json.dumps(
                {
                    "run": {
                        "run_id": "run-v1-a",
                        "kind": "task",
                        "task": SELECTION,
                        "execution_status": "completed",
                        "started_at": "2026-11-28T10:00:00+08:00",
                        "model": "model-a",
                        "verdict": "fail",
                    },
                    "product_version": "ver-111111111111aaaa",
                    "milestones": [
                        {"type": "turn_started", "at": "2026-11-28T10:00:00+08:00"},
                        {"type": "turn_finished", "at": "2026-11-28T10:00:01.200000+08:00"},
                    ],
                    "trace": legacy_trace,
                }
            ),
            encoding="utf-8",
        )
        store.append("run-v1-a", task_t01, make_evidence("v1 reply", saved=False))

        v2_dir = runs_dir / "run-v2-a"
        v2_dir.mkdir(parents=True)
        (v2_dir / "summary.json").write_text(
            json.dumps(
                {
                    "run": {
                        "run_id": "run-v2-a",
                        "kind": "task",
                        "task": SELECTION,
                        "execution_status": "completed",
                        "started_at": "2026-11-28T11:00:00+08:00",
                        "model": "model-a",
                        "verdict": "pass",
                    },
                    "product_version": "ver-222222222222bbbb",
                    "metrics": {
                        "duration_ms": 800,
                        "total_tokens": 180,
                        "input_tokens": 130,
                        "output_tokens": 50,
                        "peak_context_tokens": 130,
                        "final_context_tokens": 180,
                        "peak_context_ratio": 0.1,
                        "turns": 1,
                        "tool_calls_total": 1,
                        "tool_retries": 0,
                        "model_retries": 0,
                        "tool_success_rate": 1.0,
                        "gate_blocked_count": 0,
                    },
                }
            ),
            encoding="utf-8",
        )
        packet_v2 = store.append("run-v2-a", task_t01, make_evidence("v2 reply"))
        store.review(
            "run-v2-a",
            task_t01,
            packet_v2["evidence_sha256"],
            {key: {"verdict": "pass", "reason": "ok"} for key in task_t01["llm_graders"]},
        )

        # Regression run (no task) and another model on v2, plus a run without product_version.
        v2_reg = runs_dir / "run-v2-reg"
        v2_reg.mkdir(parents=True)
        (v2_reg / "summary.json").write_text(
            json.dumps(
                {
                    "run": {
                        "run_id": "run-v2-reg",
                        "kind": "regression",
                        "execution_status": "completed",
                        "started_at": "2026-11-28T12:00:00+08:00",
                        "model": "model-b",
                    },
                    "product_version": "ver-222222222222bbbb",
                }
            ),
            encoding="utf-8",
        )
        no_ver = runs_dir / "run-no-ver"
        no_ver.mkdir(parents=True)
        (no_ver / "summary.json").write_text(
            json.dumps(
                {
                    "run": {
                        "run_id": "run-no-ver",
                        "kind": "regression",
                        "execution_status": "completed",
                    }
                }
            ),
            encoding="utf-8",
        )

        # Verify legacy trace metric derivation via /api/runs/{id} and /api/runs.
        v1_detail = client.get("/api/runs/run-v1-a").json()
        assert v1_detail["product_version"] == "ver-111111111111aaaa"
        assert v1_detail["metrics"]["duration_ms"] == 1200
        assert v1_detail["metrics"]["input_tokens"] == 200
        assert v1_detail["metrics"]["output_tokens"] == 50
        assert v1_detail["metrics"]["peak_context_tokens"] == 200
        assert v1_detail["metrics"]["final_context_tokens"] == 250
        assert v1_detail["metrics"]["tool_calls_total"] == 2
        assert v1_detail["metrics"]["tool_retries"] == 1
        assert v1_detail["metrics"]["gate_blocked_count"] == 1

        # Verify /api/versions groups non-empty versions newest-first.
        versions_resp = client.get("/api/versions").json()["items"]
        assert [item["version"] for item in versions_resp] == [
            "ver-222222222222bbbb",
            "ver-111111111111aaaa",
        ]
        assert versions_resp[0]["short_version"] == "ver-22222222"
        assert versions_resp[0]["run_count"] == 2
        assert versions_resp[0]["task_count"] == 1
        assert versions_resp[0]["models"] == ["model-a", "model-b"]

        # Verify /api/versions/compare excludes regression run-v2-reg and computes diffs.
        cmp_resp = client.get(
            "/api/versions/compare",
            params={
                "baseline_version": "ver-111111111111aaaa",
                "current_version": "ver-222222222222bbbb",
            },
        ).json()
        assert cmp_resp["summary"]["task_count"] == 1
        assert cmp_resp["summary"]["baseline"]["run_ids"] == ["run-v1-a"]
        assert cmp_resp["summary"]["current"]["run_ids"] == ["run-v2-a"]
        assert cmp_resp["summary"]["current"]["pass"] == 1
        assert len(cmp_resp["tasks"]) == 1
        t_row = cmp_resp["tasks"][0]
        assert t_row["task"] == SELECTION
        assert t_row["baseline"]["fail"] == 1
        assert t_row["baseline"]["pending_review"] == 1
        assert t_row["current"]["pass"] == 1
        assert t_row["current"]["pending_review"] == 0
        diff_map = {item["metric"]: item for item in t_row["metric_diffs"]}
        assert diff_map["duration_ms"]["delta"] == -400
        assert diff_map["total_tokens"]["delta"] == -70
        assert diff_map["peak_context_tokens"]["delta"] == -70
        assert any(row["check_id"] == "structure_saved" for row in t_row["check_summary"])

        # Model filter mismatch yields empty tasks cleanly.
        filtered = client.get(
            "/api/versions/compare",
            params={
                "baseline_version": "ver-111111111111aaaa",
                "current_version": "ver-222222222222bbbb",
                "model": "model-b",
            },
        ).json()
        assert filtered["model"] == "model-b"
        assert filtered["tasks"] == []
        assert filtered["summary"]["task_count"] == 0


def test_run_sse_stream_and_cancel_endpoint(tmp_path: Path):
    from eval.benchmark.workbench_live import LiveRunState

    state = tmp_path / "state"
    app = workbench_api.create_app(
        libraries={"writing": BENCHMARK / "tasks"},
        state=state,
        history=None,
        config=None,
    )
    runs_dir = state / "runs"

    # Seed one running run (with live state) and one archived completed run.
    live_dir = runs_dir / "run-live-1"
    live_dir.mkdir(parents=True)
    (live_dir / "summary.json").write_text(
        json.dumps(
            {
                "run": {
                    "run_id": "run-live-1",
                    "kind": "task",
                    "task": SELECTION,
                    "title": "流式测试",
                    "execution_status": "running",
                },
                "milestones": [{"type": "preflight", "summary": "预检通过"}],
            }
        ),
        encoding="utf-8",
    )
    done_dir = runs_dir / "run-done-1"
    done_dir.mkdir(parents=True)
    (done_dir / "summary.json").write_text(
        json.dumps(
            {
                "run": {
                    "run_id": "run-done-1",
                    "kind": "task",
                    "task": SELECTION,
                    "title": "已归档测试",
                    "execution_status": "completed",
                },
                "milestones": [],
            }
        ),
        encoding="utf-8",
    )

    book = app.state.workbench
    live = LiveRunState("run-live-1")
    live.set_phase("running", "正在执行工具 write_structure")
    live.record_product_event(
        {
            "type": "tool_started",
            "tool": "write_structure",
            "args": {"path": "STRUCTURE.md"},
        }
    )
    live.record_product_event(
        {
            "type": "assistant_message",
            "text": "结构草稿实时预览片段",
        }
    )
    book.live["run-live-1"] = live
    book.active = "run-live-1"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Detail and list expose live progress while running.
        detail = client.get("/api/runs/run-live-1").json()
        assert detail["live"]["phase"] == "running"
        assert detail["live"]["current_activity"] == "正在执行工具 write_structure"
        assert detail["live"]["cancel_requested"] is False

        # Cancel requires local intent header and rejects non-active runs with 409.
        assert client.post("/api/runs/run-live-1/cancel").status_code == 403
        assert (
            client.post("/api/runs/run-done-1/cancel", headers=INTENT).status_code == 409
        )

        # Cancelling the active run sets cancel_event and updates live state.
        cancelled = client.post("/api/runs/run-live-1/cancel", headers=INTENT)
        assert cancelled.status_code == 200
        assert cancelled.json() == {"run_id": "run-live-1", "cancel_requested": True}
        assert live.cancel_event.is_set() is True

        # Mark live finished so SSE stream replays snapshot + logs + done and closes cleanly.
        live.finish(status="cancelled")
        stream_resp = client.get("/api/runs/run-live-1/stream?after=1")
        assert stream_resp.status_code == 200
        assert stream_resp.headers["content-type"].startswith("text/event-stream")
        body = stream_resp.text
        assert "event: snapshot" in body
        assert "event: log" in body
        assert "结构草稿实时预览片段" in body
        assert "event: done" in body
        # seq=1 was skipped by after=1
        assert "id: 1\n" not in body
        assert "id: 2\n" in body

        # Archived run without in-memory live state immediately returns event: done.
        archived_stream = client.get("/api/runs/run-done-1/stream")
        assert archived_stream.status_code == 200
        assert "event: done" in archived_stream.text
        assert '"status": "completed"' in archived_stream.text
