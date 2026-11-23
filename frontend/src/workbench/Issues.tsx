import { useEffect, useState } from "react";
import { patch, post, type Issue, type Run } from "./api";
import { Card, Drawer, navigate, Notice, stateLabel } from "./ui";

const categoryNext: Record<Issue["category"], string> = {
  product: "改完代码/Prompt 后 → 发起复跑验证",
  evaluator: "修完取证/规则后 → 对原运行重判",
  env: "记为无效运行，不归咎 Agent",
};

export function IssuesView({ issues, runs, loading, error, refresh, onLaunch, onCreate }: {
  issues: Issue[]; runs: Run[]; loading?: boolean; error?: string; refresh: () => void;
  onLaunch: (issueId?: string) => void; onCreate: () => void;
}) {
  const [busy, setBusy] = useState<string>();
  const [actionError, setActionError] = useState<string>();

  async function mark(issue: Issue, status: Issue["status"], verify_run_id?: string | null, verify_summary?: string) {
    setBusy(issue.id);
    setActionError(undefined);
    try {
      await patch(`/api/issues/${encodeURIComponent(issue.id)}`, { status, verify_run_id, verify_summary });
      refresh();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : String(reason));
    } finally { setBusy(undefined); }
  }

  return <>
    <header className="wb-topbar">
      <div className="wb-topbar-head">
        <div>
          <h1>问题与修改闭环（Error Analysis）</h1>
          <p className="muted">发现异常 → 归因分流 → 记录修改决定 → 重判或复跑验证</p>
        </div>
        <button type="button" className="wb-primary" onClick={onCreate}>+ 记一个问题</button>
      </div>
      <div className="wb-loop">
        <div className="wb-loop-step"><strong>1. 从运行中抓异常</strong><p>从失败检查项或被拦截的工具调用直接生成问题单。</p></div>
        <div className="wb-loop-step"><strong>2A. 评测器/取证 → 修尺子</strong><p>修完后对原运行补证重判，不把尺子变准当成 Agent 变强。</p></div>
        <div className="wb-loop-step"><strong>2B. 产品/Agent → 修系统</strong><p>记下修改决定并改代码，同条件复跑验证原问题消失且无退化。</p></div>
      </div>
    </header>
    <Notice loading={loading} error={error ?? actionError} />
    <div className="wb-stack">
      {!loading && !issues.length && <Card title="暂无问题单"><p className="muted">从运行异常点「记一个问题」，把修改决定和验证运行串起来。</p></Card>}
      {issues.map(issue => {
        const found = runs.find(run => run.run_id === issue.found_run_id);
        const verify = runs.find(run => run.run_id === issue.verify_run_id);
        return <article key={issue.id} className="wb-issue" id={`issue-${issue.id}`}>
          <div className="wb-issue-head">
            <div className="wb-stack" style={{ gap: 6 }}>
              <div className="wb-actions">
                <code>{issue.id}</code>
                <span className="badge" data-verdict={issue.category === "env" ? "fail" : issue.category === "evaluator" ? "inconclusive" : undefined}>{stateLabel(issue.category)}</span>
                <span className="badge" data-verdict={issue.status === "verified" || issue.status === "regraded" ? "pass" : "inconclusive"}>{stateLabel(issue.status)}</span>
              </div>
              <h3>{issue.title}</h3>
            </div>
            <div className="wb-actions">
              {issue.status === "open" && issue.category === "product" && <button type="button" className="wb-small wb-primary" onClick={() => onLaunch(issue.id)}>改完后复跑验证</button>}
              {issue.status === "open" && issue.category === "evaluator" && <button type="button" className="wb-small" disabled={busy === issue.id} onClick={() => void mark(issue, "regraded", issue.found_run_id, "已对原运行补证重判完成（未重跑模型）。")}>标记已补证重判</button>}
            </div>
          </div>
          <dl className="wb-issue-grid">
            <div>
              <dt>发现来源</dt>
              <dd>
                {found ? <button type="button" className="wb-ghost-link" onClick={() => navigate({ run_id: found.run_id, ...(found.task ?? {}) })}>{found.title ?? found.run_id}</button>
                  : <span>{issue.found_run_id ?? "未关联运行"}</span>}
                <div className="muted">{issue.found_node || "从运行复盘登记"}</div>
              </dd>
            </div>
            <div>
              <dt>下一步 / 验证结果</dt>
              <dd>
                {verify
                  ? <><button type="button" className="wb-ghost-link" onClick={() => navigate({ run_id: verify.run_id, ...(verify.task ?? {}) })}>查看验证运行 · {verify.title ?? verify.run_id}</button>
                    <div className="muted">{issue.verify_summary || stateLabel(verify.verdict)}</div></>
                  : <span className="muted">{categoryNext[issue.category]}</span>}
              </dd>
            </div>
            <div style={{ gridColumn: "1 / -1" }}>
              <dt>修改决定</dt>
              <dd>{issue.decision || "待补充具体修改方案。"}</dd>
            </div>
          </dl>
        </article>;
      })}
    </div>
  </>;
}

export function IssueDrawer({ open, sourceRunId, sourceNode, onClose, onSaved }: {
  open: boolean; sourceRunId?: string; sourceNode?: string; onClose: () => void; onSaved: () => void;
}) {
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState<Issue["category"]>("product");
  const [decision, setDecision] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setTitle(sourceNode ?? "");
    setCategory("product");
    setDecision("");
    setError(undefined);
  }, [open, sourceNode, sourceRunId]);

  async function save() {
    if (!title.trim() || busy) return;
    setBusy(true);
    setError(undefined);
    try {
      await post("/api/issues", {
        title: title.trim(), category, decision: decision.trim(),
        found_run_id: sourceRunId || null, found_node: sourceNode || "从运行复盘手动登记",
      });
      onSaved();
      onClose();
      navigate({ view: "issues" });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally { setBusy(false); }
  }

  return <Drawer
    open={open}
    onClose={onClose}
    title="记一个问题"
    subtitle="区分「修尺子（评测器）」与「修系统（产品/Agent）」"
    footer={<>
      <button type="button" onClick={onClose}>取消</button>
      <button type="button" className="wb-primary" disabled={!title.trim() || busy} onClick={() => void save()}>保存问题单</button>
    </>}
  >
    <label>关联运行<input readOnly value={sourceRunId ?? "未指定"} /></label>
    <label>发现什么问题（一句话概括）
      <input value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：首行有文档标题时 write_structure 报错拦截" />
    </label>
    <label>问题归因
      <select value={category} onChange={e => setCategory(e.target.value as Issue["category"])}>
        <option value="product">产品 / Agent 问题（改完后 → 复跑验证）</option>
        <option value="evaluator">评测器 / 取证问题（修完后 → 同轮重判）</option>
        <option value="env">环境 / 模型故障（记为无效，不归咎 Agent）</option>
      </select>
    </label>
    <label>修改决定 / 行动方案
      <textarea rows={4} value={decision} onChange={e => setDecision(e.target.value)} placeholder="记下你打算怎么改，方便改完后对照复跑结果验收…" />
    </label>
    <Notice error={error} />
  </Drawer>;
}
