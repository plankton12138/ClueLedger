import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Info } from "lucide-react";

import { saveReadingPosition, type FileView } from "../../api/workspace";
import { errorMessage } from "../../api/errors";
import { FONT_SCALE, useLayoutStore } from "../../state/layout";
import { navigate } from "../../state/navigation";
import { usePagePositions } from "../../state/pagePositions";
import { useDiscussionFocusStore } from "../../state/discussionContext";
import { useWorkspaceStore } from "../../state/workspace";
import { useWritingStore, writingDraftKey } from "../../state/writing";
import { preparePaperNavigation } from "../../state/revisions";
import { useConversationsStore } from "../../state/conversations";
import RevisionEditor from "../writing/RevisionEditor";
import { Button } from "../ui/Button";
import SelectionToChat, { type ProseSelection } from "./SelectionToChat";
import { sourceAnchorsPlugin } from "./SourceAnchors";

interface Props {
  file: FileView | null;
  /** 正在读取的文章路径；null 表示没有读取请求在途。 */
  openingPath: string | null;
  /** 有正文正在读取；恢复上次阅读位置时路径可能还没确定。 */
  fileLoading: boolean;
  /** 作品级操作进行中：翻章按钮在此期间禁用。 */
  busy: boolean;
  chapterId?: string | null;
}

export default function Paper({ file, openingPath, fileLoading, busy, chapterId = null }: Props) {
  const workspaceId = useWorkspaceStore(state => state.currentId);
  const chapters = useWorkspaceStore(state => state.catalog.chapters);
  const [diff, setDiff] = useState(false);
  const readOnly = useConversationsStore(state =>
    state.workspaceId === workspaceId && Boolean(state.pendingKey || Object.values(state.entries).some(entry => entry.running)),
  );
  const book = useWritingStore(state => state.workbench?.book);
  const chapter = book?.chapters.find(item => item.id === chapterId);
  const fontScale = useLayoutStore(state => state.fontScale);
  const setFontScale = useLayoutStore(state => state.setFontScale);
  const openingEntry = openingPath
    ? chapters.find(entry => entry.path === openingPath)
    : undefined;
  // 读取同一篇时保留现有正文；换成另一篇或首次打开时才显示载入。
  const waiting = !chapterId && fileLoading && (!file || openingPath !== file.path);
  const activePath = chapterId || waiting ? openingPath : file?.path;
  const chapterIndex = activePath ? chapters.findIndex(chapter => chapter.path === activePath) : -1;
  const previous = chapterIndex > 0 ? chapters[chapterIndex - 1] : undefined;
  const next = chapterIndex >= 0 ? chapters[chapterIndex + 1] : undefined;
  const positionKey = `${workspaceId}:paper:${activePath ?? ""}`;
  const scroll = useRef<HTMLDivElement>(null);
  const [positionError, setPositionError] = useState<string | null>(null);
  const draft = useWritingStore(state =>
    workspaceId && chapterId ? state.drafts[writingDraftKey(workspaceId, chapterId)] : undefined,
  );

  const fileSize = useMemo(() => draft ? new Blob([draft.baseText]).size : file?.size, [draft?.baseText, file?.size]);
  const readingDigest = draft?.baseDigest ?? file?.digest;

  async function readChapter(path: string) {
    if (!workspaceId || !await preparePaperNavigation(workspaceId)) return;
    const target = book?.chapters.find(item => item.prose_path === path);
    if (target) navigate({ kind: "writing", workspaceId, chapterId: target.id });
    else navigate({ kind: "writing", workspaceId, prosePath: path });
  }

  useEffect(() => {
    if (!workspaceId || !file || !readingDigest) return;
    const id = workspaceId, source = file, digest = readingDigest;
    let token = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let active = true;
    let lastOffset = -1;
    const save = () => {
      const offset = usePagePositions.getState().offsets[positionKey] ?? 0;
      if (offset === lastOffset) return;
      lastOffset = offset;
      const request = ++token;
      void saveReadingPosition(id, { path: source.path, digest, offset })
        .then(() => { if (active && request === token) setPositionError(null); })
        .catch(error => { if (active && request === token) setPositionError(errorMessage(error, "阅读位置")); });
    };
    const unsubscribe = usePagePositions.subscribe((state, before) => {
      if (state.offsets[positionKey] === before.offsets[positionKey]) return;
      clearTimeout(timer); timer = setTimeout(save, 200);
    });
    save();
    window.addEventListener("pagehide", save);
    return () => { active = false; clearTimeout(timer); save(); unsubscribe(); window.removeEventListener("pagehide", save); };
  }, [workspaceId, file?.path, readingDigest, positionKey]);

  useLayoutEffect(() => {
    const node = scroll.current;
    if (!node) return;
    const offset = usePagePositions.getState().offsets[positionKey] ?? 0;
    // 页面常驻但可能隐藏；在重新可见后恢复，避免 hidden 时写入 scrollTop 失效。
    const observer = new ResizeObserver(() => restore());
    function restore() {
      if (node && node.clientHeight) {
        node.scrollTop = offset;
        observer.disconnect();
      }
    }
    observer.observe(node); restore();
    return () => observer.disconnect();
  }, [positionKey]);

  if (!file && !chapterId) {
    if (waiting) {
      return <div className="grid h-full place-items-center px-8 text-center text-sm text-sub">
        <p role="status">{openingPath ? "正在读取文章…" : "正在载入作品…"}</p>
      </div>;
    }
    return <div className="grid h-full place-items-center px-8 text-center text-sm text-sub">
      <div>
        <p className="font-serif text-lg font-bold text-fg-strong">还没有打开文章</p>
        <p className="mt-2 text-xs">从左侧选择一篇正文或一份设定。</p>
      </div>
    </div>;
  }

  const title = chapter?.title || openingEntry?.display_title || file?.display_title || "正文";
  const status = draft?.conflict ? "正文冲突" : draft?.error ? "保存失败"
    : draft?.saving ? "正在静默保存…" : draft?.dirty ? "待保存" : "已保存";

  function discussSelection(selection: ProseSelection) {
    if (!file || !selection.range || !readingDigest) return;
    const quote = selection.range.quote;
    useDiscussionFocusStore.getState().prepare({
      focus: {
        kind: "selection",
        path: file.path,
        digest: readingDigest,
        start: selection.range.start,
        end: selection.range.end,
        quote,
      },
      label: `选段：${quote.length > 24 ? `${quote.slice(0, 24)}…` : quote}`,
    });
  }

  return <article className="reader-document" aria-busy={waiting}>
    <header className="paper-toolbar">
      <div className="paper-navigation" aria-label="章节翻页">
        <Button size="compact" aria-label="上一章" title={previous?.display_title ?? "没有上一章"} disabled={!previous || busy || waiting} onClick={() => previous && readChapter(previous.path)}><ChevronLeft aria-hidden="true" size={18} /></Button>
        <Button size="compact" aria-label="下一章" title={next?.display_title ?? "没有下一章"} disabled={!next || busy || waiting} onClick={() => next && readChapter(next.path)}><ChevronRight aria-hidden="true" size={18} /></Button>
      </div>
      <h2 title={title}>{title}</h2>
      {chapterId && draft && <>
        <span role="status" className="text-[11px] text-[#8a8267]">{status}</span>
        <Button size="compact" aria-pressed={diff} onClick={() => setDiff(value => !value)}>
          {diff ? "返回编辑" : "看差异"}
        </Button>
      </>}
      <div className="paper-reading-tools" aria-label="阅读设置">
        <Button size="compact" aria-label="减小字号" title="减小字号" disabled={fontScale <= FONT_SCALE.min} onClick={() => setFontScale(fontScale - 10)}>A−</Button>
        <Button size="compact" aria-label="增大字号" title="增大字号" disabled={fontScale >= FONT_SCALE.max} onClick={() => setFontScale(fontScale + 10)}>A+</Button>
        {!waiting && file && <details className="paper-file-info"><summary aria-label="文件信息" title="文件信息"><Info aria-hidden="true" size={17} /></summary><div>{file.path}<br />{fileSize} 字节</div></details>}
      </div>
      {busy && <span className="text-[11px]">读取中…</span>}
      {!waiting && file && file.metadata_warnings.length > 0 && <p className="meta-warning basis-full">{file.metadata_warnings.join("；")}</p>}
    </header>
    {!waiting && positionError && <p role="status" className="text-xs text-amber">{positionError}</p>}
    {waiting ? <div className="paper-sheet grid min-h-0 flex-1 place-items-center rounded-sm" role="status">
      <p className="text-sm text-[#8a8371]">正在读取文章…</p>
    </div> : chapterId && workspaceId ? <RevisionEditor
      workspaceId={workspaceId}
      chapterId={chapterId}
      readOnly={readOnly}
      diff={diff}
      scroll={scroll}
      onDiscuss={discussSelection}
      fontScale={fontScale}
      onScroll={top => usePagePositions.getState().offset(positionKey, top)}
    /> : file && <div ref={scroll} className="paper-sheet min-h-0 flex-1 overflow-auto rounded-sm" onScroll={event => { if (event.currentTarget.clientHeight) usePagePositions.getState().offset(positionKey, event.currentTarget.scrollTop); }}>
      <div className="paper-lined min-h-full px-8 py-6">
        {file.display_text.trim() ? <SelectionToChat
          source={{ title: file.display_title, source: file.path, version: file.digest }}
          sourceText={file.display_text}
          onDiscuss={discussSelection}
        >
          <div className="prose-paper">
            <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[
              [sourceAnchorsPlugin, { text: file.display_text }],
            ]} skipHtml>
              {file.display_text}
            </ReactMarkdown>
          </div>
        </SelectionToChat> : <p className="text-sm italic text-[#8a8371]">这一页还是空的。</p>}
      </div>
    </div>}
  </article>;
}
