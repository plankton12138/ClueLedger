# 线簿的提示词设计

线簿把**任务规则、作品材料和写入条件**分开处理。讨论构思时，模型需要知道作者的计划。检查正文时，判断必须能回到已保存的原文。模拟试读时，提前提供真相会让读者反馈失去意义。应用因此按任务决定给模型哪些信息和工具，并在接收结果时检查权限、版本或输出格式。

## 提示词在哪里

| 要看的内容 | 代码入口 |
| --- | --- |
| 写作伙伴的基本行为、讨论与修改的区别、构思和候选规则 | [authoring.py](C:/Projects/Agent/myagent/src/hastings/prompts/authoring.py:13) |
| 只读检查与证据要求 | [reviewing.py](C:/Projects/Agent/myagent/src/hastings/prompts/reviewing.py:7) |
| 试读身份与固定问题 | [reading.py](C:/Projects/Agent/myagent/src/hastings/prompts/reading.py:8) |
| 章节起草、续写与自查格式 | [self_check.py](C:/Projects/Agent/myagent/src/hastings/prompts/self_check.py:34) |
| 工具说明、上下文分区措辞、构思事实的呈现 | [tools.py](C:/Projects/Agent/myagent/src/hastings/prompts/tools.py) · [sections.py](C:/Projects/Agent/myagent/src/hastings/prompts/sections.py) · [story.py](C:/Projects/Agent/myagent/src/hastings/prompts/story.py) |
| 对话摘要、连接测试、生成中继续与插话 | [tasks.py](C:/Projects/Agent/myagent/src/hastings/prompts/tasks.py) |

一些专项提示放在使用它们的业务代码中，例如空作品起步和结构起草、标题与灵感辅助、改稿归纳和章节索引。 [structure_startup.py](C:/Projects/Agent/myagent/src/hastings/workspace/structure_startup.py:76) · [creative_assist.py](C:/Projects/Agent/myagent/src/hastings/workspace/creative_assist.py:391) · [revision_analysis.py](C:/Projects/Agent/myagent/src/hastings/workspace/revision_analysis.py:489) · [story_index_jobs.py](C:/Projects/Agent/myagent/src/hastings/workspace/story_index_jobs.py:192)

## 一次对话实际发给模型什么

1. **选任务规则。** 工作台为写作和检查选择不同的系统提示。随后根据作品和任务状态追加起步、构思或候选正文要求。 [agent.py](C:/Projects/Agent/myagent/src/hastings/workspace/agent.py:3555) · [prepare_request_inputs](C:/Projects/Agent/myagent/src/hastings/workspace/agent.py:3645)
2. **装入本轮材料。** 按需加入全书结构 `STRUCTURE.md`、作者的 `STYLE.md`、正文台账、模块目录、选中的材料和人物状态等。全书结构及铁律给出作品方向和约束，台账提供已写事实。资料过多时，部分分区可以省略或保留读取入口，必需分区超预算时会报错。按需读取节省输入，也可能增加工具往返。 [service.py](C:/Projects/Agent/myagent/src/hastings/workspace/service.py:2967) · [context.py](C:/Projects/Agent/myagent/src/hastings/workspace/context.py:311) · [assembly.py](C:/Projects/Agent/myagent/src/hastings/workspace/assembly.py:223)
3. **同时发送消息和工具。** 当前作者请求和可回放的对话历史走消息列表，工具名称、说明和参数随工具定义发送。应用记录的执行事实单独进入上下文，让模型能区分「助手说要修改」和「工具已成功修改」。 [service.py](C:/Projects/Agent/myagent/src/hastings/workspace/service.py:3009) · [AgentHarness 配置](C:/Projects/Agent/myagent/src/hastings/workspace/agent.py:4059) · [工具序列化示例](C:/Projects/Agent/myagent/src/tau_ai/openai_compatible.py:1274)

例如「只改第二章里这句，其余不变」，提示词让模型先读取原文、登记修改范围，再提交局部替换。写入工具还会核对范围、读取前提和版本。改动写作提示的措辞，会改变模型收到的指引。要改变允许写入的范围，需要看工具的检查代码。 [写作规则](C:/Projects/Agent/myagent/src/hastings/prompts/authoring.py:94) · [写前检查](C:/Projects/Agent/myagent/src/hastings/workspace/agent.py:310)

## 三条容易混淆的路径

- **检查正文**走只读检查规则。报告需要路径、版本、区间和原文引文。材料没读全时，报告要说明未覆盖范围。 [reviewing.py](C:/Projects/Agent/myagent/src/hastings/prompts/reviewing.py:7)
- **试读**走独立请求。应用只给截止位置内的可见材料和固定问题，发送前再检查隐藏内容是否混入。工具、作者讨论和对话摘要都不进入这次调用。 [service.py](C:/Projects/Agent/myagent/src/hastings/workspace/service.py:2744) · [story_context.py](C:/Projects/Agent/myagent/src/hastings/workspace/story_context.py:870)
- **起草／续写辅助接口**用独立的系统提示和用户提示，不带工具。应用先对台账并把缺章改派结论写入提示，再提供结构、写作约定、正文末尾、选段与补充要求。生成结果进入候选。代码从最后一个 `### 自查` 分隔正文，识别「必发生」「铁律」「读者」三类内容，缺项则标记候选失败。正式保存另走章节接口。 [提示词装配](C:/Projects/Agent/myagent/src/hastings/workspace/creative_assist.py:273) · [模型调用与候选检查](C:/Projects/Agent/myagent/src/hastings/workspace/creative_assist.py:171) · [保存接口](C:/Projects/Agent/myagent/src/hastings/workspace/story_api.py:332)

## 当前实现中的两个细节

- 三层自查是模型自检。解析器检查三类内容是否存在，不能据此断定每条创作约束都已满足。代码里的 `_SELF_CHECK_REQUIREMENT` 定义了更详细的逐层要求，但当前 `prose_draft_user_prompt()` 没有拼入这段常量。 [self_check.py](C:/Projects/Agent/myagent/src/hastings/prompts/self_check.py:47)
- 历史探针里的第四层「线索核对」属于暂缓的章节线索登记功能。看当前起草提示时以运行代码为准。 [v1.3 状态](C:/Projects/Agent/myagent/dev-notes/versions/versions/v1.3/README.md:3)
