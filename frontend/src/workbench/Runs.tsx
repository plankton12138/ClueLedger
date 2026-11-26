import { useEffect, useRef, useState } from "react";
import { Evidence, evidenceValue, ReplyPreview, UnifiedTimeline } from "./Artifacts";
import { PAGE_SIZE, post, request, type Check, type Comparison, type Issue, type Rule, type RunDetail, type RunPage, type TaskDetail, type TaskKey, runUrl, taskUrl, url, useResource } from "./api";
import { GraderRule, TaskSchemaDialog } from "./Tasks";
import { Card, Data, Notice, Verdict, displayDate, navigate, stateLabel } from "./ui";

type ReviewInput = { verdict: string; reason: string; evidence_refs: string[] };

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
  const timeline = useRef<HTMLDetailsElement>(null);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [taskOpen, setTaskOpen] = useState(false);
  const [focusId, setFocusId] = useState<string>();
  const [artifact, setArtifact] = useState<"structure_text" | "prose_text">("structure_text");
  const [evidenceVersion, setEvidenceVersion] = useState("");
  const [reportVersion, setReportVersion] = useState("");
  const [showEvidence, setShowEvidence] = useState(false);
  const [replyOpen, setReplyOpen] = useState(false);
  const [action, setAction] = useState<{ busy?: boolean; message?: string; error?: string }>({});
  const [drafts, setDrafts] = useState<Record<string, Partial<ReviewInput>>>({});
  const [reviewGeneration, setReviewGeneration] = useState(0);
  const pending = useRef(false);
  const latest = useResource<RunDetail>(runUrl(id), { keepDataOnError: true });
  const historical = useResource<RunDetail>(reportVersion ? url(runUrl(id), { report_version: reportVersion }) : null);
  const detail = latest.data;
  const reportDetail = reportVersion ? historical.data : detail;
  const task = useResource<TaskDetail>(detail?.run.task ? taskUrl(detail.run.task) : null);
  const reportEvidence = reportDetail?.evidence_version;
  const evidence = useResource<Record<string, unknown>>(
    detail && (!reportVersion || reportEvidence) ? url(runUrl(id, "/evidence"), { version: reportEvidence }) : null,
    { refreshKey: `${reportDetail?.evidence_sha256}:${reviewGeneration}` },
  );
  const [chosenBaseline, setChosenBaseline] = useState<string>();
  const baselineId = chosenBaseline ?? detail?.baseline_id ?? detail?.run.baseline_id ?? "";
  const peers = useMergedRuns(detail?.run.task ?? null);
  const comparison = useResource<Comparison>(baselineId && baselineId !== id ? url(runUrl(id, "/compare"), { baseline_id: baselineId }) : null);
  const running = detail?.run.execution_status === "running";
  const refresh = latest.refresh;
  const failures = latest.failures ?? 0;

  useEffect(() => {
    if (!running) return;
    const timer = window.setTimeout(refresh, Math.min(900 * 2 ** failures, 15000));
    return () => window.clearTimeout(timer);
  }, [running, detail, failures, refresh]);

  const [wasRunning, setWasRunning] = useState(false);
  useEffect(() => {
    if (running) setWasRunning(true);
    else if (wasRunning && detail) {
      setWasRunning(false);
      refreshLists();
    }
  }, [running, wasRunning, detail, refreshLists]);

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
  const incidents = deriveIncidents(detail);
  const linkedIssues = issues.filter(issue => issue.found_run_id === id);
  const pendingReview = !reportVersion && Boolean(detail.evidence_sha256) && Object.keys(detail.review_inputs).length > 0
    && detail.run.execution_status !== "running" && report?.verdict !== "invalid"
    && Object.keys(detail.review_inputs).some(checkId => {
      const current = report?.checks.find(check => check.check_id === checkId);
      return !current || current.verdict === "unknown";
    });
  const readableKeys = (["structure_text", "prose_text"] as const).filter(key => evidence.data?.[key] != null);
  const activeArtifact = readableKeys.includes(artifact) ? artifact : readableKeys[0];
  const reply = evidence.data?.assistant_reply;
  const hasReply = typeof reply === "string" || reportDetail?.available_evidence.includes("assistant_reply");

  async function submitReview() {
    const current = latest.data;
    const digest = current?.evidence_sha256;
    if (!current || !digest || !pendingReview || action.busy) return;
    const checks = Object.fromEntries(Object.entries(current.review_inputs)
      .map(([checkId, input]) => {
        const draft = drafts[checkId];
        if (!draft?.verdict || !draft.reason?.trim()) return null;
        return [checkId, { verdict: draft.verdict, reason: draft.reason.trim(), evidence_refs: input.evidence_refs }] as const;
      }).filter((row): row is readonly [string, ReviewInput] => Boolean(row)));
    if (!Object.keys(checks).length) return;
    await updateRun("review", { evidence_sha256: digest, checks });
  }

  return <>
    <section className="wb-topbar" aria-label={detail.run.title ?? detail.run.run_id}>
      <div className="wb-topbar-head">
        <div>
          <h1>{detail.run.title ?? detail.run.run_id}</h1>
          <div className="wb-topbar-meta">
            <span className="mono">{detail.run.run_id}</span>
            <span>{detail.run.task ? `${detail.run.task.library_id} / ${detail.run.task.task_id} · r${detail.run.task.revision}` : "独立回归"}</span>
            <span>模型：{detail.run.model ?? "未记录"}</span>
            <span>{detail.run.started_at ? displayDate(detail.run.started_at) : stateLabel(detail.run.execution_status)}</span>
          </div>
        </div>
        <div className="wb-actions">
          <button type="button" onClick={() => onCreateIssue()}>+ 记一个问题</button>
          {detail.run.task && <button type="button" className="wb-primary" onClick={() => { if (detail.run.task) onLaunch(detail.run.task, detail.run.run_id); }}>再次执行</button>}
        </div>
      </div>
      {detail.run.task && <section className="wb-check-reason wb-stack" aria-label="任务说明">
        <div className="wb-run-line">
          <strong>任务说明</strong>
          {taskObject && <button type="button" className="wb-small wb-ghost" aria-haspopup="dialog" onClick={() => setTaskOpen(true)}>查看任务定义</button>}
        </div>
        <p>{taskObject?.scenario.description ?? (task.loading ? "正在读取任务说明…" : "暂时无法读取该修订的任务说明。")}</p>
      </section>}
      <div className="wb-status-strip">
        <span>执行状态 <span className="badge">{stateLabel(detail.run.execution_status)}</span></span>
        <span>业务判定 <Verdict value={detail.run.verdict ?? detail.report?.verdict} /></span>
        <span>人工复核 <span className="badge">{stateLabel(detail.review_status)}</span></span>
      </div>
      {detail.evidence_sha256 && <p className="muted mono">当前证据摘要 · {detail.evidence_sha256}</p>}
      {(latest.error || action.error) && <Notice error={latest.error ?? action.error} />}
      {action.message && <p role="status">{action.message}</p>}
    </section>

    {detail.run.task && <label>对照运行<select value={baselineId} onChange={event => setChosenBaseline(event.target.value)}>
      <option value="">选择同一任务修订的记录</option>
      {baselineId && !peers.items.some(row => row.run_id === baselineId) && <option value={baselineId}>{baselineId}</option>}
      {peers.items.filter(row => row.run_id !== id && row.execution_status !== "running").map(row =>
        <option key={row.run_id} value={row.run_id}>{displayDate(row.started_at)} · {row.title ?? row.run_id} · {row.run_id.slice(0, 8)}</option>
      )}
    </select></label>}
    {baselineId && <Notice {...comparison} />}
    {comparison.data && <section className={`wb-callout ${comparison.data.comparable ? "good" : "warn"}`}>
      <div className="wb-callout-title">
        <h2>修复验证对照 · 对比 {comparison.data.baseline.title ?? baselineId}</h2>
        <span className="badge" data-verdict={comparison.data.comparable ? "pass" : "inconclusive"}>
          {comparison.data.comparable ? "同条件产品改动回归" : "控制变量存在差异"}
        </span>
      </div>
      <div className="wb-actions">
        {!comparison.data.differences.length && <span className="badge" data-verdict="pass">✓ 控制变量一致</span>}
        {comparison.data.differences.map(row => <span key={row.field} className="badge">{fieldLabels[row.field] ?? row.field} 不一致</span>)}
        {(comparison.data.expected_changes ?? []).map(row => <span key={row.field} className="badge" data-verdict="inconclusive">Δ 预期变动 · {fieldLabels[row.field] ?? row.field}</span>)}
      </div>
      {(comparison.data.check_diffs ?? []).length > 0 && <div className="wb-table"><table>
        <thead><tr><th>检查项</th><th>基线</th><th>本轮</th></tr></thead>
        <tbody>{comparison.data.check_diffs!.map(row => <tr key={row.check_id}>
          <td><strong>{row.check_id}</strong></td>
          <td><Verdict value={row.baseline} /></td>
          <td><Verdict value={row.current} /></td>
        </tr>)}</tbody>
      </table></div>}
    </section>}

    {incidents.length > 0 && <details className="wb-run-details"><summary>本轮异常（{incidents.length}）</summary><section className={`wb-callout ${incidents.some(item => item.severity === "bad") ? "bad" : "warn"}`}>
      <div className="wb-callout-title">
        <h2>本轮发现的异常（{incidents.length} 处）</h2>
        <span className="muted">可定位到过程节点，或记入问题单</span>
      </div>
      <ul className="wb-incident-list">
        {incidents.map((item, index) => {
          const linked = linkedIssues[index] ?? linkedIssues.find(issue => item.title.includes(issue.title) || issue.found_node?.includes(item.title));
          return <li key={`${item.title}:${index}`} className="wb-incident">
            <div>
              <strong>{item.title}</strong>
              <p className="muted">{item.detail}</p>
            </div>
            <div className="wb-actions">
              {item.nodeId && <button type="button" className="wb-small" onClick={() => { setOnlyIssues(false); setFocusId(item.nodeId); if (timeline.current) timeline.current.open = true; document.getElementById(item.nodeId!)?.scrollIntoView({ behavior: "smooth", block: "center" }); }}>定位过程</button>}
              {linked
                ? <button type="button" className="wb-small" onClick={() => navigate({ view: "issues" })}>已记入 {linked.id}</button>
                : <button type="button" className="wb-small" onClick={() => onCreateIssue(item.title)}>+ 记入问题单</button>}
            </div>
          </li>;
        })}
      </ul>
    </section></details>}

    <Card title="检查判定与实际产物" hint="代码自动判定 + 语义原地复核">
      {detail.report_versions.length > 0 && <label>报告版本<select value={reportVersion} onChange={e => setReportVersion(e.target.value)}>
        <option value="">当前报告</option>{detail.report_versions.map(version => <option key={version} value={version}>{version}</option>)}
      </select></label>}
      <Notice {...historical} />
      {hasReply && <details className="wb-run-details" onToggle={event => setReplyOpen(event.currentTarget.open)}>
        <summary>公开回复</summary>
        {replyOpen && (typeof reply === "string" ? <ReplyPreview text={reply} /> : <>
          <Notice {...evidence} />
          {evidence.error && <button type="button" onClick={evidence.refresh}>重新读取回复</button>}
          {!evidence.error && !evidence.loading && <p className="muted">未读取到公开回复。</p>}
        </>)}
      </details>}
      {semanticChecks.length > 0 && <>
        <div className="wb-group-label"><span>{reportVersion ? "语义复核记录" : "语义检查 · 原地人工复核"}</span><span className="badge">{stateLabel(reportDetail?.review_status)}</span></div>
        {readableKeys.length > 0 && <div className="wb-artifact">
          <div className="wb-artifact-tabs">
            <div className="wb-actions">
              {readableKeys.map(key => <button key={key} type="button" className={`wb-small ${activeArtifact === key ? "wb-active" : ""}`} onClick={() => setArtifact(key)}>
                {{ structure_text: "STRUCTURE.md", prose_text: "正文" }[key]}
              </button>)}
            </div>
            {reportDetail?.evidence_sha256 && <span className="muted mono">{reportDetail.evidence_sha256.slice(0, 12)}…</span>}
          </div>
          <pre className="wb-artifact-body">{String(evidence.data?.[activeArtifact!] ?? "正在读取…")}</pre>
        </div>}
      </>}
      {checkGroups.filter(group => group.checks.length > 0).map(group => <section key={group.label} className="wb-stack" aria-label={group.label}>
        <h3 className="wb-group-label">{group.label}</h3>
        {group.checks.map(check => {
          const semantic = semanticChecks.includes(check);
          const graders = semantic ? taskObject?.llm_graders : taskObject?.code_graders;
          const grader = graders && Object.prototype.hasOwnProperty.call(graders, check.check_id) ? graders[check.check_id] : undefined;
          const inputs = reportDetail?.review_inputs;
          const input = inputs && Object.prototype.hasOwnProperty.call(inputs, check.check_id) ? inputs[check.check_id] : undefined;
          const rule = semantic ? input?.rule ?? grader?.rule : undefined;
          const reviewMissing = semantic && check.verdict === "unknown" && check.reason === "Missing human verdict.";
          const evidenceMissing = check.verdict === "unknown" && !input && Boolean(grader) && !reviewMissing;
          const role = check.role ?? grader?.role;
          return <article key={`${check.case_id ?? ""}/${check.step_id ?? ""}/${check.check_id}`} className="wb-check-item">
            <div className="wb-run-line"><h3>{check.check_id}</h3><Verdict value={reviewMissing ? "pending" : evidenceMissing ? "blocked" : check.verdict} /></div>
            <p className="muted">{[check.case_id, check.step_id, role === "required" ? "必过" : role === "diagnostic" ? "诊断" : null].filter(Boolean).join(" · ")}</p>
            {rule && <GraderRule rule={rule} />}
            <div className="wb-check-reason">{reviewMissing ? "尚未提交该项人工结论。" : check.reason || "理由未记录"}</div>
            {(check.evidence_refs.length > 0 || Boolean(check.trace_refs?.length)) && <CheckEvidence check={check} evidence={evidence} unbound={Boolean(reportVersion && !reportEvidence)} />}
            {check.judge && <details><summary>Judge 对照（不作裁决）</summary><Data value={check.judge} /></details>}
            {pendingReview && input && <div className="wb-review-inline">
              <label>结论 · {check.check_id}<select value={drafts[check.check_id]?.verdict ?? ""} onChange={e => setDrafts(prev => ({ ...prev, [check.check_id]: { ...prev[check.check_id], verdict: e.target.value } }))}>
                <option value="">不修改此项</option><option value="pass">通过</option><option value="fail">不通过</option><option value="unknown">无法判断</option>
              </select></label>
              <label>理由 · {check.check_id}<textarea rows={2} value={drafts[check.check_id]?.reason ?? ""} onChange={e => setDrafts(prev => ({ ...prev, [check.check_id]: { ...prev[check.check_id], reason: e.target.value } }))} /></label>
            </div>}
          </article>;
        })}
      </section>)}
      {pendingReview && semanticChecks.length > 0 && <div className="wb-actions" style={{ justifyContent: "flex-end" }}>
        <button type="button" className="wb-primary" disabled={action.busy || !Object.values(drafts).some(draft => draft.verdict && draft.reason?.trim())} onClick={() => void submitReview()}>提交本轮人工复核</button>
      </div>}
      {!report?.checks.length && <p className="muted">此版本没有逐项报告。</p>}
      <details>
        <summary>原始证据快照、历史版本与同轮重判</summary>
        <div className="wb-stack" style={{ marginTop: 8 }}>
          <button type="button" className="wb-small wb-fit" onClick={() => setShowEvidence(value => !value)}>{showEvidence ? "收起证据浏览" : "展开证据浏览"}</button>
          {showEvidence && <Evidence detail={detail} version={evidenceVersion} change={setEvidenceVersion} reference="" unbound={false} />}
          {detail.run.task && detail.evidence_versions.length > 0 && detail.run.execution_status !== "running" && !reportVersion && <>
            <label htmlFor="wb-regrade-version">重判证据版本</label>
            <select id="wb-regrade-version" value={evidenceVersion || detail.evidence_version || detail.evidence_versions.at(-1) || ""} onChange={e => setEvidenceVersion(e.target.value)}>
              {detail.evidence_versions.map(version => <option key={version} value={version}>{version}</option>)}
            </select>
            <button type="button" className="wb-fit" disabled={action.busy} onClick={() => void updateRun("regrade", { evidence_version: evidenceVersion || detail.evidence_version || detail.evidence_versions.at(-1) })}>用所选证据重判本轮（不重跑模型）</button>
          </>}
        </div>
      </details>
    </Card>

    <details ref={timeline} className="wb-run-details"><summary>查看执行时间线与 Trace</summary>
    <Card title="统一执行时间线"
      actions={<div className="wb-actions">
        <button type="button" className={`wb-small ${onlyIssues ? "wb-active" : ""}`} onClick={() => setOnlyIssues(value => !value)}>仅看问题</button>
      </div>}>
      <UnifiedTimeline detail={detail} onlyIssues={onlyIssues} focusId={focusId} />
    </Card></details>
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
      {traceRefs.length > 0 && <p className="muted">运行级 Trace 引用 · {traceRefs.join("、")}（见执行时间线）</p>}
    </div>}
  </details>;
}
