import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { IssueDrawer, IssuesView } from "./Issues";
import { LaunchDrawer } from "./Launch";
import { RunView, useMergedRuns } from "./Runs";
import { TaskDrawer } from "./Tasks";
import { type Issue, type Run, type TaskDetail, type TaskKey, type TaskPage, PAGE_SIZE, taskUrl, url, useResource } from "./api";
import { Card, displayDate, navigate, Notice, stateLabel, taskKey, Verdict } from "./ui";
import "./workbench.css";

function RunList({ runs, offset, showPage }: {
  runs: ReturnType<typeof useMergedRuns>; offset: number; showPage: (offset: number) => void;
}) {
  return <>
    <Notice loading={runs.loading} error={runs.error} />
    {runs.items.length > 0 && <div className="wb-table"><table>
      <thead><tr><th>开始时间</th><th>运行</th><th>执行状态</th><th>评测结论</th></tr></thead>
      <tbody>{runs.items.map(run => <tr key={run.run_id}>
        <td>{displayDate(run.started_at)}</td>
        <td>
          <button type="button" className="wb-ghost" onClick={() => openRun(run)}>{run.title ?? run.run_id}</button>
          <div className="muted mono">{run.task ? run.task.task_id + " · r" + run.task.revision : "独立回归"} · {run.run_id}</div>
        </td>
        <td>{stateLabel(run.execution_status)}</td>
        <td><Verdict value={run.verdict === "inconclusive" && run.review_status === "pending" ? "pending" : run.verdict} /></td>
      </tr>)}</tbody>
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
  const archive = view === "archive";
  const oldIssues = view === "issues";
  const taskPage = !archive && !oldIssues && !chosenRun;
  const [legacyLaunchOpen, setLegacyLaunchOpen] = useState(params.get("page") === "launch");
  const [launch, setLaunch] = useState<{ task: TaskKey; baseline?: string }>();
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
  const issues = useResource<{ items: Issue[] }>(chosenRun || oldIssues ? "/api/issues" : null);
  const archiveFilter = params.get("kind") === "regression" ? { kind: "regression" } : selected;
  const runs = useMergedRuns(archive ? archiveFilter ?? {} : oldIssues ? {} : taskPage ? activeTask : null, runOffset);
  const scenario = taskDetail.data?.task.scenario;
  const recent = runOffset === 0 ? runs.items.find(run => run.execution_status === "running") ?? runs.items[0] : undefined;

  const activeLaunch = launch ?? (legacyLaunchOpen && activeTask
    ? { task: activeTask, baseline: params.get("baseline_id") ?? undefined } : undefined);
  function openLaunch(task: TaskKey, baseline?: string) {
    setLaunch({ task, baseline });
  }
  function closeLaunch() {
    setLaunch(undefined);
    setLegacyLaunchOpen(false);
  }
  function showPage(offset: number) {
    navigate(archive
      ? { view: "archive", ...(archiveFilter ?? {}), offset }
      : { ...(activeTask ?? {}), offset });
  }

  return <div className="wb-app">
    <header className="wb-header">
      <strong>线簿 · 评测工作台</strong>
      <nav aria-label="主导航">
        <button type="button" aria-current={taskPage ? "page" : undefined} onClick={() => navigate(activeTask ?? {})}>任务库</button>
        <button type="button" aria-current={archive ? "page" : undefined} onClick={() => navigate({ view: "archive" })}>运行记录</button>
      </nav>
    </header>
    <div className={taskPage ? "wb-shell" : "wb-wide"}>
      {taskPage && <aside className="wb-side">
        <div className="wb-side-label">评测任务</div>
        <Notice {...tasks} />
        {(tasks.data?.items ?? []).map(({ title, ...key }) => {
          const selected = activeTask?.library_id === key.library_id && activeTask.task_id === key.task_id;
          return <button type="button" key={key.library_id + "/" + key.task_id}
            className={"wb-scenario wb-task-choice" + (selected ? " active" : "")}
            aria-current={selected ? "true" : undefined}
            onClick={() => navigate(key)}>
            <span className="wb-scenario-id">{key.task_id} · r{selected ? activeTask.revision : key.revision}</span>
            <span>{title}</span>
          </button>;
        })}
        {!tasks.loading && !tasks.error && !tasks.data?.items.length && <p className="muted">暂无任务。</p>}
        {(taskOffset > 0 || tasks.data?.has_more) && <div className="wb-actions">
          <button type="button" disabled={taskOffset === 0} onClick={() => setTaskOffset(taskOffset - PAGE_SIZE)}>上一页</button>
          <button type="button" disabled={!tasks.data?.has_more} onClick={() => setTaskOffset(taskOffset + PAGE_SIZE)}>下一页</button>
        </div>}
      </aside>}

      <main className="wb-main">
        {archive ? <Card title="运行记录" actions={<label>任务 <select value={selected ? taskUrl(selected) : (params.get("kind") ?? "")} onChange={event => {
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
        : oldIssues ? <IssuesView issues={issues.data?.items ?? []} runs={runs.items}
            loading={issues.loading} error={issues.error} refresh={issues.refresh}
            onLaunch={() => { if (activeTask) openLaunch(activeTask); }} onCreate={() => setIssueOpen({})} />
        : chosenRun ? <>
          {selected && <button type="button" className="wb-ghost wb-back" onClick={() => navigate(selected)}>← 返回任务</button>}
          <RunView key={chosenRun} id={chosenRun} issues={issues.data?.items ?? []}
            onLaunch={openLaunch} onCreateIssue={node => setIssueOpen({ runId: chosenRun, node })}
            refreshLists={runs.refresh} />
        </>
        : activeTask && <>
          <Notice {...taskDetail} />
          {scenario && <section className="wb-topbar">
            <div className="wb-topbar-head">
              <div>
                <p className="wb-scenario-id">{activeTask.task_id} · r{activeTask.revision}</p>
                <h1>{scenario.title}</h1>
              </div>
              <button type="button" className="wb-primary" onClick={() => openLaunch(activeTask)}>执行评测</button>
            </div>
            <p className="muted">{scenario.description}</p>
            <button type="button" className="wb-ghost" onClick={() => setTaskOpen(true)}>查看原话与判据</button>
          </section>}
          {recent && <Card title="最近一次评测" actions={<button type="button" onClick={() => openRun(recent)}>查看结果</button>}>
            <div className="wb-run-line">
              <span>{displayDate(recent.started_at)} · {stateLabel(recent.execution_status)}</span>
              <Verdict value={recent.verdict === "inconclusive" && recent.review_status === "pending" ? "pending" : recent.verdict} />
            </div>
          </Card>}
          <Card title="历次运行"><RunList runs={runs} offset={runOffset} showPage={showPage} /></Card>
        </>}
      </main>
    </div>
    <LaunchDrawer open={Boolean(activeLaunch)} selection={activeLaunch?.task ?? null} baseline={activeLaunch?.baseline} onClose={closeLaunch} />
    <TaskDrawer open={taskOpen} selection={activeTask} task={taskDetail} onClose={() => setTaskOpen(false)} />
    <IssueDrawer open={Boolean(issueOpen)} sourceRunId={issueOpen?.runId} sourceNode={issueOpen?.node}
      onClose={() => setIssueOpen(null)} onSaved={issues.refresh} />
  </div>;
}

createRoot(document.getElementById("root")!).render(<Workbench />);
