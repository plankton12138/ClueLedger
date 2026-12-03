import { useCallback, useEffect, useRef, useState } from "react";

export type TaskKey = { library_id: string; task_id: string; revision: number };
export type TaskRow = TaskKey & { title: string };
export type Rule = Record<string, unknown>;
export type Grader = { checkpoint: { case: string; step: string }; role: string; evidence: string[]; rule: Rule };
export type Task = {
  schema_version: number;
  scenario: {
    id: string; revision: number; title: string; description: string; risks?: string[];
    environment: Rule; messages: Record<string, string>;
    cases: Record<string, { title: string; fixture: Rule; steps: { id: string; message: string }[] }>;
  };
  code_graders: Record<string, Grader>;
  llm_graders: Record<string, Grader>;
};
export type EvaluationDimensions = {
  version: number;
  dimensions: { id: string; label: string }[];
  check_dimensions: Record<string, string>;
};
export type TaskDetail = {
  task: Task; revisions: number[]; runnable: boolean; reason?: string;
  evaluation_dimensions?: EvaluationDimensions;
};
export type Page<T> = { items: T[]; has_more: boolean };
export type TaskPage = Page<TaskRow> & { libraries: string[] };
export type ToolMetrics = {
  name: string;
  total: number;
  succeeded: number;
  failed: number;
  retries: number;
  error_codes: string[];
};
export type ContextBreakdown = {
  system_tokens?: number;
  tool_tokens?: number;
  message_tokens?: number;
  protocol_tokens?: number;
};

export type RunMetrics = {
  duration_ms: number | null;
  model_duration_ms: number | null;
  tool_duration_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number | null;
  cache_read_tokens: number | null;
  usage_partial: boolean;
  peak_context_tokens?: number | null;
  final_context_tokens?: number | null;
  context_window_tokens?: number | null;
  input_limit_tokens?: number | null;
  peak_context_ratio?: number | null;
  context_breakdown?: ContextBreakdown | null;
  context_trimmed_count?: number;
  turns: number;
  model_requests: number;
  model_retries: number;
  tool_calls_total: number;
  tool_calls_succeeded: number;
  tool_calls_failed: number;
  tool_success_rate: number | null;
  tool_retries: number;
  gate_blocked_count: number;
  by_tool: ToolMetrics[];
};
export type MetricDiff = {
  metric: string;
  baseline: number | null;
  current: number | null;
  delta: number | null;
};
export type LiveSummary = {
  phase: string;
  phase_label: string;
  current_activity: string;
  elapsed_ms: number;
  started_at?: string | null;
  cancel_requested: boolean;
  log_count: number;
  last_seq: number;
  done: boolean;
};
export type LiveLogEntry = {
  seq: number;
  at?: string | null;
  elapsed_ms: number;
  level: "info" | "warn" | "error";
  kind: string;
  title: string;
  preview?: string | null;
  meta?: Record<string, unknown>;
};
export type Run = {
  run_id: string; kind: "task" | "regression"; task?: TaskKey | null;
  title?: string | null; started_at?: string | null; execution_status: string;
  verdict?: string | null; model?: string | null; turn_id?: string | null;
  review_status?: string | null; baseline_id?: string | null;
  product_version?: string | null; metrics?: RunMetrics | null;
  live?: LiveSummary | null;
};
export type RunPage = Page<Run> & { default_run_id?: string | null };
export type Check = {
  check_id: string; case_id?: string; step_id?: string; role?: string; verdict: string;
  reason: string; evidence_refs: string[]; trace_refs?: string[]; judge?: Rule;
};
export type Report = { verdict: string; checks: Check[] };
export type Milestone = { at?: string | null; type: string; summary: string; trace_refs?: string[] };
export type RunDetail = {
  run: Run; report: Report | null; review_status: string; evidence_sha256?: string;
  review_inputs: Record<string, { rule: Rule; evidence_refs: string[] }>;
  milestones: Milestone[]; baseline_id?: string | null;
  product_version?: string | null; metrics?: RunMetrics | null;
  live?: LiveSummary | null;
  evidence_versions: string[]; evidence_version?: string;
  report_versions: string[]; report_version?: string; available_evidence: string[];
};
export type EvidencePayload = Rule & {
  workspace_texts?: Record<string, string>;
  structure_text?: string;
  prose_text?: string;
  assistant_reply?: string;
};
export type TraceArchive = { events: import("../components/trace/types").TraceEvent[]; details: Record<string, Rule> };
export type Comparison = {
  baseline: Run; current: Run;
  differences: { field: string; baseline: unknown; current: unknown }[];
  expected_changes?: { field: string; baseline: unknown; current: unknown }[];
  check_diffs?: { check_id: string; baseline?: string | null; current?: string | null; role?: string | null }[];
  metric_diffs?: MetricDiff[];
  comparable: boolean;
};
export type VersionItem = {
  version: string;
  short_version: string;
  run_count: number;
  task_count: number;
  models: string[];
  latest_at?: string | null;
};
export type VersionsResponse = { items: VersionItem[] };
export type VersionSide = {
  total: number;
  pass: number;
  fail: number;
  inconclusive: number;
  invalid: number;
  pending_review: number;
  run_ids: string[];
  metrics: Record<string, number | null>;
};
export type VersionCheckSummary = {
  check_id: string;
  baseline: Record<string, number>;
  current: Record<string, number>;
};
export type VersionTaskCompare = {
  task: TaskKey;
  title: string;
  baseline: VersionSide;
  current: VersionSide;
  metric_diffs: MetricDiff[];
  check_summary: VersionCheckSummary[];
};
export type VersionComparison = {
  baseline_version: string;
  current_version: string;
  model: string | null;
  summary: {
    task_count: number;
    baseline: VersionSide;
    current: VersionSide;
    metric_diffs: MetricDiff[];
  };
  tasks: VersionTaskCompare[];
};
export type Issue = {
  id: string; title: string; category: "product" | "evaluator" | "env";
  status: "open" | "fixed" | "verified" | "regraded";
  found_run_id?: string | null; found_node?: string;
  decision?: string; verify_run_id?: string | null; verify_summary?: string;
  created_at?: string; updated_at?: string;
};
export const PAGE_SIZE = 50;

export function runUrl(id: string, suffix = "") {
  return `/api/runs/${encodeURIComponent(id)}${suffix}`;
}

export function url(path: string, params: object = {}) {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value != null && value !== "") query.set(name, String(value));
  }
  return query.size ? `${path}?${query}` : path;
}

export function taskUrl(key: TaskKey) {
  return `/api/tasks/${encodeURIComponent(key.library_id)}/${encodeURIComponent(key.task_id)}/${key.revision}`;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, { credentials: "same-origin", mode: "same-origin", cache: "no-store", ...options });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const reason = payload?.detail ?? payload?.reason ?? payload?.error;
    throw new Error(typeof reason === "string" ? reason : reason?.why ?? `请求失败（HTTP ${response.status}）`);
  }
  return response.json() as Promise<T>;
}

export function post<T>(path: string, body: object) {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Workbench-Intent": "local" },
    body: JSON.stringify(body),
  });
}

export function patch<T>(path: string, body: object) {
  return request<T>(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", "X-Workbench-Intent": "local" },
    body: JSON.stringify(body),
  });
}

export function useResource<T>(path: string | null, { keepDataOnError = false, refreshKey }: { keepDataOnError?: boolean; refreshKey?: string } = {}) {
  const [loaded, setLoaded] = useState<{ path: string; data?: T; error?: string; failures?: number }>();
  const [generation, refresh] = useState(0);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    request<T>(path, { signal: controller.signal }).then(
      data => { if (!controller.signal.aborted) setLoaded({ path, data }); },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const message = error instanceof Error ? error.message : String(error);
        setLoaded(previous => {
          const sameResource = previous?.path === path ? previous : undefined;
          return {
            path, error: message, data: keepDataOnError ? sameResource?.data : undefined,
            failures: (sameResource?.failures ?? 0) + 1,
          };
        });
      },
    );
    return () => controller.abort();
  }, [path, generation, keepDataOnError, refreshKey]);
  const reload = useCallback(() => refresh(g => g + 1), []);
  const accept = useCallback((data: T) => { if (path) setLoaded({ path, data }); }, [path]);
  return { ...(loaded?.path === path ? loaded : undefined), loading: Boolean(path && loaded?.path !== path), refresh: reload, accept };
}

export type StreamStatus = "idle" | "connecting" | "open" | "fallback" | "done";

export function useRunStream(runId: string, enabled: boolean, onDone?: () => void) {
  const [state, setState] = useState<{
    runId: string;
    status: StreamStatus;
    live: LiveSummary | null;
    metrics: RunMetrics | null;
    milestones: Milestone[] | null;
    logs: LiveLogEntry[];
  }>({ runId, status: "idle", live: null, metrics: null, milestones: null, logs: [] });

  const onDoneRef = useRef(onDone);
  onDoneRef.current = onDone;

  useEffect(() => {
    setState(prev => (prev.runId === runId ? prev : {
      runId, status: "idle", live: null, metrics: null, milestones: null, logs: [],
    }));
  }, [runId]);

  useEffect(() => {
    if (!enabled) return;
    if (typeof EventSource === "undefined") {
      setState(prev => ({ ...prev, runId, status: "fallback" }));
      return;
    }

    let closed = false;
    setState(prev => ({ ...prev, runId, status: "connecting" }));
    const source = new EventSource(runUrl(runId, "/stream"));

    const applyState = (raw: string, nextStatus: StreamStatus) => {
      try {
        const parsed = JSON.parse(raw) as {
          live?: LiveSummary | null;
          metrics?: RunMetrics | null;
          milestones?: Milestone[] | null;
        };
        if (closed) return;
        setState(prev => ({
          ...prev,
          runId,
          status: nextStatus,
          live: parsed.live !== undefined ? parsed.live : prev.live,
          metrics: parsed.metrics !== undefined ? parsed.metrics : prev.metrics,
          milestones: parsed.milestones !== undefined ? parsed.milestones : prev.milestones,
        }));
      } catch {
        // Ignore malformed SSE payload
      }
    };

    source.onopen = () => {
      if (!closed) setState(prev => (prev.status === "done" ? prev : { ...prev, runId, status: "open" }));
    };
    source.addEventListener("snapshot", event => applyState((event as MessageEvent<string>).data, "open"));
    source.addEventListener("state", event => applyState((event as MessageEvent<string>).data, "open"));
    source.addEventListener("log", event => {
      try {
        const entry = JSON.parse((event as MessageEvent<string>).data) as LiveLogEntry;
        if (closed || typeof entry?.seq !== "number") return;
        setState(prev => {
          if (prev.logs.some(item => item.seq === entry.seq)) return prev;
          const nextLogs = [...prev.logs, entry];
          return {
            ...prev,
            runId,
            status: "open",
            logs: nextLogs.length > 500 ? nextLogs.slice(-500) : nextLogs,
          };
        });
      } catch {
        // Ignore malformed log frame
      }
    });
    source.addEventListener("done", event => {
      applyState((event as MessageEvent<string>).data, "done");
      closed = true;
      source.close();
      onDoneRef.current?.();
    });
    source.onerror = () => {
      if (closed) return;
      closed = true;
      source.close();
      setState(prev => (prev.status === "done" ? prev : { ...prev, runId, status: "fallback" }));
    };

    return () => {
      closed = true;
      source.close();
    };
  }, [runId, enabled]);

  if (state.runId !== runId) {
    return { status: "idle" as StreamStatus, live: null, metrics: null, milestones: null, logs: [] as LiveLogEntry[] };
  }
  return state;
}
