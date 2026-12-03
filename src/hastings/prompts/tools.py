"""模型连接探测与只读检查工具的精简说明。"""

from __future__ import annotations

import json
from collections.abc import Sequence

__all__ = [
    "PROBE_ECHO_PARAM_DESCRIPTION",
    "PROBE_TOOL_DESCRIPTION",
    "REVIEW_PARAMETERS_REQUIREMENT_PARAM_DESCRIPTION",
    "REVIEW_TARGET_PATHS_PARAM_DESCRIPTION",
    "REVIEW_UNCOVERED_PARAM_DESCRIPTION",
    "SAVE_REVIEW_REPORT_GUIDELINES",
    "save_review_report_description",
]

PROBE_TOOL_DESCRIPTION = "连接测试用的固定工具：无论收到什么参数，都返回 pong。"
PROBE_ECHO_PARAM_DESCRIPTION = "任意字符串"

REVIEW_TARGET_PATHS_PARAM_DESCRIPTION = "本轮允许的检查目标；参考文件不放入此列表"
REVIEW_PARAMETERS_REQUIREMENT_PARAM_DESCRIPTION = "作者的检查要求（原话或摘要）"
REVIEW_UNCOVERED_PARAM_DESCRIPTION = "没有覆盖到的部分；状态为 incomplete 时必填"

SAVE_REVIEW_REPORT_GUIDELINES = (
    "先读完目标再判断；每条问题至少一处原文证据，跨文件冲突列双方出处。",
    "没读完或来源不可用时用 incomplete，并写明未覆盖的部分。",
)


def save_review_report_description(review_targets: Sequence[str]) -> str:
    """检查报告工具的描述；本轮有允许目标时追加一份并列的目标清单。"""
    base = (
        "发布这一轮的检查报告：目标、状态、问题与未覆盖部分。"
        "每条问题都要引用实际读到的原文；没读完就报告为未完成。"
        "target_paths 仅填写本轮检查目标，参考文件只作为 evidence。"
    )
    if not review_targets:
        return base
    return base + f"本轮允许的目标：{json.dumps(list(review_targets), ensure_ascii=False)}。"
