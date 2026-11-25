import { describe, expect, it } from "vitest";

import type { Catalog, FileEntry } from "../../api/workspace";
import { referenceGroups } from "./ReferencePicker";

function entry(path: string, title: string, exists: boolean): FileEntry {
  return {
    path,
    title,
    display_title: title,
    kind: "chapter",
    order: "",
    chapter_number: null,
    chapter_type: null,
    exists,
    size: exists ? 10 : 0,
    metadata_warnings: [],
  };
}

describe("referenceGroups", () => {
  it("只列出真实存在的章节", () => {
    const catalog = {
      chapters: [entry("正文/0001.md", "第一章", true), entry("正文/0002.md", "第二章", false)],
    } satisfies Catalog;

    expect(referenceGroups(catalog)).toEqual([
      { label: "正文", entries: [expect.objectContaining({ path: "正文/0001.md" })] },
    ]);
  });
});
