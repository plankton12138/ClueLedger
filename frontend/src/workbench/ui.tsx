import type { ComponentProps, ReactNode } from "react";
import * as RadixTabs from "@radix-ui/react-tabs";
import { type RunMetrics, type TaskKey, url } from "./api";

export function SearchLink({ to, onClick, ...props }: ComponentProps<"a"> & { to: object }) {
  const href = url(window.location.pathname, to);
  return <a {...props} href={href} onClick={event => {
    onClick?.(event);
    if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(to);
  }} />;
}

export function navigate(to: object, replace = false) {
  const href = url(window.location.pathname, to);
  if (href === window.location.pathname + window.location.search) return;
  if (replace) window.history.replaceState(null, "", href);
  else window.history.pushState(null, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

export function taskKey(params: URLSearchParams): TaskKey | null {
  const library_id = params.get("library_id");
  const task_id = params.get("task_id");
  const revision = params.get("revision");
  if (!library_id || !task_id || !revision || !/^[1-9][0-9]*$/.test(revision) || !Number.isSafeInteger(Number(revision))) return null;
  return { library_id, task_id, revision: Number(revision) };
}

export function Data({ value }: { value: unknown }) {
  if (value == null) return <p className="muted">未记录</p>;
  if (value === "" || (typeof value === "object" && !Object.keys(value).length)) return <p className="muted">已记录为空</p>;
  return <pre>{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>;
}

export function Notice({ error, loading }: { error?: string; loading?: boolean }) {
  return error ? <p className="wb-error" role="alert">{error}</p> : loading ? <p role="status" className="muted">正在读取…</p> : null;
}

const labels: Record<string, string> = {
  not_started: "未启动", running: "执行中", completed: "已完成", failed: "执行失败",
  cancelled: "已中止", unknown: "未知", pending: "待人工复核", reviewed: "已复核",
  not_applicable: "不适用", partial: "部分复核", blocked: "缺少证据", pass: "通过",
  fail: "失败", inconclusive: "待定", invalid: "运行无效", not_run: "未执行",
  open: "待修改", fixed: "已修复·待验证", verified: "复跑已验证", regraded: "重判已修正",
  product: "产品 / Agent", evaluator: "评测器 / 取证", env: "环境 / 模型",
};

export function stateLabel(value?: string | null) {
  return value ? labels[value] ?? value : "未记录";
}

export function Verdict({ value }: { value?: string | null }) {
  return <span className="badge" data-verdict={value ?? undefined}>{stateLabel(value)}</span>;
}

export function displayDate(at?: string | null) {
  return at && Number.isFinite(Date.parse(at)) ? new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hourCycle: "h23", timeZoneName: "shortOffset",
  }).format(new Date(at)) : "时间未记录";
}

export function Drawer({ title, subtitle, open, onClose, children, footer }: {
  title: string; subtitle?: string; open: boolean; onClose?: () => void; children: ReactNode; footer?: ReactNode;
}) {
  if (!open) return null;
  return <div className="wb-backdrop" onClick={event => { if (event.target === event.currentTarget) onClose?.(); }}>
    <div className="wb-drawer" role="dialog" aria-label={title}>
      <div className="wb-drawer-head">
        <div><h2>{title}</h2>{subtitle && <small className="muted">{subtitle}</small>}</div>
        <button type="button" className="wb-ghost" onClick={onClose} disabled={!onClose} aria-label="关闭">✕</button>
      </div>
      <div className="wb-drawer-body">{children}</div>
      {footer && <div className="wb-drawer-foot">{footer}</div>}
    </div>
  </div>;
}

export function Card({ title, hint, actions, children }: {
  title: string; hint?: string; actions?: ReactNode; children: ReactNode;
}) {
  return <section className="wb-card" aria-label={title}>
    <div className="wb-card-head">
      <div><h2>{title}</h2>{hint && <p className="muted">{hint}</p>}</div>
      {actions}
    </div>
    <div className="wb-card-body">{children}</div>
  </section>;
}

export function formatDuration(ms?: number | null, fallback = "未记录") {
  if (ms == null || !Number.isFinite(ms)) return fallback;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const mins = Math.floor(ms / 60_000);
  const secs = Math.round((ms % 60_000) / 1000);
  return secs === 60 ? `${mins + 1}m 0s` : `${mins}m ${secs}s`;
}

export function formatTokens(count?: number | null, partial = false, fallback = "未记录") {
  if (count == null || !Number.isFinite(count)) return fallback;
  const formatted = Math.round(count).toLocaleString("en-US");
  return partial ? `${formatted} (部分)` : formatted;
}

export function formatPercent(rate?: number | null, fallback = "未记录") {
  if (rate == null || !Number.isFinite(rate)) return fallback;
  const pct = Math.round(rate * 1000) / 10;
  return `${Number.isInteger(pct) ? pct.toFixed(0) : pct.toFixed(1)}%`;
}

export function formatShortVersion(version?: string | null, fallback = "—") {
  return version ? version.slice(0, 12) : fallback;
}

export function formatContextCell(
  metrics?: Pick<RunMetrics, "peak_context_tokens" | "peak_context_ratio"> | null,
  fallback = "—",
) {
  if (metrics?.peak_context_tokens == null || !Number.isFinite(metrics.peak_context_tokens)) {
    return fallback;
  }
  const tokens = formatTokens(metrics.peak_context_tokens, false, fallback);
  if (metrics.peak_context_ratio == null || !Number.isFinite(metrics.peak_context_ratio)) {
    return tokens;
  }
  return `${tokens} (${formatPercent(metrics.peak_context_ratio, fallback)})`;
}

type MetricSpec = {
  label: string;
  format: (value: number | null | undefined, fallback?: string) => string;
  formatDelta: (delta: number) => string;
  polarity: "lower" | "higher" | "neutral";
};

const integerFormat = (v: number | null | undefined, fallback = "—") => (v == null || !Number.isFinite(v) ? fallback : String(v));
const signed = (delta: number, body: string) => (delta > 0 ? `+${body}` : delta < 0 ? `-${body}` : "0");

export const METRIC_SPECS: Record<string, MetricSpec> = {
  duration_ms: {
    label: "总耗时",
    format: (v, fb = "—") => formatDuration(v, fb),
    formatDelta: d => signed(d, formatDuration(Math.abs(d), "0 ms")),
    polarity: "lower",
  },
  model_duration_ms: {
    label: "模型耗时",
    format: (v, fb = "—") => formatDuration(v, fb),
    formatDelta: d => signed(d, formatDuration(Math.abs(d), "0 ms")),
    polarity: "lower",
  },
  tool_duration_ms: {
    label: "工具耗时",
    format: (v, fb = "—") => formatDuration(v, fb),
    formatDelta: d => signed(d, formatDuration(Math.abs(d), "0 ms")),
    polarity: "lower",
  },
  total_tokens: {
    label: "总 Token",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "lower",
  },
  input_tokens: {
    label: "输入 Token",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "lower",
  },
  output_tokens: {
    label: "输出 Token",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "lower",
  },
  peak_context_tokens: {
    label: "峰值上下文",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "lower",
  },
  final_context_tokens: {
    label: "收尾上下文",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "lower",
  },
  peak_context_ratio: {
    label: "上下文占比",
    format: (v, fb = "—") => formatPercent(v, fb),
    formatDelta: d => {
      if (d === 0) return "0%";
      const pct = Math.round(Math.abs(d) * 1000) / 10;
      return `${d > 0 ? "+" : "-"}${Number.isInteger(pct) ? pct.toFixed(0) : pct.toFixed(1)}%`;
    },
    polarity: "lower",
  },
  context_trimmed_count: {
    label: "上下文裁剪",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "lower",
  },
  cache_read_tokens: {
    label: "缓存读取",
    format: (v, fb = "—") => formatTokens(v, false, fb),
    formatDelta: d => signed(d, formatTokens(Math.abs(d), false, "0")),
    polarity: "neutral",
  },
  turns: {
    label: "回合数",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "lower",
  },
  model_requests: {
    label: "模型请求",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "neutral",
  },
  model_retries: {
    label: "模型重试",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "lower",
  },
  tool_calls_total: {
    label: "工具调用",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "neutral",
  },
  tool_retries: {
    label: "工具重试",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "lower",
  },
  tool_success_rate: {
    label: "工具成功率",
    format: (v, fb = "—") => formatPercent(v, fb),
    formatDelta: d => {
      if (d === 0) return "0%";
      const pct = Math.round(Math.abs(d) * 1000) / 10;
      return `${d > 0 ? "+" : "-"}${Number.isInteger(pct) ? pct.toFixed(0) : pct.toFixed(1)}%`;
    },
    polarity: "higher",
  },
  gate_blocked_count: {
    label: "门控拦截",
    format: integerFormat,
    formatDelta: d => signed(d, String(Math.abs(d))),
    polarity: "lower",
  },
};

export function metricDeltaTone(metric: string, delta: number | null | undefined): "good" | "bad" | "neutral" {
  if (delta == null || !Number.isFinite(delta) || delta === 0) return "neutral";
  const polarity = METRIC_SPECS[metric]?.polarity ?? "neutral";
  if (polarity === "lower") return delta < 0 ? "good" : "bad";
  if (polarity === "higher") return delta > 0 ? "good" : "bad";
  return "neutral";
}

export function MetricDiffPills({ diffs, metrics }: {
  diffs: { metric: string; baseline: number | null; current: number | null; delta: number | null }[];
  metrics?: string[];
}) {
  const rows = metrics ? diffs.filter(row => metrics.includes(row.metric)) : diffs;
  const visible = rows.filter(row => row.baseline != null || row.current != null);
  if (!visible.length) return null;
  return <div className="wb-diff-pills">
    {visible.map(row => {
      const spec = METRIC_SPECS[row.metric];
      const label = spec?.label ?? row.metric;
      const baseText = spec ? spec.format(row.baseline) : String(row.baseline ?? "—");
      const currText = spec ? spec.format(row.current) : String(row.current ?? "—");
      const deltaText = row.delta != null && spec ? spec.formatDelta(row.delta) : row.delta != null ? String(row.delta) : null;
      const tone = metricDeltaTone(row.metric, row.delta);
      return <span key={row.metric} className={`wb-diff-pill wb-tone-${tone}`}>
        <span className="muted">{label}</span>
        <span>{baseText} → {currText}</span>
        {deltaText !== null && <strong>({deltaText})</strong>}
      </span>;
    })}
  </div>;
}

export function WorkbenchTabs({
  value,
  onValueChange,
  label,
  tabs,
}: {
  value: string;
  onValueChange: (value: string) => void;
  label: string;
  tabs: { id: string; label: string; badge?: string | number; content: ReactNode }[];
}) {
  return <RadixTabs.Root value={value} onValueChange={onValueChange} className="wb-tabs-root">
    <RadixTabs.List className="wb-tablist" aria-label={label}>
      {tabs.map(tab => <RadixTabs.Trigger key={tab.id} value={tab.id} className="wb-tab">
        <span>{tab.label}</span>
        {tab.badge !== undefined && <span className="wb-tab-badge">{tab.badge}</span>}
      </RadixTabs.Trigger>)}
    </RadixTabs.List>
    {tabs.map(tab => <RadixTabs.Content key={tab.id} value={tab.id} className="wb-tabpanel">
      {tab.content}
    </RadixTabs.Content>)}
  </RadixTabs.Root>;
}
