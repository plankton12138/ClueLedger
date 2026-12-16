import { chromium, type Browser, type Page } from "@playwright/test";
import { build } from "vite";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { formatChapterLabel } from "./RevisionMemory";

it.each([
  ["正文/0001 拔牙人进镇.md", "第 1 章 拔牙人进镇"],
  ["0002", "第 2 章"],
  ["正文/序章.md", "序章"],
  ["后记", "后记"],
  ["正文/.md", "正文/.md"],
])("将 %s 显示为 %s", (path, label) => {
  expect(formatChapterLabel(path)).toBe(label);
});

const first = {
  id: "one", path: "正文/0001 拔牙人进镇.md", source: "author", confirmed_at: "2026-01-01",
  author_note: "", tags: [], memory_status: "auto", selected_hunk_ids: [], hunk_count: 1, analyzable: true,
};
const second = { ...first, id: "two", path: "正文/0002.md", hunk_count: 2 };
const change = {
  id: "hunk_0001", active: true, before: "他走进镇。", after: "他跑进镇。",
  inline: [
    { kind: "equal", text: "他" }, { kind: "delete", text: "走" },
    { kind: "insert", text: "跑" }, { kind: "equal", text: "进镇。" },
  ],
};
const fallback = { id: "hunk_0002", active: false, inline: [], before: "天黑了", after: "夜幕降临" };

describe("修订记忆", () => {
  let browser: Browser;
  let page: Page;
  let patches: unknown[];
  let script: string;
  let css: string;

  beforeAll(async () => {
    const output = await build({
      configFile: false,
      logLevel: "silent",
      esbuild: { jsxDev: false },
      build: {
        write: false,
        cssCodeSplit: false,
        rollupOptions: { input: "memory-test", output: { format: "iife" } },
      },
      plugins: [{
        name: "memory-test",
        resolveId(id) { if (id === "memory-test") return id; },
        load(id) {
          if (id === "memory-test") return `
            import { createElement } from "react";
            import { createRoot } from "react-dom/client";
            import Drawer from "/src/components/writing/RevisionDrawer";
            import "/src/index.css";
            createRoot(document.querySelector("main")).render(createElement(Drawer, {
              workspaceId: "book", chapterId: null, view: "revisions", onShowStyle() {}, onClose() {}
            }));
          `;
        },
      }],
    });
    if (!("output" in output)) throw new Error("未生成测试页面");
    for (const file of output.output) {
      if (file.type === "asset" && file.fileName.endsWith(".css")) css = String(file.source);
      if (file.type === "chunk") script = file.code;
    }
    browser = await chromium.launch();
  }, 30000);

  beforeEach(async () => {
    patches = [];
    page = await browser.newPage({ viewport: { width: 719, height: 900 } });
    page.setDefaultTimeout(4000);
    let revision = first;
    await page.route("http://localhost/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/") return route.fulfill({ contentType: "text/html", body: '<main class="flex h-screen"></main>' });
      if (path.endsWith("/style")) return route.fulfill({ json: { text: "" } });
      if (path.endsWith("/revisions")) return route.fulfill({ json: { items: [revision, second], total: 2 } });
      if (path.endsWith("/memory-preview")) {
        const included = revision.memory_status === "archived" ? [] : [{ ...revision, hunk_ids: [change.id] }];
        return route.fulfill({ json: {
          included_items: included, excluded: [], used_chars: 50, budget_chars: 4000, total_revisions: 2,
          partition_title: "改稿", rendered_text: "原始示范", vfs_index_text: "目录内容",
        } });
      }
      if (path.endsWith("/one/memory") && request.method() === "PATCH") {
        patches.push(request.postDataJSON());
        revision = { ...revision, ...request.postDataJSON() };
      }
      const multiple = path.endsWith("/two");
      return route.fulfill({ json: {
        revision: multiple ? second : revision, hunks: multiple ? [change, fallback] : [change],
        active_hunk_ids: [change.id], analyzable: true, latest_analysis: null,
      } });
    });
    await page.goto("http://localhost/");
    await page.addStyleTag({ content: css });
    await page.addScriptTag({ content: script });
    await page.locator("del").first().waitFor();
  });

  afterEach(async () => { await page?.close(); });
  afterAll(async () => { await browser?.close(); });

  it("窄屏显示作者视角的标签，单处改稿只对比一次", async () => {
    const text = await page.locator("main").innerText();
    for (const label of ["改稿记录", "下次写作参考", "每次必学", "自动参考", "不给 AI 看", "提炼成全书规则 / 更新设定"]) {
      expect(text).toContain(label);
    }
    expect(text).not.toMatch(/固定示范|已归档|自动候选|指定注入片段|未勾选具体片段|只挑部分片段|让模型分析|注入预览/);
    expect(await page.locator("li p").allTextContents()).toEqual(["他走跑进镇。"]);
    expect(await page.locator("p del + ins").textContent()).toBe("跑");
    expect(await page.locator('input[type="checkbox"]').count()).toBe(0);
  });

  it("批注和标签有改动时才能保存", async () => {
    const save = page.getByRole("button", { name: "保存", exact: true });
    expect(await save.isDisabled()).toBe(true);
    await page.getByText("+ 加个标签").click();
    await page.getByLabel("标签", { exact: true }).fill("克制，动作");
    await page.getByLabel("作者批注").fill("动作代替解释");
    await save.click();
    await page.getByText("已保存批注。").waitFor();
    expect(patches).toEqual([{ author_note: "动作代替解释", tags: ["克制", "动作"] }]);
    expect(await save.isDisabled()).toBe(true);
  });

  it("多处改稿按需展开，切换记录后收起", async () => {
    const rows = page.getByRole("list", { name: "改稿记录" }).getByRole("button");
    await rows.nth(1).click();
    const choose = page.getByText("只挑部分片段给 AI");
    await choose.waitFor();
    expect(await page.getByRole("checkbox").count()).toBe(0);
    await choose.click();
    expect(await page.getByRole("checkbox").count()).toBe(2);
    expect(await page.locator("p del + ins").last().textContent()).toBe("夜幕降临");
    await rows.first().click();
    await page.getByText("共 1 处改动", { exact: false }).waitFor();
    await rows.nth(1).click();
    await choose.waitFor();
    expect(await page.getByRole("checkbox").count()).toBe(0);
  });

  it("移出失败时保留参考，显示错误并允许重试", async () => {
    await page.route("**/one/memory", route => route.fulfill({
      status: 409, json: { error: { why: "改稿已变更" } },
    }), { times: 1 });
    await page.getByRole("button", { name: "下次写作参考" }).click();
    const remove = page.getByRole("button", { name: "移出参考" });
    await remove.click();
    await page.getByRole("alert").waitFor();
    expect(await page.getByRole("alert").innerText()).toContain("改稿已变更");
    expect(await remove.isEnabled()).toBe(true);
    await remove.click();
    await page.getByText(/自动带上 0 条/).waitFor();
  });

  it("宽屏并排，原始内容默认折叠，移出参考更新列表和预览", async () => {
    const note = page.getByLabel("作者批注");
    await note.fill("未保存的批注");
    await page.setViewportSize({ width: 720, height: 900 });
    const aside = page.locator("aside");
    await aside.getByText("带入 1 处改稿").waitFor();
    expect(await page.locator(".revision-tabs").isVisible()).toBe(false);
    expect(await aside.textContent()).not.toContain("hunk_");
    const details = aside.locator("details");
    expect(await details.locator("summary").innerText()).toBe("查看发给 AI 的原始文本与目录（高级）");
    expect(await details.evaluate(element => element.hasAttribute("open"))).toBe(false);
    expect(await details.locator("pre").allTextContents()).toEqual(["## 改稿\n\n原始示范", "目录内容"]);
    await aside.getByText("移出参考").evaluate(button => {
      if (!(button instanceof HTMLButtonElement)) throw new Error("移出参考应为按钮");
      button.click();
      button.click();
    });
    await aside.getByText(/自动带上 0 条/).waitFor();
    await page.locator("ul").getByText("不给 AI 看").waitFor();
    await page.getByLabel("是否给 AI 参考").getByRole("button", { name: "不给 AI 看", pressed: true }).waitFor();
    expect(await note.inputValue()).toBe("未保存的批注");
    expect(patches).toEqual([{ memory_status: "archived" }]);
  });
});
