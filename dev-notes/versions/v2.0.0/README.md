# v2.0.0 开发日志：评测工作台升级与 Pi 风格 4 工具极简重构

日期：2026-11-21 ~ 2026-12-03。此处是开发记录的版本编号，不表示安装包已发布或运行时版本号已变更。

## 为什么改

1. **早期结构门限与评测盲区（11-21）**：T01 基线中，结构首稿已有 `## 铁律`，却因前面有一级标题被拒绝；同时评测需要覆盖更多真实写作场景，并采集能耗、时长、重试、门控与上下文占用等指标。
2. **工具与门控膨胀（12-03）**：原有工作区装配了 **39 个专用工具**和多层事前登记门控（`set_task_scope` / `register_references` / 候选正文流程等）。真实 T03 测试暴露出明显损耗：仅工具 Schema 就占用 `5,729 tokens`，系统提示 `5,652 tokens`，还要白耗 1 个回合（`41.6s`）登记范围，且 `read_file` 禁止读 `STYLE.md` 导致 0ms 失败。

## 改了什么

### 1. 评测工作台 v2（任务集、可观测性与界面重构）
- **真实任务集扩展**：在 T01/T02 基础上新增贴近真实使用场景的 [t03.json](../../../eval/benchmark/tasks/t03.json)–[t06.json](../../../eval/benchmark/tasks/t06.json)（按全书结构与写作约定起草第 1 章、局部改稿、带前置设定写作、多文件维护）。
- **指标体系与上下文占用**：在 [workbench_metrics.py](../../../eval/benchmark/workbench_metrics.py) 新增耗时分项、Token、回合/重试、工具成功率、门控拦截次数，以及**上下文占用**（`peak_context_tokens`、`final_context_tokens`、`peak_context_ratio`、`context_breakdown`、`context_trimmed_count`），并支持按 `product_version` 横向聚合中位数对比。
- **SSE 实时流与中止控制**：新增 [workbench_live.py](../../../eval/benchmark/workbench_live.py) 与 `/api/runs/{id}/stream`、`/api/runs/{id}/cancel`，运行中实时推送 4 阶段进度条、动态 KPI 与带安全脱敏的内容预览日志，支持随时中止当前回合；并将人工复核中的「理由」设为选填。
- **工作台前端收敛**：[frontend/src/workbench/](../../../frontend/src/workbench/main.tsx) 收敛为**任务与运行**、**版本对比**、**记录与问题** 3 视图，详情页采用顶部 6 项核心 KPI 卡片 + 「更多操作」收拢低频项 + 3 标签页布局。

### 2. Pi 风格 4 工具极简架构（路线 A 两步走）
- **极简 4 工具与系统提示**：新增 [minimal_tools.py](../../../src/hastings/workspace/minimal_tools.py) 与 [minimal.py](../../../src/hastings/prompts/minimal.py)，将写入主路径收口为 4 个通用工具：
  - `read`：列目录、全文检索与分页读取（支持 `STRUCTURE.md`、`STYLE.md`、`正文/*.md`）。
  - `write`：无需事前 `set_task_scope` / `digest` 仪式，直接新建或整篇写入受管文件。
  - `edit`：单处或批量 `edits` 精确匹配局部替换。
  - `version`：支持 `log`、`diff`、`show` 与非破坏性 `restore`（将单文件或全部受管作品文件回滚到指定历史提交，本轮结束仍保留完整 Git 历史）。
- **隐形底层护栏与 Git 全覆**：保留受管路径沙箱、`STYLE.md` 只读保护、`STRUCTURE.md` 预算与首次起草铁律检查，并在 [git.py](../../../src/hastings/workspace/git.py) 将 `STRUCTURE.md` 纳入版本管理，增加 `resolve_commit`、`show_file`、`restore_managed`。
- **第二步大瘦身清理**：重写精简 [agent.py](../../../src/hastings/workspace/agent.py)（由 ~4,500 行降至 586 行），清理 [service.py](../../../src/hastings/workspace/service.py) 与 [prompts/tools.py](../../../src/hastings/prompts/tools.py) 中的候选草稿与 scope 耦合，移除 `story_tools.py`、`story_candidate.py`、`story_drafts.py`、`task_scope.py`、`structure_startup.py`、`prompts/authoring.py` 等废弃模块与对应旧单测；作者前端 [AppHeader.tsx](../../../frontend/src/components/workspace/AppHeader.tsx)、[WritingNavigator.tsx](../../../frontend/src/components/writing/WritingNavigator.tsx)、[WritingLayout.tsx](../../../frontend/src/components/workspace/WritingLayout.tsx) 移除冗余的「模块库」与「让模型补充资料」入口，回归「一纸一笔」。

## T03 实测对比（`deepseek-flash` · 旧版 39 工具 vs 新版 4 工具）

| 指标 | 旧版（39 工具）`b0611ccf` | 新版（4 工具）`600ed2e9` | 变化 |
|---|---:|---:|---|
| 工具 Schema（`tool_tokens`） | 5,729 | **768** | **-86.6%** |
| 系统提示（`system_tokens`） | 5,652 | **2,970** | **-47.5%** |
| 协议开销（`protocol_tokens`） | 544 | **84** | **-84.6%** |
| 模型回合数（`turns`） | 6 回合 | **3 回合** | **-50.0%** |
| 工具调用与成功率 | 6 次 · 83.3%（`read_file` 失败） | **2 次 · 100%** | **零失败** |
| 输入 Token（`input_tokens`） | 4,277 | **3,870** | -9.5% |

正文质量方面，新版一次性完整写齐结构要求的 6 处必用地形与章末门厅迎客钩子，未提前泄露第 2 章晚饭冲突，并如实报告字数（2,821 字符，报「约 2800 字」）。

## 验证与索引

- 评测运行档案与版本对比留在本机 `eval/data/workbench/`，[T01 评测日志与证据索引](../../../eval/benchmark/t01-regression-log.md) 记录早期基线，[workbench.md](../../../eval/benchmark/workbench.md) 说明工作台使用方式。
- 代码精简与重构后通过后端最小工具/评测/核心工作区单测、Ruff 静态检查、作者前端与工作台构建及 Playwright E2E 验证。
