"""线簿 / ClueLedger 修订记忆对照评测入口。"""

import argparse
import asyncio
import json
import logging
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

from hastings.server.provider_config import DEFAULT_CONFIG_PATH
from hastings.server.provider_runtime import ModelSnapshot
from hastings.workspace.chat.service import TurnService
from hastings.workspace.files.git import GitRepo
from hastings.workspace.revisions.store import RevisionStore

from .arms import ARMS, controls, files, seed
from .grading import METRICS, grade, summarize
from .providers import Observation, Script, online
from .scenarios import SCENARIOS


def evidence(events):
    """仅导出判分和定位所需字段，舍弃模型响应、异常文本和服务商调用标识。"""
    ids = {}
    rows = []
    for event in events:
        row = {k: event[k] for k in ("seq", "type", "status", "recording") if k in event}
        if event["type"] in ("tool_started", "tool_finished"):
            raw = event["tool_call_id"]
            row["tool_call_id"] = ids.setdefault(raw, len(ids) + 1)
            row["args"] = {"path": event["args"].get("path", "")}
            row.update({k: event[k] for k in ("tool", "ok", "code") if k in event})
        rows.append(row)
    return rows


async def run_case(root, arm_name, scenario, factory=None):
    arm = ARMS[arm_name]
    workspace, store, library = seed(root, arm, scenario)
    revisions = RevisionStore(store.root)
    before = files(workspace, library)
    prior = {r.id: asdict(r) for r in revisions.list(limit=None)}
    repo = GitRepo(workspace.root)
    baseline = repo.head()
    snapshot = (
        factory()
        if factory
        else ModelSnapshot(
            connection_id="script",
            display_name="离线脚本",
            model="script",
            provider=Script(scenario),
        )
    )
    observed = Observation(snapshot.provider)
    service = TurnService(
        workspace, store, lambda: replace(snapshot, provider=observed), library=library
    )
    with controls(arm, scenario) as selection:
        info = await service.accept(SCENARIOS[scenario], "benchmark")
        await service.wait(info.turn_id)
    events = evidence(store.events(info.conversation_id))
    if events[-1].get("status") != "completed":
        raise RuntimeError(f"{arm_name} / {scenario} 未完成，请检查轮次配置和工具调用")
    after = files(workspace, library)
    current = {r.id: asdict(r) for r in revisions.list(limit=None)}
    intact = all(current.get(key) == value for key, value in prior.items())
    return {
        "arm": arm_name,
        "scenario": scenario,
        "request": SCENARIOS[scenario],
        "system": observed.system,
        "tools": observed.tools,
        "events": events,
        "selection": selection,
        "revisions": {"before": prior, "after": current},
        "git": {"baseline": baseline, "head": repo.head(), "recording": events[-1]["recording"]},
        "diff": {
            p: {"before": before.get(p), "after": after.get(p)}
            for p in sorted(before.keys() | after.keys())
            if before.get(p) != after.get(p)
        },
        "overhead": observed.overhead(selection, events),
        **grade(scenario, before, after, events, intact),
    }


def markdown(report):
    mode = report["mode"]
    lines = [f"# 线簿 / ClueLedger 修订记忆对比（{mode}）", ""]
    if mode == "dry-run":
        lines.extend(["离线分差由脚本设定，仅用于验证装配、执行和判分，不能推断在线模型效果。", ""])
    header = "| 组别 | 总分 | 文风 | 修订查阅 | 全局同步 |"
    divider = "|---|---:|---:|---:|---:|"

    def scores(row):
        return " | ".join("—" if row[k] is None else f"{row[k]:.4f}" for k in METRICS)

    for key, title in (("averages", "组均分"), ("deltas", "完整组减去对照组")):
        if report["summary"][key]:
            lines.extend([f"## {title}", "", header, divider])
            for name, row in report["summary"][key].items():
                lines.append(f"| {name} | {scores(row)} |")
            lines.append("")
    lines.extend(["## 场景明细", "", "| 场景 " + header, "|---" + divider])
    for row in report["results"]:
        lines.append(f"| {row['scenario']} | {row['arm']} | {scores(row)} |")
    for row in report["results"]:
        lines.extend(
            [
                "",
                f"### {row['arm']} · {row['scenario']}",
                "",
                row["request"],
                "",
                " · ".join(
                    f"{k} {v if v is not None else '—'}" for k, v in row["overhead"].items()
                ),
                "",
            ]
        )
        for c in row["checks"]:
            lines.append(f"- {'通过' if c['passed'] else '失败'} · {c['name']} · {c['detail']}")
    return "\n".join(lines) + "\n"


async def matrix(args):
    factory, secret = online(args.config) if args.mode == "live" else (None, "")
    results = []
    for arm in args.arms:
        for scenario in args.scenarios:
            with tempfile.TemporaryDirectory() as root:
                results.append(await run_case(Path(root), arm, scenario, factory))
    report = {"mode": args.mode, "summary": summarize(results), "results": results}
    document = json.dumps(report, ensure_ascii=False, indent=2)
    table = markdown(report)
    if secret and (json.dumps(secret, ensure_ascii=False)[1:-1] in document or secret in table):
        raise RuntimeError("报告含敏感内容，已阻止导出")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "report.json").write_text(document, "utf8")
    (args.output / "report.md").write_text(table, "utf8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    parser.add_argument("--output", type=Path, default=Path("eval-results/revision_memory"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    args = parser.parse_args(argv)
    if args.mode == "dry-run":
        asyncio.run(matrix(args))
        return
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        asyncio.run(matrix(args))
    except Exception:
        parser.exit(
            2,
            "在线评测无法完成。请在线簿模型设置中选择有效的在线 API Key 连接和模型，"
            "检查网络、凭据和输出目录，或用 --config 指定 config.yaml。\n",
        )
    finally:
        logging.disable(previous)


if __name__ == "__main__":
    main()
