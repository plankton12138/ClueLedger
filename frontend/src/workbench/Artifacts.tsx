import { useState } from "react";
import ChatMarkdown from "../components/chat/ChatMarkdown";
import { TraceTimelineView } from "../components/trace/TraceTimelineView";
import { failedStatuses } from "../components/trace/labels";
import type { TraceEvent, TurnTrace } from "../components/trace/types";
import { AppDialog } from "../components/ui/AppDialog";
import { type Rule, type RunDetail, type TraceArchive, runUrl, url, useResource } from "./api";
import { Data, displayDate, Notice } from "./ui";

export const evidenceLabels: Record<string, string> = {
  author_message: "作者原话", workspace_before: "运行前文件快照", workspace_after: "运行后文件快照",
  modules_after: "模块库与作品绑定", structure_text: "实际保存的 STRUCTURE.md", prose_text: "实际保存的正文",
  assistant_reply: "Agent 当轮公开回复", execution_error: "执行错误", preflight: "预检记录",
};

export function versionLabel(version: string) {
  return version === "legacy-original" ? "历史原始版" : version === "legacy-current" ? "历史核对版" : version;
}

function property(value: unknown, key: string): unknown {
  return value != null && typeof value === "object" && Object.prototype.hasOwnProperty.call(value, key) ? (value as Rule)[key] : undefined;
}

export function evidenceValue(data: Rule, ref: string) {
  const exact = property(data, ref);
  if (exact !== undefined) return exact;
  const slash = ref.indexOf("/");
  if (slash < 0) return undefined;
  return property(property(data, ref.slice(0, slash)), ref.slice(slash + 1));
}

export function ReplyPreview({ text }: { text: string }) {
  const [source, setSource] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  if (text === "") return <Data value={text} />;

  const modes = <div className="wb-actions" role="group" aria-label="回复显示方式">
    <button type="button" className="wb-small" aria-pressed={!source} onClick={() => setSource(false)}>Markdown 预览</button>
    <button type="button" className="wb-small" aria-pressed={source} onClick={() => setSource(true)}>原文</button>
  </div>;
  const content = source ? <pre className="wb-artifact-body wb-reply-source">{text}</pre>
    : <div className="wb-markdown"><ChatMarkdown text={text} /></div>;

  return <div className="wb-artifact">
    <div className="wb-artifact-tabs">
      {modes}
      <AppDialog open={fullscreen} onOpenChange={setFullscreen} title="公开回复 · 全屏查看"
        className="wb-reply-dialog" trigger={<button type="button" className="wb-small">全屏查看</button>}>
        <div className="wb-artifact-tabs">{modes}</div>
        <div className="wb-full-reply-scroll" role="region" aria-label="全屏回复内容" tabIndex={0}>
          {content}
        </div>
      </AppDialog>
    </div>
    <div className="wb-reply-scroll" role="region" aria-label="内嵌回复内容" tabIndex={0}>
      {content}
    </div>
  </div>;
}

export function Evidence({ detail, version, change, reference, unbound }: {
  detail: RunDetail; version: string; change: (version: string) => void; reference: string; unbound: boolean;
}) {
  const { evidence_versions, available_evidence } = detail;
  const needsChoice = unbound && !version;
  const response = useResource<Rule>(!needsChoice && (evidence_versions.length || available_evidence.length)
    ? url(runUrl(detail.run.run_id, "/evidence"), { version }) : null);
  return <div className="wb-stack">
    {evidence_versions.length > 0 && <>
      <label htmlFor="wb-evidence-version">证据版本</label>
      <select id="wb-evidence-version" value={version} onChange={e => change(e.target.value)}>
        <option value="">{unbound ? "请选择证据版本" : "当前证据"}</option>
        {evidence_versions.map(v => <option key={v} value={v}>{versionLabel(v)}</option>)}
      </select>
    </>}
    <p className="muted">公开回复不等于落盘证明。未采集与已记录为空分开显示。</p>
    {unbound && <p className="muted">服务未提供所选历史报告绑定的证据版本，不能把手动选择的版本视为原判定依据。</p>}
    <Notice {...response} />
    {reference && !needsChoice && <div className="wb-target"><strong>引用 · {reference}</strong><Data value={response.data ? evidenceValue(response.data, reference) : undefined} /></div>}
    {!needsChoice && !response.loading && !response.error && (response.data ?
      [...new Set([...Object.keys(evidenceLabels), ...available_evidence, ...Object.keys(response.data)])].map(key => {
        const value = property(response.data, key);
        return <details key={key}>
          <summary>{evidenceLabels[key] ?? key} {value == null && <small>· 未记录</small>}</summary>
          {key === "assistant_reply" && typeof value === "string" ? <ReplyPreview text={value} /> : <Data value={value} />}
        </details>;
      }) : <p className="muted">本轮没有可读取的归档证据。</p>)}
  </div>;
}

function isIssue(event: TraceEvent) {
  return failedStatuses.has(event.status) || Boolean(event.error_code);
}

export function UnifiedTimeline({ detail, onlyIssues, focusId }: {
  detail: RunDetail; onlyIssues: boolean; focusId?: string;
}) {
  const response = useResource<TraceArchive>(runUrl(detail.run.run_id, "/trace"), {
    refreshKey: detail.run.execution_status,
  });
  const milestones = detail.milestones.filter(node => !onlyIssues || /warn|error|fail|block|漏|拦截|拒/i.test(`${node.type} ${node.summary}`));
  const events = (response.data?.events ?? []).filter(event => !onlyIssues || isIssue(event));
  const [span, setSpan] = useState(focusId ?? "");
  const selected = events.find(event => event.span_id === span || event.start_event_id === focusId || event.finish_event_id === focusId);
  const parentLoop = response.data?.events.find(event => event.span_id === selected?.parent_span_id && event.kind === "loop");
  const trace: TurnTrace | null = response.data ? {
    events,
    range_ms: Math.max(0, ...response.data.events.map(event => (event.start_offset_ms ?? 0) + (event.duration_ms ?? 0))),
    turn: {
      turn_id: detail.run.turn_id ?? "", seq: 0, text: "归档 Agent 执行", status: detail.run.execution_status,
      duration_ms: null, started_at: detail.run.started_at ?? "", finished_at: null, trace_available: true,
    },
    cursor: "", usage: { input: null, output: null, partial: false },
  } : null;
  return <div className="wb-stack">
    <div className="wb-rail">
      {milestones.map((node, index) => {
        const bad = /error|fail/i.test(node.type);
        const warn = /warn|block|漏|拦截|拒/i.test(`${node.type} ${node.summary}`);
        return <details key={`${index}:${node.type}`} className={`wb-node ${bad ? "bad" : warn ? "warn" : "good"}`} open={Boolean(focusId) || warn || bad} id={`flow-${index}`}>
          <summary>
            <span className="wb-node-left"><span className="wb-layer">评测</span><strong>{node.summary}</strong></span>
            <span className="muted mono">{displayDate(node.at)}</span>
          </summary>
          <div className="wb-node-body">
            <p className="muted">{node.type}</p>
            {node.trace_refs?.map(id => <button key={id} type="button" className="wb-small" onClick={() => setSpan(id)}>定位 Agent · {id}</button>)}
          </div>
        </details>;
      })}
    </div>
    <Notice {...response} />
    {response.error && <button type="button" className="wb-fit" onClick={response.refresh}>重试读取 Trace</button>}
    {trace && events.length > 0 && <AgentLane archive={response.data!} detail={detail} onlyIssues={onlyIssues} initial={selected} span={span} setSpan={setSpan} parentLoop={parentLoop?.span_id} />}
    {!milestones.length && !response.loading && !(events.length) && <p className="muted">{onlyIssues ? "没有已记录的问题节点。" : "未记录评测流程或 Agent Trace。"}</p>}
  </div>;
}

function AgentLane({ archive, detail, onlyIssues, initial, span, setSpan, parentLoop }: {
  archive: TraceArchive; detail: RunDetail; onlyIssues: boolean; initial?: TraceEvent; span: string;
  setSpan: (id: string) => void; parentLoop?: string;
}) {
  const visible = onlyIssues ? archive.events.filter(isIssue) : archive.events;
  const selected = visible.find(event => event.span_id === span) ?? initial;
  const trace: TurnTrace = {
    events: visible,
    range_ms: Math.max(0, ...archive.events.map(event => (event.start_offset_ms ?? 0) + (event.duration_ms ?? 0))),
    turn: {
      turn_id: detail.run.turn_id ?? "", seq: 0, text: "归档 Agent 执行", status: detail.run.execution_status,
      duration_ms: null, started_at: detail.run.started_at ?? "", finished_at: null, trace_available: true,
    },
    cursor: "", usage: { input: null, output: null, partial: false },
  };
  if (!visible.length) return null;
  const records = selected ? [...new Set([selected.start_event_id, selected.finish_event_id])]
    .flatMap(id => id && Object.prototype.hasOwnProperty.call(archive.details, id) ? [archive.details[id]] : []) : [];
  return <div className="wb-stack">
    <p className="muted">Agent 执行</p>
    <TraceTimelineView trace={trace} activeSpanId={selected?.span_id ?? ""} onSelect={setSpan}
      initiallyOpenLoop={parentLoop} detail={selected && <section className="wb-target" aria-label="选中事件详情">
        <h3>{selected.name} · 事件详情</h3>{selected.summary && <p>{selected.summary}</p>}
        <p className="muted">{selected.span_id}{selected.error_code ? ` · ${selected.error_code}` : ""}</p>
        {selected.retry_of_span_id && <button type="button" onClick={() => setSpan(selected.retry_of_span_id!)}>定位重试来源</button>}
        <Data value={records.length ? records : undefined} />
      </section>} />
  </div>;
}
