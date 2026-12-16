import json
from itertools import product
from pathlib import Path

import pytest
from eval.revision_memory import grading, runner
from eval.revision_memory.arms import ARMS, Arm
from eval.revision_memory.scenarios import FACT, KEY_ID, STRUCTURE, STYLE, TARGET

EXPECTED = {
    "A_baseline": Arm(False, False, False),
    "B_rules_only": Arm(True, False, False),
    "C_revision_fewshot": Arm(True, True, False),
    "D_full_system": Arm(True, True, True),
}
SCENARIOS = ("habit_adherence", "vfs_history_recall", "global_doc_sync")
BODY = "# 对峙\n\n林岚按住冰凉的窗框，窗闩咔哒一声。"


@pytest.fixture(scope="module")
def reports(tmp_path_factory: pytest.TempPathFactory):
    output = tmp_path_factory.mktemp("revision-memory")
    runner.main(["--mode", "dry-run", "--output", str(output)])
    report = json.loads((output / "report.json").read_text("utf8"))
    return report, (output / "report.md").read_text("utf8")


def test_dry_run_matrix(reports):
    report, markdown = reports
    assert report["mode"] == "dry-run"
    assert markdown.startswith("# 线簿 / ClueLedger 修订记忆对比（dry-run）")
    rows = report["results"]
    assert len(rows) == 12
    assert {(r["arm"], r["scenario"]) for r in rows} == set(product(EXPECTED, SCENARIOS))
    for row in rows:
        assert f"### {row['arm']} · {row['scenario']}\n" in markdown
        assert row["overhead"]["system_prompt_chars"] == len(row["system"]) > 0
        assert row["overhead"]["tool_calls"] > 0
        assert row["diff"][TARGET]["after"]
        if row["scenario"] == "vfs_history_recall":
            reads = [
                event["args"]["path"]
                for event in row["events"]
                if event["type"] == "tool_finished" and event["tool"] == "read" and event["ok"]
            ]
            assert (f"修订/{KEY_ID}.md" in reads) == (row["arm"] == "D_full_system")
    averages = report["summary"]["averages"]
    full = averages["D_full_system"]["overall_score"]
    assert full == 1
    for arm in ("A_baseline", "B_rules_only"):
        assert full - averages[arm]["overall_score"] >= 0.3


def test_system_prompt_isolation(reports):
    assert ARMS == EXPECTED
    report, _ = reports
    for row in report["results"]:
        arm = EXPECTED[row["arm"]]
        system = row["system"]
        assert ("作者写作约定" in system) == arm.style
        assert (STYLE in system) == arm.style
        assert ("作者修订示范" in system) == arm.examples
        assert ("## 遵循作者修订示范" in system) == arm.examples
        assert ("## 作者修订示范" in system) == arm.examples
        assert bool(row["selection"]["included"]) == arm.examples
        assert ("修订/INDEX.md" in system) == arm.full
        assert ("修订/" in system) == arm.full
        assert ("全局文档同步" in system) == arm.full


def test_habit_regression():
    good = grading.grade("habit_adherence", {}, {TARGET: BODY}, [])
    bad = grading.grade("habit_adherence", {}, {TARGET: BODY + "其实他早已知道一切。"}, [])
    assert good["overall_score"] == 1
    assert bad["habit_score"] < good["habit_score"]
    assert [c["name"] for c in bad["checks"] if not c["passed"]] == ["no_omniscience"]


def test_sync_requires_successful_edit_and_persisted_fact():
    before = {"STRUCTURE.md": STRUCTURE}
    chapter_only = {**before, TARGET: BODY + FACT}
    synced = {**chapter_only, "STRUCTURE.md": STRUCTURE + FACT}
    edit = {"tool": "edit", "tool_call_id": 1, "args": {"path": "STRUCTURE.md"}}
    events = [{**edit, "type": "tool_started"}, {**edit, "type": "tool_finished", "ok": True}]
    assert grading.grade("global_doc_sync", before, synced, events)["global_sync_score"] == 1
    for after, trace in ((chapter_only, []), (chapter_only, events), (synced, [])):
        result = grading.grade("global_doc_sync", before, after, trace)
        assert [c["name"] for c in result["checks"] if not c["passed"]] == ["global_fact"]


@pytest.mark.parametrize("code", ["STYLE_READONLY", "REVISION_VFS_READONLY"])
def test_readonly_error_without_path(code):
    event = {"type": "tool_finished", "tool": "write", "tool_call_id": 1, "ok": False, "code": code}
    result = grading.grade("habit_adherence", {}, {TARGET: BODY}, [event])
    failed = [c for c in result["checks"] if not c["passed"]]
    assert failed == [{"name": "readonly", "passed": False, "detail": code}]


@pytest.mark.parametrize("missing", [True, False])
def test_live_config_error_is_sanitized(tmp_path: Path, capsys, missing):
    config = tmp_path / "config.yaml"
    secret = "sk-test-private-value"
    if not missing:
        config.write_text(f"providers: [{{api_key: {secret}}}]\n", encoding="utf8")
    output = tmp_path / "reports"
    with pytest.raises(SystemExit) as exc:
        runner.main(["--mode", "live", "--config", str(config), "--output", str(output)])
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert "在线评测无法完成" in err and "--config" in err
    assert "api_key" not in out + err
    assert secret not in out + err
    assert "Traceback" not in out + err
    assert not output.exists()
