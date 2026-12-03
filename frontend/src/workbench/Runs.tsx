import { useEffect, useMemo, useRef, useState } from "react";
import { Evidence, evidenceValue, ReplyPreview, UnifiedTimeline } from "./Artifacts";
import {
  PAGE_SIZE,
  type Check,
  type Comparison,
  type EvidencePayload,
  type Issue,
  type LiveLogEntry,
  type Rule,
  type RunDetail,
  type RunPage,
  type TaskDetail,
  type TaskKey,
  post,
  request,
  runUrl,
  taskUrl,
  url,
  useResource,
  useRunStream,
} from "./api";
import { GraderRule, TaskSchemaDialog } from "./Tasks";
import {
  Card,
  Data,
  MetricDiffPills,
  Notice,
  Verdict,
  WorkbenchTabs,
  displayDate,
  formatDuration,
  formatPercent,
  formatShortVersion,
  formatTokens,
  navigate,
  stateLabel,
} from "./ui";

type ReviewInput = { verdict: string; reason: string; evidence_refs: string[] };
type RunTab = "verdict" | "execution" | "evidence";

const LIVE_STEPS = [
  { id: "preflight", label: "1. 预检" },
  { id: "running", label: "2. 执行回合" },
  { id: "collecting", label: "3. 采集证据" },
  { id: "grading", label: "4. 自动判分" },
] as const;

const LOG_KIND_LABELS: Record<string, string> = {
  milestone: "评测",
  model: "模型",
  tool: "工具",
  gate: "门控",
  retry: "重试",
  reply: "回复",
  error: "异常",
};

function formatElapsedTag(ms: number) {
  const seconds = Math.max(0, ms) / 1000;
  return `+${seconds < 10 ? "0" : ""}${seconds.toFixed(1)}s`;
}

function LiveLogPanel({
  logs,
  running,
}: {
  logs: LiveLogEntry[];
  running: boolean;
}) {
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [follow, setFollow] = useState(true);
  const [copied, setCopied] = useState(false);
  const viewportRef = useRef<HTMLDivElement>(null);

  const visible = useMemo(
    () =>
      onlyIssues
        ? logs.filter(item => item.level !== "info" || item.kind === "gate" || item.kind === "retry" || item.kind === "error")
        : logs,
    [logs, onlyIssues],
  );

  useEffect(() => {
    if (!follow || !viewportRef.current) return;
    viewportRef.current.scrollTop = viewportRef.current.scrollHeight;
  }, [visible.length, follow]);

  async function copyLogs() {
    const text = visible
      .map(item => {
        const tag = LOG_KIND_LABELS[item.kind] ?? item.kind;
        return `${formatElapsedTag(item.elapsed_ms)} [${tag}] ${item.title}${item.preview ? ` — ${item.preview}` : ""}`;
      })
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable
    }
  }

  const controls = (
    <div className="wb-actions">
      <button
        type="button"
        className={`wb-small ${onlyIssues ? "wb-active" : ""}`}
        aria-pressed={onlyIssues}
        onClick={() => setOnlyIssues(value => !value)}
      >
        仅问题与重试
      </button>
      {running && (
        <button
          type="button"
          className={`wb-small ${follow ? "wb-active" : ""}`}
          aria-pressed={follow}
          onClick={() => setFollow(value => !value)}
        >
          跟随最新
        </button>
      )}
      <button type="button" className="wb-small" disabled={visible.length === 0} onClick={() => void copyLogs()}>
        {copied ? "已复制" : "复制日志"}
      </button>
    </div>
  );

  const listBody = (
    <div className="wb-log-stream" ref={viewportRef} role="log" aria-label="实时执行日志" aria-live="polite">
      {visible.length === 0 ? (
        <p className="muted wb-log-empty">
          {onlyIssues ? "当前没有问题或重试日志。" : running ? "等待评测事件推送…" : "未捕获到实时事件日志。"}
        </p>
      ) : (
        visible.map(entry => (
          <div key={entry.seq} className={`wb-log-row wb-log-${entry.level}`}>
            <span className="wb-log-time mono">{formatElapsedTag(entry.elapsed_ms)}</span>
            <span className={`wb-log-kind wb-log-kind-${entry.kind}`}>
              {LOG_KIND_LABELS[entry.kind] ?? entry.kind}
            </span>
            <div className="wb-log-main">
              <div className="wb-log-title">{entry.title}</div>
              {entry.preview && <div className="wb-log-preview">{entry.preview}</div>}
            </div>
          </div>
        ))
      )}
    </div>
  );

  if (running) {
    return (
      <Card title="实时执行日志" hint={`已接收 ${logs.length} 条脱敏事件与内容预览`} actions={controls}>
        {listBody}
      </Card>
    );
  }

  return (
    <details className="wb-card wb-live-log-details">
      <summary className="wb-live-log-summary">
        <span>本次执行日志（{logs.length} 条）</span>
        <span className="muted">展开查看运行期间的事件与内容预览</span>
      </summary>
      <div className="wb-card-body">
        <div className="wb-live-log-toolbar">{controls}</div>
        {listBody}
      </div>
    </details>
  );
}

function formatContextHint(metrics?: RunDetail["metrics"] | null): string {
  if (!metrics) return "暂无上下文统计";
  const parts: string[] = [];
  const breakdown = metrics.context_breakdown;
  if (breakdown) {
    if (breakdown.system_tokens != null) parts.push(`系统 ${formatTokens(breakdown.system_tokens)}`);
    if (breakdown.tool_tokens != null) parts.push(`工具 ${formatTokens(breakdown.tool_tokens)}`);
    if (breakdown.message_tokens != null) parts.push(`消息 ${formatTokens(breakdown.message_tokens)}`);
  } else if (metrics.final_context_tokens != null) {
    parts.push(`收尾 ${formatTokens(metrics.final_context_tokens)}`);
  }
  if ((metrics.context_trimmed_count ?? 0) > 0) {
    parts.push(`裁剪 ${metrics.context_trimmed_count} 次`);
  }
  return parts.length > 0 ? parts.join(" · ") : "暂无上下文统计";
}

const fieldLabels: Record<string, string> = {
  task: "任务修订", model: "实际模型", connection_id: "模型连接",
  initial_sha256: "初态摘要", evaluator_version: "评测器版本", product_version: "产品版本",
};

export function useMergedRuns(filters: object | null, offset = 0) {
  const read = (timing: string) => filters ? url("/api/runs", {
    ...filters, timing, limit: PAGE_SIZE, offset, newest_first: true,
  }) : null;
  const started = useResource<RunPage>(read("started"));
  const notStarted = useResource<RunPage>(read("not_started"));
  const unknown = useResource<RunPage>(read("unknown"));
  const seen = new Set<string>();
  const items = [...(started.data?.items ?? []), ...(notStarted.data?.items ?? []), ...(unknown.data?.items ?? [])]
    .filter(run => {
      if (seen.has(run.run_id)) return false;
      seen.add(run.run_id);
      return true;
    });
  return {
    items,
    hasMore: Boolean(started.data?.has_more || notStarted.data?.has_more || unknown.data?.has_more),
    loading: started.loading || notStarted.loading || unknown.loading,
    error: started.error ?? notStarted.error ?? unknown.error,
    refresh: () => { started.refresh(); notStarted.refresh(); unknown.refresh(); },
  };
}

function deriveIncidents(detail: RunDetail) {
  const rows: { severity: "bad" | "warn"; title: string; detail: string; nodeId?: string }[] = [];
  for (const [index, node] of detail.milestones.entries()) {
    if (!/warn|error|fail|block|漏|拦截|拒/i.test(`${node.type} ${node.summary}`)) continue;
    rows.push({
      severity: /error|fail/i.test(node.type) ? "bad" : "warn",
      title: node.summary,
      detail: node.type,
      nodeId: `flow-${index}`,
    });
  }
  for (const check of detail.report?.checks ?? []) {
    if (check.verdict !== "fail") continue;
    rows.push({
      severity: "bad",
      title: `检查失败 · ${check.check_id}`,
      detail: check.reason || "未记录理由",
    });
  }
  return rows;
}

export function RunView({ id, issues, onLaunch, onCreateIssue, refreshLists }: {
  id: string; issues: Issue[]; onLaunch: (selection: TaskKey, baseline?: string) => void;
  onCreateIssue: (node?: string) => void; refreshLists: () => void;
}) {
  const [activeTab, setActiveTab] = useState<RunTab>("verdict");
  const [menuOpen, setMenuOpen] = useState(false);
  const [baselinePickerOpen, setBaselinePickerOpen] = useState(false);
  const [incidentsOpen, setIncidentsOpen] = useState(false);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [taskOpen, setTaskOpen] = useState(false);
  const [focusId, setFocusId] = useState<string>();
  const [artifactKey, setArtifactKey] = useState<string>("structure_text");
  const [evidenceVersion, setEvidenceVersion] = useState("");
  const [reportVersion, setReportVersion] = useState("");
  const [replyOpen, setReplyOpen] = useState(false);
  const [expandedChecks, setExpandedChecks] = useState<Record<string, boolean>>({});
  const [action, setAction] = useState<{ busy?: boolean; message?: string; error?: string }>({});
  const [drafts, setDrafts] = useState<Record<string, Partial<ReviewInput>>>({});
  const [reviewGeneration, setReviewGeneration] = useState(0);
  const pending = useRef(false);
  const menuRef = useRef<HTMLDivElement>(null);

  const latest = useResource<RunDetail>(runUrl(id), { keepDataOnError: true });
  const historical = useResource<RunDetail>(reportVersion ? url(runUrl(id), { report_version: reportVersion }) : null);
  const detail = latest.data;
  const reportDetail = reportVersion ? historical.data : detail;
  const task = useResource<TaskDetail>(detail?.run.task ? taskUrl(detail.run.task) : null);
  const reportEvidence = reportDetail?.evidence_version;
  const evidence = useResource<EvidencePayload>(
    detail && (!reportVersion || reportEvidence) ? url(runUrl(id, "/evidence"), { version: reportEvidence }) : null,
    { refreshKey: `${reportDetail?.evidence_sha256}:${reviewGeneration}` },
  );
  const urlBaseline = useMemo(() => new URLSearchParams(window.location.search).get("baseline_id") ?? undefined, []);
  const [chosenBaseline, setChosenBaseline] = useState<string | undefined>(urlBaseline);
  const baselineId = chosenBaseline !== undefined ? chosenBaseline : (detail?.baseline_id ?? detail?.run.baseline_id ?? "");
  const peers = useMergedRuns(detail?.run.task ?? null);
  const comparison = useResource<Comparison>(baselineId && baselineId !== id ? url(runUrl(id, "/compare"), { baseline_id: baselineId }) : null);
  const running = detail?.run.execution_status === "running";
  const refresh = latest.refresh;
  const failures = latest.failures ?? 0;
  const stream = useRunStream(id, running, () => {
    refresh();
    refreshLists();
  });
  const [cancelling, setCancelling] = useState(false);
  const [nowTick, setNowTick] = useState(() => Date.now());
  const liveBaseRef = useRef<{ elapsedMs: number; at: number } | null>(null);
  const autoSwitchedForRun = useRef("");
  const activeLive = stream.live ?? detail?.live ?? null;

  useEffect(() => {
    if (running && autoSwitchedForRun.current !== id) {
      autoSwitchedForRun.current = id;
      setActiveTab("execution");
    }
  }, [id, running]);

  useEffect(() => {
    if (activeLive?.elapsed_ms != null) {
      liveBaseRef.current = { elapsedMs: activeLive.elapsed_ms, at: Date.now() };
    }
  }, [activeLive?.elapsed_ms, activeLive?.last_seq]);

  useEffect(() => {
    if (!running) {
      liveBaseRef.current = null;
      return;
    }
    const timer = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) setMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (!running || stream.status === "open") return;
    const timer = window.setTimeout(refresh, Math.min(900 * 2 ** failures, 15000));
    return () => window.clearTimeout(timer);
  }, [running, stream.status, detail, failures, refresh]);

  const [wasRunning, setWasRunning] = useState(false);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning && detail) {
      setWasRunning(false);
      refreshLists();
    }
  }, [running, wasRunning, detail, refreshLists]);

  useEffect(() => {
    if (activeTab !== "execution" || !focusId) return;
    const timer = window.setTimeout(() => {
      document.getElementById(focusId)?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 50);
    return () => window.clearTimeout(timer);
  }, [activeTab, focusId]);

  const artifactTabs = useMemo(() => {
    const data = evidence.data;
    if (!data) return [];
    const list: { key: string; label: string; content: string }[] = [];
    const hasStructure = data.structure_text != null;
    if (hasStructure) {
      list.push({ key: "structure_text", label: "STRUCTURE.md", content: String(data.structure_text) });
    }
    if (data.workspace_texts && typeof data.workspace_texts === "object") {
      for (const [path, text] of Object.entries(data.workspace_texts)) {
        if (typeof text !== "string") continue;
        if (path === "STRUCTURE.md" && hasStructure) continue;
        list.push({ key: `ws:${path}`, label: path, content: text });
      }
    }
    if (data.prose_text != null) {
      list.push({ key: "prose_text", label: "正文", content: String(data.prose_text) });
    }
    return list;
  }, [evidence.data]);

  async function cancelRun() {
    if (cancelling || !detail || !running) return;
    setCancelling(true);
    setAction({ busy: true });
    try {
      await post<{ run_id: string; cancel_requested: boolean }>(runUrl(id, "/cancel"), {});
      setAction({ message: "已发送中止请求，正在停止本轮运行…" });
    } catch (reason) {
      setAction({ error: reason instanceof Error ? reason.message : String(reason) });
    } finally {
      setCancelling(false);
    }
  }

  async function updateRun(operation: "review" | "regrade", body: object) {
    if (pending.current || !detail) return;
    pending.current = true;
    setAction({ busy: true });
    let posted = false;
    try {
      await post<RunDetail>(runUrl(id, `/${operation}`), body);
      posted = true;
      const verified = await request<RunDetail>(runUrl(id));
      if (verified.run.run_id !== id) throw new Error("读回的运行 ID 不匹配。");
      latest.accept(verified);
      refreshLists();
      if (operation === "review") {
        setReviewGeneration(n => n + 1);
        setReportVersion("");
        setDrafts({});
        setAction({ message: "已读取提交后的报告与复核状态。" });
      } else {
        const added = verified.report_versions.filter(version => !detail.report_versions.includes(version)).at(-1);
        setReportVersion(added && added !== verified.report_version ? added : "");
        setAction({ message: "已读取重判后的运行；没有启动新运行。" });
      }
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason);
      setAction({ error: posted ? `写入已返回，但无法读回核对：${message}` : message });
      if (!posted && operation === "review") refresh();
    } finally { pending.current = false; }
  }

  if (!detail) return <Card title="运行详情"><Notice {...latest} />{latest.error && <button type="button" onClick={refresh}>重试读取运行</button>}</Card>;

  const report = reportDetail?.report;
  const taskObject = task.data?.task;
  const checks = report?.checks ?? [];
  const semanticChecks = checks.filter(check =>
    (taskObject && Object.prototype.hasOwnProperty.call(taskObject.llm_graders, check.check_id))
    || Object.prototype.hasOwnProperty.call(reportDetail?.review_inputs ?? {}, check.check_id));
  const dimensions = task.data?.evaluation_dimensions;
  const bindings = dimensions?.check_dimensions ?? {};
  const mapped = new Set(dimensions?.dimensions.map(dimension => dimension.id));
  const checkGroups = Object.keys(bindings).length && dimensions ? [
    ...dimensions.dimensions.map(({ id: dimension, label }) => ({ label, checks: checks.filter(check => bindings[check.check_id] === dimension) })),
    { label: "未归类检查", checks: checks.filter(check => !mapped.has(bindings[check.check_id])) },
  ] : [
    { label: "确定性检查", checks: checks.filter(check => taskObject && Object.prototype.hasOwnProperty.call(taskObject.code_graders, check.check_id)) },
    { label: "语义检查", checks: semanticChecks },
    { label: "其他检查", checks: checks.filter(check => !semanticChecks.includes(check) && !(taskObject && Object.prototype.hasOwnProperty.call(taskObject.code_graders, check.check_id))) },
  ];

  const rawMetrics = running ? (stream.metrics ?? detail.metrics ?? detail.run.metrics) : (detail.metrics ?? detail.run.metrics);
  const liveElapsedMs = running && liveBaseRef.current
    ? liveBaseRef.current.elapsedMs + Math.max(0, nowTick - liveBaseRef.current.at)
    : activeLive?.elapsed_ms ?? rawMetrics?.duration_ms ?? null;
  const metrics = rawMetrics
    ? (running && liveElapsedMs != null ? { ...rawMetrics, duration_ms: liveElapsedMs } : rawMetrics)
    : null;
  const effectiveMilestones = running && stream.milestones?.length ? stream.milestones : detail.milestones;
  const effectiveDetail = effectiveMilestones === detail.milestones && metrics === detail.metrics
    ? detail
    : { ...detail, milestones: effectiveMilestones, metrics };
  const productVersion = detail.product_version ?? detail.run.product_version;
  const incidents = deriveIncidents(effectiveDetail);
  const linkedIssues = issues.filter(issue => issue.found_run_id === id);
  const pendingReview = !reportVersion && Boolean(detail.evidence_sha256) && Object.keys(detail.review_inputs).length > 0
    && detail.run.execution_status !== "running" && report?.verdict !== "invalid"
    && Object.keys(detail.review_inputs).some(checkId => {
      const current = report?.checks.find(check => check.check_id === checkId);
      return !current || current.verdict === "unknown";
    });
  const activeArtifact = artifactTabs.find(item => item.key === artifactKey) ?? artifactTabs[0];
  const reply = evidence.data?.assistant_reply;
  const hasReply = typeof reply === "string" || reportDetail?.available_evidence.includes("assistant_reply");

  async function submitReview() {
    const current = latest.data;
    const digest = current?.evidence_sha256;
    if (!current || !digest || !pendingReview || action.busy) return;
    const reviewChecks = Object.fromEntries(Object.entries(current.review_inputs)
      .map(([checkId, input]) => {
        const draft = drafts[checkId];
        if (!draft?.verdict) return null;
        return [checkId, { verdict: draft.verdict, reason: (draft.reason ?? "").trim(), evidence_refs: input.evidence_refs }] as const;
      }).filter((row): row is readonly [string, ReviewInput] => Boolean(row)));
    if (!Object.keys(reviewChecks).length) return;
    await updateRun("review", { evidence_sha256: digest, checks: reviewChecks });
  }

  const verdictTabContent = (
    <div className="wb-stack">
      <Notice {...historical} />
      {reportVersion && (
        <div className="wb-callout warn wb-run-line">
          <span>正在查看历史报告版本 <code>{reportVersion}</code></span>
          <button type="button" className="wb-small" onClick={() => setReportVersion("")}>切回当前报告</button>
        </div>
      )}

      {(artifactTabs.length > 0 || hasReply) && (
        <Card title="产物与回复预览">
          {artifactTabs.length > 0 && (
            <div className="wb-artifact">
              <div className="wb-artifact-tabs">
                <div className="wb-actions">
                  {artifactTabs.map(tab => (
                    <button
                      key={tab.key}
                      type="button"
                      className={`wb-small ${activeArtifact?.key === tab.key ? "wb-active" : ""}`}
                      onClick={() => setArtifactKey(tab.key)}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
              </div>
              <pre className="wb-artifact-body">{activeArtifact?.content ?? "正在读取…"}</pre>
            </div>
          )}
          {hasReply && (
            <details className="wb-run-details" onToggle={event => setReplyOpen(event.currentTarget.open)}>
              <summary>公开回复</summary>
              {replyOpen && (typeof reply === "string" ? <ReplyPreview text={reply} /> : <>
                <Notice {...evidence} />
                {evidence.error && <button type="button" onClick={evidence.refresh}>重新读取回复</button>}
                {!evidence.error && !evidence.loading && <p className="muted">未读取到公开回复。</p>}
              </>)}
            </details>
          )}
        </Card>
      )}

      <Card
        title="检查判定"
        hint="已通过项默认折叠为单行；失败、未知或待人工复核项默认展开"
        actions={semanticChecks.length > 0 ? <span className="badge">{stateLabel(reportDetail?.review_status)}</span> : undefined}
      >
        {checkGroups.filter(group => group.checks.length > 0).map(group => (
          <section key={group.label} className="wb-stack" aria-label={group.label}>
            <h3 className="wb-group-label">{group.label}</h3>
            {group.checks.map(check => {
              const checkKey = `${check.case_id ?? ""}/${check.step_id ?? ""}/${check.check_id}`;
              const semantic = semanticChecks.includes(check);
              const graders = semantic ? taskObject?.llm_graders : taskObject?.code_graders;
              const grader = graders && Object.prototype.hasOwnProperty.call(graders, check.check_id) ? graders[check.check_id] : undefined;
              const inputs = reportDetail?.review_inputs;
              const input = inputs && Object.prototype.hasOwnProperty.call(inputs, check.check_id) ? inputs[check.check_id] : undefined;
              const rule = semantic ? input?.rule ?? grader?.rule : undefined;
              const reviewMissing = semantic && check.verdict === "unknown" && check.reason === "Missing human verdict.";
              const evidenceMissing = check.verdict === "unknown" && !input && Boolean(grader) && !reviewMissing;
              const role = check.role ?? grader?.role;
              const roleText = role === "required" ? "必过" : role === "diagnostic" ? "诊断" : null;
              const needsReviewForm = Boolean(pendingReview && input);
              const collapsiblePass = check.verdict === "pass" && !needsReviewForm;
              const isExpanded = !collapsiblePass || Boolean(expandedChecks[checkKey]);

              if (collapsiblePass && !isExpanded) {
                return (
                  <article key={checkKey} className="wb-check-item wb-check-collapsed">
                    <button
                      type="button"
                      className="wb-check-toggle"
                      aria-expanded={false}
                      onClick={() => setExpandedChecks(prev => ({ ...prev, [checkKey]: true }))}
                    >
                      <span className="wb-check-toggle-main">
                        <Verdict value="pass" />
                        <strong className="mono">{check.check_id}</strong>
                        {roleText && <span className="badge">{roleText}</span>}
                        <span className="wb-check-summary-reason muted">{check.reason || "通过"}</span>
                      </span>
                      <span className="muted wb-check-caret">展开 ▾</span>
                    </button>
                  </article>
                );
              }

              return (
                <article key={checkKey} className="wb-check-item">
                  <div className="wb-run-line">
                    <div className="wb-actions">
                      <h3>{check.check_id}</h3>
                      {roleText && <span className="badge">{roleText}</span>}
                    </div>
                    <div className="wb-actions">
                      <Verdict value={reviewMissing ? "pending" : evidenceMissing ? "blocked" : check.verdict} />
                      {collapsiblePass && (
                        <button
                          type="button"
                          className="wb-small wb-ghost"
                          aria-expanded={true}
                          onClick={() => setExpandedChecks(prev => ({ ...prev, [checkKey]: false }))}
                        >
                          收起 ▲
                        </button>
                      )}
                    </div>
                  </div>
                  {rule && <GraderRule rule={rule} />}
                  <div className="wb-check-reason">{reviewMissing ? "尚未提交该项人工结论。" : check.reason || (semantic ? "未填写理由" : "理由未记录")}</div>
                  {(check.evidence_refs.length > 0 || Boolean(check.trace_refs?.length)) && (
                    <CheckEvidence check={check} evidence={evidence} unbound={Boolean(reportVersion && !reportEvidence)} />
                  )}
                  {check.judge && <details><summary>Judge 对照（不作裁决）</summary><Data value={check.judge} /></details>}
                  {(check.case_id || check.step_id) && (
                    <details className="wb-check-meta-toggle">
                      <summary>检查点与定位标识</summary>
                      <p className="muted mono">{[check.case_id, check.step_id].filter(Boolean).join(" / ")}</p>
                    </details>
                  )}
                  {needsReviewForm && (
                    <div className="wb-review-inline">
                      <label>结论 · {check.check_id}<select value={drafts[check.check_id]?.verdict ?? ""} onChange={e => setDrafts(prev => ({ ...prev, [check.check_id]: { ...prev[check.check_id], verdict: e.target.value } }))}>
                        <option value="">不修改此项</option><option value="pass">通过</option><option value="fail">不通过</option><option value="unknown">无法判断</option>
                      </select></label>
                      <label>理由 · {check.check_id}（可选）<textarea rows={2} placeholder="选填，可留空直接提交" value={drafts[check.check_id]?.reason ?? ""} onChange={e => setDrafts(prev => ({ ...prev, [check.check_id]: { ...prev[check.check_id], reason: e.target.value } }))} /></label>
                    </div>
                  )}
                </article>
              );
            })}
          </section>
        ))}
        {pendingReview && semanticChecks.length > 0 && (
          <div className="wb-actions" style={{ justifyContent: "flex-end" }}>
            <button
              type="button"
              className="wb-primary"
              disabled={action.busy || !Object.values(drafts).some(draft => Boolean(draft.verdict))}
              onClick={() => void submitReview()}
            >
              提交本轮人工复核
            </button>
          </div>
        )}
        {!report?.checks.length && <p className="muted">此版本没有逐项报告。</p>}
      </Card>
    </div>
  );

  const executionTabContent = (
    <div className="wb-stack">
      {(running || stream.logs.length > 0) && (
        <LiveLogPanel logs={stream.logs} running={running} />
      )}
      <Card title="工具调用统计" hint="按工具汇总调用次数、成功/失败、重试与错误码">
        {metrics?.by_tool?.length ? (
          <div className="wb-table">
            <table>
              <thead>
                <tr>
                  <th>工具</th>
                  <th>调用</th>
                  <th>成功</th>
                  <th>失败</th>
                  <th>重试</th>
                  <th>错误码</th>
                </tr>
              </thead>
              <tbody>
                {metrics.by_tool.map(row => (
                  <tr key={row.name}>
                    <td><code>{row.name}</code></td>
                    <td className="mono">{row.total}</td>
                    <td className="mono">{row.succeeded}</td>
                    <td className={row.failed > 0 ? "mono wb-error" : "mono"}>{row.failed}</td>
                    <td className={row.retries > 0 ? "mono wb-warn-text" : "mono"}>{row.retries}</td>
                    <td>
                      {row.error_codes.length ? (
                        <div className="wb-actions">
                          {row.error_codes.map(code => <code key={code}>{code}</code>)}
                        </div>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">暂无工具调用统计。</p>
        )}
      </Card>

      <Card
        title="统一执行时间线"
        actions={
          <div className="wb-actions">
            <button type="button" className={`wb-small ${onlyIssues ? "wb-active" : ""}`} onClick={() => setOnlyIssues(value => !value)}>
              仅看问题
            </button>
          </div>
        }
      >
        <UnifiedTimeline detail={effectiveDetail} onlyIssues={onlyIssues} focusId={focusId} />
      </Card>
    </div>
  );

  const evidenceTabContent = (
    <div className="wb-stack">
      <Card title="版本与重判">
        <dl className="wb-meta">
          <dt>完整证据摘要</dt>
          <dd className="mono">{reportDetail?.evidence_sha256 ?? detail.evidence_sha256 ?? "未记录"}</dd>
          <dt>代码版本</dt>
          <dd className="mono">{productVersion ?? "未记录"}</dd>
        </dl>
        {detail.report_versions.length > 0 && (
          <label>
            报告版本
            <select value={reportVersion} onChange={e => setReportVersion(e.target.value)}>
              <option value="">当前报告</option>
              {detail.report_versions.map(version => <option key={version} value={version}>{version}</option>)}
            </select>
          </label>
        )}
        {detail.run.task && detail.evidence_versions.length > 0 && detail.run.execution_status !== "running" && !reportVersion && (
          <div className="wb-regrade-box">
            <label htmlFor="wb-regrade-version">重判证据版本</label>
            <div className="wb-actions">
              <select
                id="wb-regrade-version"
                value={evidenceVersion || detail.evidence_version || detail.evidence_versions.at(-1) || ""}
                onChange={e => setEvidenceVersion(e.target.value)}
              >
                {detail.evidence_versions.map(version => <option key={version} value={version}>{version}</option>)}
              </select>
              <button
                type="button"
                disabled={action.busy}
                onClick={() => void updateRun("regrade", { evidence_version: evidenceVersion || detail.evidence_version || detail.evidence_versions.at(-1) })}
              >
                用所选证据重判本轮（不重跑模型）
              </button>
            </div>
          </div>
        )}
      </Card>

      <Card title="证据浏览">
        <Evidence
          detail={detail}
          version={evidenceVersion}
          change={setEvidenceVersion}
          reference=""
          unbound={Boolean(reportVersion && !reportEvidence)}
        />
      </Card>
    </div>
  );

  return <>
    <section className="wb-topbar" aria-label={detail.run.title ?? detail.run.run_id}>
      <div className="wb-topbar-head">
        <div>
          <h1>{detail.run.title ?? detail.run.run_id}</h1>
          <div className="wb-topbar-meta">
            <span>{detail.run.task ? `${detail.run.task.library_id} / ${detail.run.task.task_id} · r${detail.run.task.revision}` : "独立回归"}</span>
            <span>模型：{detail.run.model ?? "未记录"}</span>
            <span title={productVersion ?? undefined}>版本：{productVersion ? formatShortVersion(productVersion) : "未记录"}</span>
            <span>{detail.run.started_at ? displayDate(detail.run.started_at) : stateLabel(detail.run.execution_status)}</span>
            <span className="mono">{detail.run.run_id}</span>
          </div>
        </div>
        <div className="wb-actions">
          <button type="button" onClick={() => onCreateIssue()}>+ 记一个问题</button>
          {detail.run.task && (
            <button type="button" className="wb-primary" onClick={() => { if (detail.run.task) onLaunch(detail.run.task, detail.run.run_id); }}>
              再次执行
            </button>
          )}
          <div className="wb-more-menu" ref={menuRef}>
            <button
              type="button"
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen(open => !open)}
            >
              更多操作 ▾
            </button>
            {menuOpen && (
              <div className="wb-menu-popover" role="menu" aria-label="更多操作">
                {detail.run.task && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => { setMenuOpen(false); setTaskOpen(true); }}
                  >
                    查看任务定义
                  </button>
                )}
                {detail.run.task && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => { setMenuOpen(false); setBaselinePickerOpen(open => !open); }}
                  >
                    对照基线运行
                  </button>
                )}
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => { setMenuOpen(false); setActiveTab("evidence"); }}
                >
                  证据摘要
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="wb-status-strip">
        <span>执行状态 <span className="badge">{stateLabel(detail.run.execution_status)}</span></span>
        <span>业务判定 <Verdict value={detail.run.verdict ?? detail.report?.verdict} /></span>
        <span>人工复核 <span className="badge">{stateLabel(detail.review_status)}</span></span>
      </div>

      {running && (
        <div className="wb-live-banner" role="region" aria-label="实时执行进度">
          <div className="wb-live-head">
            <div className="wb-live-status">
              <span className={`wb-pulse ${activeLive?.cancel_requested ? "warn" : ""}`} aria-hidden="true" />
              <strong>{activeLive?.current_activity ?? "正在执行评测任务…"}</strong>
              {liveElapsedMs != null && <span className="muted mono">已耗时 {formatDuration(liveElapsedMs)}</span>}
              <span className="wb-live-mode muted">
                {stream.status === "open" ? "实时流" : stream.status === "fallback" ? "轮询同步" : "连接中"}
              </span>
            </div>
            <button
              type="button"
              className="wb-danger-btn"
              disabled={cancelling || Boolean(activeLive?.cancel_requested)}
              onClick={() => void cancelRun()}
            >
              {activeLive?.cancel_requested || cancelling ? "中止中…" : "中止运行"}
            </button>
          </div>
          <ol className="wb-stepper" aria-label="执行阶段">
            {LIVE_STEPS.map((step, index) => {
              const activeIndex = Math.max(0, LIVE_STEPS.findIndex(item => item.id === (activeLive?.phase ?? "preflight")));
              const state = index < activeIndex ? "done" : index === activeIndex ? "active" : "pending";
              return (
                <li key={step.id} className={`wb-step wb-step-${state}`} aria-current={state === "active" ? "step" : undefined}>
                  {step.label}
                </li>
              );
            })}
          </ol>
        </div>
      )}

      <div className="wb-kpi-grid wb-kpi-compact" role="region" aria-label="运行关键指标">
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">总耗时</span>
          <strong className="wb-kpi-value">{metrics?.duration_ms != null ? formatDuration(metrics.duration_ms) : "未记录"}</strong>
          <span className="wb-kpi-hint muted">
            {metrics ? `模型 ${formatDuration(metrics.model_duration_ms)} · 工具 ${formatDuration(metrics.tool_duration_ms)}` : "暂无耗时分项"}
          </span>
        </div>
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">Token 消耗</span>
          <strong className="wb-kpi-value">{metrics?.total_tokens != null ? formatTokens(metrics.total_tokens, metrics.usage_partial) : "未记录"}</strong>
          <span className="wb-kpi-hint muted">
            {metrics ? `入 ${formatTokens(metrics.input_tokens)} / 出 ${formatTokens(metrics.output_tokens)}${metrics.usage_partial ? " · 部分" : ""}` : "暂无用量记录"}
          </span>
        </div>
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">回合与重试</span>
          <strong className="wb-kpi-value">{metrics ? `${metrics.turns} 回合` : "未记录"}</strong>
          <span className="wb-kpi-hint muted">
            {metrics ? `模型重试 ${metrics.model_retries} · 工具重试 ${metrics.tool_retries}` : "暂无回合统计"}
          </span>
        </div>
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">工具成功率</span>
          <strong className="wb-kpi-value">{metrics?.tool_success_rate != null ? formatPercent(metrics.tool_success_rate) : "未记录"}</strong>
          <span className="wb-kpi-hint muted">
            {metrics ? `成功 ${metrics.tool_calls_succeeded} / ${metrics.tool_calls_total}` : "暂无工具统计"}
          </span>
        </div>
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">门控拦截</span>
          <strong className="wb-kpi-value">{metrics ? `${metrics.gate_blocked_count} 次` : "未记录"}</strong>
          <span className="wb-kpi-hint muted">
            {metrics ? `模型请求 ${metrics.model_requests} 次` : "暂无拦截统计"}
          </span>
        </div>
        <div className="wb-kpi-card">
          <span className="wb-kpi-label">上下文占用</span>
          <strong className="wb-kpi-value">
            {metrics?.peak_context_tokens != null
              ? metrics.peak_context_ratio != null
                ? `${formatTokens(metrics.peak_context_tokens)} (${formatPercent(metrics.peak_context_ratio)})`
                : formatTokens(metrics.peak_context_tokens)
              : "未记录"}
          </strong>
          <span className="wb-kpi-hint muted">{formatContextHint(metrics)}</span>
        </div>
      </div>

      {incidents.length > 0 && (
        <div className="wb-incident-wrap">
          <button
            type="button"
            className={`wb-incident-bar ${incidents.some(item => item.severity === "bad") ? "bad" : "warn"}`}
            aria-expanded={incidentsOpen}
            onClick={() => setIncidentsOpen(open => !open)}
          >
            <span>本轮异常（{incidents.length}）· {incidents[0].title}{incidents.length > 1 ? ` 等 ${incidents.length} 项` : ""}</span>
            <span className="muted">{incidentsOpen ? "收起 ▲" : "展开处理 ▼"}</span>
          </button>
          {incidentsOpen && (
            <section className={`wb-callout ${incidents.some(item => item.severity === "bad") ? "bad" : "warn"}`}>
              <ul className="wb-incident-list">
                {incidents.map((item, index) => {
                  const linked = linkedIssues[index] ?? linkedIssues.find(issue => item.title.includes(issue.title) || issue.found_node?.includes(item.title));
                  return (
                    <li key={`${item.title}:${index}`} className="wb-incident">
                      <div>
                        <strong>{item.title}</strong>
                        <p className="muted">{item.detail}</p>
                      </div>
                      <div className="wb-actions">
                        {item.nodeId && (
                          <button
                            type="button"
                            className="wb-small"
                            onClick={() => {
                              setOnlyIssues(false);
                              setFocusId(item.nodeId);
                              setActiveTab("execution");
                            }}
                          >
                            定位过程
                          </button>
                        )}
                        {linked
                          ? <button type="button" className="wb-small" onClick={() => navigate({ view: "issues" })}>已记入 {linked.id}</button>
                          : <button type="button" className="wb-small" onClick={() => onCreateIssue(item.title)}>+ 记入问题单</button>}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
        </div>
      )}

      {(latest.error || action.error) && <Notice error={latest.error ?? action.error} />}
      {action.message && <p role="status">{action.message}</p>}
    </section>

    {(baselinePickerOpen || (detail.run.task && baselineId)) && (
      <section className="wb-stack">
        {baselinePickerOpen && detail.run.task && (
          <div className="wb-baseline-picker">
            <label>
              对照基线运行
              <select value={baselineId} onChange={event => setChosenBaseline(event.target.value)}>
                <option value="">不对照基线</option>
                {baselineId && !peers.items.some(row => row.run_id === baselineId) && <option value={baselineId}>{baselineId}</option>}
                {peers.items.filter(row => row.run_id !== id && row.execution_status !== "running").map(row => (
                  <option key={row.run_id} value={row.run_id}>
                    {displayDate(row.started_at)} · {row.title ?? row.run_id} · {row.run_id.slice(0, 8)}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
        {baselineId && baselineId !== id && <Notice {...comparison} />}
        {comparison.data && (
          <section className={`wb-callout ${comparison.data.comparable ? "good" : "warn"}`} aria-label="基线对照">
            <div className="wb-callout-title">
              <h2>基线对照 · {comparison.data.baseline.title ?? baselineId}</h2>
              <div className="wb-actions">
                <span className="badge" data-verdict={comparison.data.comparable ? "pass" : "inconclusive"}>
                  {comparison.data.comparable ? "同条件产品改动回归" : "控制变量存在差异"}
                </span>
                {detail.run.task && (
                  <button type="button" className="wb-small" onClick={() => setBaselinePickerOpen(open => !open)}>
                    {baselinePickerOpen ? "收起选择" : "更换基线"}
                  </button>
                )}
              </div>
            </div>
            <div className="wb-actions">
              {!comparison.data.differences.length && <span className="badge" data-verdict="pass">✓ 控制变量一致</span>}
              {comparison.data.differences.map(row => <span key={row.field} className="badge">{fieldLabels[row.field] ?? row.field} 不一致</span>)}
              {(comparison.data.expected_changes ?? []).map(row => <span key={row.field} className="badge" data-verdict="inconclusive">Δ 预期变动 · {fieldLabels[row.field] ?? row.field}</span>)}
            </div>
            <MetricDiffPills diffs={comparison.data.metric_diffs ?? []} />
            {(comparison.data.check_diffs ?? []).length > 0 && (
              <div className="wb-table">
                <table>
                  <thead><tr><th>检查项</th><th>基线</th><th>本轮</th></tr></thead>
                  <tbody>
                    {comparison.data.check_diffs!.map(row => (
                      <tr key={row.check_id}>
                        <td className="mono"><strong>{row.check_id}</strong></td>
                        <td><Verdict value={row.baseline} /></td>
                        <td><Verdict value={row.current} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}
      </section>
    )}

    <WorkbenchTabs
      value={activeTab}
      onValueChange={value => setActiveTab(value as RunTab)}
      label="运行详情视图"
      tabs={[
        {
          id: "verdict",
          label: "判定与复核",
          badge: checks.length || undefined,
          content: verdictTabContent,
        },
        {
          id: "execution",
          label: "执行与工具",
          badge: metrics ? metrics.tool_calls_total : undefined,
          content: executionTabContent,
        },
        {
          id: "evidence",
          label: "原始证据与版本",
          badge: detail.report_versions.length > 1 ? detail.report_versions.length : undefined,
          content: evidenceTabContent,
        },
      ]}
    />

    <TaskSchemaDialog open={taskOpen} selection={detail.run.task ?? null} task={task} onClose={() => setTaskOpen(false)} />
  </>;
}

function CheckEvidence({ check, evidence, unbound }: {
  check: Check; evidence: { data?: Rule; loading?: boolean; error?: string }; unbound: boolean;
}) {
  const [open, setOpen] = useState(false);
  const snapshotRefs = check.evidence_refs.filter(ref => !ref.startsWith("trace/"));
  const traceRefs = [...new Set([
    ...(check.trace_refs ?? []),
    ...check.evidence_refs.filter(ref => ref.startsWith("trace/")).map(ref => ref.slice("trace/".length)),
  ])];
  return <details className="wb-check-evidence" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>查看判定证据</summary>
    {open && <div className="wb-stack">
      {snapshotRefs.length > 0 && (unbound ? <p className="muted">此历史报告没有绑定可读取的证据版本。</p> : <>
        <Notice {...evidence} />
        {!evidence.loading && !evidence.error && snapshotRefs.map(ref => <div key={ref}>
          <code>{ref}</code><Data value={evidence.data ? evidenceValue(evidence.data, ref) : undefined} />
        </div>)}
      </>)}
      {traceRefs.length > 0 && <p className="muted">运行级 Trace 引用 · {traceRefs.join("、")}（见「执行与工具」）</p>}
    </div>}
  </details>;
}
