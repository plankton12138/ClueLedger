import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  applyModuleDecisions,
  applyRevisionAnalysis,
  applyStructureDecisions,
  listRevisions,
  listWorkspaceRevisions,
  updateRevisionMemory,
  type MemoryStatus,
  type RevisionMemoryUpdate,
  readRevision,
  readRevisionAnalysis,
  readStyle,
  saveStyle,
  startRevisionAnalysis,
  type RevisionAnalysis,
  type RevisionDetail,
  type RevisionHunk,
  type RevisionSummary,
  type StyleDocument,
} from "../../api/revisions";
import { writingKey } from "../../api/writing";
import { useModuleLibraryStore } from "../../state/moduleLibrary";
import { errorMessage } from "../../api/errors";
import { formatChapterLabel, MemoryFields, MemoryPreview, PolicySwitch, StatusBadge, statuses, statusLabel } from "./RevisionMemory";
import { Button } from "../ui/Button";

const SOURCE_LABEL: Record<string, string> = {
  author: "作者修订",
  model: "按作者要求改稿",
  candidate: "采用模型候选",
  author_after_model: "按作者要求改稿并由作者编辑",
};

const TARGET_LABEL: Record<string, string> = {
  style: "写作约定",
  structure: "全书结构",
  module_entry: "模块资料",
  chapter_only: "仅当前场景",
};

function timeLabel(value: string): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return `${date.getMonth() + 1}月${date.getDate()}日 ${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function AnalysisLog({ analysis }: { analysis: RevisionAnalysis }) {
  const trace = analysis.trace;
  if (!trace || (!trace.reads?.length && !trace.steps?.length)) return null;
  return (
    <details className="mt-3 rounded-sm border border-[#e2dbc6] p-2 text-[11px] text-[#6b5d3e]">
      <summary className="cursor-pointer select-none">查看运行日志</summary>
      {trace.model && <p className="mt-1 text-[#8a8267]">模型：{trace.model}</p>}
      {trace.reads?.length > 0 && (
        <div className="mt-2">
          <h5 className="font-semibold">读取的资料</h5>
          <ul className="mt-0.5 space-y-0.5">
            {trace.reads.map(read => (
              <li key={read.label} className="flex gap-2">
                <span className="w-20 shrink-0 text-[#8a8267]">{read.label}</span>
                <span>{read.detail}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {trace.steps?.length > 0 && (
        <div className="mt-2">
          <h5 className="font-semibold">执行步骤</h5>
          <ol className="mt-0.5 space-y-0.5">
            {trace.steps.map((step, index) => (
              <li key={`${step.label}-${index}`} className="flex gap-2">
                <span className="w-20 shrink-0 text-[#8a8267]">{timeLabel(step.at)}</span>
                <span className={step.status === "failed" ? "text-[#8d3a2a]" : ""}>
                  {step.label}
                  {step.detail ? ` · ${step.detail}` : ""}
                </span>
              </li>
            ))}
          </ol>
        </div>
      )}
    </details>
  );
}

function Hunk({ hunk, number, checked, disabled, onToggle }: {
  hunk: RevisionHunk;
  number: number;
  checked?: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <li className="flex items-start gap-2">
      {checked !== undefined && (
        <input type="checkbox" className="mt-2 accent-[#3e6231]" aria-label={`选择第 ${number} 处改稿`}
          checked={checked} disabled={disabled} onChange={onToggle} />
      )}
      <p className="min-w-0 whitespace-pre-wrap break-words font-serif text-[15px] leading-7">
        {hunk.inline.length ? hunk.inline.map((span, index) => {
          if (span.kind === "delete") return <del key={index} className="revision-del">{span.text}</del>;
          if (span.kind === "insert") return <ins key={index} className="revision-ins">{span.text}</ins>;
          return span.text;
        }) : (
          <>
            {hunk.before && <del className="revision-del">{hunk.before}</del>}
            {hunk.after && <ins className="revision-ins">{hunk.after}</ins>}
          </>
        )}
        {!hunk.active && (
          <span className="ml-2 rounded-sm bg-[#f1ead7] px-1.5 py-0.5 font-sans text-[11px] text-[#8a7451]">
            已在后续改稿中失效
          </span>
        )}
      </p>
    </li>
  );
}

function RevisionChanges({ detail, disabled, onToggle }: {
  detail: RevisionDetail;
  disabled: boolean;
  onToggle: (id: string) => void;
}) {
  const ids = detail.revision.selected_hunk_ids;
  const [choosing, setChoosing] = useState(ids.length > 0);
  const multiple = detail.hunks.length > 1;
  return (
    <>
      {multiple && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-1 text-[#6b5d3e]">
          <span>本次有 {detail.hunks.length} 处修改，{ids.length ? `已指定 ${ids.length} 处给 AI` : "默认全部参与参考"}</span>
          <button type="button" aria-expanded={choosing} className="underline underline-offset-4"
            onClick={() => setChoosing(!choosing)}>
            {choosing ? "完成片段选择" : "只挑部分片段给 AI"}
          </button>
        </div>
      )}
      <ul className="mt-3 space-y-3">
        {detail.hunks.map((hunk, index) => (
          <Hunk key={hunk.id} hunk={hunk} number={index + 1}
            checked={multiple && choosing ? ids.includes(hunk.id) : undefined}
            disabled={disabled} onToggle={() => onToggle(hunk.id)} />
        ))}
      </ul>
    </>
  );
}

interface DrawerProps {
  workspaceId: string;
  chapterId: string | null;
  initialRevisionId?: string | null;
  autoAnalyze?: boolean;
  conversationId?: string | null;
  view: "revisions" | "style";
  onShowStyle: () => void;
  onClose?: () => void;
}

export default function RevisionDrawer(props: DrawerProps) {
  const key = JSON.stringify([props.workspaceId, props.chapterId, props.conversationId, props.initialRevisionId]);
  return <RevisionPanel key={key} {...props} />;
}

function RevisionPanel({
  workspaceId,
  chapterId,
  initialRevisionId = null,
  autoAnalyze = false,
  conversationId = null,
  view,
  onShowStyle,
  onClose,
}: DrawerProps) {
  const [preview, setPreview] = useState(false);
  const [wholeBook, setWholeBook] = useState(!chapterId);
  const [filter, setFilter] = useState<MemoryStatus | null>(null);
  const [refreshPending, setRefreshPending] = useState(false);
  const [listVersion, setListVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [readingDetail, setReadingDetail] = useState(false);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<RevisionSummary[]>([]);
  const [selected, setSelected] = useState(initialRevisionId);
  const [detail, setDetail] = useState<RevisionDetail | null>(null);
  const [analysis, setAnalysis] = useState<RevisionAnalysis | null>(null);
  const [style, setStyle] = useState<StyleDocument | null>(null);
  const [styleDraft, setStyleDraft] = useState("");
  const [styleDirty, setStyleDirty] = useState(false);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [chosenStructure, setChosenStructure] = useState<Set<number>>(new Set());
  const [chosenModules, setChosenModules] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const autoStarted = useRef(false);
  const initialSelection = useRef(initialRevisionId);
  const detailDisabled = !!busy || loading || readingDetail;
  const handleRemoving = useCallback((removing: boolean) => {
    setBusy(removing ? "移出参考" : null);
  }, []);

  const styleToken = useRef(0);
  const styleEdits = useRef(0);
  const loadStyle = useCallback(async () => {
    const token = ++styleToken.current;
    const edits = styleEdits.current;
    const document = await readStyle(workspaceId);
    if (token !== styleToken.current) return;
    setStyle(document);
    if (edits !== styleEdits.current) return;
    setStyleDraft(document.text);
    setStyleDirty(false);
  }, [workspaceId]);

  useEffect(() => {
    let cancelled = false;
    void loadStyle().catch(exc => {
      if (!cancelled) setError(errorMessage(exc, "写作约定"));
    });
    return () => {
      cancelled = true;
      styleToken.current++;
    };
  }, [loadStyle]);

  useEffect(() => {
    function refresh(event: Event) {
      if ((event as CustomEvent).detail?.previewOnly) return;
      setRefreshPending(true);
    }
    window.addEventListener("hastings:revision-changed", refresh);
    return () => window.removeEventListener("hastings:revision-changed", refresh);
  }, []);

  useEffect(() => {
    if (!busy && refreshPending) {
      setRefreshPending(false);
      setListVersion(version => version + 1);
    }
  }, [busy, refreshPending]);

  useEffect(() => {
    if (view !== "revisions") return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    setNotice(null);
    void (async () => {
      try {
        const page = wholeBook || !chapterId
          ? await listWorkspaceRevisions(workspaceId, { status: filter ?? undefined, limit: 200 })
          : await listRevisions(workspaceId, chapterId);
        if (cancelled) return;
        const rows = page.items.filter(item => !filter || item.memory_status === filter);
        const requested = initialSelection.current;
        if (requested && !rows.some(item => item.id === requested)) {
          const result = await readRevision(workspaceId, requested, conversationId);
          if (cancelled) return;
          rows.unshift(result.revision);
        }
        initialSelection.current = null;
        setItems(rows);
        setTotal("total" in page ? page.total : rows.length);
        setSelected(previous => rows.some(item => item.id === previous) ? previous : rows[0]?.id ?? null);
      } catch (exc) {
        if (!cancelled) {
          setTotal(0);
          setItems([]);
          setSelected(null);
          setError(errorMessage(exc, "修订"));
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [view, workspaceId, chapterId, conversationId, wholeBook, filter, listVersion]);

  useEffect(() => {
    setDetail(current => current?.revision.id === selected ? current : null);
    setAnalysis(null);
    if (view !== "revisions" || !selected || loading) {
      setReadingDetail(false);
      return;
    }
    setReadingDetail(true);
    let cancelled = false;
    void (async () => {
      try {
        const next = await readRevision(workspaceId, selected, conversationId);
        if (!cancelled) {
          setDetail(next);
          setAnalysis(next.latest_analysis);
          setChosen(new Set(next.latest_analysis?.decisions.flatMap((decision, index) =>
            decision.target === "style" && !decision.applied ? [index] : [],
          )));
          setChosenStructure(new Set());
          setChosenModules(new Set());
          setNotice(null);
        }
      } catch (exc) {
        if (!cancelled) {
          setDetail(null);
          setError(errorMessage(exc, "修订"));
        }
      } finally {
        if (!cancelled) setReadingDetail(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [view, workspaceId, selected, conversationId, loading]);

  useEffect(() => {
    if (!analysis || (analysis.status !== "queued" && analysis.status !== "running")) return;
    let active = true;
    let timer: number;
    function poll() {
      if (!analysis) return;
      void readRevisionAnalysis(workspaceId, analysis.id)
        .then(next => {
          if (!active) return;
          setAnalysis(next);
          setError(null);
          if (next.status === "ready") {
            setChosen(new Set(next.decisions.map((_, index) => index).filter(
              index => next.decisions[index].target === "style",
            )));
          }
        })
        .catch(exc => {
          if (!active) return;
          setError(errorMessage(exc, "修订"));
          timer = window.setTimeout(poll, 3000);
        });
    }
    timer = window.setTimeout(poll, 900);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [analysis, workspaceId]);

  const activeHunks = useMemo(
    () => detail?.hunks.filter(hunk => hunk.active) ?? [],
    [detail],
  );

  useEffect(() => {
    if (!autoAnalyze || autoStarted.current || detailDisabled || !detail?.analyzable) return;
    if (detail.revision.id !== selected) return;
    if (analysis || (initialRevisionId && initialRevisionId !== detail.revision.id)) return;
    autoStarted.current = true;
    void analyze();
    // analyze 只依赖当前详情；自动发起一次后由 autoStarted 挡住重复。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoAnalyze, detail, analysis, detailDisabled, selected, initialRevisionId]);

  async function updateMemory(input: RevisionMemoryUpdate) {
    if (!detail || detailDisabled) return;
    setBusy("更新示范");
    setError(null);
    setNotice(null);
    try {
      const updated = await updateRevisionMemory(workspaceId, detail.revision.id, input);
      window.dispatchEvent(new CustomEvent("hastings:revision-changed", { detail: { previewOnly: true } }));
      const revision = {
        ...updated.revision,
        analyzable: updated.analyzable,
        active_hunk_count: updated.active_hunk_ids.length,
      };
      if (filter && filter !== revision.memory_status) {
        const remaining = items.filter(item => item.id !== revision.id);
        setItems(remaining);
        setTotal(value => value - 1);
        setSelected(remaining[0]?.id ?? null);
        setDetail(null);
        setAnalysis(null);
      } else {
        setItems(rows => rows.map(item => item.id === revision.id ? revision : item));
        setDetail(current => current?.revision.id === revision.id ? { ...current, ...updated, revision } : current);
      }
      if (input.author_note !== undefined) setNotice("已保存批注。");
    } catch (exc) {
      setError(errorMessage(exc, "修订示范"));
    } finally {
      setBusy(null);
    }
  }

  function toggleHunk(id: string) {
    if (!detail) return;
    const ids = detail.revision.selected_hunk_ids;
    const selectedIds = ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id];
    void updateMemory({ selected_hunk_ids: selectedIds });
  }

  async function analyze() {
    if (!detail || !detail.analyzable) return;
    setBusy("分析中");
    setError(null);
    setNotice(null);
    try {
      const result = await startRevisionAnalysis(workspaceId, detail.revision.id, {
        hunk_ids: activeHunks.map(hunk => hunk.id),
        conversation_id: conversationId ?? "",
        request_key: writingKey("analysis"),
      });
      setAnalysis(result);
    } catch (exc) {
      setError(errorMessage(exc, "修订"));
    } finally {
      setBusy(null);
    }
  }

  async function saveSelected() {
    if (!analysis) return;
    const indexes = [...chosen].sort((a, b) => a - b);
    setBusy("保存写作约定");
    setError(null);
    try {
      await applyRevisionAnalysis(workspaceId, analysis.id, {
        text: analysis.proposed_style_text,
        expected_digest: analysis.style_digest || null,
        decision_indexes: indexes,
        request_key: writingKey("apply"),
      });
      await loadStyle();
      setNotice("已保存到写作约定；下一轮写作会用新版本。");
      setAnalysis({ ...analysis, decisions: analysis.decisions.map((row, index) => (chosen.has(index) ? { ...row, applied: true } : row)) });
    } catch (exc) {
      setError(errorMessage(exc, "修订"));
    } finally {
      setBusy(null);
    }
  }

  async function applyStructure() {
    if (!analysis) return;
    const indexes = [...chosenStructure].sort((a, b) => a - b);
    if (indexes.length === 0) return;
    setBusy("写入结构");
    setError(null);
    setNotice(null);
    try {
      const result = await applyStructureDecisions(workspaceId, analysis.id, {
        decision_indexes: indexes,
        expected_digest: analysis.structure_digest || null,
      });
      setAnalysis(result.analysis);
      setChosenStructure(new Set());
      setNotice("已写入全书结构；下一次写作按新结构装配。");
    } catch (exc) {
      setError(errorMessage(exc, "修订"));
    } finally {
      setBusy(null);
    }
  }

  async function applyModules() {
    if (!analysis) return;
    const indexes = [...chosenModules].sort((a, b) => a - b);
    if (indexes.length === 0) return;
    setBusy("写入模块");
    setError(null);
    setNotice(null);
    try {
      const result = await applyModuleDecisions(workspaceId, analysis.id, {
        decision_indexes: indexes,
        expected_digest: analysis.assembly_digest || null,
      });
      setAnalysis(result.analysis);
      setChosenModules(new Set());
      setNotice("已写入作品模块；后续写作使用新版本。");
      void useModuleLibraryStore.getState().trackAssembly(workspaceId);
    } catch (exc) {
      setError(errorMessage(exc, "修订"));
    } finally {
      setBusy(null);
    }
  }

  async function saveStyleDraft() {
    setBusy("保存写作约定");
    setError(null);
    try {
      const saved = await saveStyle(workspaceId, {
        text: styleDraft,
        expected_digest: style?.digest ?? null,
        request_key: writingKey("style"),
      });
      setStyle({ path: saved.path, exists: true, text: saved.text, digest: saved.digest, size: saved.text.length });
      setStyleDraft(saved.text);
      setStyleDirty(false);
      setNotice("写作约定已保存。");
    } catch (exc) {
      setError(errorMessage(exc, "修订"));
    } finally {
      setBusy(null);
    }
  }

  function openProposal() {
    if (!analysis) return;
    styleEdits.current++;
    setStyleDraft(analysis.proposed_style_text);
    setStyleDirty(true);
    onShowStyle();
  }

  const styleDecisions = analysis?.decisions
    .map((decision, index) => ({ decision, index }))
    .filter(row => row.decision.target === "style") ?? [];
  const structureDecisions = analysis?.decisions
    .map((decision, index) => ({ decision, index }))
    .filter(row => row.decision.target === "structure") ?? [];
  const moduleDecisions = analysis?.decisions
    .map((decision, index) => ({ decision, index }))
    .filter(row => row.decision.target === "module_entry") ?? [];
  const otherDecisions = analysis?.decisions
    .map((decision, index) => ({ decision, index }))
    .filter(
      row =>
        row.decision.target !== "style"
        && row.decision.target !== "structure"
        && row.decision.target !== "module_entry",
    ) ?? [];

  return (
    <section className="revision-stage flex min-h-0 flex-1 flex-col bg-[#fbf8ef]" aria-label="修订与写作约定">
      <header className="flex items-center justify-between gap-3 border-b border-[#d8cfb2] px-4 py-2 text-[#4b4737]">
        <div>
          <h2 className="font-serif text-lg font-semibold">{view === "style" ? "写作约定 · STYLE.md" : "修订记忆"}</h2>
          {view === "revisions" && (
            <p className="mt-1 text-xs leading-5 text-[#6b5d3e]">你在稿纸里改过的句子会留在这里，AI 下次写正文时会照着学。</p>
          )}
        </div>
        {onClose && <Button size="compact" onClick={onClose}>返回稿纸</Button>}
      </header>
      {(error || notice) && (
        <div className={`flex-none px-4 py-2 text-xs ${error ? "bg-[#f8e4de] text-[#8d3a2a]" : "bg-[#edf3e2] text-[#3e6231]"}`}>
          {error ?? notice}
        </div>
      )}

      {view === "revisions" ? (
        <>
          <div className="revision-tabs flex gap-4 border-b border-[#d8cfb2] px-4 text-xs text-[#6b5d3e]" role="group" aria-label="修订视图">
            {[
              { label: "改稿记录", showPreview: false },
              { label: "下次写作参考", showPreview: true },
            ].map(({ label, showPreview }) => (
              <button
                type="button"
                key={label}
                aria-pressed={preview === showPreview}
                className="border-b-2 border-transparent py-2 aria-pressed:border-[#6b5d3e] aria-pressed:font-semibold"
                onClick={() => setPreview(showPreview)}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="revision-columns flex min-h-0 flex-1" data-preview={preview}>
            <div className="revision-management flex min-h-0 min-w-0 flex-1 flex-col text-xs text-[#4b4737]">
              <div className="flex items-center justify-between gap-2 border-b border-[#e2dbc6] px-3 py-2">
                <div className="revision-modes" role="group" aria-label="修订范围">
                  <button type="button" disabled={!chapterId || !!busy} aria-pressed={!wholeBook}
                    className={wholeBook ? "" : "active"} onClick={() => setWholeBook(false)}>本章</button>
                  <button type="button" disabled={!!busy} aria-pressed={wholeBook}
                    className={wholeBook ? "active" : ""} onClick={() => setWholeBook(true)}>全书</button>
                </div>
                <select aria-label="按参考方式筛选" className="well-input min-w-0 px-2 py-1"
                  disabled={!!busy} value={filter ?? ""}
                  onChange={event => setFilter((event.target.value as MemoryStatus) || null)}>
                  <option value="">全部记录</option>
                  {statuses.map(status => (
                    <option key={status} value={status}>只看：{statusLabel[status]}</option>
                  ))}
                </select>
              </div>
              {!loading && total > items.length && <p className="px-4 pt-2">共 {total} 条，显示最近 {items.length} 条</p>}
              {loading || items.length === 0 ? (
                <p className="p-4 leading-6 text-[#8a8267]">
                  {loading ? "正在读取改稿记录…" : "当前范围内没有符合条件的改稿记录。"}
                </p>
              ) : (
                <ul aria-label="改稿记录" className="max-h-52 overflow-y-auto border-b border-[#e2dbc6]">
                  {items.map(item => (
                    <li key={item.id}>
                      <button type="button" aria-pressed={selected === item.id} disabled={!!busy}
                        className="flex w-full items-center gap-2 border-l-2 border-transparent px-3 py-2 text-left leading-5 hover:bg-[#f6f1e4] aria-pressed:border-[#887044] aria-pressed:bg-[#f1ead7]"
                        onClick={() => {
                          if (selected === item.id) return;
                          setDetail(null);
                          setAnalysis(null);
                          setError(null);
                          setNotice(null);
                          setSelected(item.id);
                        }}>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-medium">
                            {formatChapterLabel(item.path)} · 改了 {item.hunk_count} 处{item.analyzable ? "" : " · 已不在当前稿"}
                          </span>
                          <span className="block truncate text-[11px] text-[#756d54]">
                            {timeLabel(item.confirmed_at)} · {SOURCE_LABEL[item.source] ?? item.source}
                            {item.author_note ? ` · 「${item.author_note.slice(0, 18)}…」` : ""}
                          </span>
                        </span>
                        <StatusBadge status={item.memory_status} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {detail && detail.revision.id === selected && (
                <div className="min-h-0 flex-1 overflow-y-auto p-3" key={detail.revision.id}>
                  <article className="rounded-md border border-[#e2dbc6] bg-[#fffdf6] p-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 break-words">
                        <h3 className="font-serif text-base font-semibold">{formatChapterLabel(detail.revision.path)}</h3>
                        <p className="mt-1 text-[11px] text-[#756d54]">
                          {timeLabel(detail.revision.confirmed_at)} · {SOURCE_LABEL[detail.revision.source] ?? detail.revision.source} · 共 {detail.hunks.length} 处改动
                        </p>
                      </div>
                      <PolicySwitch value={detail.revision.memory_status} disabled={detailDisabled}
                        onChange={status => void updateMemory({ memory_status: status })} />
                    </div>
                    <RevisionChanges detail={detail} disabled={detailDisabled} onToggle={toggleHunk} />
                    <MemoryFields revision={detail.revision} disabled={detailDisabled} update={updateMemory} />
                    {detail.revision.author_message && (
                      <details className="mt-2">
                        <summary className="cursor-pointer text-[#6b5d3e]">展开作者原请求</summary>
                        <p className="mt-1 whitespace-pre-wrap break-words leading-6">{detail.revision.author_message}</p>
                      </details>
                    )}
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-dashed border-[#d8cfb2] pt-3">
                      <p className="flex-[1_1_13rem] leading-5 text-[#756d54]">
                        想把这次改法变成长期规律？可让 AI 判断是否写入《写作约定》或全书设定。
                      </p>
                      <Button size="compact" onClick={() => void analyze()}
                        disabled={!detail.analyzable || detailDisabled || analysis?.status === "queued" || analysis?.status === "running"}
                        disabledReason={!detail.analyzable ? "这次改动已不在当前正文里" : undefined}>
                        提炼成全书规则 / 更新设定
                      </Button>
                    </div>
                  </article>

                  {analysis && (
                    <section className="mt-5 rounded-sm border border-[#d8cfb2] bg-[#fffdf6] p-3">
                      <div className="flex items-center gap-2">
                        <h3 className="font-semibold text-[#4b4737]">模型判断</h3>
                        <span role="status" className="text-[11px] text-[#8a8267]">
                          {analysis.status === "ready"
                            ? "已完成"
                            : analysis.status === "failed"
                              ? "失败"
                              : "分析中…"}
                        </span>
                      </div>
                      {analysis.status === "failed" && (
                        <p className="mt-2 text-[#8d3a2a]">{analysis.error}</p>
                      )}
                      <AnalysisLog analysis={analysis} />
                      {analysis.status === "ready" && (
                        <>
                          <p className="mt-2 leading-6">{analysis.summary}</p>
                          {styleDecisions.length > 0 && (
                            <div className="mt-3">
                              <h4 className="text-[11px] font-semibold text-[#6b5d3e]">写作约定建议</h4>
                              <ul className="mt-1 space-y-2">
                                {styleDecisions.map(({ decision, index }) => (
                                  <li key={index} className="rounded-sm border border-[#e2dbc6] p-2">
                                    <label className="flex items-start gap-2">
                                      <input
                                        type="checkbox"
                                        className="mt-1"
                                        checked={chosen.has(index)}
                                        disabled={decision.applied}
                                        onChange={event => {
                                          setChosen(current => {
                                            const next = new Set(current);
                                            if (event.target.checked) next.add(index);
                                            else next.delete(index);
                                            return next;
                                          });
                                        }}
                                      />
                                      <span>
                                        <span className="block whitespace-pre-wrap leading-6">{decision.proposal}</span>
                                        <span className="mt-1 block text-[11px] text-[#8a8267]">
                                          依据：{decision.reason}
                                        </span>
                                        {decision.applied && (
                                          <span className="mt-1 block text-[11px] text-[#3e6231]">已写入</span>
                                        )}
                                      </span>
                                    </label>
                                  </li>
                                ))}
                              </ul>
                              <div className="mt-2 flex gap-2">
                                <Button
                                  size="compact"
                                  onClick={() => void saveSelected()}
                                  disabled={chosen.size === 0 || busy !== null}
                                  disabledReason="先选一条建议"
                                >
                                  保存到写作约定
                                </Button>
                                <Button size="compact" onClick={openProposal}>
                                  编辑后再保存
                                </Button>
                              </div>
                            </div>
                          )}
                          {structureDecisions.length > 0 && (
                            <div className="mt-3">
                              <h4 className="text-[11px] font-semibold text-[#6b5d3e]">全书结构建议</h4>
                              <ul className="mt-1 space-y-2">
                                {structureDecisions.map(({ decision, index }) => {
                                  const appliable = Boolean(
                                    decision.patch_find
                                    && decision.patch_replace
                                    && !decision.patch_error,
                                  );
                                  return (
                                    <li key={index} className="rounded-sm border border-[#e2dbc6] p-2">
                                      <label className="flex items-start gap-2">
                                        <input
                                          type="checkbox"
                                          className="mt-1"
                                          checked={chosenStructure.has(index)}
                                          disabled={!appliable || decision.applied}
                                          onChange={event => {
                                            setChosenStructure(current => {
                                              const next = new Set(current);
                                              if (event.target.checked) next.add(index);
                                              else next.delete(index);
                                              return next;
                                            });
                                          }}
                                        />
                                        <span className="min-w-0">
                                          <span className="block text-[11px] font-semibold text-[#6b5d3e]">
                                            {decision.target_label || "全书结构"}
                                          </span>
                                          <span className="mt-1 block whitespace-pre-wrap leading-6">{decision.proposal}</span>
                                          <span className="mt-1 block text-[11px] text-[#8a8267]">
                                            依据：{decision.reason}
                                          </span>
                                          {appliable && (
                                            <span className="mt-2 block rounded-sm bg-[#fbf8ef] p-2 text-[12px] leading-6">
                                              <del className="bg-[#f6dcd7] text-[#8d3a2a]">{decision.patch_find}</del>
                                              <span className="mx-1 text-[#8a8267]">→</span>
                                              <ins className="bg-[#e3eed6] text-[#3e6231] no-underline">{decision.patch_replace}</ins>
                                            </span>
                                          )}
                                          {decision.patch_error ? (
                                            <span className="mt-1 block text-[11px] text-[#8d3a2a]">
                                              {decision.patch_error}；可在对话中继续说明。
                                            </span>
                                          ) : !appliable && !decision.applied ? (
                                            <span className="mt-1 block text-[11px] text-[#8a8267]">
                                              这条建议没有可直接应用的补丁；可在对话中继续说明。
                                            </span>
                                          ) : null}
                                          {decision.applied && (
                                            <span className="mt-1 block text-[11px] text-[#3e6231]">已写入</span>
                                          )}
                                        </span>
                                      </label>
                                    </li>
                                  );
                                })}
                              </ul>
                              <div className="mt-2 flex gap-2">
                                <Button
                                  size="compact"
                                  onClick={() => void applyStructure()}
                                  disabled={chosenStructure.size === 0 || busy !== null}
                                  disabledReason="先选一条结构建议"
                                >
                                  应用到全书结构
                                </Button>
                              </div>
                            </div>
                          )}
                          {moduleDecisions.length > 0 && (
                            <div className="mt-3">
                              <h4 className="text-[11px] font-semibold text-[#6b5d3e]">模块资料建议</h4>
                              <ul className="mt-1 space-y-2">
                                {moduleDecisions.map(({ decision, index }) => {
                                  const appliable = Boolean(
                                    decision.patch_find
                                    && decision.patch_replace
                                    && !decision.patch_error,
                                  );
                                  return (
                                    <li key={index} className="rounded-sm border border-[#e2dbc6] p-2">
                                      <label className="flex items-start gap-2">
                                        <input
                                          type="checkbox"
                                          className="mt-1"
                                          checked={chosenModules.has(index)}
                                          disabled={!appliable || decision.applied}
                                          onChange={event => {
                                            setChosenModules(current => {
                                              const next = new Set(current);
                                              if (event.target.checked) next.add(index);
                                              else next.delete(index);
                                              return next;
                                            });
                                          }}
                                        />
                                        <span className="min-w-0">
                                          <span className="block text-[11px] font-semibold text-[#6b5d3e]">
                                            {decision.target_label || "模块条目"}
                                          </span>
                                          <span className="mt-1 block whitespace-pre-wrap leading-6">{decision.proposal}</span>
                                          <span className="mt-1 block text-[11px] text-[#8a8267]">
                                            依据：{decision.reason}
                                          </span>
                                          {appliable && (
                                            <span className="mt-2 block rounded-sm bg-[#fbf8ef] p-2 text-[12px] leading-6">
                                              <del className="bg-[#f6dcd7] text-[#8d3a2a]">{decision.patch_find}</del>
                                              <span className="mx-1 text-[#8a8267]">→</span>
                                              <ins className="bg-[#e3eed6] text-[#3e6231] no-underline">{decision.patch_replace}</ins>
                                            </span>
                                          )}
                                          {decision.patch_error ? (
                                            <span className="mt-1 block text-[11px] text-[#8d3a2a]">
                                              {decision.patch_error}；可在对话中继续说明。
                                            </span>
                                          ) : !appliable && !decision.applied ? (
                                            <span className="mt-1 block text-[11px] text-[#8a8267]">
                                              这条建议没有可直接应用的补丁；可在对话中继续说明。
                                            </span>
                                          ) : null}
                                          {decision.applied && (
                                            <span className="mt-1 block text-[11px] text-[#3e6231]">已写入</span>
                                          )}
                                        </span>
                                      </label>
                                    </li>
                                  );
                                })}
                              </ul>
                              <div className="mt-2 flex gap-2">
                                <Button
                                  size="compact"
                                  onClick={() => void applyModules()}
                                  disabled={chosenModules.size === 0 || busy !== null}
                                  disabledReason="先选一条模块建议"
                                >
                                  写入作品模块
                                </Button>
                              </div>
                            </div>
                          )}
                          {otherDecisions.length > 0 && (
                            <div className="mt-3">
                              <h4 className="text-[11px] font-semibold text-[#6b5d3e]">其它去向</h4>
                              <ul className="mt-1 space-y-2">
                                {otherDecisions.map(({ decision, index }) => (
                                  <li key={index} className="rounded-sm border border-[#e2dbc6] p-2">
                                    <span className="block text-[11px] font-semibold text-[#6b5d3e]">
                                      {TARGET_LABEL[decision.target] ?? decision.target}
                                      {decision.target_label ? ` · ${decision.target_label}` : ""}
                                    </span>
                                    {decision.proposal && (
                                      <p className="mt-1 whitespace-pre-wrap leading-6">{decision.proposal}</p>
                                    )}
                                    <p className="mt-1 text-[11px] text-[#8a8267]">依据：{decision.reason}</p>
                                    {decision.evidence && (
                                      <p className="mt-1 text-[11px] text-[#8a8267]">现有内容：{decision.evidence}</p>
                                    )}
                                  </li>
                                ))}
                              </ul>
                              <p className="mt-2 text-[11px] leading-5 text-[#8a8267]">
                                其余改动需要连同具体场景一起确认；在对话里继续说明即可。
                              </p>
                            </div>
                          )}
                        </>
                      )}
                    </section>
                  )}
                </div>
              )}
            </div>
            <aside className="revision-preview flex min-h-0 min-w-0 flex-1 flex-col bg-[#fffdf6]" aria-label="下次写作参考">
              <MemoryPreview workspaceId={workspaceId} disabled={!!busy} onRemoving={handleRemoving} />
            </aside>
          </div>
        </>
        ) : (
          <div className="mx-auto flex min-h-0 w-full max-w-4xl flex-1 flex-col px-5 py-4">
            <p className="text-[11px] leading-5 text-[#8a8267]">
              整份写作约定都会进入每次正文生成。只写可执行的规则；一次换景或单处改句通常不足以成为全书规则。
            </p>
            <textarea
              aria-label="写作约定"
              readOnly={!style || busy === "保存写作约定"}
              className="mt-2 min-h-44 flex-1 resize-none rounded-sm border border-[#d8cfb2] bg-[#fffdf6] p-6 font-serif text-base leading-8 text-[#4b4737] outline-none focus:border-[#8a8267]"
              value={styleDraft}
              onChange={event => {
                styleEdits.current++;
                setStyleDraft(event.target.value);
                setStyleDirty(true);
              }}
              placeholder="例如：&#10;- 写环境先写人物能感知的细节，不写全知视角。&#10;- 人物回避追问时，先用动作再开口。"
            />
            <div className="mt-2 flex items-center gap-2 text-[11px] text-[#8a8267]">
              <span>{styleDraft.length} 字符</span>
              {styleDirty && <span>有未保存的修改</span>}
              <div className="flex-1" />
              <Button
                size="compact"
                onClick={() => {
                  setStyleDraft(style?.text ?? "");
                  setStyleDirty(false);
                }}
                disabled={!styleDirty}
              >
                撤销修改
              </Button>
              <Button
                size="compact"
                variant="primary"
                onClick={() => void saveStyleDraft()}
                disabled={!styleDirty || !style || busy !== null}
              >
                保存
              </Button>
            </div>
          </div>
        )}
    </section>
  );
}
