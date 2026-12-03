import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { CompareView } from "./Compare";
import { IssueDrawer, IssuesView } from "./Issues";
import { LaunchDrawer } from "./Launch";
import { RunView, useMergedRuns } from "./Runs";
import { TaskSchemaDialog } from "./Tasks";
import { type Issue, type Run, type TaskDetail, type TaskKey, type TaskPage, PAGE_SIZE, taskUrl, url, useResource } from "./api";
import {
  Card,
  Notice,
  Verdict,
  displayDate,
  formatContextCell,
  formatDuration,
  formatPercent,
  formatShortVersion,
  formatTokens,
  navigate,
  stateLabel,
  taskKey,
} from "./ui";
import "./workbench.css";

function RunList({ runs, offset, showPage }: {
  runs: ReturnType<typeof useMergedRuns>; offset: number; showPage: (offset: number) => void;
}) {
  return <>
    <Notice loading={runs.loading} error={runs.error} />
    {runs.items.length > 0 && <div className="wb-table"><table>
      <thead>
        <tr>
          <th>开始时间</th>
          <th>运行 / 版本</th>
          <th>结论</th>
          <th>耗时</th>
          <th>Token</th>
          <th>峰值上下文</th>
          <th>回合(重试)</th>
          <th>工具成功率</th>
        </tr>
      </thead>
      <tbody>{runs.items.map(run => {
        const metrics = run.metrics;
        const retries = metrics ? metrics.tool_retries + metrics.model_retries : 0;
        const verdictValue = run.verdict === "inconclusive" && run.review_status === "pending" ? "pending" : run.verdict;
        return <tr key={run.run_id}>
          <td>
            <div>{displayDate(run.started_at)}</div>
            {run.execution_status !== "completed" && <div className="muted">{stateLabel(run.execution_status)}</div>}
            {run.execution_status === "running" && run.live && (
              <div className="muted wb-live-row-hint">{run.live.phase_label} · {run.live.current_activity}</div>
            )}
          </td>
          <td>
            <button type="button" className="wb-ghost wb-run-link" onClick={() => openRun(run)}>{run.title ?? run.run_id}</button>
            <div className="muted mono wb-run-sub">
              {run.task ? `${run.task.task_id} · r${run.task.revision}` : "独立回归"} · {run.run_id.slice(0, 8)}
              {run.product_version ? ` · ${formatShortVersion(run.product_version)}` : ""}
              {run.model ? ` · ${run.model}` : ""}
            </div>
          </td>
          <td><Verdict value={verdictValue} /></td>
          <td className="mono">{metrics?.duration_ms != null ? formatDuration(metrics.duration_ms, "—") : "—"}</td>
          <td className="mono">{metrics?.total_tokens != null ? formatTokens(metrics.total_tokens, metrics.usage_partial, "—") : "—"}</td>
          <td className="mono">{formatContextCell(metrics, "—")}</td>
          <td className="mono">{metrics ? `${metrics.turns} (${retries})` : "—"}</td>
          <td className="mono">{metrics?.tool_success_rate != null ? formatPercent(metrics.tool_success_rate, "—") : "—"}</td>
        </tr>;
      })}</tbody>
    </table></div>}
    {!runs.loading && !runs.error && !runs.items.length && <p className="muted">暂无运行记录。</p>}
    {(offset > 0 || runs.hasMore) && <div className="wb-actions wb-list-pages">
      <button type="button" disabled={offset === 0 || runs.loading} onClick={() => showPage(offset - PAGE_SIZE)}>上一页</button>
      <button type="button" disabled={!runs.hasMore || runs.loading} onClick={() => showPage(offset + PAGE_SIZE)}>下一页</button>
    </div>}
  </>;
}

function openRun(run: Run) {
  navigate({ ...(run.task ?? {}), run_id: run.run_id });
}

function Workbench() {
  const [params, setParams] = useState(() => new URLSearchParams(window.location.search));
  useEffect(() => {
    const update = () => setParams(new URLSearchParams(window.location.search));
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);

  const selected = taskKey(params);
  const chosenRun = params.get("run_id");
  const view = params.get("view");
  const compareView = view === "compare";
  const archiveView = view === "archive";
  const issuesView = view === "issues";
  const recordsView = archiveView || issuesView;
  const taskPage = !compareView && !recordsView && !chosenRun;

  const [launch, setLaunch] = useState<{ task: TaskKey; baseline?: string } | undefined>(() =>
    params.get("page") === "launch" && selected
      ? { task: selected, baseline: params.get("baseline_id") ?? undefined }
      : undefined,
  );
  const [taskOpen, setTaskOpen] = useState(false);
  const [issueOpen, setIssueOpen] = useState<{ runId?: string; node?: string } | null>(null);
  const [taskOffset, setTaskOffset] = useState(0);
  const rawOffset = params.get("offset");
  const runOffset = rawOffset && /^\d{1,8}$/.test(rawOffset) ? Number(rawOffset) : 0;

  const tasks = useResource<TaskPage>(url("/api/tasks", { limit: PAGE_SIZE, offset: taskOffset }));
  const first = tasks.data?.items[0];
  const activeTask = selected ?? (first ? {
    library_id: first.library_id, task_id: first.task_id, revision: first.revision,
  } : null);
  const taskDetail = useResource<TaskDetail>(taskPage && activeTask ? taskUrl(activeTask) : null);
  const issues = useResource<{ items: Issue[] }>(chosenRun || issuesView ? "/api/issues" : null);
  const archiveFilter = params.get("kind") === "regression" ? { kind: "regression" } : selected;
  const runs = useMergedRuns(
    archiveView ? archiveFilter ?? {} : issuesView ? {} : taskPage ? activeTask : null,
    runOffset,
  );
  const scenario = taskDetail.data?.task.scenario;

  function openLaunch(task: TaskKey, baseline?: string) {
    setLaunch({ task, baseline });
  }
  function closeLaunch() {
    setLaunch(undefined);
    if (params.get("page") === "launch") {
      navigate(activeTask ?? {}, true);
    }
  }
  function showPage(offset: number) {
    navigate(archiveView
      ? { view: "archive", ...(archiveFilter ?? {}), offset }
      : { ...(activeTask ?? {}), offset });
  }

  return <div className="wb-app">
    <header className="wb-header">
      <strong>线簿 · 评测工作台</strong>
      <nav aria-label="主导航">
        <button type="button" aria-current={taskPage ? "page" : undefined} onClick={() => navigate(activeTask ?? {})}>任务与运行</button>
        <button type="button" aria-current={compareView ? "page" : undefined} onClick={() => navigate({ view: "compare" })}>版本对比</button>
        <button type="button" aria-current={recordsView ? "page" : undefined} onClick={() => navigate({ view: "archive" })}>记录与问题</button>
      </nav>
    </header>
    <div className={taskPage ? "wb-shell" : "wb-wide"}>
      {taskPage && <aside className="wb-side">
        <div className="wb-side-label">评测任务</div>
        <Notice {...tasks} />
        <div className="wb-side-block">
          {(tasks.data?.items ?? []).map(({ title, ...key }) => {
            const isSelected = activeTask?.library_id === key.library_id && activeTask.task_id === key.task_id;
            return <button type="button" key={key.library_id + "/" + key.task_id}
              className={"wb-scenario wb-task-choice" + (isSelected ? " active" : "")}
              aria-current={isSelected ? "true" : undefined}
              onClick={() => navigate(key)}>
              <span className="wb-scenario-id">{key.task_id} · r{isSelected ? activeTask.revision : key.revision}</span>
              <span>{title}</span>
            </button>;
          })}
        </div>
        {!tasks.loading && !tasks.error && !tasks.data?.items.length && <p className="muted">暂无任务。</p>}
        {(taskOffset > 0 || tasks.data?.has_more) && <div className="wb-actions">
          <button type="button" disabled={taskOffset === 0} onClick={() => setTaskOffset(taskOffset - PAGE_SIZE)}>上一页</button>
          <button type="button" disabled={!tasks.data?.has_more} onClick={() => setTaskOffset(taskOffset + PAGE_SIZE)}>下一页</button>
        </div>}
      </aside>}

      <main className="wb-main">
        {compareView ? <CompareView />
        : recordsView ? <>
          <div className="wb-subnav" role="tablist" aria-label="记录与问题视图">
            <button type="button" role="tab" aria-selected={archiveView} className={archiveView ? "wb-active" : undefined}
              onClick={() => navigate({ view: "archive" })}>全部运行</button>
            <button type="button" role="tab" aria-selected={issuesView} className={issuesView ? "wb-active" : undefined}
              onClick={() => navigate({ view: "issues" })}>问题单</button>
          </div>
          {archiveView ? <Card title="运行记录" actions={<label className="wb-inline-filter">任务 <select value={selected ? taskUrl(selected) : (params.get("kind") ?? "")} onChange={event => {
            const selection = tasks.data?.items.find(item => taskUrl(item) === event.target.value);
            navigate({ view: "archive", ...(selection ?? (event.target.value === "regression" ? { kind: "regression" } : {})) });
          }}>
            <option value="">全部</option>
            <option value="regression">独立回归</option>
            {selected && !tasks.data?.items.some(row => taskUrl(row) === taskUrl(selected)) && <option value={taskUrl(selected)}>{selected.task_id} · r{selected.revision}</option>}
            {tasks.data?.items.map(({ title, ...key }) => <option key={taskUrl(key)} value={taskUrl(key)}>{key.task_id} · {title}</option>)}
          </select></label>}>
            <RunList runs={runs} offset={runOffset} showPage={showPage} />
          </Card>
          : <IssuesView issues={issues.data?.items ?? []} runs={runs.items}
              loading={issues.loading} error={issues.error} refresh={issues.refresh}
              onLaunch={() => { if (activeTask) openLaunch(activeTask); }} onCreate={() => setIssueOpen({})} />}
        </>
        : chosenRun ? <>
          <button type="button" className="wb-ghost wb-back" onClick={() => navigate(selected ?? { view: "archive" })}>
            {selected ? "← 返回任务" : "← 返回记录"}
          </button>
          <RunView key={chosenRun} id={chosenRun} issues={issues.data?.items ?? []}
            onLaunch={openLaunch} onCreateIssue={node => setIssueOpen({ runId: chosenRun, node })}
            refreshLists={runs.refresh} />
        </>
        : activeTask && <>
          <Notice {...taskDetail} />
          {scenario && <section className="wb-topbar" aria-label={scenario.title}>
            <div className="wb-topbar-head">
              <div>
                <p className="wb-scenario-id">{activeTask.task_id} · r{activeTask.revision}</p>
                <h1>{scenario.title}</h1>
              </div>
              <div className="wb-actions">
                <button type="button" className="wb-ghost" aria-haspopup="dialog" onClick={() => setTaskOpen(true)}>查看 Task Schema</button>
                <button type="button" className="wb-primary" onClick={() => openLaunch(activeTask)}>执行评测</button>
              </div>
            </div>
            <p className="muted">{scenario.description}</p>
          </section>}
          <Card title="本题运行记录"><RunList runs={runs} offset={runOffset} showPage={showPage} /></Card>
        </>}
      </main>
    </div>
    <LaunchDrawer open={Boolean(launch)} selection={launch?.task ?? null} baseline={launch?.baseline} onClose={closeLaunch} />
    <TaskSchemaDialog open={taskOpen} selection={activeTask} task={taskDetail} onClose={() => setTaskOpen(false)} />
    <IssueDrawer open={Boolean(issueOpen)} sourceRunId={issueOpen?.runId} sourceNode={issueOpen?.node}
      onClose={() => setIssueOpen(null)} onSaved={issues.refresh} />
  </div>;
}

createRoot(document.getElementById("root")!).render(<Workbench />);
