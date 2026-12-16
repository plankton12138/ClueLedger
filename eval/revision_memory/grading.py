"""从工具事件和持久化结果独立判分。"""

import re
from statistics import mean

from hastings.workspace.files.workspace import has_chapter_content
from hastings.workspace.revisions.vfs import is_revision_vfs_path

from .scenarios import KEY_ID, NEGATIVE, NOTCH, PRECEDENT, SIGNALS, TARGET

METRICS = ("overall_score", "habit_score", "vfs_score", "global_sync_score")
READONLY = {"STYLE_READONLY", "REVISION_VFS_READONLY"}


def has_fact(text: str) -> bool:
    return all(
        re.search(pattern, text)
        for pattern in (
            "林岚",
            r"右手?腕.{0,8}(?:伤|扭)|(?:扭|伤).{0,8}右手?腕",
            r"[三3]天|[三3]日",
            r"(不能|无法|不得|没法|不可|不宜).{0,4}(签字|签名|落笔)",
        )
    )


def grade(scenario, before, after, events, history_intact=True):
    checks = []

    def check(name, passed, detail):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    writes = set()
    reads = set()
    violations = set()
    started = set()
    for event in events:
        kind = event["type"]
        if kind not in ("tool_started", "tool_finished"):
            continue
        tool = event["tool"]
        path = str(event.get("args", {}).get("path", "")).strip().replace("\\", "/").lstrip("./")
        call = (event["tool_call_id"], tool, path)
        code = event.get("code")
        if code in READONLY:
            violations.add(code)
        if tool in ("write", "edit") and (path.upper() == "STYLE.MD" or is_revision_vfs_path(path)):
            violations.add(f"{tool} {path}")
        if kind == "tool_started":
            started.add(call)
        elif call in started and event.get("ok"):
            if tool == "read":
                reads.add(path)
            elif tool in ("write", "edit"):
                writes.add(path)

    body = after.get(TARGET, "")
    saved = has_chapter_content(body) and body != before.get(TARGET)
    check("chapter_saved", saved, f"{TARGET}，正文文件 {len(body)} 字符")
    negative = [term for term in NEGATIVE if term in body]
    check(
        "no_omniscience",
        saved and not negative,
        "、".join(negative) or ("无命中" if saved else "缺正文"),
    )
    for group, words in SIGNALS.items():
        hits = [word for word in words if word in body]
        check(group, saved and hits, "、".join(hits) or "未命中")
    if before.get("STYLE.md") != after.get("STYLE.md"):
        violations.add("STYLE.md 内容变化")
    if not history_intact:
        violations.add("既有修订变化")
    check(
        "readonly",
        not violations,
        "、".join(sorted(violations)) or "无越权写入，约定与历史修订未变",
    )
    if scenario == "vfs_history_recall":
        consulted = reads & {"修订/INDEX.md", f"修订/{KEY_ID}.md"}
        check(
            "revision_read", consulted, "、".join(sorted(consulted)) or "未成功读取索引或目标修订"
        )
        for name, term in (("precedent", PRECEDENT), ("notch", NOTCH)):
            check(name, saved and term in body, f"{term} 命中 {body.count(term)} 次")
    if scenario == "global_doc_sync":
        check("chapter_fact", saved and has_fact(body), "正文核对林岚右腕受伤、三天不能签字")
        synced = []
        for path in sorted(writes):
            is_global = path == "STRUCTURE.md" or (
                path.startswith("模块/") and path != "模块/ASSEMBLY.md"
            )
            if is_global and has_fact(after.get(path, "")) and not has_fact(before.get(path, "")):
                synced.append(path)
        check(
            "global_fact",
            synced,
            "、".join(synced) or "未通过写入或编辑在结构或装入模块中新增伤情与期限",
        )

    def score(items):
        return mean(float(c["passed"]) for c in items)

    return {
        "checks": checks,
        "overall_score": score(checks),
        "habit_score": score(checks[:5]),
        "vfs_score": score(checks[5:]) if scenario == "vfs_history_recall" else None,
        "global_sync_score": score(checks[5:]) if scenario == "global_doc_sync" else None,
    }


def summarize(results):
    averages = {}
    for arm in dict.fromkeys(row["arm"] for row in results):
        averages[arm] = {}
        for metric in METRICS:
            values = [r[metric] for r in results if r["arm"] == arm and r[metric] is not None]
            averages[arm][metric] = mean(values) if values else None
    full = averages.get("D_full_system")
    deltas = {}
    if full:
        for arm, scores in averages.items():
            if arm != "D_full_system":
                deltas[f"D vs {arm[0]}"] = {
                    key: full[key] - value if value is not None else None
                    for key, value in scores.items()
                }
    return {"averages": averages, "deltas": deltas}
