/**
 * 写作工作台的接口。
 *
 * 与后端 `workspace/story_api.py` 一一对应。页面只发送
 * 自然语言、章节标识与「读到的版本」，标识、修订与路径都由服务端生成。
 */

import { request } from "./workspace";

export interface ChapterPlanView {
  id: string;
  order: number;
  title: string | null;
  prose_path: string | null;
  moves: Record<string, unknown>[];
}

export interface ChapterSummary {
  id: string;
  order: number;
  title: string | null;
  summary: string;
  prose_path: string | null;
}

export interface WritingBookView {
  structure_exists: boolean;
  chapters: ChapterSummary[];
}

export interface WritingProseView {
  path: string;
  digest: string;
  text: string;
  editable: false;
}

export interface ChapterView {
  plan: ChapterPlanView | null;
  prose: WritingProseView | null;
  index?: null;
}

export interface ModelSupportView {
  available: boolean;
  disabled_reason: string | null;
  supported_assists: string[];
}

export interface WritingWorkbenchView {
  workspace_id: string;
  selection: Record<string, string>;
  plan_revision: string | null;
  book: WritingBookView;
  chapter: ChapterView | null;
  model_support: ModelSupportView;
  view_revision: string;
}

export interface WorkbenchSelection {
  chapterId?: string | null;
  prosePath?: string | null;
}

export interface ProseSaveResult {
  path: string;
  prose_digest: string;
  plan_revision: string | null;
  committed_change_id: string;
  /** 本次保存产生的修订；首次起草、纯追加或内容未变时为空。 */
  revision_id: string | null;
  index?: null;
}

/** 工作台的读取：选择章节时带 `chapter_id`，只读打开文件时带 `prose_path`。 */
export function readWorkbench(
  workspaceId: string,
  selection: WorkbenchSelection = {},
  signal?: AbortSignal,
): Promise<WritingWorkbenchView> {
  const params = new URLSearchParams();
  if (selection.chapterId) params.set("chapter_id", selection.chapterId);
  else if (selection.prosePath) params.set("prose_path", selection.prosePath);
  const query = params.size ? `?${params}` : "";
  return request<WritingWorkbenchView>(`/${workspaceId}/story/workbench${query}`, { signal });
}

export function renameChapter(
  workspaceId: string,
  chapterId: string,
  input: { title?: string | null; expected_plan_revision: string; request_key: string },
): Promise<{ chapter_id: string; title: string | null; plan_revision: string; change_id: string }> {
  return request(`/${workspaceId}/story/chapters/${chapterId}`, {
    method: "PUT",
    body: JSON.stringify(input),
  });
}

export function renameUnplannedProse(
  workspaceId: string,
  input: { path: string; title: string; expected_digest: string },
): Promise<{ path: string; title: string; digest: string }> {
  return request(`/${workspaceId}/story/prose-title`, {
    method: "PUT",
    body: JSON.stringify(input),
  });
}

export function saveChapterProse(
  workspaceId: string,
  chapterId: string,
  input: {
    text: string;
    expected_digest: string;
    draft_revision: string;
    edit_session_id?: string;
    author_note?: string;
    tags?: string[];
    request_key: string;
  },
): Promise<ProseSaveResult> {
  return request(`/${workspaceId}/story/chapters/${chapterId}/prose`, {
    method: "PUT",
    body: JSON.stringify(input),
  });
}

/** 同一次操作重试沿用同一个键；新输入必须重新生成。 */
export function writingKey(prefix: string): string {
  const suffix =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${suffix}`;
}
