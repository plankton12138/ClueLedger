import { AppDialog } from "../components/ui/AppDialog";
import { type EvaluationDimensions, type Grader, type Rule, type Task, type TaskDetail, type TaskKey } from "./api";
import { Data, Notice } from "./ui";

export function GraderRule({ rule }: { rule: Rule }) {
  return typeof rule.criterion === "string" ? <>
    <p>{rule.criterion}</p>
    {Object.entries(rule).filter(([key]) => key !== "criterion").map(([key, value]) => <details key={key}>
      <summary>{({ pass_examples: "通过示例", fail_examples: "不通过示例" } as Record<string, string>)[key] ?? key}</summary><Data value={value} />
    </details>)}
  </> : <Data value={rule} />;
}

const evidenceNames: Record<string, string> = {
  workspace_before: "运行前文件快照", workspace_after: "运行后文件快照",
  modules_after: "模块状态", assistant_reply: "公开回复", turn_trace: "执行 Trace",
};
const changeNames: Record<string, string> = { created: "新建", modified: "修改", deleted: "删除" };

function CodeRule({ rule }: { rule: Rule }) {
  let summary;
  switch (rule.type) {
    case "workspace_diff":
      summary = <>
        {rule.required && typeof rule.required === "object" ? <ul>{Object.entries(rule.required).map(([path, change]) =>
          <li key={path}>{changeNames[String(change)] ?? String(change)} <code>{path}</code></li>)}</ul> : null}
        {typeof rule.allow_other_changes === "boolean" && <p>{rule.allow_other_changes ? "允许其他文件改动" : "不允许其他文件改动"}</p>}
      </>;
      break;
    case "workspace_unchanged": summary = <p>作品文件清单和内容保持原样。</p>; break;
    case "modules_empty": summary = <p>模块库和作品模块绑定均为空。</p>; break;
    case "chapter_saved": summary = <p>第 {String(rule.chapter)} 章已正式保存且正文非空。</p>; break;
  }
  return <>
    {summary}
    <details><summary>规则配置 {typeof rule.type === "string" && <code>{rule.type}</code>}</summary><Data value={rule} /></details>
  </>;
}

function Graders({ title, field, items, dimensions }: {
  title: string; field: "code_graders" | "llm_graders"; items: Record<string, Grader>;
  dimensions?: EvaluationDimensions;
}) {
  return <section className="wb-schema-block" aria-label={title}>
    <header><h3>{title}</h3><code>{field}</code></header>
    <div className="wb-schema-items">
      {Object.keys(items).length ? Object.entries(items).map(([id, grader]) => {
        const label = dimensions?.dimensions.find(dimension => dimension.id === dimensions.check_dimensions[id])?.label;
        return <article key={id} className="wb-schema-item">
          <div className="wb-run-line"><strong className="mono">{id}</strong><span className="badge" data-role={grader.role}>{grader.role === "required" ? "必过" : "诊断"}</span></div>
          {label && <div><span className="badge wb-dimension-tag">{label}</span></div>}
          <div className="wb-schema-item wb-schema-criterion">
            {field === "code_graders" ? <CodeRule rule={grader.rule} /> : <GraderRule rule={grader.rule} />}
          </div>
          <small className="muted">检查点 · <span className="mono">{grader.checkpoint.case} / {grader.checkpoint.step}</span></small>
          <small className="muted">证据 · {grader.evidence.map(key => evidenceNames[key] ?? key).join("、")}</small>
        </article>;
      }) : <p className="muted">没有此类检查。</p>}
    </div>
  </section>;
}

function Scenario({ scenario }: { scenario: Task["scenario"] }) {
  return <section className="wb-schema-block" aria-label="1. 场景实例与输入">
    <header><h3>1. 场景实例与输入</h3><code>scenario</code></header>
    <div className="wb-schema-items">
      {Object.entries(scenario.cases).map(([id, instance]) => <article key={id} className="wb-schema-item">
        <div className="wb-run-line"><strong>{instance.title}</strong><code>{id}</code></div>
        <details><summary>隔离初态与焦点</summary><Data value={instance.fixture} /></details>
        <p className="muted">作者原话 · 按步骤原样发送</p>
        <ol>{instance.steps.map(step => <li key={step.id}>
          <code>{step.id}</code> <small className="muted">消息 · {step.message}</small>
          <Data value={scenario.messages[step.message]} />
        </li>)}</ol>
      </article>)}
      {Boolean(scenario.risks?.length) && <details className="wb-schema-item">
        <summary>场景风险</summary><ul>{scenario.risks?.map(risk => <li key={risk}>{risk}</li>)}</ul>
      </details>}
    </div>
  </section>;
}

export function TaskSchemaDialog({ open, selection, task, onClose }: {
  open: boolean; selection: TaskKey | null; onClose: () => void;
  task: { data?: TaskDetail; loading?: boolean; error?: string };
}) {
  const definition = selection ? task.data?.task : undefined;
  const scenario = definition?.scenario;
  const dimensions = task.data?.evaluation_dimensions;
  const covered = new Set(Object.values(dimensions?.check_dimensions ?? {}));
  return <AppDialog open={open} onOpenChange={value => { if (!value) onClose(); }}
    title={selection ? `${selection.task_id} r${selection.revision} · 场景定义与判据` : "场景定义"}
    className="wb-task-schema"
  >
    <div className="wb-schema-body" role="region" aria-label="任务定义内容" tabIndex={0}>
      <Notice {...task} />
      {!selection && <p className="muted">尚未选择场景。</p>}
      {selection && definition && scenario && <>
        <div className="wb-schema-intro">
          <span className="wb-scenario-id">{selection.library_id} · Task Schema v{definition.schema_version} · 只读</span>
          <h3>{scenario.title}</h3>
          <p className="muted">{scenario.description}</p>
        </div>
        <section className="wb-schema-env" aria-label="运行前置">
          <strong>运行前置</strong>
          <div className="wb-actions">
            <span>{scenario.environment.entrypoint === "workspace_chat" ? "写作台对话" : "入口未识别"}</span>
            <span>隔离作品、会话与模块库</span>
            <span>{scenario.environment.model === "online" ? "在线模型 · 以开跑预检为准" : "模型要求未识别"}</span>
          </div>
          {task.data?.runnable === false && <p className="wb-error">不可运行 · {task.data.reason ?? "未配置 Runner"}</p>}
        </section>
        {dimensions && <section className="wb-schema-env wb-dimension-coverage" aria-label="判据覆盖维度">
          <strong>判据覆盖维度</strong>
          <ul className="wb-actions">{dimensions.dimensions.map(({ id, label }) =>
            <li key={id} className={`badge${covered.has(id) ? " wb-dimension-tag" : ""}`}>
              {label} · {covered.has(id) ? "已覆盖" : "未覆盖"}
            </li>)}
          </ul>
          <small className="muted">按已归类的判据显示覆盖范围，不代表每项指标都已取证。</small>
        </section>}
        <div className="wb-schema-grid">
          <Scenario scenario={scenario} />
          <Graders title="2. 确定性 Code Grader" field="code_graders" items={definition.code_graders} dimensions={dimensions} />
          <Graders title="3. LLM Grader" field="llm_graders" items={definition.llm_graders} dimensions={dimensions} />
        </div>
        <details className="wb-schema-json">
          <summary>查看完整 Task JSON</summary>
          <section aria-label="Task JSON"><Data value={definition} /></section>
        </details>
      </>}
    </div>
    {definition && <footer className="wb-schema-foot">
      <strong>全部必过检查通过，Task 才判定成功。</strong>
      <span>诊断项不计入成败；评分规则不会发送给 Agent。</span>
    </footer>}
  </AppDialog>;
}
