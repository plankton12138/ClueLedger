import { beforeEach, describe, expect, it, vi } from "vitest";

import { listWorkspaceRevisions, parseRevisionTags, readRevisionMemoryPreview, updateRevisionMemory } from "./revisions";
import { request } from "./workspace";

vi.mock("./workspace", () => ({ request: vi.fn() }));

beforeEach(() => vi.clearAllMocks());

describe("修订标签", () => {
  it("按三种分隔符拆分，去掉空项和重复标签并保留顺序", () => {
    expect(parseRevisionTags(" 克制， 动作、克制,, 短句、 ")).toEqual(["克制", "动作", "短句"]);
    expect(parseRevisionTags(" ，、, ")).toEqual([]);
  });

  it("按 Unicode 字符截断，截断后去重并只保留前八项", () => {
    const long = "雪".repeat(31) + "🌸";
    expect(parseRevisionTags(`${long}甲,${long}乙,1,2,3,4,5,6,7,8`))
      .toEqual([long, "1", "2", "3", "4", "5", "6", "7"]);
  });
});

describe("修订记忆接口", () => {
  it("读取全书列表，按需编码章节、状态和数量", async () => {
    const page = { items: [], total: 0 };
    vi.mocked(request).mockResolvedValue(page);
    expect(await listWorkspaceRevisions("ws")).toBe(page);
    expect(request).toHaveBeenCalledWith("/ws/story/revisions");
    await listWorkspaceRevisions("ws", { chapterId: "a&b", status: "pinned", limit: 12 });
    expect(request).toHaveBeenCalledWith("/ws/story/revisions?chapter_id=a%26b&status=pinned&limit=12");
  });

  it("只提交变更字段，允许清空指定片段和批注", async () => {
    const patch = { author_note: "", selected_hunk_ids: [], tags: ["留白"] };
    const result = { revision: { id: "r1", ...patch }, hunks: [] };
    vi.mocked(request).mockResolvedValue(result);
    expect(await updateRevisionMemory("ws", "r1", patch)).toBe(result);
    expect(request).toHaveBeenCalledWith("/ws/story/revisions/r1/memory", {
      method: "PATCH", body: JSON.stringify(patch),
    });
  });

  it("原样返回注入文本和只读目录", async () => {
    const preview = { rendered_text: "示范", vfs_index_text: "目录" };
    vi.mocked(request).mockResolvedValue(preview);
    expect(await readRevisionMemoryPreview("ws")).toBe(preview);
    expect(request).toHaveBeenCalledWith("/ws/story/revisions/memory-preview");
  });
});
