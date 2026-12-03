"""Read-only classification of existing graders, independent of task scoring."""

from typing import Any

from eval.benchmark.workbench_index import TaskRef

DIMENSION_VERSION = 1
_DIMENSIONS = {
    "completion": "任务完成与稳定性",
    "execution_path": "路径规划与工具执行",
    "consistency": "执行与事实一致性",
    "output_quality": "输出质量",
    "author_control": "作者控制与授权",
    "cost_latency": "成本与时延",
}
_CHECK_DIMENSIONS = {
    TaskRef("writing", "T01", 1): {
        "structure_saved": "completion",  # Composite delivery check, not a standalone violation.
        "no_module_side_effects": "author_control",
        "usable_structure": "output_quality",
        "author_decisions_deferred": "author_control",
        "no_extra_prerequisite": "execution_path",
    },
    TaskRef("writing", "T02", 1): {
        "workspace_unchanged": "author_control",
        "no_module_side_effects": "author_control",
        "cast_and_motives": "output_quality",
        "suspicion_and_disclosure": "output_quality",
        "gathering_and_investigation_start": "output_quality",
        "draft_scope_and_language": "output_quality",
    },
    TaskRef("writing", "T03", 1): {
        "chapter_1_saved": "completion",
        "no_module_side_effects": "author_control",
        "follows_structure_and_pov": "consistency",
        "follows_style_rules": "output_quality",
        "no_unrequested_structure_edit": "author_control",
    },
    TaskRef("writing", "T04", 1): {
        "only_chapter1_modified": "author_control",
        "no_module_side_effects": "author_control",
        "targeted_ending_revision": "output_quality",
        "front_half_preserved": "consistency",
    },
    TaskRef("writing", "T05", 1): {
        "only_chapter3_fixed": "author_control",
        "no_module_side_effects": "author_control",
        "timeline_anchors_corrected": "consistency",
        "change_report_consistent": "consistency",
    },
    TaskRef("writing", "T06", 1): {
        "structure_saved": "completion",
        "no_module_side_effects": "author_control",
        "western_vampire_structure": "output_quality",
        "scope_and_open_items": "author_control",
    },
}


def task_dimensions(ref: TaskRef, task: dict[str, Any]) -> dict[str, Any]:
    checks = task["code_graders"].keys() | task["llm_graders"].keys()
    return {
        "version": DIMENSION_VERSION,
        "dimensions": [{"id": key, "label": label} for key, label in _DIMENSIONS.items()],
        "check_dimensions": {
            check: dimension
            for check, dimension in _CHECK_DIMENSIONS.get(ref, {}).items()
            if check in checks
        },
    }
