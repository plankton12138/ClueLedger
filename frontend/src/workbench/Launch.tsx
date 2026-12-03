import { useEffect, useRef, useState } from "react";
import { post, type TaskDetail, type TaskKey, taskUrl, useResource } from "./api";
import { Drawer, navigate, Notice } from "./ui";

type Preflight = { model?: string; connection_id?: string; evaluator_version?: string; product_version?: string } & (
  { valid: true; approval_token: string } | { valid: false; reason?: string }
);

export function LaunchDrawer({ open, selection, baseline, onClose }: {
  open: boolean; selection: TaskKey | null; baseline?: string; onClose: () => void;
}) {
  const [starting, setStarting] = useState(false);
  return <Drawer
    open={open}
    onClose={starting ? undefined : onClose}
    title={selection ? `执行评测 · ${selection.task_id} r${selection.revision}` : "执行评测"}
    subtitle="按任务初态新建隔离作品、会话与模块库。"
  >
    {selection ? <Configuration key={`${taskUrl(selection)}:${baseline ?? ""}`} selection={selection} baseline={baseline} onClose={onClose} setStarting={setStarting} />
      : <p>请先从左侧选择一个可运行的场景。</p>}
  </Drawer>;
}

function Configuration({ selection, baseline, onClose, setStarting }: {
  selection: TaskKey; baseline?: string; onClose: () => void; setStarting: (value: boolean) => void;
}) {
  const task = useResource<TaskDetail>(taskUrl(selection));
  const [preview, setPreview] = useState<Preflight>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState<"preview" | "start">();
  const pending = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const runnable = Boolean(task.data?.runnable);
  const payload = { ...selection, ...(baseline ? { baseline_id: baseline } : {}) };
  const scenario = task.data?.task.scenario;
  const approvalToken = preview?.valid ? preview.approval_token : undefined;

  async function perform(action: "preview" | "start") {
    if (pending.current || !runnable || (action === "start" && !approvalToken)) return;
    pending.current = true;
    setBusy(action);
    if (action === "start") setStarting(true);
    if (action === "preview") setPreview(undefined);
    setError(undefined);
    try {
      if (action === "preview") {
        const result = await post<Preflight>("/api/preflight", payload);
        if (result.valid && (typeof result.approval_token !== "string" || !result.approval_token)) {
          throw new Error("预检未返回启动凭证，请重新执行预检。");
        }
        setPreview(result);
      } else {
        const result = await post<{ run_id: string }>("/api/runs", { ...payload, approval_token: approvalToken });
        if (!result.run_id) throw new Error("服务没有返回运行 ID，请先查看运行档案。");
        if (mounted.current) {
          onClose();
          navigate({ library_id: selection.library_id, task_id: selection.task_id, revision: selection.revision, run_id: result.run_id });
        }
      }
    } catch (reason) {
      setPreview(undefined);
      setError(reason instanceof Error ? reason.message : String(reason));
    }
    finally {
      pending.current = false;
      setBusy(undefined);
      if (action === "start") setStarting(false);
    }
  }

  useEffect(() => {
    if (runnable) void perform("preview");
  }, [runnable]);

  return <div className="wb-stack">
    <Notice {...task} />
    <div className="wb-check-reason">
      <strong>{scenario?.title ?? selection.task_id}</strong>
      <p className="muted">{selection.library_id} / {selection.task_id} · r{selection.revision}</p>
      {scenario && <p>{scenario.description}</p>}
      {scenario && <p className="wb-env-line muted">
        {[
          scenario.environment?.entrypoint === "workspace_chat" || !scenario.environment?.entrypoint ? "写作台对话" : String(scenario.environment.entrypoint),
          "隔离作品与模块库",
          scenario.environment?.model === "online" || !scenario.environment?.model ? "在线模型" : String(scenario.environment.model),
        ].join(" · ")}
      </p>}
      {baseline && <p>对比基线 · <code>{baseline}</code></p>}
    </div>
    {!runnable && task.data && <p role="status" className="wb-error">不可运行 · {task.data.reason ?? "未配置 Runner 或此修订不受支持。"}</p>}
    <dl className="wb-meta">
      <dt>模型连接</dt><dd>{preview?.connection_id ?? "待预检"}</dd>
      <dt>实际模型</dt><dd>{preview?.model ?? "待预检"}</dd>
      <dt>后端代码摘要</dt><dd title={preview?.product_version}>{preview?.product_version?.slice(0, 12) ?? "待预检"}</dd>
      <dt>评测器版本</dt><dd>{preview?.evaluator_version ?? "待预检"}</dd>
    </dl>
    {preview && <p role="status" className={preview.valid ? undefined : "wb-error"}>{preview.valid ? "预检通过。确认后方可开始运行。" : preview.reason ?? "预检未通过。"}</p>}
    {error && <Notice error={error} />}
    <div className="wb-actions">
      <button type="button" disabled={!runnable || Boolean(busy)} onClick={() => void perform("preview")}>{busy === "preview" ? "预检中…" : "重新预检"}</button>
      <button type="button" className="wb-primary" disabled={!runnable || !approvalToken || Boolean(busy)} onClick={() => void perform("start")}>{busy === "start" ? "提交中…" : "开始运行"}</button>
    </div>
  </div>;
}
