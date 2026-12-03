import { useMemo, useState } from "react";
import {
  type MetricDiff,
  type TaskKey,
  type VersionComparison,
  type VersionItem,
  type VersionSide,
  type VersionsResponse,
  url,
  useResource,
} from "./api";
import {
  Card,
  METRIC_SPECS,
  MetricDiffPills,
  Notice,
  displayDate,
  metricDeltaTone,
  navigate,
} from "./ui";

const CORE_TASK_METRICS = [
  "duration_ms",
  "total_tokens",
  "peak_context_tokens",
  "peak_context_ratio",
  "turns",
  "tool_retries",
  "tool_success_rate",
  "gate_blocked_count",
];

function SideVerdicts({
  label,
  version,
  side,
  task,
}: {
  label: string;
  version: string;
  side: VersionSide;
  task?: TaskKey;
}) {
  const passRate = side.total > 0 ? Math.round((side.pass / side.total) * 100) : null;
  return (
    <div className="wb-compare-side">
      <div className="wb-run-line">
        <span className="muted">
          {label} <code title={version}>{version.slice(0, 12)}</code>
        </span>
        <strong>
          {side.pass} / {side.total} 通过{passRate !== null ? ` (${passRate}%)` : ""}
        </strong>
      </div>
      <div className="wb-actions">
        {side.fail > 0 && <span className="badge" data-verdict="fail">失败 {side.fail}</span>}
        {side.inconclusive > 0 && <span className="badge" data-verdict="inconclusive">待定 {side.inconclusive}</span>}
        {side.invalid > 0 && <span className="badge" data-verdict="invalid">无效 {side.invalid}</span>}
        {side.pending_review > 0 && <span className="badge" data-verdict="pending">待复核 {side.pending_review}</span>}
        {side.total === 0 && <span className="muted">该版本下暂无运行</span>}
      </div>
      {side.run_ids.length > 0 && (
        <div className="wb-actions wb-compare-runs">
          <span className="muted">运行：</span>
          {side.run_ids.map(runId => (
            <button
              key={runId}
              type="button"
              className="wb-small wb-ghost-link mono"
              onClick={() => navigate({ ...(task ?? {}), run_id: runId })}
              title={`打开运行 ${runId}`}
            >
              {runId.slice(0, 8)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function SummaryKpiCard({
  title,
  baselineText,
  currentText,
  deltaText,
  tone = "neutral",
  subtext,
}: {
  title: string;
  baselineText: string;
  currentText: string;
  deltaText?: string | null;
  tone?: "good" | "bad" | "neutral";
  subtext?: string;
}) {
  return (
    <div className="wb-kpi-card">
      <span className="wb-kpi-label">{title}</span>
      <div className="wb-kpi-value">{currentText}</div>
      <div className="wb-kpi-sub">
        <span>基线 {baselineText}</span>
        {deltaText != null && (
          <strong className={`wb-delta wb-tone-${tone}`}>{deltaText}</strong>
        )}
      </div>
      {subtext && <span className="wb-kpi-hint muted">{subtext}</span>}
    </div>
  );
}

function metricSummaryCard(
  diff: MetricDiff | undefined,
  title: string,
  metricKey: string,
) {
  const spec = METRIC_SPECS[metricKey];
  const baseText = diff ? spec.format(diff.baseline, "未记录") : "未记录";
  const currText = diff ? spec.format(diff.current, "未记录") : "未记录";
  const deltaText = diff?.delta != null ? spec.formatDelta(diff.delta) : null;
  const tone = metricDeltaTone(metricKey, diff?.delta);
  return (
    <SummaryKpiCard
      key={metricKey}
      title={title}
      baselineText={baseText}
      currentText={currText}
      deltaText={deltaText}
      tone={tone}
    />
  );
}

function versionOptionLabel(item: VersionItem) {
  const datePart = item.latest_at ? ` · ${displayDate(item.latest_at)}` : "";
  return `${item.short_version}（${item.run_count} 次运行 / ${item.task_count} 任务${datePart}）`;
}

export function CompareView() {
  const versions = useResource<VersionsResponse>("/api/versions");
  const items = versions.data?.items ?? [];

  const [selectedBaseline, setSelectedBaseline] = useState<string>("");
  const [selectedCurrent, setSelectedCurrent] = useState<string>("");
  const [selectedModel, setSelectedModel] = useState<string>("");

  const currentVersion = useMemo(() => {
    if (selectedCurrent && items.some(item => item.version === selectedCurrent)) return selectedCurrent;
    return items[0]?.version ?? "";
  }, [items, selectedCurrent]);

  const baselineVersion = useMemo(() => {
    if (selectedBaseline && items.some(item => item.version === selectedBaseline)) return selectedBaseline;
    return items.find(item => item.version !== currentVersion)?.version ?? items[1]?.version ?? "";
  }, [items, selectedBaseline, currentVersion]);

  const availableModels = useMemo(() => {
    const set = new Set<string>();
    for (const item of items) {
      if (item.version === baselineVersion || item.version === currentVersion) {
        for (const model of item.models) set.add(model);
      }
    }
    return [...set].sort();
  }, [items, baselineVersion, currentVersion]);

  const activeModel = availableModels.includes(selectedModel) ? selectedModel : "";

  const comparePath =
    items.length >= 2 && baselineVersion && currentVersion
      ? url("/api/versions/compare", {
          baseline_version: baselineVersion,
          current_version: currentVersion,
          ...(activeModel ? { model: activeModel } : {}),
        })
      : null;
  const comparison = useResource<VersionComparison>(comparePath);

  if (versions.loading && !versions.data) {
    return (
      <Card title="版本对比">
        <Notice loading={versions.loading} error={versions.error} />
      </Card>
    );
  }

  if (versions.error) {
    return (
      <Card title="版本对比">
        <Notice error={versions.error} />
        <button type="button" onClick={versions.refresh}>重试读取版本</button>
      </Card>
    );
  }

  if (items.length < 2) {
    return (
      <section className="wb-topbar" aria-label="版本对比">
        <div className="wb-topbar-head">
          <div>
            <h1>版本对比</h1>
            <p className="muted">按产品代码版本横向对比通过率、耗时、Token 消耗与工具可靠性变化</p>
          </div>
        </div>
        <div className="wb-callout warn">
          <div className="wb-callout-title">
            <h2>当前版本数量不足 2 个，暂无法进行版本对比</h2>
            <span className="badge">已记录 {items.length} 个版本</span>
          </div>
          <p className="muted">
            请先在两个不同的后端代码版本（<code>product_version</code>）下各执行至少一次评测运行。每次执行评测都会自动记录对应的产品代码摘要，随后即可在此选择基线版本与对比版本查看指标差异。
          </p>
          {items.length === 1 && (
            <p className="muted">
              当前唯一版本：<code>{items[0].short_version}</code>（{items[0].run_count} 次运行，覆盖 {items[0].task_count} 个任务）
            </p>
          )}
          <div className="wb-actions">
            <button type="button" className="wb-primary" onClick={() => navigate({})}>前往任务与运行执行评测</button>
          </div>
        </div>
      </section>
    );
  }

  const data = comparison.data;
  const summaryDiffs = new Map((data?.summary.metric_diffs ?? []).map(diff => [diff.metric, diff]));
  const basePass = data?.summary.baseline.pass ?? 0;
  const baseTotal = data?.summary.baseline.total ?? 0;
  const currPass = data?.summary.current.pass ?? 0;
  const currTotal = data?.summary.current.total ?? 0;
  const baseRate = baseTotal > 0 ? basePass / baseTotal : null;
  const currRate = currTotal > 0 ? currPass / currTotal : null;
  const rateDelta = baseRate !== null && currRate !== null ? currRate - baseRate : null;

  return (
    <div className="wb-stack">
      <section className="wb-topbar" aria-label="版本对比筛选">
        <div className="wb-topbar-head">
          <div>
            <h1>版本对比</h1>
            <p className="muted">对比不同产品代码版本在相同评测集上的通过率与执行指标变化</p>
          </div>
          {data && <span className="badge">覆盖 {data.summary.task_count} 个任务</span>}
        </div>
        <div className="wb-compare-controls">
          <label>
            基线版本
            <select value={baselineVersion} onChange={e => setSelectedBaseline(e.target.value)}>
              {items.map(item => (
                <option key={item.version} value={item.version}>
                  {versionOptionLabel(item)}
                </option>
              ))}
            </select>
          </label>
          <label>
            对比版本
            <select value={currentVersion} onChange={e => setSelectedCurrent(e.target.value)}>
              {items.map(item => (
                <option key={item.version} value={item.version}>
                  {versionOptionLabel(item)}
                </option>
              ))}
            </select>
          </label>
          <label>
            模型筛选
            <select value={activeModel} onChange={e => setSelectedModel(e.target.value)}>
              <option value="">全部模型</option>
              {availableModels.map(model => (
                <option key={model} value={model}>{model}</option>
              ))}
            </select>
          </label>
        </div>
        <Notice loading={comparison.loading} error={comparison.error} />
      </section>

      {data && (
        <>
          <section className="wb-kpi-grid" aria-label="总体指标变化">
            <SummaryKpiCard
              title="通过数 / 总数"
              baselineText={`${basePass} / ${baseTotal}`}
              currentText={`${currPass} / ${currTotal}`}
              deltaText={
                rateDelta !== null
                  ? `${rateDelta > 0 ? "+" : rateDelta < 0 ? "-" : ""}${Math.round(Math.abs(rateDelta) * 1000) / 10}%`
                  : null
              }
              tone={rateDelta === null || rateDelta === 0 ? "neutral" : rateDelta > 0 ? "good" : "bad"}
              subtext={
                data.summary.current.pending_review > 0
                  ? `对比版本仍有 ${data.summary.current.pending_review} 次待复核`
                  : undefined
              }
            />
            {metricSummaryCard(summaryDiffs.get("duration_ms"), "总耗时（中位）", "duration_ms")}
            {metricSummaryCard(summaryDiffs.get("total_tokens"), "Token 消耗（中位）", "total_tokens")}
            {metricSummaryCard(summaryDiffs.get("peak_context_tokens"), "峰值上下文（中位）", "peak_context_tokens")}
            {metricSummaryCard(summaryDiffs.get("tool_retries"), "工具重试（中位）", "tool_retries")}
            {metricSummaryCard(summaryDiffs.get("gate_blocked_count"), "门控拦截（中位）", "gate_blocked_count")}
          </section>

          <Card title="逐题对比明细" hint={`基线 ${data.baseline_version.slice(0, 12)} vs 对比 ${data.current_version.slice(0, 12)}`}>
            {data.tasks.length === 0 ? (
              <p className="muted">两个版本在当前筛选条件下没有可对比的任务运行。</p>
            ) : (
              <div className="wb-stack">
                {data.tasks.map(row => (
                  <article
                    key={`${row.task.library_id}/${row.task.task_id}/${row.task.revision}`}
                    className="wb-compare-task"
                  >
                    <div className="wb-run-line">
                      <div>
                        <span className="wb-scenario-id">
                          {row.task.task_id} · r{row.task.revision}
                        </span>
                        <h3>{row.title}</h3>
                      </div>
                      <button
                        type="button"
                        className="wb-small"
                        onClick={() => navigate(row.task)}
                      >
                        查看任务运行
                      </button>
                    </div>
                    <div className="wb-compare-sides">
                      <SideVerdicts
                        label="基线"
                        version={data.baseline_version}
                        side={row.baseline}
                        task={row.task}
                      />
                      <SideVerdicts
                        label="对比"
                        version={data.current_version}
                        side={row.current}
                        task={row.task}
                      />
                    </div>
                    <MetricDiffPills diffs={row.metric_diffs} metrics={CORE_TASK_METRICS} />
                    {row.check_summary.length > 0 && (
                      <details className="wb-check-evidence">
                        <summary>检查项分布（{row.check_summary.length} 项）</summary>
                        <div className="wb-table">
                          <table>
                            <thead>
                              <tr>
                                <th>检查项</th>
                                <th>基线分布</th>
                                <th>对比分布</th>
                              </tr>
                            </thead>
                            <tbody>
                              {row.check_summary.map(check => (
                                <tr key={check.check_id}>
                                  <td className="mono">{check.check_id}</td>
                                  <td>
                                    通过 {check.baseline.pass ?? 0} · 失败 {check.baseline.fail ?? 0} · 未知 {check.baseline.unknown ?? 0}
                                  </td>
                                  <td>
                                    通过 {check.current.pass ?? 0} · 失败 {check.current.fail ?? 0} · 未知 {check.current.unknown ?? 0}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </details>
                    )}
                  </article>
                ))}
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
