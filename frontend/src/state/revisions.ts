import { create } from "zustand";
import { useWritingStore } from "./writing";
import { useWorkspaceStore } from "./workspace";

let navigationToken = 0;

export async function preparePaperNavigation(workspaceId: string) {
  const token = ++navigationToken;
  const saved = await useWritingStore.getState().flushAndSeal(workspaceId);
  return saved && navigationToken === token && useWorkspaceStore.getState().currentId === workspaceId;
}

export interface RevisionPanelTarget {
  workspaceId: string;
  chapterId: string | null;
  revisionId: string | null;
  tab: "revisions" | "style";
  autoAnalyze: boolean;
  /** 从对话回执进入时带上当前会话，分析记录据此关联。 */
  conversationId: string | null;
}

interface RevisionPanelStore {
  target: RevisionPanelTarget | null;
  open: (
    target: Omit<RevisionPanelTarget, "autoAnalyze" | "conversationId"> & {
      autoAnalyze?: boolean;
      conversationId?: string | null;
    },
  ) => void;
  close: () => void;
}

export const useRevisionPanelStore = create<RevisionPanelStore>(set => ({
  target: null,
  open: async input => {
    if (!await preparePaperNavigation(input.workspaceId)) return;
    set({
      target: {
        ...input,
        autoAnalyze: input.autoAnalyze ?? false,
        conversationId: input.conversationId ?? null,
      },
    });
  },
  close: () => {
    navigationToken++;
    set({ target: null });
  },
}));
