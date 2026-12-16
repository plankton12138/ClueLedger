import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";

import { useRevisionPanelStore } from "../../state/revisions";
import { useConversationsStore } from "../../state/conversations";
import { errorMessage } from "../../api/errors";
import { parseRevisionTags, updateRevisionMemory } from "../../api/revisions";
import { diffParagraphs, type DiffBlock } from "../../lib/proseDiff";
import { useWritingStore, writingDraftKey } from "../../state/writing";
import { toCodePointOffset } from "../workspace/SourceAnchors";
import type { ProseSelection } from "../workspace/SelectionToChat";
import { Button } from "../ui/Button";

function Inline({ block }: { block: Extract<DiffBlock, { kind: "replace" }> }) {
  return (
    <>
      <p className="revision-diff-line">
        {block.inline.filter(span => span.kind !== "insert").map((span, index) =>
          span.kind === "delete" ? (
            <del key={index} className="revision-del">{span.text}</del>
          ) : (
            <span key={index}>{span.text}</span>
          ),
        )}
      </p>
      <p className="revision-diff-line">
        {block.inline.filter(span => span.kind !== "delete").map((span, index) =>
          span.kind === "insert" ? (
            <ins key={index} className="revision-ins">{span.text}</ins>
          ) : (
            <span key={index}>{span.text}</span>
          ),
        )}
      </p>
    </>
  );
}

function DiffView({ blocks }: { blocks: DiffBlock[] }) {
  const changed = blocks.some(block => block.kind !== "equal");
  if (!changed) {
    return <p className="revision-diff-empty">正文还没有改动。</p>;
  }
  return (
    <ul className="revision-diff" aria-label="正文差异">
      {blocks.map((block, index) => {
        if (block.kind === "equal") {
          return (
            <li key={index} className="revision-diff-equal">
              <p className="revision-diff-line">{block.text}</p>
            </li>
          );
        }
        if (block.kind === "replace") {
          return (
            <li key={index} className="revision-diff-block">
              <span className="revision-diff-tag">改写</span>
              <Inline block={block} />
            </li>
          );
        }
        if (block.kind === "delete") {
          return (
            <li key={index} className="revision-diff-block">
              <span className="revision-diff-tag">删除</span>
              <p className="revision-diff-line"><del className="revision-del">{block.before}</del></p>
            </li>
          );
        }
        return (
          <li key={index} className="revision-diff-block">
            <span className="revision-diff-tag">新增</span>
            <p className="revision-diff-line"><ins className="revision-ins">{block.after}</ins></p>
          </li>
        );
      })}
    </ul>
  );
}

interface EditorProps {
  workspaceId: string;
  chapterId: string;
  diff: boolean;
  fontScale: number;
  onDiscuss: (selection: ProseSelection) => void;
  readOnly: boolean;
  scroll: RefObject<HTMLDivElement>;
  onScroll: (top: number) => void;
}

function RevisionNote({ workspaceId, chapterId, revisionId, changes }: {
  workspaceId: string;
  chapterId: string;
  revisionId: string;
  changes: number;
}) {
  const [mode, setMode] = useState<"hint" | "form" | "pinned" | "hidden">("hint");
  const [authorNote, setAuthorNote] = useState("");
  const [tags, setTags] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const open = useRevisionPanelStore(state => state.open);

  async function pin() {
    if (busy || !authorNote.trim()) return;
    setBusy(true);
    setError("");
    try {
      await updateRevisionMemory(workspaceId, revisionId, {
        author_note: authorNote.trim(), tags: parseRevisionTags(tags), memory_status: "pinned",
      });
      window.dispatchEvent(new CustomEvent("hastings:revision-changed", { detail: { chapterId } }));
      setMode("pinned");
    } catch (exc) {
      setError(errorMessage(exc, "修订批注"));
    } finally {
      setBusy(false);
    }
  }

  if (mode === "hidden") return null;
  return <div className="flex flex-wrap items-center gap-2 border-t border-[#e2dbc6] bg-[#fffdf6] px-3 py-2 text-xs text-[#6b5d3e]">
    {mode === "form" ? (
      <form className="flex min-w-0 flex-1 flex-wrap items-center gap-2" onSubmit={event => {
        event.preventDefault();
        void pin();
      }}>
        <input aria-label="修订批注" className="well-input min-w-0 flex-[2_1_9rem] px-2 py-1"
          placeholder="记一句改稿原因" maxLength={2000} value={authorNote} disabled={busy}
          onChange={event => setAuthorNote(event.target.value)} />
        <input aria-label="修订标签" className="well-input min-w-0 flex-[1_1_6rem] px-2 py-1"
          placeholder="标签（可选）" value={tags} disabled={busy} onChange={event => setTags(event.target.value)} />
        <Button type="submit" size="compact" disabled={busy || !authorNote.trim()}>设为每次必学</Button>
        {error && <span role="alert" className="text-[#8d3a2a]">{error}</span>}
      </form>
    ) : <>
      <span role="status" className="text-[#8a8267]">
        {mode === "pinned" ? "已设为每次必学" : `已无感记入本次改稿（${changes} 处差异）`}
      </span>
      {mode === "hint" && <button onClick={() => setMode("form")}>记一句原因</button>}
      <button onClick={() => open({
        workspaceId, chapterId, revisionId, tab: "revisions",
        conversationId: useConversationsStore.getState().selectedId,
      })}>查看修订记忆</button>
    </>}
    <button aria-label="收起改稿提示" className="ml-auto px-1 text-base" onClick={() => setMode("hidden")}>×</button>
  </div>;
}

export default function RevisionEditor({ workspaceId, chapterId, readOnly, diff, scroll, onScroll, fontScale, onDiscuss }: EditorProps) {
  const key = writingDraftKey(workspaceId, chapterId);
  const draft = useWritingStore(state => state.drafts[key]);
  const { updateText, save, adoptServer, overrideWithLocal } = useWritingStore.getState();
  const textarea = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  const [selection, setSelection] = useState<ProseSelection | null>(null);
  function selectText(node: HTMLTextAreaElement) {
    const { value, selectionStart, selectionEnd } = node;
    const quote = value.slice(selectionStart, selectionEnd);
    setSelection(quote.trim() ? {
      text: quote,
      range: {
        quote,
        start: toCodePointOffset(value, selectionStart),
        end: toCodePointOffset(value, selectionEnd),
      },
    } : null);
  }
  const comparedText = diff ? draft?.text : draft?.baseText;
  const blocks = useMemo(
    () => draft?.sessionBaselineText === comparedText
      ? []
      : diffParagraphs(draft?.sessionBaselineText ?? "", comparedText ?? ""),
    [draft?.sessionBaselineText, comparedText],
  );

  useLayoutEffect(() => {
    const node = textarea.current;
    const sheet = scroll.current;
    if (!node || !sheet) return;
    function resize() {
      if (!node || !sheet || !sheet.clientWidth) return;
      const top = sheet.scrollTop;
      node.style.height = "auto";
      node.style.height = Math.max(node.scrollHeight, 320) + "px";
      sheet.scrollTop = top;
    }
    const observer = new ResizeObserver(resize);
    observer.observe(sheet);
    resize();
    return () => observer.disconnect();
  }, [diff, draft?.text, scroll, fontScale]);

  if (!draft) return <p role="status">正在读取正文…</p>;

  return (
    <div className="revision-editor flex min-h-0 flex-1 flex-col" onKeyDown={event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (!readOnly && !composing.current) void save(workspaceId, chapterId);
      }
    }}>
      {readOnly && <p role="status" className="bg-[#f1ead7] px-4 py-2 text-xs text-[#6b5d3e]">
        AI 正在改写或协作中，稿纸暂时只读保护…
      </p>}
      {draft.conflict && (
        <div className="revision-conflict" role="alert">
          <p>这一章在你编辑期间被更新了。你的文字仍保留在这里，请选择保留哪一份。</p>
          <div className="revision-conflict-actions">
            <Button size="compact" disabled={readOnly} onClick={() => void adoptServer(workspaceId, chapterId)}>
              丢弃我的文字，改用最新正文
            </Button>
            <Button size="compact" variant="primary" disabled={readOnly} onClick={() => void overrideWithLocal(workspaceId, chapterId)}>
              保留我的文字并覆盖
            </Button>
          </div>
        </div>
      )}
      {(draft.error || draft.confirmRequired) && !draft.conflict && (
        <div role="alert" className="revision-error">
          {draft.error ?? "已恢复待确认的草稿。"}
          <Button size="compact" disabled={readOnly || draft.saving} onClick={() => void save(workspaceId, chapterId)}>立即保存</Button>
        </div>
      )}
      <div ref={scroll} className="paper-sheet min-h-0 flex-1 overflow-auto rounded-sm"
        onScroll={event => { if (!diff && event.currentTarget.clientHeight) onScroll(event.currentTarget.scrollTop); }}>
        <div className="paper-lined min-h-full px-8 py-6">
          {diff ? <DiffView blocks={blocks} /> : (
            <textarea
              ref={textarea}
              aria-label="正文编辑"
              className="revision-textarea"
              value={draft.text}
              readOnly={readOnly}
              spellCheck={false}
              onSelect={event => selectText(event.currentTarget)}
              onBlur={() => setSelection(null)}
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={event => {
                composing.current = false;
                updateText(workspaceId, chapterId, event.currentTarget.value);
              }}
              onChange={event => updateText(workspaceId, chapterId, event.currentTarget.value, !composing.current)}
            />
          )}
        </div>
      </div>
      {selection && !draft.dirty && !draft.conflict && !draft.saving && !diff && (
        <button type="button" className="self-center px-3 py-1 text-xs text-[#6b5d3e]"
          onMouseDown={event => event.preventDefault()} onClick={() => onDiscuss(selection)}>讨论此段</button>
      )}
      {draft.sessionRevisionId && <RevisionNote key={draft.sessionRevisionId}
        workspaceId={workspaceId} chapterId={chapterId} revisionId={draft.sessionRevisionId}
        changes={blocks.filter(block => block.kind !== "equal").length} />}
    </div>
  );
}
