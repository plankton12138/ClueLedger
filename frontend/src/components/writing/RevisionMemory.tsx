import { useEffect, useRef, useState } from "react";

import { errorMessage } from "../../api/errors";
import {
  parseRevisionTags,
  readRevisionMemoryPreview,
  updateRevisionMemory,
  type MemoryStatus,
  type RevisionMemoryPreview,
  type RevisionMemoryUpdate,
  type RevisionSummary,
} from "../../api/revisions";
import { Button } from "../ui/Button";

export function formatChapterLabel(path: string): string {
  const name = path.replace(/^正文\//, "").replace(/\.md$/, "");
  const titled = name.match(/^0*(\d+)\s+(.+)$/);
  if (titled) return `第 ${Number(titled[1])} 章 ${titled[2]}`;
  const numbered = name.match(/^0*(\d+)$/);
  return numbered ? `第 ${Number(numbered[1])} 章` : name || path;
}

export const statuses: MemoryStatus[] = ["pinned", "auto", "archived"];
export const statusLabel = {
  pinned: "每次必学",
  auto: "自动参考",
  archived: "不给 AI 看",
};
const statusBadgeClass = {
  pinned: "bg-[#e3eed6] text-[#3e6231]",
  auto: "bg-[#f6e9d7] text-[#895521]",
  archived: "bg-[#ecebe7] text-[#625f59]",
};

export function StatusBadge({ status }: { status: MemoryStatus }) {
  return <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] ${statusBadgeClass[status]}`}>{statusLabel[status]}</span>;
}

export function PolicySwitch({ value, onChange, disabled }: {
  value: MemoryStatus;
  onChange: (value: MemoryStatus) => void;
  disabled: boolean;
}) {
  return (
    <div className="revision-modes" role="group" aria-label="是否给 AI 参考">
      {statuses.map(status => (
        <button
          key={status}
          type="button"
          disabled={disabled}
          aria-pressed={status === value}
          className={status === value ? "active" : ""}
          onClick={() => {
            if (status !== value) onChange(status);
          }}
        >
          {statusLabel[status]}
        </button>
      ))}
    </div>
  );
}

function Tags({ tags }: { tags: string[] }) {
  return tags.map(tag => (
    <span key={tag} className="rounded-full bg-[#f1ead7] px-2 text-[#6b5d3e]"># {tag}</span>
  ));
}

export function MemoryFields({ revision, disabled, update }: {
  revision: RevisionSummary;
  disabled: boolean;
  update: (input: RevisionMemoryUpdate) => void;
}) {
  const [note, setNote] = useState(revision.author_note);
  const savedTags = revision.tags.join("，");
  const [tags, setTags] = useState(savedTags);
  const [editingTags, setEditingTags] = useState(!!savedTags);
  const parsedTags = parseRevisionTags(tags);
  const dirty = note.trim() !== revision.author_note || parsedTags.join("，") !== savedTags;

  useEffect(() => {
    setNote(revision.author_note);
    setTags(savedTags);
  }, [revision.author_note, savedTags]);

  return (
    <fieldset disabled={disabled} className="mt-4 min-w-0 space-y-2">
      <div className="flex items-center gap-2">
        <input
          type="text"
          aria-label="作者批注"
          placeholder="记一句为什么这么改（可选，AI 会连同改稿一起学）"
          maxLength={2000}
          className="well-input min-w-0 flex-1 px-2 py-1 leading-5"
          value={note}
          onChange={event => setNote(event.target.value)}
        />
        <Button size="compact" variant={dirty ? "secondary" : "quiet"} disabled={disabled || !dirty}
          onClick={() => update({ author_note: note.trim(), tags: parsedTags })}>
          保存
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-2 leading-5">
        <Tags tags={revision.tags} />
        {editingTags ? (
          <input
            aria-label="标签"
            placeholder="标签用逗号隔开，如：克制，动作"
            className="well-input min-w-0 flex-[1_1_12rem] px-2 py-1"
            value={tags}
            onChange={event => setTags(event.target.value)}
          />
        ) : (
          <button type="button" className="text-[#6b5d3e] hover:underline" onClick={() => setEditingTags(true)}>
            + 加个标签
          </button>
        )}
      </div>
    </fieldset>
  );
}

const paper = "mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-sm border border-[#e2dbc6] bg-[#fffdf6] p-3 font-mono leading-6";

export function MemoryPreview({ workspaceId, disabled = false, onRemoving }: {
  workspaceId: string;
  disabled?: boolean;
  onRemoving?: (removing: boolean) => void;
}) {
  const [preview, setPreview] = useState<RevisionMemoryPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const pending = useRef<symbol | null>(null);

  useEffect(() => {
    if (!removing || !onRemoving) return;
    onRemoving(true);
    return () => onRemoving(false);
  }, [removing, onRemoving]);

  useEffect(() => {
    function refresh() {
      setRetry(value => value + 1);
    }
    window.addEventListener("hastings:revision-changed", refresh);
    setRemoving(false);
    setRemoveError(null);
    return () => {
      window.removeEventListener("hastings:revision-changed", refresh);
      pending.current = null;
    };
  }, [workspaceId]);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    setPreview(null);
    void readRevisionMemoryPreview(workspaceId).then(result => {
      if (!cancelled) setPreview(result);
    }).catch(exc => {
      if (!cancelled) setError(errorMessage(exc, "下次写作参考"));
    });
    return () => { cancelled = true; };
  }, [workspaceId, retry]);

  async function remove(id: string) {
    if (pending.current || disabled) return;
    const request = Symbol();
    pending.current = request;
    setRemoving(true);
    setRemoveError(null);
    try {
      await updateRevisionMemory(workspaceId, id, { memory_status: "archived" });
      if (pending.current !== request) return;
      window.dispatchEvent(new CustomEvent("hastings:revision-changed"));
    } catch (exc) {
      if (pending.current === request) setRemoveError(errorMessage(exc, "移出参考"));
    } finally {
      if (pending.current === request) {
        pending.current = null;
        setRemoving(false);
      }
    }
  }

  if (error) return (
    <div role="alert" className="space-y-2 p-4 text-xs text-[#8d3a2a]">
      <p>{error}</p>
      <Button size="compact" onClick={() => setRetry(value => value + 1)}>重新读取</Button>
    </div>
  );
  if (!preview) return <p role="status" className="p-4 text-xs text-[#8a8267]">正在读取下次写作参考…</p>;

  return (
    <div className="min-h-0 flex-1 space-y-4 overflow-y-auto break-words p-4 text-xs leading-5 text-[#4b4737]">
      <label className="block rounded-md bg-[#f5f1e5] p-3 text-[#6b5d3e]">
        下次让 AI 写正文时会自动带上 {preview.included_items.length} 条改稿示范
        <span className="block text-right tabular-nums">{preview.used_chars} / {preview.budget_chars} 字</span>
        <progress className="mt-1 block h-2 w-full accent-[#3e6231]"
          value={preview.used_chars} max={Math.max(1, preview.budget_chars)} />
      </label>
      {removeError && <p role="alert" className="text-[#8d3a2a]">{removeError}</p>}
      <section className="space-y-2">
        {preview.included_items.map(item => (
          <article key={item.id} className="space-y-1 rounded-md border border-[#e2dbc6] p-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-semibold">{formatChapterLabel(item.path)}</h3>
              <StatusBadge status={item.memory_status} />
              <Button className="ml-auto" size="compact" variant="quiet" disabled={disabled || removing}
                onClick={() => void remove(item.id)}>移出参考</Button>
            </div>
            {item.author_note && <p className="whitespace-pre-wrap">{item.author_note}</p>}
            <div className="flex flex-wrap items-center gap-1 text-[#756d54]">
              <Tags tags={item.tags} />
              <span>{item.hunk_ids.length ? `带入 ${item.hunk_ids.length} 处改稿` : "仅带入批注"}</span>
            </div>
          </article>
        ))}
      </section>
      {preview.excluded.length > 0 && (
        <section>
          <h3 className="font-semibold">未装入的候选（{preview.excluded.length}）</h3>
          {preview.excluded.map(item => (
            <p key={item.id} className="mt-1 text-[#756d54]">
              {item.reason === "limit" ? "超出单条字数上限" : "超出总字数预算"} · {item.chars} 字
            </p>
          ))}
        </section>
      )}
      <details className="border-t border-[#e2dbc6] pt-3">
        <summary className="cursor-pointer text-[#6b5d3e]">查看发给 AI 的原始文本与目录（高级）</summary>
        <h3 className="mt-3 font-semibold">系统提示词实际注入文本</h3>
        {preview.rendered_text
          ? <pre className={paper}>{`## ${preview.partition_title}\n\n${preview.rendered_text}`}</pre>
          : <p>下次写作不会带上改稿示范。</p>}
        <h3 className="mt-3 font-semibold">修订/INDEX.md · 全书 {preview.total_revisions} 条修订（只读）</h3>
        <pre className={paper}>{preview.vfs_index_text}</pre>
      </details>
    </div>
  );
}
