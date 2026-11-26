import { expect, test } from "@playwright/test";

const key = { library_id: "writing", task_id: "T01", revision: 2 };
const entry = { ...key, title: "隔离测试任务" };
const task = (revision: number) => ({
  scenario: {
    id: "T01", revision, title: entry.title, description: "验证新作品",
    environment: { model: "online" }, messages: { start: `作者输入 r${revision}` },
    cases: { main: { title: "副本一", fixture: { files: {}, focus: { kind: "work_home" } }, steps: [{ id: "first", message: "start" }] } },
  },
  code_graders: { saved: { checkpoint: { case: "main", step: "first" }, role: "required", evidence: ["workspace_after"], rule: { type: "workspace_diff" } } },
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
  check_dimensions: { saved: "completion", draft_usable: "output_quality", usable: "output_quality" },
};
const initial = { run_id: "first", kind: "task", task: key, title: "首次运行", started_at: "2026-11-21T00:12:00Z", execution_status: "failed", verdict: "invalid" };
const baseline = { ...initial, run_id: "baseline", title: "有效基线", started_at: "2026-11-21T00:15:00Z", execution_status: "completed", verdict: "inconclusive" };
const noTime = { run_id: "old", kind: "regression", title: "无开始时间的旧档", execution_status: "unknown" };
const runDetail = {
  run: baseline, review_status: "pending", evidence_sha256: "bound-digest", review_inputs: {},
  report: { verdict: "inconclusive", checks: [{ check_id: "saved", case_id: "main", step_id: "first", verdict: "unknown", reason: "首次快照缺失", evidence_refs: ["workspace_after/STRUCTURE.md", "trace/retry"] }] },
  milestones: [{ type: "warning", summary: "补录取证漏读 STRUCTURE.md", at: "2026-11-21T00:16:00Z" }],
  evidence_versions: ["original", "corrected"], report_versions: ["r1", "r2"], available_evidence: ["workspace_before", "workspace_after", "assistant_reply", "structure_text"],
};
const traceEvent = { span_id: "write", parent_span_id: null, kind: "tool_call", name: "首次写入", start_offset_ms: 0, duration_ms: 10, point: false, status: "failed", summary: "格式门槛拦截", start_event_id: "event-first", finish_event_id: null, started_at: null, finished_at: null, error_code: "FORMAT", usage: null, retry_of_span_id: null };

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
  await expect(page.getByRole("dialog", { name: /执行评测/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "重新预检" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "开始运行" })).toBeDisabled();
});

test("运行记录可展开公开回复、预览 Markdown 并查看证据与 Trace", async ({ page }) => {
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
      case "/api/tasks/writing/T01/2": return route.fulfill({ json: { task: task(2), evaluation_dimensions: { ...dimensions, check_dimensions: { saved: "completion" } }, revisions: [2], runnable: false } });
      case "/api/runs/baseline": return route.fulfill({ json: url.searchParams.get("report_version") === "r1" ? { ...runDetail, report: null, evidence_version: "original" } : runDetail });
      case "/api/runs/baseline/evidence": return route.fulfill({ json: url.searchParams.get("version") === "original"
        ? { workspace_before: {}, assistant_reply: "## 历史回复" }
        : { workspace_before: {}, workspace_after: { "STRUCTURE.md": "archived-hash" }, structure_text: "铁律正文", assistant_reply: reply } });
      case "/api/runs/baseline/trace": return route.fulfill({ json: { events: [traceEvent, { ...traceEvent, span_id: "retry", status: "completed", name: "重试写入", summary: "已保存", error_code: null, retry_of_span_id: "write", start_event_id: "event-retry" }], details: { "event-retry": { args: { result: "archived trace detail" } } } } });
      default: return route.fulfill({ status: 404, json: { detail: "未记录" } });
    }
  });
  await page.goto("/workbench.html");
  await expect(page.getByRole("button", { name: /首次运行/ })).toBeVisible();
  await expect(page.getByRole("region", { name: "最近一次评测" })).toBeVisible();
  await expect(page.getByRole("button", { name: /无开始时间的旧档/ })).toHaveCount(0);
  await page.getByRole("button", { name: "运行记录", exact: true }).click();
  await expect(page.getByRole("button", { name: /无开始时间的旧档/ })).toBeVisible();
  await page.getByRole("button", { name: /有效基线/ }).click();
  const taskDescription = page.getByRole("region", { name: "任务说明" });
  await expect(taskDescription).toContainText("验证新作品");
  await taskDescription.getByRole("button", { name: "查看任务定义" }).click();
  const taskDefinition = page.getByRole("dialog", { name: "T01 r2 · 场景定义与判据" });
  await expect(taskDefinition.getByRole("region", { name: /场景实例与输入/ })).toContainText("作者输入 r2");
  await expect(taskDefinition.getByRole("region", { name: /确定性 Code Grader/ })).toContainText("saved");
  await expect(taskDefinition.getByRole("region", { name: /LLM Grader/ })).toContainText("没有此类检查");
  await taskDefinition.getByRole("button", { name: "关闭" }).click();
  await expect(taskDescription.getByRole("button", { name: "查看任务定义" })).toBeFocused();
  const completion = page.getByRole("region", { name: "任务完成与稳定性", exact: true });
  await expect(completion.getByRole("heading", { name: "saved" })).toBeVisible();
  await expect(completion.getByText("首次快照缺失")).toBeVisible();
  await completion.getByText("查看判定证据", { exact: true }).click();
  await expect(completion.getByText("archived-hash", { exact: true })).toBeVisible();
  await completion.getByText("查看判定证据", { exact: true }).click();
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
  await page.getByText("本轮异常（1）", { exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "补录取证漏读 STRUCTURE.md" })).toBeVisible();
  await page.getByText("原始证据快照、历史版本与同轮重判").click();
  await page.getByRole("button", { name: "展开证据浏览" }).click();
  await page.getByText("运行后文件快照", { exact: true }).click();
  await expect(page.getByText("archived-hash")).toBeVisible();
  await page.locator("#wb-evidence-version").selectOption("original");
  await page.getByText("运行前文件快照", { exact: true }).click();
  await expect(page.getByText("已记录为空", { exact: true })).toBeVisible();
  await page.getByText("查看执行时间线与 Trace", { exact: true }).click();
  await expect(page.getByRole("button", { name: /首次写入/ })).toBeVisible();
  await page.getByRole("button", { name: "仅看问题" }).click();
  await expect(page.getByRole("button", { name: /重试写入/ })).toHaveCount(0);
  await page.getByLabel("报告版本").selectOption("r1");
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
  const fill = async () => {
    await page.getByLabel("结论 · usable").selectOption("pass");
    await page.getByLabel("理由 · usable").fill(reviewedCheck.reason);
  };
  await fill();
  await save.click();
  await expect(page.getByRole("alert")).toContainText("证据已更新，请重新复核");
  await expect(page.getByText("changed-digest")).toBeVisible();
  await fill();
  await save.click();
  await expect(page.getByText("已复核", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(reviewedCheck.reason)).toBeVisible();
  expect(readsAfterWrite).toBeGreaterThanOrEqual(1);
});

test("比较显示控制变量差异；选择证据重判读回同一运行", async ({ page }) => {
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
      return route.fulfill({ json: { baseline: initial, current: baseline, comparable: false, differences: [{ field: "model", baseline: "旧模型", current: "新模型" }], expected_changes: [{ field: "product_version", baseline: "v1", current: "v2" }], check_diffs: [{ check_id: "saved", baseline: "fail", current: "unknown" }] } });
    }
    if (pathname === "/api/tasks") return route.fulfill({ json: { items: [entry], libraries: ["writing"], has_more: false } });
    if (pathname === "/api/issues") return route.fulfill({ json: { items: [] } });
    if (pathname === "/api/runs") return route.fulfill({ json: { items: [initial, baseline], default_run_id: "baseline", has_more: false } });
    if (pathname === "/api/tasks/writing/T01/2") return route.fulfill({ json: { task: task(2), revisions: [2], runnable: true } });
    if (pathname === "/api/runs/baseline/trace") return route.fulfill({ json: { events: [], details: {} } });
    return route.fulfill({ json: { items: [], has_more: false } });
  });
  await page.goto("/workbench.html?run_id=baseline");
  await expect(page.getByText("控制变量存在差异")).toBeVisible();
  await expect(page.getByText("实际模型 不一致")).toBeVisible();
  await expect(page.getByText("预期变动 · 产品版本")).toBeVisible();
  await page.getByText("原始证据快照、历史版本与同轮重判").click();
  await page.locator("#wb-regrade-version").selectOption("original");
  await page.getByRole("button", { name: "用所选证据重判本轮（不重跑模型）" }).click();
  await expect(page.getByRole("status").filter({ hasText: "已读取重判后的运行" })).toBeVisible();
  await expect(page.getByLabel("报告版本").locator("option[value=r3]")).toHaveCount(1);
  await expect(page).toHaveURL(/run_id=baseline/);
  expect(regrades).toBe(1);
  expect(readsAfterWrite).toBeGreaterThanOrEqual(1);
});

test("问题单可登记并进入闭环页", async ({ page }) => {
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
      return route.fulfill({ json: { ...runDetail, run: { ...baseline, execution_status: completed ? "completed" : "running" } } });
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
  await page.getByText("本轮异常（1）", { exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "补录取证漏读 STRUCTURE.md" })).toBeVisible();
  completed = true;
  await expect(inspector.getByText("已完成", { exact: true })).toBeVisible();
  await page.getByText("查看执行时间线与 Trace", { exact: true }).click();
  await expect(page.getByRole("button", { name: /首次写入/ })).toBeVisible();
});
