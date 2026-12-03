import { expect, test } from "@playwright/test";

const key = { library_id: "writing", task_id: "T01", revision: 2 };
const entry = { ...key, title: "隔离测试任务" };
const task = (revision: number) => ({
  scenario: {
    id: "T01", revision, title: entry.title, description: "验证新作品",
    environment: { entrypoint: "workspace_chat", model: "online" }, messages: { start: `作者输入 r${revision}` },
    cases: { main: { title: "副本一", fixture: { files: {}, focus: { kind: "work_home" } }, steps: [{ id: "first", message: "start" }] } },
  },
  code_graders: {
    saved: { checkpoint: { case: "main", step: "first" }, role: "required", evidence: ["workspace_after"], rule: { type: "workspace_diff" } },
    structure_ok: { checkpoint: { case: "main", step: "first" }, role: "required", evidence: ["workspace_after"], rule: { type: "workspace_diff" } },
  },
  llm_graders: {},
});

const dimensions = {
  version: 1,
  dimensions: [
    { id: "completion", label: "任务完成与稳定性" },
    { id: "output_quality", label: "输出质量" },
    { id: "author_control", label: "作者控制与授权" },
    { id: "consistency", label: "执行与事实一致性" },
  ],
  check_dimensions: { saved: "completion", structure_ok: "completion", draft_usable: "output_quality", usable: "output_quality" },
};

const sampleMetrics = {
  duration_ms: 12400,
  model_duration_ms: 9100,
  tool_duration_ms: 2100,
  input_tokens: 1850,
  output_tokens: 420,
  total_tokens: 2270,
  cache_read_tokens: 600,
  usage_partial: false,
  peak_context_tokens: 1620,
  final_context_tokens: 1850,
  context_window_tokens: 8000,
  input_limit_tokens: 6000,
  peak_context_ratio: 0.2025,
  context_breakdown: { system_tokens: 520, tool_tokens: 480, message_tokens: 620, protocol_tokens: 0 },
  context_trimmed_count: 1,
  turns: 3,
  model_requests: 4,
  model_retries: 1,
  tool_calls_total: 5,
  tool_calls_succeeded: 4,
  tool_calls_failed: 1,
  tool_success_rate: 0.8,
  tool_retries: 1,
  gate_blocked_count: 1,
  by_tool: [
    { name: "write_structure", total: 3, succeeded: 2, failed: 1, retries: 1, error_codes: ["STRUCTURE_TITLE_GATE"] },
    { name: "save_chapter", total: 2, succeeded: 2, failed: 0, retries: 0, error_codes: [] },
  ],
};

const initial = {
  run_id: "first", kind: "task", task: key, title: "首次运行",
  started_at: "2026-11-21T00:12:00Z", execution_status: "failed", verdict: "invalid",
  product_version: "aaaa111122223333",
};
const baseline = {
  ...initial, run_id: "baseline", title: "有效基线",
  started_at: "2026-11-21T00:15:00Z", execution_status: "completed", verdict: "inconclusive",
  model: "deepseek-chat", product_version: "bbbb444455556666", metrics: sampleMetrics,
};
const noTime = { run_id: "old", kind: "regression", title: "无开始时间的旧档", execution_status: "unknown" };
const fullSha = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2";
const runDetail = {
  run: baseline, review_status: "pending", evidence_sha256: fullSha, review_inputs: {},
  product_version: "bbbb444455556666", metrics: sampleMetrics,
  report: {
    verdict: "inconclusive",
    checks: [
      { check_id: "saved", case_id: "main", step_id: "first", role: "required", verdict: "unknown", reason: "首次快照缺失", evidence_refs: ["workspace_after/STRUCTURE.md", "trace/retry"] },
      { check_id: "structure_ok", case_id: "main", step_id: "first", role: "required", verdict: "pass", reason: "STRUCTURE.md 结构符合约定", evidence_refs: ["workspace_after/STRUCTURE.md"] },
    ],
  },
  milestones: [{ type: "warning", summary: "补录取证漏读 STRUCTURE.md", at: "2026-11-21T00:16:00Z" }],
  evidence_versions: ["original", "corrected"], report_versions: ["r1", "r2"],
  available_evidence: ["workspace_before", "workspace_after", "workspace_texts", "assistant_reply", "structure_text"],
};
const traceEvent = {
  span_id: "write", parent_span_id: null, kind: "tool_call", name: "首次写入",
  start_offset_ms: 0, duration_ms: 10, point: false, status: "failed",
  summary: "格式门槛拦截", start_event_id: "event-first", finish_event_id: null,
  started_at: null, finished_at: null, error_code: "FORMAT", usage: null, retry_of_span_id: null,
};

test("任务定义并排展示三块 Schema、前置与通过条件，窄屏按顺序堆叠", async ({ page }) => {
  const definition = {
    ...task(2), schema_version: 1,
    scenario: { ...task(2).scenario, environment: { entrypoint: "workspace_chat", model: "online" } },
    code_graders: { saved: { ...task(2).code_graders.saved, rule: {
      type: "workspace_diff", required: { "STRUCTURE.md": "created" }, allow_other_changes: false,
    } } },
    llm_graders: { draft_usable: {
      checkpoint: { case: "main", step: "first" }, role: "diagnostic", evidence: ["assistant_reply"],
      rule: { criterion: "草稿可供审阅", pass_examples: ["明确交代人物关系"], fail_examples: ["只有人物名单"] },
    } },
  };
  await page.setViewportSize({ width: 1360, height: 850 });
  await page.route("**/api/**", async route => {
    expect(route.request().method()).toBe("GET");
    const url = new URL(route.request().url());
    if (url.pathname === "/api/tasks") {
      return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    }
    if (url.pathname === "/api/tasks/writing/T01/2") {
      return route.fulfill({ json: { task: definition, evaluation_dimensions: dimensions, revisions: [1, 2], runnable: false, reason: "任务未启用" } });
    }
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html");
  await expect(page.getByRole("button", { name: /隔离测试任务/ })).toBeVisible();
  const open = page.getByRole("button", { name: "查看 Task Schema", exact: true });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "T01 r2 · 场景定义与判据" });
  const environment = dialog.getByRole("region", { name: "运行前置" });
  await expect(environment).toContainText("隔离作品、会话与模块库");
  await expect(environment).toContainText("在线模型");
  await expect(dialog.getByText("不可运行 · 任务未启用")).toBeVisible();
  const scene = dialog.getByRole("region", { name: /场景实例与输入/ });
  const code = dialog.getByRole("region", { name: /确定性 Code Grader/ });
  const rubric = dialog.getByRole("region", { name: /LLM Grader/ });
  await expect(scene).toContainText("作者输入 r2");
  await scene.getByText("隔离初态与焦点", { exact: true }).click();
  await expect(scene.getByText(/work_home/)).toBeVisible();
  await expect(code).toContainText("STRUCTURE.md");
  await expect(code).toContainText("不允许其他文件改动");
  await expect(code.getByText("必过", { exact: true })).toBeVisible();
  await expect(rubric).toContainText("草稿可供审阅");
  await expect(rubric.getByText("诊断", { exact: true })).toBeVisible();
  await expect(rubric.getByText("输出质量", { exact: true })).toBeVisible();
  const coverage = dialog.getByRole("region", { name: "判据覆盖维度" });
  await expect(coverage).toContainText("输出质量 · 已覆盖");
  await expect(coverage).toContainText("执行与事实一致性 · 未覆盖");
  await rubric.getByText("通过示例", { exact: true }).click();
  await expect(rubric.getByText(/明确交代人物关系/)).toBeVisible();
  await expect(dialog.getByText("全部必过检查通过，Task 才判定成功。")).toBeVisible();
  const boxes = (await Promise.all([scene.boundingBox(), code.boundingBox(), rubric.boundingBox()])).map(box => box!);
  expect(boxes.map(box => box.y)).toEqual([boxes[0].y, boxes[0].y, boxes[0].y]);
  expect(boxes[0].x).toBeLessThan(boxes[1].x);
  expect(boxes[1].x).toBeLessThan(boxes[2].x);
  await dialog.getByText("查看完整 Task JSON", { exact: true }).click();
  expect(JSON.parse((await dialog.getByRole("region", { name: "Task JSON" }).locator("pre").textContent())!)).toEqual(definition);
  await page.setViewportSize({ width: 390, height: 844 });
  const narrow = (await Promise.all([scene.boundingBox(), code.boundingBox(), rubric.boundingBox()])).map(box => box!);
  expect(narrow.map(box => box.x)).toEqual([narrow[0].x, narrow[0].x, narrow[0].x]);
  expect(narrow[0].y).toBeLessThan(narrow[1].y);
  expect(narrow[1].y).toBeLessThan(narrow[2].y);
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(open).toBeFocused();
  await page.getByRole("button", { name: "执行评测" }).click();
  const launchDialog = page.getByRole("dialog", { name: /执行评测/ });
  await expect(launchDialog).toBeVisible();
  await expect(launchDialog.getByText("写作台对话 · 隔离作品与模块库 · 在线模型")).toBeVisible();
  await expect(page.getByRole("button", { name: "重新预检" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "开始运行" })).toBeDisabled();
});

test("运行记录展示指标表、KPI 指标条、已通过项折叠展开、3 Tab 与 Trace", async ({ page }) => {
  const reply = [
    "## 人物草稿",
    "| 人物 | 关系 |\n| --- | --- |\n| 山田 | 同行者 |",
    "- **调查起点**",
    ...Array.from({ length: 36 }, (_, index) => `第 ${index + 1} 条人物资料。`),
  ].join("\n\n");
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    expect(route.request().method()).toBe("GET");
    switch (url.pathname) {
      case "/api/tasks": return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
      case "/api/issues": return route.fulfill({ json: { items: [] } });
      case "/api/runs": {
        const timing = url.searchParams.get("timing");
        const taskId = url.searchParams.get("task_id");
        return route.fulfill({ json: { items: timing === "started" ? [baseline, initial] : timing === "unknown" && !taskId ? [noTime] : [], has_more: false } });
      }
      case "/api/tasks/writing/T01/2": return route.fulfill({ json: { task: task(2), evaluation_dimensions: { ...dimensions, check_dimensions: { saved: "completion", structure_ok: "completion" } }, revisions: [2], runnable: false } });
      case "/api/runs/baseline": return route.fulfill({ json: url.searchParams.get("report_version") === "r1" ? { ...runDetail, report: null, evidence_version: "original" } : runDetail });
      case "/api/runs/baseline/evidence": return route.fulfill({ json: url.searchParams.get("version") === "original"
        ? { workspace_before: {}, assistant_reply: "## 历史回复" }
        : { workspace_before: {}, workspace_after: { "STRUCTURE.md": "archived-hash" }, workspace_texts: { "正文/0001 初章.md": "第一章正文内容" }, structure_text: "铁律正文", assistant_reply: reply } });
      case "/api/runs/baseline/trace": return route.fulfill({ json: { events: [traceEvent, { ...traceEvent, span_id: "retry", status: "completed", name: "重试写入", summary: "已保存", error_code: null, retry_of_span_id: "write", start_event_id: "event-retry" }], details: { "event-retry": { args: { result: "archived trace detail" } } } } });
      default: return route.fulfill({ status: 404, json: { detail: "未记录" } });
    }
  });

  await page.goto("/workbench.html");
  await expect(page.getByRole("button", { name: /首次运行/ })).toBeVisible();
  // Removed redundant 最近一次评测 card; task run table shows metrics columns directly
  await expect(page.getByRole("region", { name: "最近一次评测" })).toHaveCount(0);
  await expect(page.getByRole("columnheader", { name: "工具成功率" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "12.4 s" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "2,270" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "1,620 (20.3%)" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "3 (2)" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "80%" })).toBeVisible();

  await expect(page.getByRole("button", { name: /无开始时间的旧档/ })).toHaveCount(0);
  await page.getByRole("button", { name: "记录与问题", exact: true }).click();
  await expect(page.getByRole("tab", { name: "全部运行" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("button", { name: /无开始时间的旧档/ })).toBeVisible();
  await page.getByRole("button", { name: /有效基线/ }).click();

  // Topbar does not expose 64-char sha256 directly
  const topbar = page.getByRole("region", { name: "有效基线" });
  await expect(topbar).not.toContainText(fullSha);
  await expect(topbar).toContainText("bbbb44445555");

  // 6-cell KPI bar
  const kpi = page.getByRole("region", { name: "运行关键指标" });
  await expect(kpi).toContainText("12.4 s");
  await expect(kpi).toContainText("2,270");
  await expect(kpi).toContainText("3 回合");
  await expect(kpi).toContainText("80%");
  await expect(kpi).toContainText("1 次");
  await expect(kpi).toContainText("1,620 (20.3%)");
  await expect(kpi).toContainText("系统 520 · 工具 480 · 消息 620 · 裁剪 1 次");

  // More actions menu -> 查看任务定义
  await page.getByRole("button", { name: /更多操作/ }).click();
  await page.getByRole("menuitem", { name: "查看任务定义" }).click();
  const taskDefinition = page.getByRole("dialog", { name: "T01 r2 · 场景定义与判据" });
  await expect(taskDefinition.getByRole("region", { name: /场景实例与输入/ })).toContainText("作者输入 r2");
  await expect(taskDefinition.getByRole("region", { name: /确定性 Code Grader/ })).toContainText("saved");
  await expect(taskDefinition.getByRole("region", { name: /LLM Grader/ })).toContainText("没有此类检查");
  await taskDefinition.getByRole("button", { name: "关闭" }).click();

  // Tab 1: 判定与复核 (default)
  await expect(page.getByRole("tab", { name: /判定与复核/ })).toHaveAttribute("aria-selected", "true");
  // Artifact preview supports workspace_texts
  await expect(page.getByText("铁律正文")).toBeVisible();
  await page.getByRole("button", { name: "正文/0001 初章.md" }).click();
  await expect(page.getByText("第一章正文内容")).toBeVisible();

  const completion = page.getByRole("region", { name: "任务完成与稳定性", exact: true });
  // Non-pass check is expanded by default
  await expect(completion.getByRole("heading", { name: "saved" })).toBeVisible();
  await expect(completion.getByText("首次快照缺失")).toBeVisible();
  await completion.getByText("查看判定证据", { exact: true }).click();
  await expect(completion.getByText("archived-hash", { exact: true })).toBeVisible();
  await completion.getByText("查看判定证据", { exact: true }).click();

  // Pass check is collapsed by default as a single line, clicking expands rule/evidence
  const passToggle = completion.getByRole("button", { name: /structure_ok/ });
  await expect(passToggle).toHaveAttribute("aria-expanded", "false");
  await expect(completion.getByRole("heading", { name: "structure_ok" })).toHaveCount(0);
  await passToggle.click();
  await expect(completion.getByRole("heading", { name: "structure_ok" })).toBeVisible();
  await expect(completion.getByRole("button", { name: /收起/ })).toBeVisible();

  // Public reply preview + narrow viewport + fullscreen
  const publicReply = page.getByText("公开回复", { exact: true });
  await expect(page.getByRole("heading", { name: "人物草稿" })).toBeHidden();
  await publicReply.click();
  await expect(page.getByRole("heading", { name: "人物草稿" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "同行者" })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  const inlineReply = page.getByRole("region", { name: "内嵌回复内容" });
  expect(await inlineReply.evaluate(node => node.clientHeight <= 290 && node.scrollHeight > node.clientHeight)).toBe(true);
  const fullscreen = page.getByRole("button", { name: "全屏查看" });
  await fullscreen.click();
  const reader = page.getByRole("dialog", { name: "公开回复 · 全屏查看" });
  await expect(reader.getByRole("heading", { name: "人物草稿" })).toBeVisible();
  const readerBounds = await reader.boundingBox();
  expect(readerBounds).toEqual({ x: 0, y: 0, width: 390, height: 844 });
  const fullReply = reader.getByRole("region", { name: "全屏回复内容" });
  expect(await fullReply.evaluate(node => node.scrollHeight > node.clientHeight)).toBe(true);
  await reader.getByRole("button", { name: "原文", exact: true }).click();
  await expect(fullReply.locator(".wb-reply-source")).toContainText("## 人物草稿");
  await page.keyboard.press("Escape");
  await expect(reader).toBeHidden();
  await expect(fullscreen).toBeFocused();
  await expect(inlineReply.locator(".wb-reply-source")).toContainText("## 人物草稿");
  await page.getByRole("button", { name: "Markdown 预览" }).click();
  await expect(inlineReply.getByRole("heading", { name: "人物草稿" })).toBeVisible();
  await publicReply.click();
  await expect(page.getByRole("heading", { name: "人物草稿" })).toBeHidden();

  // Incident bar
  await page.getByRole("button", { name: /本轮异常（1）/ }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "补录取证漏读 STRUCTURE.md" })).toBeVisible();

  // Tab 2: 执行与工具
  await page.getByRole("tab", { name: /执行与工具/ }).click();
  const toolCard = page.getByRole("region", { name: "工具调用统计" });
  await expect(toolCard).toContainText("write_structure");
  await expect(toolCard).toContainText("STRUCTURE_TITLE_GATE");
  await expect(toolCard).toContainText("save_chapter");
  const traceSection = page.getByRole("region", { name: "执行时间线", exact: true });
  await expect(traceSection).toContainText("12.4 s");
  await expect(traceSection).toContainText("1850 入 / 420 出");
  await expect(page.getByRole("button", { name: /首次写入/ })).toBeVisible();
  await page.getByRole("button", { name: "仅看问题" }).click();
  await expect(page.getByRole("button", { name: /重试写入/ })).toHaveCount(0);

  // Tab 3: 原始证据与版本
  await page.getByRole("tab", { name: /原始证据与版本/ }).click();
  await expect(page.getByText(fullSha)).toBeVisible();
  await page.getByText("运行后文件快照", { exact: true }).click();
  await expect(page.getByText("archived-hash")).toBeVisible();
  await page.locator("#wb-evidence-version").selectOption("original");
  await page.getByText("运行前文件快照", { exact: true }).click();
  await expect(page.getByText("已记录为空", { exact: true })).toBeVisible();
  await page.getByLabel("报告版本").selectOption("r1");
  await page.getByRole("tab", { name: /判定与复核/ }).click();
  await expect(page.getByText("此版本没有逐项报告。", { exact: true })).toBeVisible();
  await publicReply.click();
  await expect(page.getByRole("heading", { name: "历史回复", exact: true })).toBeVisible();
});

test("预检拒绝时不启动；明确启动后直接轮询新运行", async ({ page }) => {
  const approvalToken = "opaque-approval/from-preflight+=测试";
  let preflights = 0;
  let starts = 0;
  let reads = 0;
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    const req = route.request();
    if (req.method() === "POST") {
      expect(req.headers()["x-workbench-intent"]).toBe("local");
      if (pathname === "/api/preflight") {
        expect(req.postDataJSON()).toEqual(key);
        preflights++;
        return route.fulfill({ json: preflights === 1 ? { valid: false, reason: "没有可用模型" } : { valid: true, approval_token: approvalToken, model: "configured-model", connection_id: "workbench-test", evaluator_version: "test-v1" } });
      }
      expect(pathname).toBe("/api/runs");
      expect(req.postDataJSON()).toEqual({ ...key, approval_token: approvalToken });
      starts++;
      return route.fulfill({ status: 202, json: { run_id: "fresh" } });
    }
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: true } });
    if (pathname === "/api/runs/fresh/trace") return route.fulfill({ json: { events: [], details: {} } });
    if (pathname === "/api/runs/fresh/evidence") return route.fulfill({ json: {} });
    if (pathname === "/api/runs/fresh") {
      reads++;
      return route.fulfill({ json: { ...runDetail, run: { ...baseline, run_id: "fresh", title: "新运行", started_at: null, execution_status: reads === 1 ? "running" : "completed" }, milestones: [] } });
    }
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [], has_more: false } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?page=launch&library_id=writing&task_id=T01&revision=2");
  await expect(page.getByRole("dialog", { name: /执行评测/ })).toBeVisible();
  const start = page.getByRole("button", { name: "开始运行", exact: true });
  await expect(start).toBeDisabled();
  await expect(page.getByText("没有可用模型")).toBeVisible();
  expect(preflights).toBe(1);
  await expect(start).toBeDisabled();
  expect(starts).toBe(0);
  await page.getByRole("button", { name: "重新预检" }).click();
  await expect(page.getByText("configured-model", { exact: true })).toBeVisible();
  expect(starts).toBe(0);
  await start.click();
  await expect(page).toHaveURL(/run_id=fresh/);
  await expect(page.getByRole("region", { name: "新运行" }).locator(".badge", { hasText: "已完成" })).toBeVisible({ timeout: 10000 });
  expect(starts).toBe(1);
  expect(reads).toBeGreaterThanOrEqual(2);
});

test("运行详情遇到 503 时保留运行状态，退避后继续轮询", async ({ page }) => {
  let reads = 0;
  await page.clock.install({ time: new Date("2026-11-21T00:20:00Z") });
  await page.clock.pauseAt(new Date("2026-11-21T00:21:00Z"));
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/runs/baseline") {
      reads++;
      if (reads === 2 || reads === 3) return route.fulfill({ status: 503, json: { detail: `服务暂不可用 ${reads}` } });
      return route.fulfill({ json: { ...runDetail, run: { ...baseline, execution_status: reads === 1 ? "running" : "completed" } } });
    }
    if (pathname === "/api/runs/baseline/trace") return route.fulfill({ json: { events: [], details: {} } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: false } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  const inspector = page.getByRole("region", { name: baseline.title });
  const running = inspector.getByText("执行中", { exact: true });
  await expect(running).toBeVisible();
  await page.clock.runFor(900);
  await expect(page.getByRole("alert")).toContainText("服务暂不可用 2");
  await expect(running).toBeVisible();
  await page.clock.runFor(900);
  expect(reads).toBe(2);
  await page.clock.runFor(900);
  await expect(page.getByRole("alert")).toContainText("服务暂不可用 3");
  await expect(running).toBeVisible();
  await page.clock.runFor(1800);
  expect(reads).toBe(3);
  await page.clock.runFor(1800);
  await expect(inspector.getByText("已完成", { exact: true })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await page.clock.runFor(5000);
  expect(reads).toBe(4);
});

test("复核绑定证据，拒绝过期标注后读回新报告", async ({ page }) => {
  let attempts = 0;
  let readsAfterWrite = 0;
  const reviewedCheck = { check_id: "usable", verdict: "pass", reason: "稿件符合要求", evidence_refs: ["structure_text"] };
  const before = {
    ...runDetail, evidence_sha256: "old-digest",
    review_inputs: { usable: { rule: { criterion: "检查已保存稿件" }, evidence_refs: ["structure_text"] } },
    report: { verdict: "inconclusive", checks: [{ check_id: "usable", verdict: "unknown", reason: "Missing human verdict.", evidence_refs: ["structure_text"] }] },
  };
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    const req = route.request();
    if (pathname === "/api/runs/baseline/review") {
      expect(req.method()).toBe("POST");
      expect(req.headers()["x-workbench-intent"]).toBe("local");
      attempts++;
      const { check_id: _id, ...input } = reviewedCheck;
      expect(req.postDataJSON()).toEqual({ evidence_sha256: attempts === 1 ? "old-digest" : "changed-digest", checks: { usable: input } });
      if (attempts === 1) return route.fulfill({ status: 409, json: { detail: "证据已更新，请重新复核" } });
      return route.fulfill({ json: { ...before, review_status: "pending" } });
    }
    if (pathname === "/api/runs/baseline/evidence") return route.fulfill({ json: { structure_text: "现场保存的稿件" } });
    if (pathname === "/api/runs/baseline") {
      if (attempts === 2) {
        readsAfterWrite++;
        return route.fulfill({ json: { ...before, evidence_sha256: "changed-digest", review_status: "reviewed", report: { verdict: "inconclusive", checks: [reviewedCheck] } } });
      }
      return route.fulfill({ json: { ...before, evidence_sha256: attempts ? "changed-digest" : "old-digest" } });
    }
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: { ...task(2), llm_graders: { usable: { checkpoint: { case: "main", step: "first" }, role: "required", evidence: ["structure_text"], rule: { criterion: "检查已保存稿件" } } } }, evaluation_dimensions: { ...dimensions, check_dimensions: { usable: "output_quality" } }, revisions: [2], runnable: true } });
    if (pathname === "/api/runs/baseline/trace") return route.fulfill({ json: { events: [], details: {} } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  const quality = page.getByRole("region", { name: "输出质量", exact: true });
  await expect(quality.getByText("检查已保存稿件")).toBeVisible();
  await expect(quality.getByText("待人工复核", { exact: true })).toBeVisible();
  const save = page.getByRole("button", { name: "提交本轮人工复核" });
  await expect(save).toBeDisabled();
  // Selecting a verdict alone enables submission without requiring a reason
  await page.getByLabel("结论 · usable").selectOption("pass");
  await expect(save).toBeEnabled();
  const fill = async () => {
    await page.getByLabel("结论 · usable").selectOption("pass");
    await page.getByLabel("理由 · usable").fill(reviewedCheck.reason);
  };
  await fill();
  await save.click();
  await expect(page.getByRole("alert")).toContainText("证据已更新，请重新复核");
  // Via 更多操作 -> 证据摘要, verify updated digest in Tab 3, then return to Tab 1
  await page.getByRole("button", { name: /更多操作/ }).click();
  await page.getByRole("menuitem", { name: "证据摘要" }).click();
  await expect(page.getByText("changed-digest")).toBeVisible();
  await page.getByRole("tab", { name: /判定与复核/ }).click();
  await fill();
  await save.click();
  await expect(page.getByText("已复核", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(reviewedCheck.reason)).toBeVisible();
  expect(readsAfterWrite).toBeGreaterThanOrEqual(1);
});

test("比较显示控制变量与指标差异；选择证据重判读回同一运行", async ({ page }) => {
  let regrades = 0;
  let readsAfterWrite = 0;
  await page.route("**/api/**", async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    const req = route.request();
    if (req.method() === "POST") {
      expect(pathname).toBe("/api/runs/baseline/regrade");
      expect(req.headers()["x-workbench-intent"]).toBe("local");
      expect(req.postDataJSON()).toEqual({ evidence_version: "original" });
      regrades++;
      return route.fulfill({ json: runDetail });
    }
    if (pathname === "/api/runs/baseline") {
      if (regrades) readsAfterWrite++;
      return route.fulfill({ json: { ...runDetail, baseline_id: "first", report_versions: regrades ? [...runDetail.report_versions, "r3"] : runDetail.report_versions } });
    }
    if (pathname === "/api/runs/baseline/compare") {
      expect(searchParams.get("baseline_id")).toBe("first");
      return route.fulfill({
        json: {
          baseline: initial, current: baseline, comparable: false,
          differences: [{ field: "model", baseline: "旧模型", current: "新模型" }],
          expected_changes: [{ field: "product_version", baseline: "v1", current: "v2" }],
          check_diffs: [{ check_id: "saved", baseline: "fail", current: "unknown" }],
          metric_diffs: [
            { metric: "duration_ms", baseline: 15000, current: 12400, delta: -2600 },
            { metric: "total_tokens", baseline: 2600, current: 2270, delta: -330 },
          ],
        },
      });
    }
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [initial, baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: true } });
    if (pathname === "/api/runs/baseline/trace") return route.fulfill({ json: { events: [], details: {} } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  const cmpCard = page.getByRole("region", { name: "基线对照" });
  await expect(cmpCard.getByText("控制变量存在差异")).toBeVisible();
  await expect(cmpCard.getByText("实际模型 不一致")).toBeVisible();
  await expect(cmpCard.getByText("预期变动 · 产品版本")).toBeVisible();
  await expect(cmpCard).toContainText("-2.6 s");
  await expect(cmpCard).toContainText("-330");
  await page.getByRole("tab", { name: /原始证据与版本/ }).click();
  await page.locator("#wb-regrade-version").selectOption("original");
  await page.getByRole("button", { name: "用所选证据重判本轮（不重跑模型）" }).click();
  await expect(page.getByRole("status").filter({ hasText: "已读取重判后的运行" })).toBeVisible();
  await expect(page.getByLabel("报告版本").locator("option[value=r3]")).toHaveCount(1);
  await expect(page).toHaveURL(/run_id=baseline/);
  expect(regrades).toBe(1);
  expect(readsAfterWrite).toBeGreaterThanOrEqual(1);
});

test("问题单可登记并进入记录与问题闭环页", async ({ page }) => {
  let issues = [{ id: "ISS-01", title: "已有问题", category: "product", status: "open", found_run_id: "baseline", found_node: "首次写入", decision: "待改" }];
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    const req = route.request();
    if (pathname === "/api/issues" && req.method() === "POST") {
      const body = req.postDataJSON();
      const created = { id: "ISS-02", status: "open", ...body };
      issues = [created, ...issues];
      return route.fulfill({ status: 201, json: created });
    }
    if (pathname === "/api/issues") return route.fulfill({ json: { items: issues } });
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/runs/baseline") return route.fulfill({ json: runDetail });
    if (pathname === "/api/runs/baseline/trace") return route.fulfill({ json: { events: [], details: {} } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: true } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  await page.getByRole("button", { name: "+ 记一个问题" }).first().click();
  await page.getByPlaceholder("例如：首行有文档标题时 write_structure 报错拦截").fill("新发现的问题");
  await page.getByRole("button", { name: "保存问题单" }).click();
  await expect(page).toHaveURL(/view=issues/);
  await expect(page.getByRole("tab", { name: "问题单" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByText("新发现的问题")).toBeVisible();
  await expect(page.getByText("问题与修改闭环（Error Analysis）")).toBeVisible();
});

test("运行中打开的 Agent Trace 在执行结束后自动显示归档事件", async ({ page }) => {
  let completed = false;
  await page.route("**/api/**", async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/runs/baseline") {
      return route.fulfill({ json: { ...runDetail, metrics: null, run: { ...baseline, metrics: null, execution_status: completed ? "completed" : "running" } } });
    }
    if (pathname === "/api/runs/baseline/trace") {
      return route.fulfill({ json: { events: completed ? [traceEvent] : [], details: {} } });
    }
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: false } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  const inspector = page.getByRole("region", { name: baseline.title });
  await expect(inspector.getByText("执行中", { exact: true })).toBeVisible();
  // Missing metrics renders 未记录
  await expect(page.getByRole("region", { name: "运行关键指标" })).toContainText("未记录");
  await page.getByRole("button", { name: /本轮异常（1）/ }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "补录取证漏读 STRUCTURE.md" })).toBeVisible();
  completed = true;
  await expect(inspector.getByText("已完成", { exact: true })).toBeVisible();
  await page.getByRole("tab", { name: /执行与工具/ }).click();
  await expect(page.getByRole("button", { name: /首次写入/ })).toBeVisible();
});

test("版本对比视图在版本不足时给出引导，足量时展示总体 KPI、逐题分布与筛选", async ({ page }) => {
  let versionCount = 1;
  const v2 = { version: "bbbb444455556666", short_version: "bbbb44445555", run_count: 2, task_count: 1, models: ["deepseek-chat", "gpt-4o"], latest_at: "2026-11-22T00:00:00Z" };
  const v1 = { version: "aaaa111122223333", short_version: "aaaa11112222", run_count: 2, task_count: 1, models: ["deepseek-chat"], latest_at: "2026-11-21T00:00:00Z" };
  const compareResponse = (model: string | null) => ({
    baseline_version: v1.version,
    current_version: v2.version,
    model,
    summary: {
      task_count: 1,
      baseline: { total: 2, pass: 1, fail: 1, inconclusive: 0, invalid: 0, pending_review: 0, run_ids: ["run-b1"], metrics: { duration_ms: 15000, total_tokens: 3000, peak_context_tokens: 2100, tool_retries: 2, gate_blocked_count: 2 } },
      current: { total: 2, pass: 2, fail: 0, inconclusive: 0, invalid: 0, pending_review: 0, run_ids: ["run-c1"], metrics: { duration_ms: 11200, total_tokens: 2400, peak_context_tokens: 1750, tool_retries: 0, gate_blocked_count: 0 } },
      metric_diffs: [
        { metric: "duration_ms", baseline: 15000, current: 11200, delta: -3800 },
        { metric: "total_tokens", baseline: 3000, current: 2400, delta: -600 },
        { metric: "peak_context_tokens", baseline: 2100, current: 1750, delta: -350 },
        { metric: "tool_retries", baseline: 2, current: 0, delta: -2 },
        { metric: "gate_blocked_count", baseline: 2, current: 0, delta: -2 },
      ],
    },
    tasks: [
      {
        task: key,
        title: "隔离测试任务",
        baseline: { total: 2, pass: 1, fail: 1, inconclusive: 0, invalid: 0, pending_review: 0, run_ids: ["run-b1"], metrics: {} },
        current: { total: 2, pass: 2, fail: 0, inconclusive: 0, invalid: 0, pending_review: 0, run_ids: ["run-c1"], metrics: {} },
        metric_diffs: [
          { metric: "duration_ms", baseline: 15000, current: 11200, delta: -3800 },
          { metric: "total_tokens", baseline: 3000, current: 2400, delta: -600 },
          { metric: "peak_context_tokens", baseline: 2100, current: 1750, delta: -350 },
          { metric: "peak_context_ratio", baseline: 0.2625, current: 0.2188, delta: -0.0437 },
          { metric: "tool_success_rate", baseline: 0.75, current: 1.0, delta: 0.25 },
        ],
        check_summary: [
          { check_id: "saved", baseline: { pass: 1, fail: 1, unknown: 0, not_run: 0 }, current: { pass: 2, fail: 0, unknown: 0, not_run: 0 } },
        ],
      },
    ],
  });

  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (url.pathname === "/api/versions") return route.fulfill({ json: { items: versionCount === 1 ? [v2] : [v2, v1] } });
    if (url.pathname === "/api/versions/compare") {
      return route.fulfill({ json: compareResponse(url.searchParams.get("model")) });
    }
    if (url.pathname === "/api/runs/run-c1") return route.fulfill({ json: { ...runDetail, run: { ...baseline, run_id: "run-c1", title: "对比运行 C1" } } });
    if (url.pathname === "/api/runs/run-c1/evidence") return route.fulfill({ json: {} });
    if (url.pathname === "/api/runs/run-c1/trace") return route.fulfill({ json: { events: [], details: {} } });
    if (url.pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: false } });
    if (url.pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });

  // < 2 versions guidance
  await page.goto("/workbench.html?view=compare");
  await expect(page.getByText("当前版本数量不足 2 个，暂无法进行版本对比")).toBeVisible();

  // >= 2 versions comparison
  versionCount = 2;
  await page.reload();
  await expect(page.getByRole("heading", { name: "版本对比" })).toBeVisible();
  const kpiGrid = page.getByRole("region", { name: "总体指标变化" });
  await expect(kpiGrid).toContainText("2 / 2");
  await expect(kpiGrid).toContainText("11.2 s");
  await expect(kpiGrid).toContainText("-3.8 s");
  await expect(kpiGrid).toContainText("2,400");
  await expect(kpiGrid).toContainText("-600");
  await expect(kpiGrid).toContainText("1,750");
  await expect(kpiGrid).toContainText("-350");

  // Model filter triggers updated request
  const compareReq = page.waitForRequest(req => req.url().includes("/api/versions/compare") && req.url().includes("model=deepseek-chat"));
  await page.getByLabel("模型筛选").selectOption("deepseek-chat");
  await compareReq;

  // Per-task check summary & run_id jump
  await page.getByText("检查项分布（1 项）").click();
  await expect(page.getByRole("cell", { name: "saved" })).toBeVisible();
  await page.getByRole("button", { name: "run-c1" }).click();
  await expect(page).toHaveURL(/run_id=run-c1/);
  await expect(page.getByRole("heading", { name: "对比运行 C1" })).toBeVisible();
});

test("运行中通过 SSE 实时流展示阶段进度、动态 KPI、日志内容预览与中止运行", async ({ page }) => {
  let cancelCalled = false;
  let cancelHeader = "";
  const liveRun = {
    run_id: "run-stream-1",
    kind: "task",
    task: key,
    title: "实时流运行测试",
    started_at: "2026-11-28T06:00:00Z",
    execution_status: "running",
    model: "deepseek-chat",
    product_version: "bbbb444455556666",
    live: {
      phase: "running",
      phase_label: "执行模型与工具",
      current_activity: "正在执行工具 write_structure",
      elapsed_ms: 4200,
      cancel_requested: false,
      log_count: 3,
      last_seq: 3,
      done: false,
    },
  };
  const liveMetrics = {
    ...sampleMetrics,
    duration_ms: 4200,
    total_tokens: 1950,
    peak_context_tokens: 1820,
    peak_context_ratio: 0.2275,
    gate_blocked_count: 1,
    turns: 2,
  };
  const sseBody = [
    `event: snapshot\ndata: ${JSON.stringify({ run_id: "run-stream-1", live: liveRun.live, metrics: liveMetrics, milestones: [{ type: "turn_started", summary: "产品回合已启动" }] })}\n\n`,
    `id: 1\nevent: log\ndata: ${JSON.stringify({ seq: 1, elapsed_ms: 400, level: "info", kind: "model", title: "发起模型请求 #1", preview: "估算上下文 1,820 (22.8%)" })}\n\n`,
    `id: 2\nevent: log\ndata: ${JSON.stringify({ seq: 2, elapsed_ms: 2100, level: "warn", kind: "gate", title: "write_structure 失败 · STRUCTURE_MARKER_REQUIRED", preview: "path=STRUCTURE.md · 缺少章节标记" })}\n\n`,
    `id: 3\nevent: log\ndata: ${JSON.stringify({ seq: 3, elapsed_ms: 3900, level: "info", kind: "reply", title: "Agent 输出内容", preview: "第一版结构草稿片段预览…" })}\n\n`,
  ].join("");

  await page.route("**/api/**", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (url.pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: true, evaluation_dimensions: dimensions } });
    if (url.pathname === "/api/runs/run-stream-1") {
      return route.fulfill({
        json: {
          run: liveRun,
          report: null,
          review_status: "not_applicable",
          review_inputs: {},
          milestones: [{ type: "turn_started", summary: "产品回合已启动" }],
          live: { ...liveRun.live, cancel_requested: cancelCalled },
          metrics: liveMetrics,
          evidence_versions: [],
          report_versions: [],
          available_evidence: [],
        },
      });
    }
    if (url.pathname === "/api/runs/run-stream-1/stream") {
      return route.fulfill({
        status: 200,
        headers: { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache" },
        body: sseBody,
      });
    }
    if (url.pathname === "/api/runs/run-stream-1/cancel" && req.method() === "POST") {
      cancelCalled = true;
      cancelHeader = req.headers()["x-workbench-intent"] ?? "";
      return route.fulfill({ json: { run_id: "run-stream-1", cancel_requested: true } });
    }
    if (url.pathname === "/api/runs/run-stream-1/trace") return route.fulfill({ json: { events: [], details: {} } });
    if (url.pathname === "/api/runs") return route.fulfill({ json: { items: [liveRun], has_more: false } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });

  await page.goto("/workbench.html?run_id=run-stream-1");

  // Running view auto-selects 执行与工具 tab
  await expect(page.getByRole("tab", { name: /执行与工具/ })).toHaveAttribute("aria-selected", "true");

  // Top live progress banner + stepper
  const progressBanner = page.getByRole("region", { name: "实时执行进度" });
  await expect(progressBanner).toContainText("正在执行工具 write_structure");
  await expect(progressBanner).toContainText("2. 执行回合");

  // Live KPI metrics reflect SSE payload
  const kpi = page.getByRole("region", { name: "运行关键指标" });
  await expect(kpi).toContainText("1,950");
  await expect(kpi).toContainText("1,820 (22.8%)");

  // Live execution log renders entries + content previews and supports filtering
  const logRegion = page.getByRole("log", { name: "实时执行日志" });
  await expect(logRegion).toContainText("发起模型请求 #1");
  await expect(logRegion).toContainText("path=STRUCTURE.md · 缺少章节标记");
  await expect(logRegion).toContainText("第一版结构草稿片段预览…");
  await page.getByRole("button", { name: "仅问题与重试" }).click();
  await expect(logRegion).toContainText("STRUCTURE_MARKER_REQUIRED");
  await expect(logRegion).not.toContainText("第一版结构草稿片段预览…");

  // Clicking 中止运行 sends POST /cancel with local intent header
  await progressBanner.getByRole("button", { name: "中止运行" }).click();
  await expect.poll(() => cancelCalled).toBe(true);
  expect(cancelHeader).toBe("local");
  await expect(page.getByText("已发送中止请求，正在停止本轮运行…")).toBeVisible();
});
