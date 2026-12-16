/**
 * 写作页状态：草稿按章节分开、刷新恢复、摘要冲突与保存回写。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  readWorkbench: vi.fn(),
  saveChapterProse: vi.fn(),
}));

vi.mock("../api/writing", async () => {
  const actual = await vi.importActual<typeof import("../api/writing")>("../api/writing");
  return { ...actual, readWorkbench: api.readWorkbench, saveChapterProse: api.saveChapterProse };
});

import { WorkspaceApiError } from "../api/workspace";
import type { WritingWorkbenchView } from "../api/writing";
import { useWritingStore, writingDraftKey } from "./writing";

function workbench(text = "初始正文", digest = "d1"): WritingWorkbenchView {
  return {
    workspace_id: "ws1",
    selection: { kind: "chapter", chapter_id: "ch1" },
    plan_revision: "plan_1",
    book: {
      structure_exists: true,
      chapters: [{
        id: "ch1", order: 0, title: "第一章", summary: "发现钥匙", prose_path: "正文/0001.md",
      }],
    },
    chapter: {
      plan: {
        id: "ch1", order: 0, title: "第一章", moves: [], prose_path: "正文/0001.md",
      },
      prose: { path: "正文/0001.md", digest, text, editable: false },
      index: null,
    },
    model_support: { available: false, disabled_reason: "没有模型", supported_assists: [] },
    view_revision: "view_1",
  };
}

let storage: Map<string, string>;

beforeEach(() => {
  storage = new Map();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value); },
    removeItem: (key: string) => { storage.delete(key); },
  });
  useWritingStore.getState().reset();
  vi.clearAllMocks();
  api.readWorkbench.mockResolvedValue(workbench());
});

afterEach(() => {
  useWritingStore.getState().reset();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("草稿与保存", () => {
  it("按章节保存草稿，保存成功后回写摘要并在刷新时沿用本地文字", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    const key = writingDraftKey("ws1", "ch1");
    expect(useWritingStore.getState().drafts[key]).toMatchObject({ text: "初始正文", dirty: false });

    useWritingStore.getState().updateText("ws1", "ch1", "本地修改");
    expect(useWritingStore.getState().drafts[key]).toMatchObject({ text: "本地修改", dirty: true });

    api.saveChapterProse.mockResolvedValue({
      path: "正文/0001.md", prose_digest: "d2", plan_revision: "plan_2",
      committed_change_id: "change_1", revision_id: null, index: null,
    });
    expect(await useWritingStore.getState().save("ws1", "ch1")).toBe(true);

    const call = api.saveChapterProse.mock.calls[0];
    expect(call?.[2]).toMatchObject({
      text: "本地修改",
      expected_digest: "d1",
    });
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      text: "本地修改",
      baseDigest: "d2",
      dirty: false,
    });
    expect(useWritingStore.getState().workbench?.chapter?.prose?.digest).toBe("d2");
    expect(storage.size).toBe(0);
  });

  it("摘要冲突保留本地文字，载入服务端版本后清除冲突", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    useWritingStore.getState().updateText("ws1", "ch1", "我的修改");
    api.saveChapterProse.mockRejectedValue(new WorkspaceApiError(
      "PROSE_DIGEST_MISMATCH", "正文已被修改", "比较后再保存", 409, "正文/0001.md",
      { current_text: "服务端修改", current_digest: "server_digest" },
    ));

    expect(await useWritingStore.getState().save("ws1", "ch1")).toBe(false);
    const key = writingDraftKey("ws1", "ch1");
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      text: "我的修改",
      dirty: true,
      conflict: { serverText: "服务端修改", serverDigest: "server_digest" },
    });

    expect(await store.flushAndSeal("ws1")).toBe(false);
    api.readWorkbench.mockResolvedValue(workbench("服务端修改", "server_digest"));
    await useWritingStore.getState().adoptServer("ws1", "ch1");
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      text: "服务端修改",
      dirty: false,
      conflict: null,
    });
  });
});

describe("无感改稿", () => {
  const key = writingDraftKey("ws1", "ch1");
  const current = () => useWritingStore.getState().drafts[key];

  it("停笔 1200ms 自动保存，连续改稿共用会话，离开前保存剩余文字再封口", async () => {
    vi.useFakeTimers();
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    const session = current().editSessionId;
    expect(session).toMatch(/^edit-/);
    api.saveChapterProse.mockResolvedValueOnce({ prose_digest: "d2", revision_id: "rev1" })
      .mockResolvedValueOnce({ prose_digest: "d3", revision_id: "rev1" })
      .mockResolvedValueOnce({ prose_digest: "d4", revision_id: "rev1" });
    store.updateText("ws1", "ch1", "初稿");
    await vi.advanceTimersByTimeAsync(1199);
    expect(api.saveChapterProse).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(current().coalescedSaves).toBe(1);
    store.updateText("ws1", "ch1", "第二稿");
    await vi.advanceTimersByTimeAsync(1200);
    expect(current()).toMatchObject({
      editSessionId: session, coalescedSaves: 2, sessionBaselineText: "初始正文",
      baseText: "第二稿", sessionRevisionId: "rev1", lastRevisionId: "rev1",
    });
    store.updateText("ws1", "ch1", "封口稿");
    expect(await store.flushAndSeal("ws1")).toBe(true);
    await vi.advanceTimersByTimeAsync(2000);
    expect(api.saveChapterProse.mock.calls.map(call => call[2].edit_session_id)).toEqual([session, session, session]);
    expect(api.saveChapterProse.mock.lastCall?.[2]).toMatchObject({ expected_digest: "d3", text: "封口稿" });
    expect(current()).toMatchObject({
      dirty: false, sessionBaselineText: "封口稿", sessionRevisionId: null, coalescedSaves: 0,
    });
    expect(current().editSessionId).not.toBe(session);
  });

  it("迟到的工作台读取不能覆盖刚刚保存的改稿或重置会话", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    const session = current().editSessionId;
    let finish!: (view: WritingWorkbenchView) => void;
    api.readWorkbench.mockReturnValueOnce(new Promise<WritingWorkbenchView>(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(workbench("新正文", "d2"));
    const refresh = store.refresh();
    store.updateText("ws1", "ch1", "新正文");
    api.saveChapterProse.mockResolvedValueOnce({ prose_digest: "d2", revision_id: "rev1" });
    await store.save("ws1", "ch1");
    finish(workbench());
    await refresh;
    expect(current()).toMatchObject({
      text: "新正文", baseDigest: "d2", sessionBaselineText: "初始正文", editSessionId: session, sessionRevisionId: "rev1",
    });
  });

  it("回到会话起点后清除本次修订", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    api.saveChapterProse.mockResolvedValueOnce({ prose_digest: "d2", revision_id: "rev1" })
      .mockResolvedValueOnce({ prose_digest: "d1", revision_id: null });
    store.updateText("ws1", "ch1", "修改");
    await store.save("ws1", "ch1");
    expect(current().sessionRevisionId).toBe("rev1");
    store.updateText("ws1", "ch1", "初始正文");
    await store.save("ws1", "ch1");
    expect(current().sessionRevisionId).toBeNull();
  });

  it("封口等待在途保存并补存新输入，保存失败保留原会话", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    const session = current().editSessionId;
    api.saveChapterProse.mockResolvedValueOnce({ prose_digest: "d2", revision_id: "rev1" })
      .mockRejectedValueOnce(new Error("网络中断"));
    store.updateText("ws1", "ch1", "修改");
    const saving = store.save("ws1", "ch1");
    store.updateText("ws1", "ch1", "继续输入");
    expect(await store.flushAndSeal("ws1")).toBe(false);
    expect(await saving).toBe(true);
    expect(api.saveChapterProse.mock.lastCall?.[2]).toMatchObject({ text: "继续输入", expected_digest: "d2" });
    expect(current()).toMatchObject({ dirty: true, editSessionId: session, sessionRevisionId: "rev1" });
  });
});

describe("刷新恢复", () => {
  it("恢复本地存储里的未保存文字；服务端摘要不同则进入冲突", async () => {
    const key = writingDraftKey("ws1", "ch1");
    storage.set(`hastings.writing.draft.ws1.ch1`, JSON.stringify({
      text: "刷新前的草稿", baseText: "初始正文", baseDigest: "d1",
    }));
    await useWritingStore.getState().load("ws1", { chapterId: "ch1" });
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      text: "刷新前的草稿",
      dirty: true,
      conflict: null,
    });

    useWritingStore.getState().reset();
    storage.set(`hastings.writing.draft.ws1.ch1`, JSON.stringify({
      text: "旧设备草稿", baseText: "旧正文", baseDigest: "old_digest",
    }));
    await useWritingStore.getState().load("ws1", { chapterId: "ch1" });
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      text: "旧设备草稿",
      dirty: false,
      conflict: { serverText: "初始正文", serverDigest: "d1" },
    });
  });
});

describe("稿纸修订草稿", () => {
  it("修订模式写入的草稿标记为等待确认，保存后清掉标记并记下修订", async () => {
    await useWritingStore.getState().load("ws1", { chapterId: "ch1" });
    useWritingStore.getState().updateText("ws1", "ch1", "亲手改的一段", false, true);
    const key = writingDraftKey("ws1", "ch1");
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      dirty: true,
      confirmRequired: true,
    });
    expect(JSON.parse(storage.get(`hastings.writing.draft.ws1.ch1`) ?? "{}")).toMatchObject({
      confirmRequired: true,
    });

    api.saveChapterProse.mockResolvedValue({
      path: "正文/0001.md", prose_digest: "d2", plan_revision: "plan_2",
      committed_change_id: "change_1", revision_id: "rev_1", index: null,
    });
    expect(await useWritingStore.getState().save("ws1", "ch1")).toBe(true);
    expect(useWritingStore.getState().drafts[key]).toMatchObject({
      dirty: false,
      confirmRequired: false,
      lastRevisionId: "rev_1",
    });
  });

  it("仅在正文、批注和标签均相同时复用失败请求的键", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    store.updateText("ws1", "ch1", "修订正文", false, true);
    api.saveChapterProse.mockRejectedValue(new Error("网络中断"));
    async function attempt(authorNote: string, tags: string[]) {
      expect(await store.save("ws1", "ch1", { authorNote, tags })).toBe(false);
      return api.saveChapterProse.mock.lastCall![2];
    }

    const first = await attempt(" 留白 ", [" 动作 ", "动作"]);
    expect(first).toMatchObject({ text: "修订正文", expected_digest: "d1", author_note: "留白", tags: ["动作"] });
    expect(first.request_key).toBeTruthy();
    expect((await attempt("留白", ["动作"])).request_key).toBe(first.request_key);
    const changed = await attempt("克制", ["动作"]);
    expect(changed.request_key).not.toBe(first.request_key);
    const retagged = await attempt("克制", ["短句"]);
    expect(retagged.request_key).not.toBe(changed.request_key);
    const cleared = await attempt("  ", [" "]);
    expect(cleared.request_key).not.toBe(retagged.request_key);
    expect(cleared).not.toHaveProperty("author_note");
    expect(cleared).not.toHaveProperty("tags");
  });

  it("切换作品前不自动提交待确认修订，冲突覆盖时携带当前批注和标签", async () => {
    const store = useWritingStore.getState();
    await store.load("ws1", { chapterId: "ch1" });
    store.updateText("ws1", "ch1", "本地正文", false, true);
    store.flush("ws1");
    expect(api.saveChapterProse).not.toHaveBeenCalled();
    api.saveChapterProse.mockRejectedValueOnce(new WorkspaceApiError(
      "PROSE_DIGEST_MISMATCH", "冲突", "比较正文", 409, "正文/0001.md",
      { current_text: "新正文", current_digest: "d2" },
    )).mockResolvedValue({ path: "正文/0001.md", prose_digest: "d3" });
    expect(await store.save("ws1", "ch1")).toBe(false);
    expect(await store.overrideWithLocal("ws1", "ch1", { authorNote: "保留动作", tags: ["克制"] })).toBe(true);
    expect(api.saveChapterProse.mock.lastCall![2]).toMatchObject({
      expected_digest: "d2", text: "本地正文", author_note: "保留动作", tags: ["克制"],
    });
  });

  it("刷新后恢复的待确认草稿不会自动入稿", async () => {
    storage.set(`hastings.writing.draft.ws1.ch1`, JSON.stringify({
      text: "刷新前没确认的修订",
      baseText: "初始正文",
      baseDigest: "d1",
      confirmRequired: true,
    }));
    vi.useFakeTimers();
    try {
      await useWritingStore.getState().load("ws1", { chapterId: "ch1" });
      vi.advanceTimersByTime(2000);
      expect(api.saveChapterProse).not.toHaveBeenCalled();
      expect(useWritingStore.getState().drafts[writingDraftKey("ws1", "ch1")]).toMatchObject({
        text: "刷新前没确认的修订",
        dirty: true,
        confirmRequired: true,
      });
    } finally {
      vi.useRealTimers();
    }
  });
});
