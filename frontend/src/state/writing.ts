/** 按章节保留草稿，以服务端摘要检测冲突，以编辑会话合并连续改稿。 */

import { create } from "zustand";

import { parseRevisionTags } from "../api/revisions";
import { errorMessage } from "../api/errors";
import { WorkspaceApiError } from "../api/workspace";
import { useWorkspaceStore } from "./workspace";
import {
  readWorkbench,
  renameChapter as renameChapterApi,
  renameUnplannedProse as renameUnplannedProseApi,
  saveChapterProse,
  writingKey,
  type WritingWorkbenchView,
  type WorkbenchSelection,
} from "../api/writing";

const DRAFT_PREFIX = "hastings.writing.draft.";
const AUTOSAVE_DELAY = 1200;

export interface DraftConflict {
  serverText: string;
  serverDigest: string;
}

export interface WritingDraft {
  text: string;
  /** 最后一次服务端确认的文字与摘要；保存前用它比较。 */
  baseText: string;
  baseDigest: string;
  sessionBaselineText: string;
  editSessionId: string;
  sessionRevisionId: string | null;
  coalescedSaves: number;
  dirty: boolean;
  saving: boolean;
  error: string | null;
  conflict: DraftConflict | null;
  savedAt: string | null;
  /** 同一内容的网络重试复用同一个请求键。 */
  pendingKey: string | null;
  pendingText: string | null;
  pendingMeta?: string | null;
  /** 最近一次保存产生的修订；首次起草或内容未变时为空。 */
  lastRevisionId: string | null;
  /** 旧版待确认草稿恢复时不启动定时保存。 */
  confirmRequired: boolean;
}

interface PersistedDraft {
  text: string;
  baseText: string;
  baseDigest: string;
  confirmRequired?: boolean;
}

interface SaveOptions {
  authorNote?: string;
  tags?: string[];
}

interface WritingStore {
  workspaceId: string | null;
  selection: WorkbenchSelection;
  workbench: WritingWorkbenchView | null;
  loading: boolean;
  error: string | null;
  drafts: Record<string, WritingDraft>;

  load(workspaceId: string, selection?: WorkbenchSelection): Promise<void>;
  refresh(workspaceId?: string, selection?: WorkbenchSelection): Promise<void>;
  updateText(workspaceId: string, chapterId: string, text: string, schedule?: boolean, confirmRequired?: boolean): void;
  /** 修改章节名；返回错误文案，成功后刷新工作台。 */
  renameChapter(workspaceId: string, chapterId: string, title: string | null, expectedPlanRevision: string): Promise<string | null>;
  /** 修改未挂章节正文的首行标题；返回错误文案。 */
  renameProse(workspaceId: string, path: string, title: string, expectedDigest: string): Promise<string | null>;
  save(workspaceId: string, chapterId: string, options?: SaveOptions): Promise<boolean>;
  adoptServer(workspaceId: string, chapterId: string): Promise<void>;
  overrideWithLocal(workspaceId: string, chapterId: string, options?: SaveOptions): Promise<boolean>;
  discardLocal(workspaceId: string, chapterId: string): Promise<void>;
  flushAndSeal(workspaceId: string): Promise<boolean>;
  flush(workspaceId: string): void;

  reset(): void;
}

const saveTimers: Record<string, ReturnType<typeof setTimeout>> = {};
let loadToken = 0;

export function writingDraftKey(workspaceId: string, chapterId: string): string {
  return `${workspaceId}::${chapterId}`;
}

function storage(): Storage | null {
  try {
    return globalThis.localStorage ? globalThis.localStorage : null;
  } catch {
    return null;
  }
}

function readPersisted(workspaceId: string, chapterId: string): PersistedDraft | null {
  const store = storage();
  if (!store) return null;
  try {
    const raw = store.getItem(`${DRAFT_PREFIX}${workspaceId}.${chapterId}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedDraft> | null;
    if (!parsed || typeof parsed.text !== "string" || typeof parsed.baseDigest !== "string") return null;
    return {
      text: parsed.text,
      baseText: typeof parsed.baseText === "string" ? parsed.baseText : "",
      baseDigest: parsed.baseDigest,
      confirmRequired: parsed.confirmRequired === true,
    };
  } catch {
    return null;
  }
}

function writePersisted(workspaceId: string, chapterId: string, draft: WritingDraft): void {
  const store = storage();
  if (!store) return;
  try {
    store.setItem(
      `${DRAFT_PREFIX}${workspaceId}.${chapterId}`,
      JSON.stringify({
        text: draft.text,
        baseText: draft.baseText,
        baseDigest: draft.baseDigest,
        confirmRequired: draft.confirmRequired,
      } satisfies PersistedDraft),
    );
  } catch {
    // 存储不可写或配额满时只放弃刷新恢复能力，不影响本次编辑。
  }
}

function clearPersisted(workspaceId: string, chapterId: string): void {
  const store = storage();
  if (!store) return;
  try {
    store.removeItem(`${DRAFT_PREFIX}${workspaceId}.${chapterId}`);
  } catch {
    // 与写入相同：清理失败不改变正文状态。
  }
}

function newSession(sessionBaselineText: string) {
  return {
    sessionBaselineText,
    editSessionId: writingKey("edit"),
    sessionRevisionId: null,
    coalescedSaves: 0,
  };
}

function cancelSave(key: string) {
  clearTimeout(saveTimers[key]);
  delete saveTimers[key];
}

function seedDraft(
  previous: Record<string, WritingDraft>,
  workspaceId: string,
  chapterId: string,
  serverText: string,
  serverDigest: string,
): WritingDraft {
  const key = writingDraftKey(workspaceId, chapterId);
  const local = previous[key];
  if (local?.saving || (local && !local.conflict && local.baseDigest === serverDigest)) return local;
  const persisted = readPersisted(workspaceId, chapterId);
  if (local?.conflict) {
    return {
      ...local,
      baseText: serverText,
      baseDigest: serverDigest,
      conflict: { serverText, serverDigest },
    };
  }
  if (local?.dirty) {
    // 本地还有未保存文字，服务端摘要已改变。
    return {
      ...local,
      conflict: { serverText, serverDigest },
      error: null,
      pendingKey: null,
      pendingText: null,
      pendingMeta: null,
      lastRevisionId: local.lastRevisionId,
    };
  }
  if (persisted && persisted.text !== serverText) {
    const conflict = persisted.baseDigest === serverDigest ? null : { serverText, serverDigest };
    return {
      ...newSession(serverText),
      text: persisted.text,
      baseText: conflict ? serverText : persisted.baseText,
      baseDigest: persisted.baseDigest || serverDigest,
      dirty: conflict === null,
      saving: false,
      error: null,
      conflict,
      savedAt: null,
      pendingKey: null,
      pendingText: null,
      pendingMeta: null,
      lastRevisionId: local?.lastRevisionId ?? null,
      confirmRequired: persisted.confirmRequired === true,
    };
  }
  clearPersisted(workspaceId, chapterId);
  return {
    ...newSession(serverText),
    text: serverText,
    baseText: serverText,
    baseDigest: serverDigest,
    dirty: false,
    saving: false,
    error: null,
    conflict: null,
    savedAt: null,
    pendingKey: null,
    pendingText: null,
    pendingMeta: null,
    lastRevisionId: null,
    confirmRequired: false,
  };
}

function scheduleSave(workspaceId: string, chapterId: string): void {
  const key = writingDraftKey(workspaceId, chapterId);
  cancelSave(key);
  saveTimers[key] = setTimeout(() => {
    delete saveTimers[key];
    if (!useWritingStore.getState().drafts[key]?.confirmRequired) {
      void useWritingStore.getState().save(workspaceId, chapterId);
    }
  }, AUTOSAVE_DELAY);
}

function flushDrafts(workspaceId: string, drafts: Record<string, WritingDraft>): void {
  const prefix = `${workspaceId}::`;
  for (const key of Object.keys(drafts)) {
    const draft = drafts[key];
    if (key.startsWith(prefix) && draft?.dirty && !draft.confirmRequired) {
      void useWritingStore.getState().save(workspaceId, key.slice(prefix.length));
    }
  }
}

export const useWritingStore = create<WritingStore>()((set, get) => ({
  workspaceId: null,
  selection: {},
  workbench: null,
  loading: false,
  error: null,
  drafts: {},

  async load(workspaceId, selection = {}) {
    const token = ++loadToken;
    const beforeLoad = get().drafts;
    const previousWorkspace = get().workspaceId;
    if (previousWorkspace && previousWorkspace !== workspaceId) {
      flushDrafts(previousWorkspace, get().drafts);
      set({ workbench: null });
    }
    set({
      workspaceId,
      selection,
      loading: true,
      error: null,
    });
    try {
      const view = await readWorkbench(workspaceId, selection);
      if (token !== loadToken || get().workspaceId !== workspaceId) return;
      const drafts = { ...get().drafts };
      const chapter = view.chapter;
      if (chapter?.plan && chapter.prose) {
        const key = writingDraftKey(workspaceId, chapter.plan.id);
        // 读取期间保存已完成，旧快照不能覆盖新的正文或摘要。
        if (beforeLoad[key]?.baseDigest !== drafts[key]?.baseDigest) {
          return get().load(workspaceId, selection);
        }
        drafts[key] = seedDraft(
          drafts,
          workspaceId,
          chapter.plan.id,
          chapter.prose.text,
          chapter.prose.digest,
        );
      }
      set({
        workbench: view,
        loading: false,
        error: null,
        drafts,
      });
      // 从本地存储恢复的未保存文字继续自动保存；冲突草稿等作者决定。
      const prefix = `${workspaceId}::`;
      for (const [key, draft] of Object.entries(get().drafts)) {
        // 兼容旧版本保留的待确认草稿。
        if (key.startsWith(prefix) && draft.dirty && !draft.conflict && !draft.confirmRequired) {
          scheduleSave(workspaceId, key.slice(prefix.length));
        }
      }
    } catch (error) {
      if (token !== loadToken || get().workspaceId !== workspaceId) return;
      set({ loading: false, error: errorMessage(error, "写作工作台") });
    }
  },

  async refresh(workspaceId, selection) {
    const id = workspaceId ?? get().workspaceId;
    if (!id) return;
    await get().load(id, selection ?? get().selection);
  },

  updateText(workspaceId, chapterId, text, schedule = true, confirmRequired = false) {
    const key = writingDraftKey(workspaceId, chapterId);
    const current = get().drafts[key];
    if (!current) return;
    const dirty = text !== current.baseText;
    const next: WritingDraft = {
      ...current,
      text,
      dirty,
      error: null,
      confirmRequired: dirty && confirmRequired,
      // 新文字必须重新取请求键；同一文字的失败重试才复用旧键。
      ...(text === current.pendingText ? {} : { pendingKey: null, pendingText: null, pendingMeta: null }),
    };
    set(state => ({ drafts: { ...state.drafts, [key]: next } }));
    cancelSave(key);
    if (next.dirty || next.conflict || next.saving) {
      writePersisted(workspaceId, chapterId, next);
      // 中文输入法组合期间先不排队保存；组合结束后再按同一次输入处理。
      if (schedule && !next.conflict) scheduleSave(workspaceId, chapterId);
    } else {
      clearPersisted(workspaceId, chapterId);
    }
  },

  async renameChapter(workspaceId, chapterId, title, expectedPlanRevision) {
    const key = writingDraftKey(workspaceId, chapterId);
    const draft = get().drafts[key];
    if (draft?.conflict) return "章节：正文有未处理的版本冲突。建议：先处理正文冲突再改名。";
    if (draft?.dirty) {
      const saved = await get().save(workspaceId, chapterId);
      if (!saved) return "章节：正文还有未保存的修改。建议：先处理正文冲突再改名。";
    }
    try {
      await renameChapterApi(workspaceId, chapterId, {
        title: title?.trim() || null,
        expected_plan_revision: expectedPlanRevision,
        request_key: writingKey(`chapter-rename-${chapterId}`),
      });
      await get().refresh(workspaceId);
      return null;
    } catch (error) {
      return errorMessage(error, `章节/${chapterId}`);
    }
  },

  async renameProse(workspaceId, path, title, expectedDigest) {
    try {
      await renameUnplannedProseApi(workspaceId, {
        path,
        title: title.trim(),
        expected_digest: expectedDigest,
      });
      await Promise.all([
        get().refresh(workspaceId),
        useWorkspaceStore.getState().refreshCatalog(),
      ]);
      const workspace = useWorkspaceStore.getState();
      if (workspace.currentId === workspaceId && workspace.selectedPath === path) {
        await workspace.openPath(path);
      }
      return null;
    } catch (error) {
      return errorMessage(error, path);
    }
  },

  async save(workspaceId, chapterId, options) {
    const key = writingDraftKey(workspaceId, chapterId);
    const draft = get().drafts[key];
    if (!draft || draft.saving || !draft.dirty || draft.conflict) return false;
    const authorNote = options?.authorNote?.trim() ?? "";
    const tags = parseRevisionTags(options?.tags?.join(",") ?? "");
    cancelSave(key);
    const pendingMeta = JSON.stringify({ authorNote, tags, edit_session_id: draft.editSessionId });
    const requestKey = draft.pendingKey && draft.pendingText === draft.text && draft.pendingMeta === pendingMeta
      ? draft.pendingKey
      : writingKey(`prose-${chapterId}`);
    const sent = draft.text;
    set(state => ({
      drafts: {
        ...state.drafts,
        [key]: {
          ...state.drafts[key]!,
          saving: true,
          error: null,
          pendingKey: requestKey,
          pendingText: sent,
          pendingMeta,
        },
      },
    }));
    try {
      const result = await saveChapterProse(workspaceId, chapterId, {
        text: sent,
        edit_session_id: draft.editSessionId,
        ...(authorNote && { author_note: authorNote }),
        ...(tags.length > 0 && { tags }),
        expected_digest: draft.baseDigest,
        draft_revision: requestKey,
        request_key: requestKey,
      });
      if (get().drafts[key]?.editSessionId !== draft.editSessionId) return false;
      let followUp = false;
      set(state => {
        const current = state.drafts[key];
        if (!current) return {};
        const typedMore = current.text !== sent;
        followUp = typedMore;
        const nextDraft: WritingDraft = {
          ...current,
          baseText: sent,
          baseDigest: result.prose_digest,
          dirty: typedMore,
          saving: false,
          error: null,
          conflict: null,
          savedAt: new Date().toISOString(),
          pendingKey: null,
          pendingText: null,
          pendingMeta: null,
          sessionRevisionId: result.revision_id ?? (sent === current.sessionBaselineText ? null : current.sessionRevisionId),
          coalescedSaves: current.coalescedSaves + (result.revision_id ? 1 : 0),
          lastRevisionId: result.revision_id ?? current.lastRevisionId,
          confirmRequired: false,
        };
        const currentView = state.workbench;
        const workbench = currentView?.workspace_id === workspaceId
          ? {
              ...currentView,
              plan_revision: result.plan_revision ?? currentView.plan_revision,
              chapter: currentView.chapter?.plan?.id === chapterId
                ? {
                    ...currentView.chapter,
                    plan: currentView.chapter.plan
                      ? { ...currentView.chapter.plan, prose_path: result.path }
                      : null,
                    prose: {
                      ...currentView.chapter.prose!,
                      path: result.path,
                      text: sent,
                      digest: result.prose_digest,
                      editable: false as const,
                    },
                    index: null,
                  }
                : currentView.chapter,
            }
          : currentView;
        return { drafts: { ...state.drafts, [key]: nextDraft }, workbench };
      });
      if ((result.revision_id || draft.sessionRevisionId) && typeof window !== "undefined") {
        window.dispatchEvent(
          new CustomEvent("hastings:revision-changed", { detail: { chapterId } }),
        );
      }
      const latest = get().drafts[key];
      if (latest?.dirty) {
        writePersisted(workspaceId, chapterId, latest);
        if (followUp && !saveTimers[key]) scheduleSave(workspaceId, chapterId);
      } else clearPersisted(workspaceId, chapterId);
      return true;
    } catch (error) {
      if (get().drafts[key]?.editSessionId !== draft.editSessionId) return false;
      if (error instanceof WorkspaceApiError && error.code === "PROSE_DIGEST_MISMATCH") {
        const serverText = String(error.details.current_text ?? "");
        const serverDigest = String(error.details.current_digest ?? "");
        set(state => ({
          drafts: {
            ...state.drafts,
            [key]: {
              ...state.drafts[key]!,
              saving: false,
              error: null,
              pendingKey: null,
              pendingText: null,
              pendingMeta: null,
              conflict: { serverText, serverDigest },
            },
          },
        }));
        return false;
      }
      set(state => ({
        drafts: {
          ...state.drafts,
          [key]: {
            ...state.drafts[key]!,
            saving: false,
            error: errorMessage(error, `章节/${chapterId}`),
            pendingKey: requestKey,
            pendingText: sent,
          },
        },
      }));
      return false;
    }
  },

  async adoptServer(workspaceId, chapterId) {
    const key = writingDraftKey(workspaceId, chapterId);
    const draft = get().drafts[key];
    if (!draft?.conflict) return;
    set(state => ({
      drafts: {
        ...state.drafts,
        [key]: {
          ...state.drafts[key]!,
          text: draft.conflict!.serverText,
          ...newSession(draft.conflict!.serverText),
          baseText: draft.conflict!.serverText,
          baseDigest: draft.conflict!.serverDigest,
          dirty: false,
          saving: false,
          error: null,
          conflict: null,
          pendingKey: null,
          pendingText: null,
          pendingMeta: null,
          confirmRequired: false,
        },
      },
    }));
    clearPersisted(workspaceId, chapterId);
    await get().refresh(workspaceId, { chapterId });
  },

  async overrideWithLocal(workspaceId, chapterId, options) {
    const key = writingDraftKey(workspaceId, chapterId);
    const draft = get().drafts[key];
    if (!draft?.conflict) return false;
    set(state => ({
      drafts: {
        ...state.drafts,
        [key]: {
          ...state.drafts[key]!,
          ...newSession(draft.conflict!.serverText),
          baseText: draft.conflict!.serverText,
          baseDigest: draft.conflict!.serverDigest,
          dirty: true,
          error: null,
          conflict: null,
          pendingKey: null,
          pendingText: null,
          pendingMeta: null,
          confirmRequired: true,
        },
      },
    }));
    const latest = get().drafts[key];
    if (latest) writePersisted(workspaceId, chapterId, latest);
    return get().save(workspaceId, chapterId, options);
  },

  async discardLocal(workspaceId, chapterId) {
    const key = writingDraftKey(workspaceId, chapterId);
    cancelSave(key);
    clearPersisted(workspaceId, chapterId);
    set(state => {
      const drafts = { ...state.drafts };
      delete drafts[key];
      return { drafts };
    });
    await get().refresh(workspaceId, { chapterId });
  },

  async flushAndSeal(workspaceId) {
    const prefix = workspaceId + "::";
    const keys = () => Object.keys(get().drafts).filter(key => key.startsWith(prefix));
    for (const key of keys()) cancelSave(key);

    // 等待在途保存，再检查请求发出后作者是否继续输入。
    while (true) {
      const pending = keys().find(key => {
        const draft = get().drafts[key];
        return draft.saving || (draft.dirty && !draft.conflict);
      });
      if (!pending) break;
      if (get().drafts[pending].saving) {
        const ok = await new Promise<boolean>(resolve => {
          const unsubscribe = useWritingStore.subscribe(state => {
            const draft = state.drafts[pending];
            if (draft?.saving) return;
            unsubscribe();
            resolve(Boolean(draft && !draft.error && !draft.conflict));
          });
        });
        if (!ok) return false;
      } else if (!await get().save(workspaceId, pending.slice(prefix.length))) {
        return false;
      }
    }
    const drafts = { ...get().drafts };
    if (keys().some(key => drafts[key].conflict)) return false;
    for (const key of keys()) {
      cancelSave(key);
      drafts[key] = { ...drafts[key], ...newSession(drafts[key].baseText) };
    }
    set({ drafts });
    return true;
  },

  flush(workspaceId) {
    flushDrafts(workspaceId, get().drafts);
  },

  reset() {
    loadToken += 1;
    for (const timer of Object.values(saveTimers)) clearTimeout(timer);
    for (const key of Object.keys(saveTimers)) delete saveTimers[key];
    set({ workspaceId: null, selection: {}, workbench: null, loading: false, error: null, drafts: {} });
  },
}));
