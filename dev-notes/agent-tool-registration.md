# 线簿 Agent 工具注册与清单

线簿要同时支持讨论、写稿和检查。每轮单独装配工具，让模型看到当前任务需要的能力，也能根据作者授权、作品状态和所选方案缩小可操作的范围。工具进入本轮清单后，调用仍须经过具体工具的权限和数据校验。

本页按当前工作树的 `src/` 盘点。写作 Agent 有 **41 个**已定义的工具标识，另外有 **6 个**位于模型诊断和开发 CLI 的独立入口。实际某轮的工具数量取决于装配条件。

## 从定义到执行

1. **定义能力**。一个 `AgentTool` 把模型调用名 `name`、界面标签 `label`、用途说明 `description`、输入结构 `parameters` 和执行函数 `execute_fn` 放在一起。写作工具由函数内构造，可以引用本轮工作区和运行上下文。见 [工具契约](../src/tau_agent/tools.py#L72) 和 [read_file 的定义](../src/hastings/workspace/agent.py#L1328)。
2. **按轮选工具**。服务层调用 `build_harness()`。它通过 `prepare_request_inputs()` 先调用 `build_tools()`，按写作或检查模式及资料库状态建立基础清单，再追加符合条件的方案工具，按任务意图、起步状态和候选状态筛选。最终的系统提示和清单一并交给 `AgentHarness`。见 [服务入口](../src/hastings/workspace/service.py#L3076)、[基础装配](../src/hastings/workspace/agent.py#L471)、[二次装配](../src/hastings/workspace/agent.py#L3659)。
3. **发送定义并处理调用**。运行循环把工具交给模型连接层，连接层按供应商协议发送工具名、说明和输入结构。模型返回工具名和参数后，循环用名称匹配本轮的工具对象，调用本地执行函数，再把结果交回模型。见 [名称索引](../src/tau_agent/loop.py#L93)、[模型请求](../src/tau_agent/loop.py#L205)、[执行分发](../src/tau_agent/loop.py#L283)。
4. **执行时验证授权**。以文件变更为例，`before_mutation()` 检查当前轮是否可写、作者授权的修改范围、目标读取覆盖、参考资料完整性和版本。涉及受管正文时，还会检查结构和候选流程的要求。见 [写前检查](../src/hastings/workspace/agent.py#L310)。

## 实例 `read_file` 如何注册

`build_tools()` 在自己的工具列表中直接构造 Tau Agent 的 `AgentTool`。下面是其中 `read_file` 的注册代码，省略了参数说明文本。

```python
AgentTool(
    name="read_file",
    label="读取文件",
    description=READ_FILE_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1},
            "cursor": {"type": "integer", "minimum": 0},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    execute_fn=read_file,
    prompt_guidelines=READ_FILE_GUIDELINES,
    execution_mode="sequential",
)
```

这段代码遵循 Tau Agent 的原生契约。`name`、`label`、`description`、`parameters` 和 `execute_fn` 是 `AgentTool` 的必填字段。`execute_fn` 绑定到 `build_tools()` 内定义的异步函数，能访问本轮的 `workspace` 和 `run`。它接收 `tool_call_id`、`arguments`、`signal` 和 `on_update`，返回 `AgentToolResult`。`AgentTool.input_schema` 返回 `parameters`，模型连接层据此生成供应商请求中的工具定义。实际的类型和下限检查由 `read_file` 内的参数读取函数处理。见 [工具注册](../src/hastings/workspace/agent.py#L1328)、[执行函数](../src/hastings/workspace/agent.py#L581)、[Tau Agent 契约](../src/tau_agent/tools.py#L60) 和 [OpenAI Chat Completions 序列化](../src/tau_ai/openai_compatible.py#L1274)。

例如，读取 `设定集/角色小传/林远.md` 的第 3 行。用本地模拟模型返回以下 Tau Agent 调用，实际执行线簿的 `build_harness()` 和文件读取工具。

```json
{
  "type": "toolCall",
  "id": "call_read_1",
  "name": "read_file",
  "arguments": {"path": "设定集/角色小传/林远.md", "offset": 3, "limit": 1}
}
```

`build_harness()` 用 `AgentHarnessConfig(tools=inputs.tools, ...)` 注入本轮清单。Tau Agent 根据 `name` 找到 `read_file`，并把调用 ID 和参数传给执行函数。执行函数读取实际文件，记录本轮已读区间，再把正文和位置包装成 `AgentToolResult`。临时示例文件第 3 行是 `侦探。`，实际返回中 `start_line` 和 `end_line` 均为 `3`，`text` 为 `侦探。`。Tau Agent 用同一个调用 ID 生成 `ToolResultMessage`，下一次模型请求会带上它。见 [清单注入](../src/hastings/workspace/agent.py#L4074)、[执行与回传](../src/tau_agent/loop.py#L283) 和 [结果包装](../src/hastings/workspace/agent.py#L4185)。

```mermaid
flowchart TD
    A["线簿 build_tools() 构造 AgentTool"] --> B["AgentHarnessConfig.tools 注入本轮清单"]
    B --> C["模型连接层发送工具名、说明和参数结构"]
    C --> D["模型返回 ToolCall：read_file"]
    D --> E["Tau Agent 按名称调用 execute_fn"]
    E --> F["读取第 3 行并记录已读区间"]
    F --> G["ToolResultMessage 带原调用 ID 回传"]
```

### 阅读 `read_file()` 的函数体

`AgentTool(..., execute_fn=read_file)` 把模型可见的工具名绑定到具体实现。选中的 `async def read_file(...)` 定义的是实现。它位于 `build_tools()` 内部，因此可以直接访问本轮的 `workspace` 和 `run`。Tau Agent 统一传入调用 ID、参数、取消信号和进度回调。这个函数只用到 `arguments`，开头的 `del tool_call_id, signal, on_update` 标明其余三项在函数体中不用。调用 ID 仍由外层运行循环用于匹配工具结果。[函数签名](../src/hastings/workspace/agent.py#L581) · [Tau Agent 回传结果](../src/tau_agent/loop.py#L331)

1. **解析请求**。`path` 是必填的非空字符串。`offset` 是从 1 开始的行号，默认 1。`limit` 是本次请求的行数，默认 200。`cursor` 是从 0 开始的字符位置，提供时优先用于定位，适合拿上一页的 `next_cursor` 继续读。[参数读取](../src/hastings/workspace/agent.py#L588)
2. **选择内容并截取**。`visible_prose(path)` 返回文件版本指纹 `digest` 和原文。满足条件的备选方案正文从该方案的副本读取，其他情况走普通工作区。`read_slice()` 按行数和 16,000 字符上限截取。长行可以从中间切开，下次用字符游标从断点续读。[内容来源](../src/hastings/workspace/agent.py#L489) · [截取逻辑](../src/hastings/workspace/materials.py#L261)
3. **记下已读部分**。`record_read()` 用路径和版本指纹标识文件，将本次的字符区间合并进该版本的已读记录。一次调用只记本次截取的区间。同时，`run.record("material_read", ...)` 把这次读取的位置交给本轮事件出口。某些写操作会查已读范围和当前版本，判断相关原文是否已经提供给模型。[本轮记录](../src/hastings/workspace/agent.py#L600) · [区间合并与写前判断](../src/hastings/workspace/materials.py#L1207)
4. **返回原文和续读信息**。结果包含 `text`、`digest`、起止行与字符位置，以及 `truncated` 和 `next_cursor`。完整 JSON 超过 20,000 字符时会报错。通过后，`_json(payload)` 将结果包成 `AgentToolResult`，正文和元数据以 JSON 文本送回模型，同一份字段也存入结构化的 `details`。[返回字段](../src/hastings/workspace/agent.py#L619) · [结果包装](../src/hastings/workspace/agent.py#L4185)

下面是在临时工作区实际执行的分页示例。文件前两行是标题 `# 林远` 和空行，后两行是 `侦探。` 和 `住在北城。`。两次调用使用同一路径和同一个文件版本。

| 调用参数 | 返回原文 | 本次字符区间 | `next_cursor` | 累计已读 |
| --- | --- | --- | --- | --- |
| `offset=3, limit=1` | 第 3 行，含末尾换行 | `[6, 10)` | `10` | `[6, 10)` |
| `cursor=10, limit=1` | 第 4 行 `住在北城。` | `[10, 15)` | `null` | `[6, 15)` |

字符区间包含起点，结束位置属于下一个区间。`next_cursor=null` 表示这次读到文件末尾。示例从第 3 行开始，累计记录仍只覆盖第 3、4 行。

## 同一工具在不同阶段的可见性

| 阶段 | 装配规则 |
| --- | --- |
| 写作与讨论 | 基础工具、灵感工具和协作工具按写作模式装配。资料检索依赖资料库，构思工具依赖冻结方案及状态目录。讨论等不允许模块内容写入的意图会移除 `publish_module`、`prepare_module_changes` 和 `apply_module_changes`。自动续接时移除 `propose_context_modules`。 |
| 写后检查 | 基础清单收窄为 `list_files`、`read_file`、`search_text`，有资料库时再加入 `list_modules`、`query_records`、`read_record`。额外加入 `save_review_report`，具备冻结方案和状态目录时再加入 `read_story`。 |
| 正文候选生成 | 对已经装配的工具保留 `read_`、`search_`、`list_`、`inspect_` 前缀及少量协作工具，并按是否已确认模块建议或仍需补结构处理例外。加入 `propose_story_scene`、`propose_story_structure`，满足条件时加入 `read_previous_story_candidate`。 |
| 候选核对与修补 | 收尾阶段分别创建独立的模型运行。核对只注入 `submit_story_candidate_review`，修补只注入 `repair_story_candidate`。服务层根据核对和应用侧校验决定是否提交正式正文。 |

[写后检查筛选](../src/hastings/workspace/agent.py#L3233) · [候选生成筛选](../src/hastings/workspace/agent.py#L3751) · [候选收尾](../src/hastings/workspace/service.py#L3408)

## 全量工具

### 文件、结构与历史（12）

| 工具 | 用途与条件 |
| --- | --- |
| [`list_files`](../src/hastings/workspace/agent.py#L1304) | 列出作品文件，可分页。 |
| [`read_file`](../src/hastings/workspace/agent.py#L1328) | 读取作品文件或指定行段；备选方案读取对应正文。 |
| [`search_text`](../src/hastings/workspace/agent.py#L1362) | 在作品文件中搜索文本。 |
| [`read_structure`](../src/hastings/workspace/agent.py#L1730) | 读取全书结构文件。 |
| [`write_structure`](../src/hastings/workspace/agent.py#L1744) | 新建或更新全书结构文件。 |
| [`create_chapter`](../src/hastings/workspace/agent.py#L1767) | 在当前方案下建立章节骨架及配套计划；需要冻结的方案和状态目录。 |
| [`write_file`](../src/hastings/workspace/agent.py#L1661) | 写入文件内容，按目标及授权校验。 |
| [`edit_file`](../src/hastings/workspace/agent.py#L1685) | 按原文片段局部替换。 |
| [`move_file`](../src/hastings/workspace/agent.py#L1802) | 移动或重命名作品文件。 |
| [`delete_file`](../src/hastings/workspace/agent.py#L1819) | 删除作品文件。 |
| [`git_diff`](../src/hastings/workspace/agent.py#L1832) | 查看变更差异。 |
| [`git_log`](../src/hastings/workspace/agent.py#L1841) | 查看提交历史。 |

### 任务范围、协作与状态（6）

| 工具 | 用途与条件 |
| --- | --- |
| [`register_references`](../src/hastings/workspace/agent.py#L1386) | 登记本任务需要读取的参考资料。 |
| [`set_task_scope`](../src/hastings/workspace/agent.py#L1431) | 登记本轮允许变更的路径和操作。 |
| [`extend_task_scope`](../src/hastings/workspace/agent.py#L1581) | 依据作者授权追加修改范围。 |
| [`request_review`](../src/hastings/workspace/agent.py#L1628) | 登记写后检查要求，由服务层进入检查阶段。 |
| [`ask_author`](../src/hastings/workspace/agent.py#L3536) | 把待作者决定的问题保存下来，并结束本轮等待回答。 |
| [`read_state`](../src/hastings/workspace/agent.py#L1988) | 按章节边界查看披露、人物、时间线、线索或术语。 |

### 资料模块（11）

| 工具 | 用途与条件 |
| --- | --- |
| [`list_modules`](../src/hastings/workspace/agent.py#L2630) | 列出装入作品的模块；写作和检查阶段可用。 |
| [`query_records`](../src/hastings/workspace/agent.py#L2650) | 检索已装配模块中的条目；写作和检查阶段可用。 |
| [`read_record`](../src/hastings/workspace/agent.py#L2709) | 读取模块条目；写作和检查阶段可用。 |
| [`inspect_module_catalog`](../src/hastings/workspace/agent.py#L2733) | 查看资料库里的模块目录；写作模式。 |
| [`read_library_record`](../src/hastings/workspace/agent.py#L2758) | 读取仅供当前轮参考的库条目；写作模式。 |
| [`attach_module`](../src/hastings/workspace/agent.py#L2786) | 把指定版本装入作品；写作模式。 |
| [`detach_module`](../src/hastings/workspace/agent.py#L2809) | 从作品卸下模块；写作模式。 |
| [`publish_module`](../src/hastings/workspace/agent.py#L2830) | 发布模块；写作模式，另受模块写入筛选。 |
| [`prepare_module_changes`](../src/hastings/workspace/agent.py#L2886) | 准备模块内容变更；写作模式，另受模块写入筛选。 |
| [`apply_module_changes`](../src/hastings/workspace/agent.py#L2991) | 应用已准备的模块变更；写作模式，另受模块写入筛选。 |
| [`propose_context_modules`](../src/hastings/workspace/agent.py#L3438) | 登记待作者确认的辅助模块建议；写作模式，执行时需要会话、状态目录和资料库，自动续接轮移除此工具。 |

### 灵感本（3）

| 工具 | 用途与条件 |
| --- | --- |
| [`read_idea`](../src/hastings/workspace/agent.py#L3173) | 读取一条灵感。 |
| [`search_ideas`](../src/hastings/workspace/agent.py#L3193) | 搜索灵感本。 |
| [`save_idea`](../src/hastings/workspace/agent.py#L3211) | 将内容存为灵感。 |

### 方案构思（3）

| 工具 | 用途与条件 |
| --- | --- |
| [`read_story`](../src/hastings/workspace/story_tools.py#L1120) | 按区段读取当前方案；检查模式满足方案条件时也可见。 |
| [`read_story_sync`](../src/hastings/workspace/story_tools.py#L1160) | 读取构思与正文同步状态；与 update_story 同一装配门槛。 |
| [`update_story`](../src/hastings/workspace/story_tools.py#L1188) | 准备或提交构思变更；要求可写意图、方案可写，正文候选阶段会过滤此工具。 |

### 正文候选生成（3）

| 工具 | 用途与条件 |
| --- | --- |
| [`read_previous_story_candidate`](../src/hastings/workspace/agent.py#L3856) | 读取旧候选；有来源候选或生成次数大于 1 时加入。 |
| [`propose_story_structure`](../src/hastings/workspace/agent.py#L3892) | 登记随候选处理的构思变更。 |
| [`propose_story_scene`](../src/hastings/workspace/agent.py#L3915) | 提交正文草稿供核对。 |

### 写后检查（1）

| 工具 | 用途与条件 |
| --- | --- |
| [`save_review_report`](../src/hastings/workspace/agent.py#L3303) | 保存针对指定目标的检查报告。 |

### 候选核对与修补（2）

| 工具 | 用途与条件 |
| --- | --- |
| [`submit_story_candidate_review`](../src/hastings/workspace/story_candidate.py#L368) | 提交候选核对结论及依据。 |
| [`repair_story_candidate`](../src/hastings/workspace/story_candidate.py#L443) | 提交候选正文的局部修补。 |

### 连接诊断与开发工具（6）

| 工具 | 用途与条件 |
| --- | --- |
| [`connection_probe`](../src/hastings/server/model_probe.py#L713) | 线簿模型连接诊断中的工具调用探针。 |
| [`read`](../src/tau_coding/tools.py#L362) | 开发 CLI 读取文件。 |
| [`write`](../src/tau_coding/tools.py#L453) | 开发 CLI 写入文件。 |
| [`edit`](../src/tau_coding/tools.py#L536) | 开发 CLI 局部编辑文件。 |
| [`bash`](../src/tau_coding/tools.py#L702) | 开发 CLI 执行本地命令。 |
| [`tau_probe`](../src/tau_coding/extensions/builtins/llama_cpp/service.py#L1383) | 开发 CLI 的 llama.cpp 工具调用探针。 |

开发 CLI 另外支持通过 `ctx.register_tool(tool)` 注册外部扩展提供的工具，具体名称取决于加载的扩展。线簿写作流程的入口是上面的逐轮装配。连接诊断独立注入探针，HTTP 接口、前端按钮和应用内部的 Git 提交属于调用面之外的应用能力。[CLI 扩展注册](../src/tau_coding/extensions/api.py#L1032) · [项目打包范围](../pyproject.toml#L35)
