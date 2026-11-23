import { type Grader, type Rule, type TaskDetail, type TaskKey } from "./api";
import { Data, Drawer, Notice } from "./ui";

export function GraderRule({ rule }: { rule: Rule }) {
  return typeof rule.criterion === "string" ? <>
    <p>{rule.criterion}</p>
    {Object.entries(rule).filter(([key]) => key !== "criterion").map(([key, value]) => <details key={key}>
      <summary>{({ pass_examples: "通过示例", fail_examples: "不通过示例" } as Record<string, string>)[key] ?? key}</summary><Data value={value} />
    </details>)}
  </> : <Data value={rule} />;
}

function Graders({ title, items }: { title: string; items: Record<string, Grader> }) {
  return <section className="wb-stack">
    <h3>{title}</h3>
    {Object.keys(items).length ? Object.entries(items).map(([id, grader]) => <article key={id} className="wb-check-item">
      <div className="wb-run-line"><strong>{id}</strong><span className="badge">{grader.role === "required" ? "必过" : "诊断"}</span></div>
      <p className="muted">检查点 · {grader.checkpoint.case} / {grader.checkpoint.step}</p>
      <p>所需证据 · {grader.evidence.join("、") || "无"}</p>
      <GraderRule rule={grader.rule} />
    </article>) : <p className="muted">没有此类检查。</p>}
  </section>;
}

export function TaskDrawer({ open, selection, task, onClose }: {
  open: boolean; selection: TaskKey | null; onClose: () => void;
  task: { data?: TaskDetail; loading?: boolean; error?: string };
}) {
  return <Drawer
    open={open}
    onClose={onClose}
    title={selection ? `${selection.task_id} r${selection.revision} · 场景定义与判据` : "场景定义"}
    subtitle="只读定义。作者原话原样发送，不拼接评分规则。"
    footer={<button type="button" className="wb-primary" onClick={onClose}>完成</button>}
  >
    <Notice {...task} />
    {!selection && <p className="muted">尚未选择场景。</p>}
    {selection && task.data && <>
      <p>{task.data.task.scenario.description}</p>
      {!task.data.runnable && <p className="wb-error">不可运行 · {task.data.reason ?? "未配置 Runner"}</p>}
      <section className="wb-stack">
        <h3>作者原话</h3>
        {Object.entries(task.data.task.scenario.cases).map(([id, instance]) => <article key={id} className="wb-check-reason">
          <strong>{instance.title} <small>{id}</small></strong>
          <ol>{instance.steps.map(step => <li key={step.id}><strong>{step.id}</strong><Data value={task.data?.task.scenario.messages[step.message]} /></li>)}</ol>
          <details><summary>隔离初态与焦点</summary><Data value={instance.fixture} /></details>
        </article>)}
      </section>
      <Graders title="确定性检查" items={task.data.task.code_graders} />
      <Graders title="语义检查" items={task.data.task.llm_graders} />
    </>}
  </Drawer>;
}
