import { useEffect, useRef, useState } from "react";
import { ListTree, Pencil } from "lucide-react";
import type { WritingBookView } from "../../api/writing";
import { STRUCTURE_PATH } from "../../api/structure";
import { useWorkspaceStore } from "../../state/workspace";
import { useWorkspaceModulesStore } from "../../state/workspaceModules";
import { useWritingStore } from "../../state/writing";
import WorkspaceModules from "../workspace/WorkspaceModules";
import { AppDialog } from "../ui/AppDialog";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";

export default function WritingNavigator({
  book,
  selectedChapterId,
  selectedProsePath,
  loading,
  activeAsset,
  onStyle,
  onMemory,
  onStructure,
  onChapter,
  onAskModules,
  onAskStructure,
  onChooseModule,
  planRevision,
}: {
  book: WritingBookView | null;
  selectedChapterId: string | null;
  selectedProsePath: string | null;
  loading: boolean;
  activeAsset?: "style" | "memory" | null;
  onStyle?: () => void;
  onMemory?: () => void;
  onStructure: () => void;
  onChapter: (chapterId: string) => void;
  onProse?: (path: string) => void;
  /** 把“让模型补充资料”的请求填进对话草稿，不直接发送。 */
  onAskModules: () => void;
  /** 结构尚未建立时，把作者带到对话建立第一版结构。 */
  onAskStructure: () => void;
  /** 选中某个作品模块时的回调（例如切回写作阅读视图）。 */
  onChooseModule?: () => void | Promise<boolean>;
  /** 当前作品修订；修改章节名时作为并发前提。 */
  planRevision: string | null;
}) {
  type Chapter = WritingBookView["chapters"][number];
  type RenameTarget = { id: string; label: string; prosePath: string | null };
  const currentId = useWorkspaceStore(state => state.currentId);
  const moduleOpen = useWorkspaceModulesStore(state => state.selected?.workspaceId === currentId);
  const extras = useRef<HTMLDetailsElement>(null);
  const renameInput = useRef<HTMLInputElement>(null);
  const [renaming, setRenaming] = useState<RenameTarget | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [renameError, setRenameError] = useState<string | null>(null);
  const [renamingBusy, setRenamingBusy] = useState(false);
  // 正在读哪份模块内容，左栏就展开到哪一条，不把当前阅读位置藏起来。
  useEffect(() => { if (moduleOpen && extras.current) extras.current.open = true; }, [moduleOpen, currentId]);
  const structureActive = !activeAsset && selectedProsePath === STRUCTURE_PATH;
  const structureExists = Boolean(book?.structure_exists);
  const structureLoading = loading && !book;
  const chapters = [...(book?.chapters ?? [])].sort((left, right) => left.order - right.order);

  function beginRename(chapter: Chapter) {
    setRenaming({
      id: chapter.id,
      label: `第${chapter.order + 1}章`,
      prosePath: chapter.prose_path,
    });
    setRenameTitle(chapter.title ?? "");
    setRenameError(null);
  }
  async function submitRename() {
    if (!currentId || !renaming || renamingBusy || !planRevision) return;
    setRenamingBusy(true);
    setRenameError(null);
    const writing = useWritingStore.getState();
    const message = await writing.renameChapter(currentId, renaming.id, renameTitle, planRevision);
    setRenamingBusy(false);
    if (message) {
      setRenameError(message);
      return;
    }
    // 正文首行可能随标题一起更新；正在读这一章时重新取一次文件。
    if (renaming.prosePath && selectedChapterId === renaming.id) {
      await useWorkspaceStore.getState().openPath(renaming.prosePath);
    }
    setRenaming(null);
  }

  return <nav className="toc-pane writing-navigator" aria-label="作品目录">
    <div className="writing-nav-scroll">
      <section className="writing-structure" aria-label="全书结构">
        <button
          className={`toc-row writing-structure-row ${structureActive ? "on" : ""}`}
          aria-label="全书结构"
          aria-describedby="writing-structure-hint"
          aria-current={structureActive ? "page" : undefined}
          title={structureExists ? "打开全书结构全文" : "打开全书结构说明"}
          onClick={onStructure}
        >
          <ListTree size={16} strokeWidth={1.8} aria-hidden="true" />
          <span className="writing-structure-name">全书结构</span>
          <span className={`writing-structure-state ${structureExists ? "ready" : ""}`}>
            {structureLoading ? "读取中" : structureExists ? "已就绪" : "尚未建立"}
          </span>
        </button>
        <p className="writing-structure-hint" id="writing-structure-hint">
          {structureLoading
            ? "正在读取全书结构…"
            : structureExists
              ? "可作为写作参考。"
              : "全书结构可选，不影响开始写正文。"}
        </p>
        {!structureLoading && !structureExists && currentId && (
          <button type="button" className="writing-structure-action" onClick={onAskStructure}>
            在对话里建立结构
          </button>
        )}
        <div className="mt-2 grid grid-cols-2 gap-1">
          <button type="button" className={`toc-row justify-center py-1.5 ${activeAsset === "style" ? "on" : ""}`}
            aria-current={activeAsset === "style" ? "page" : undefined} onClick={onStyle}>写作约定</button>
          <button type="button" className={`toc-row justify-center py-1.5 ${activeAsset === "memory" ? "on" : ""}`}
            aria-current={activeAsset === "memory" ? "page" : undefined} onClick={onMemory}>修订记忆</button>
        </div>
      </section>
      <details className="writing-nav-section" open>
        <summary className="writing-nav-section-title">章节</summary>
        <ul className="toc-group">
          {chapters.map(chapter => (
            <li className="toc-line" key={`chapter:${chapter.id}`}>
              <button
                className={`toc-row px-2 py-1 ${!activeAsset && selectedChapterId === chapter.id ? "on" : ""}`}
                aria-current={!activeAsset && selectedChapterId === chapter.id ? "page" : undefined}
                onClick={() => onChapter(chapter.id)}
              >
                <span className="writing-nav-title">
                  第{chapter.order + 1}章{chapter.title ? ` · ${chapter.title}` : ""}
                </span>
              </button>
              <button
                type="button"
                className="toc-add"
                aria-label={`修改章节名 第${chapter.order + 1}章${chapter.title ? ` · ${chapter.title}` : ""}`}
                title="修改章节名"
                onClick={() => beginRename(chapter)}
              >
                <Pencil size={12} strokeWidth={1.8} aria-hidden="true" />
              </button>
            </li>
          ))}
          {chapters.length === 0 && <li className="px-2 py-1 text-sm text-mute">
            {loading ? "正在读取…" : "还没有章节。"}
          </li>}
        </ul>
      </details>
      <details className="writing-nav-extras" ref={extras}>
        <summary>作品模块</summary>
        <div className="writing-nav-module-hint">
          <p>人物小传、故事背景等长期资料，可从模块库装入或让模型创建。</p>
          <button type="button" onClick={onAskModules}>让模型补充资料</button>
        </div>
        {currentId && <WorkspaceModules workspaceId={currentId} onChoose={onChooseModule} />}
      </details>
    </div>
    <AppDialog
      title="修改章节名"
      open={Boolean(renaming)}
      onOpenChange={open => { if (!open && !renamingBusy) { setRenaming(null); setRenameError(null); } }}
      initialFocus={() => renameInput.current}
    >
      <div className="ui-action-list">
        <Field label="章节名">
          <input
            ref={renameInput}
            aria-label="章节名"
            maxLength={200}
            placeholder={renaming?.label ?? "章节名"}
            value={renameTitle}
            disabled={renamingBusy}
            onChange={event => setRenameTitle(event.target.value)}
            onKeyDown={event => { if (event.key === "Enter") void submitRename(); }}
          />
        </Field>
        <p className="ui-field-hint">留空时显示为「第N章」；正文首行一级标题会一并更新。</p>
        {renameError && <p role="alert" className="ui-field-error">{renameError}</p>}
        <Button
          variant="primary"
          busy={renamingBusy}
          disabled={!renaming || !planRevision}
          disabledReason="先建立章节"
          onClick={() => void submitRename()}
        >保存</Button>
      </div>
    </AppDialog>
  </nav>;
}
