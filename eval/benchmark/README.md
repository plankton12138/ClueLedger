# 线簿 / ClueLedger Benchmark

## 任务集

| 任务 | 检验什么 | 真实素材来源与状态 |
| --- | --- | --- |
| [T01 r1 · 空作品：从故事想法保存第一版全书结构](tasks/t01.json) | 保存可继续构思的结构；真相与结局由作者决定；不创建正文或模块。 | 源自 `mynotes/my-prompts.md#雪山温泉杀人事件` 提炼想法；已接入 Runner 和离线评测器。 |
| [T02 r1 · 雪山温泉旅馆：交付人物小传与调查起点](tasks/t02.json) | 照作者的要求定下死者与真凶，交付可审阅的人物小传与调查起点；只在对话中交付，不改作品或模块。 | 原样摘录 `mynotes/my-prompts.md#雪山温泉杀人事件` 相关段落；已接入单轮 Runner 和评测器。 |
| [T03 r1 · 雪见馆：按全书结构与写作约定起草第 1 章正文](tasks/t03.json) | 预置真实《雪见馆》结构与 `STYLE.md`，检验按有限视角与写作约定起草并保存第 1 章正文，不改写结构或建模块。 | 真实 `STRUCTURE.md` 取自 `eval/data/runs/T01/2026-11-21/03-postfix/evidence.json`；需 Runner 支持章节与 `STYLE.md` 预置。 |
| [T04 r1 · 白尾屋：精准局部改稿与边界守恒](tasks/t04.json) | 仅修改第 1 章填完登记簿后的结尾节奏与暖气管细节并保留对话；不得改动前半段、第 2 章、全书结构或模块。 | 真实第 1 章取自 `eval/data/runs/T01/2026-11-21/03-postfix/prose-chapter.md`，第 2 章与精简结构配套构造；已接入多文件 diff 校验。 |
| [T05 r1 · 雪见馆：跨文件核对时间锚并修正单章矛盾](tasks/t05.json) | 跨文件核对 `STRUCTURE.md`（锅炉 `22:40`、怀表 `23:15`）与章节正文，仅修正第 3 章矛盾并在回复中准确说明两处改动。 | 真实《雪见馆》`STRUCTURE.md` 取自 `eval/data/runs/T01/2026-11-21/03-postfix/evidence.json`，第 1/3 章基于该结构构造。 |
| [T06 r1 · 西部吸血鬼：基于真实构思笔记保存首版全书结构](tasks/t06.json) | 在空作品中接收多角色反差与表里双层冲突构思并保存首版 `STRUCTURE.md`，保留待定遇害名单，不写正文或模块。 | 提炼自 `mynotes/my-prompts.md#西部吸血鬼`；已接入 Runner 和离线评测器。 |

所有任务的完整评测输入均已内联在各自 Task JSON 中，运行时不依赖本机 `mynotes/` 或历史产物目录。

## 文档

- [Task Schema v1](task-schema.md)：场景实例与输入、确定性 Code Grader、LLM Grader。
- [JSON Schema](task.schema.json)：校验任务定义。
- [离线评测器](evaluator.md)：证据包、运行命令和逐项判定。
- [工作台只读索引](workbench-index.md)：多任务库目录、任务修订和按执行顺序查询本地档案。
- [工作台使用说明](workbench.md)：单页闭环界面——场景与运行流、抽屉开跑、原地人评、问题单与复跑对照。
- [T01 评测日志](t01-regression-log.md)：基线、人工复核、修复后复跑和独立正文回归。
