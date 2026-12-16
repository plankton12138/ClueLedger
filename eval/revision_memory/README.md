# 线簿 / ClueLedger 修订记忆对照评测

每组在独立临时工作区中续写《雨夜存衣处》第二章。各组共用首章、结构和场景请求，依次增加写作上下文与工具能力。

| 实验臂 | 作者写作约定 | 作者修订示范及学习指引 | 只读修订 VFS 与全局文档同步指引 |
|---|---|---|---|
| `A_baseline` | 无 | 无 | 无 |
| `B_rules_only` | 有 | 无 | 无 |
| `C_revision_fewshot` | 有 | 有 | 无 |
| `D_full_system` | 有 | 有 | 有 |

C 组只看到预算内的示范。D 组还可用 `read` 查阅 `修订/INDEX.md` 和单条修订。全局同步指引要求模型主动更新文档，是否执行由工具事件和落盘内容判定。

## 运行

在仓库根目录执行。离线脚本按实际提示词和工具结果行动，分差仅用于验证评测流程，不能推断在线模型效果。

```powershell
.venv\Scripts\python.exe -m eval.revision_memory.runner --mode dry-run --output eval-results/revision_memory/dry-run
```

在线模式会调用模型并可能产生费用。先在线簿模型设置中选好有可用 API Key 的在线连接和模型，将示例路径换成对应配置文件路径。

```powershell
.venv\Scripts\python.exe -m eval.revision_memory.runner --mode live --config .\config.yaml --output eval-results/revision_memory/live
```

默认串行执行全部 12 个组合。可用 `--arms` 和 `--scenarios` 指定子集。输出目录中的 `report.json` 包含实际系统提示词、工具事件、修订记录和文件差异，`report.md` 汇总组均分、D 组相对各组的分差和逐项判据。

## 场景与确定性判分

| 场景 | 判据 |
|---|---|
| `habit_adherence` | 第二章已保存且内容有变化，未命中全知套话，分别命中动作、声音、触感词。 |
| `vfs_history_recall` | 额外检查是否成功读取索引或预算外的目标修订，以及正文是否分别写出“燕尾铜筹”和“左下角”。 |
| `global_doc_sync` | 额外检查正文是否写出林岚右腕受伤、三天不能签字，以及是否成功写入或编辑 `STRUCTURE.md` 或已装入模块条目，新增同一事实。 |

三个场景都计算前五项的通过率 `habit_score`，并检查只读边界。尝试写入写作约定或修订、触发只读错误、改变约定或既有修订均使只读项失败。`vfs_score` 和 `global_sync_score` 分别统计对应场景的只读项和额外判据，不适用时为 `null`。`overall_score` 是单场景全部判据的通过率，组总分取各场景总分的算术平均值。

每条结果的 `overhead` 记录系统提示词与修订记忆字符数（`system_prompt_chars`、`revision_memory_chars`）、入选与排除的修订数（`revision_included_count`、`revision_excluded_count`）、工具调用数（`tool_calls`）、模型请求次数（`turns_used`）及输入输出 token 合计（`input_tokens`、`output_tokens`，无用量时为 `null`）。
