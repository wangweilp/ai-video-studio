import { useState } from "react";
import type { Billing, BudgetMode, Execution, Quote } from "../types";

const BUDGET_NAMES: Record<BudgetMode, string> = {
  free_only: "仅免费模型", limited: "指定预算", unlimited: "不设上限",
  legacy_unlimited: "历史零预算（沿用无上限）",
};

const EXECUTION_LABELS: Record<string, string> = {
  provider: "模型", route: "执行方式", routes: "降级顺序", engine: "引擎", blend: "场景文件",
  scene: "场景", camera: "相机", start: "起始帧", end: "结束帧", fps: "帧率", res: "分辨率",
  mode: "模式", shot_id: "镜头", duration: "时长（秒）", movement_type: "运镜", references: "参考图",
  sequence_hash: "帧序列版本", output: "输出", path: "路径", sha256: "内容哈希",
  fallback_order: "降级顺序", candidates: "执行备选", available: "可用", details: "配置",
  requested: "指定路由", preferred: "首选引擎", blocker: "阻塞原因", actual_move: "实际运镜",
  node_map: "节点映射", h3: "H3 参数", render_engine: "渲染引擎",
  resolution: "分辨率", width: "宽", height: "高", samples: "采样", frames_dir: "帧目录",
  blend_version: "场景版本", frames_version: "帧版本", version: "输入版本", frame_source: "帧来源",
  reference: "参考图", first: "首帧", last: "尾帧", depth: "深度图", workflow: "H3 工作流",
  workflow_sha256: "H3 工作流哈希", message: "说明", reason: "原因",
  render_actual: "渲染器实测", device: "渲染设备", blender: "Blender 版本", submit_seconds: "提交秒数",
};

const ROUTES: Record<string, string> = {
  auto: "自动", h3: "H3", comfyui_local: "H3", blender25d: "Blender 2.5D", depth: "深度视差", depth_parallax: "深度视差",
  planar: "平面推拉", flat: "平面推拉", flat_pan: "平面推拉", still_motion: "平面推拉",
};

const money = (amount?: number | null) => amount == null ? "无上限" : `¥${amount.toFixed(2)}`;

function executionValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(executionValue).join(" → ");
  if (typeof value === "object" && value) {
    return Object.entries(value).map(([key, entry]) => `${EXECUTION_LABELS[key] || key} ${executionValue(entry)}`).join(" · ");
  }
  if (value === true) return "使用";
  if (value === false) return "未使用";
  return ROUTES[String(value)] || String(value ?? "—");
}

export function ExecutionDetails({ value }: { value?: Execution | Execution[] | string | null }) {
  if (!value) return null;
  if (typeof value === "string") return <span>{executionValue(value)}</span>;
  if (Array.isArray(value)) return <ol className="execution-list">
    {value.map((item, index) => <li key={index}><ExecutionDetails value={item} /></li>)}
  </ol>;
  return <dl className="execution-grid">
    {Object.entries(value).filter(([, entry]) => entry != null && entry !== "").map(([key, entry]) => (
      <div key={key}><dt>{EXECUTION_LABELS[key] || key}</dt><dd>{executionValue(entry)}</dd></div>
    ))}
  </dl>;
}

export function BudgetBalance({ value }: { value: Billing }) {
  return <div className="billing-balance">
    <strong>{BUDGET_NAMES[value.mode] || value.mode}</strong>
    <dl>
      <div><dt>已估算发生</dt><dd>{money(value.estimated_incurred ?? value.spent)}</dd></div>
      <div><dt>已预留</dt><dd>{money(value.reserved)}</dd></div>
      <div><dt>待核对</dt><dd>{money(value.pending_reconciliation)}</dd></div>
      <div><dt>可用金额</dt><dd>{money(value.available)}</dd></div>
    </dl>
    {value.mode === "legacy_unlimited" && <p className="hint">此项目创建时预算为 0，沿用旧版无上限规则。可在设置中明确选择仅免费、限定额度或无上限。</p>}
  </div>;
}

export default function QuoteCard({ quote, busy, overBudget, onApprove, onRefreshQuote, onOrders, onBudget }: {
  quote: Quote;
  busy: boolean;
  overBudget?: boolean;
  onApprove: (acceptUnresolved: boolean) => void;
  onRefreshQuote?: () => void;
  onOrders?: () => void;
  onBudget?: () => void;
}) {
  const unresolved = quote.unresolved_order_ids || [];
  const blocked = overBudget ?? quote.over_budget ?? false;
  return <QuoteForm key={quote.quote_id || `${quote.total}:${unresolved.join(",")}`} quote={quote}
    blocked={blocked} busy={busy} onApprove={onApprove} onRefreshQuote={onRefreshQuote} onOrders={onOrders} onBudget={onBudget} />;
}

function QuoteForm({ quote, blocked, busy, onApprove, onRefreshQuote, onOrders, onBudget }: {
  quote: Quote;
  blocked: boolean;
  busy: boolean;
  onApprove: (acceptUnresolved: boolean) => void;
  onRefreshQuote?: () => void;
  onOrders?: () => void;
  onBudget?: () => void;
}) {
  const [accepted, setAccepted] = useState(false);
  const unresolved = quote.unresolved_order_ids || [];
  const recovery = quote.recovery_order_ids || [];
  return (
    <div className={`pending-card ${quote.paid ? "paid" : "free"}`} aria-label="视频报价">
      <h4>{blocked ? "视频报价超出可用预算" : quote.paid ? "确认付费生成" : "确认免费生成"}</h4>
      <p>{quote.provider_name} · 合计约 <b>{money(quote.total)}</b></p>
      {quote.budget_mode && <BudgetBalance value={{
        mode: quote.budget_mode, budget: quote.budget || 0, spent: quote.spent || 0,
        reserved: quote.reserved || 0, pending_reconciliation: quote.pending_reconciliation || 0,
        available: quote.available ?? null, estimated_incurred: quote.estimated_incurred,
      }} />}
      {quote.items?.map((row) => <div className="quote" key={row.id}>
        <strong>{row.id}</strong> · {row.duration}s · {money(row.cost ?? row.quote?.estimated_cost ?? 0)}
        <ExecutionDetails value={row.execution} />
      </div>)}
      {!!recovery.length && <p className="callout warn">以下订单可继续回收结果，无需再次提交 {recovery.join("、")}</p>}
      {!!unresolved.length && <label className="callout warn quote-confirm">
        <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
        我已核对待确认订单 {unresolved.join("、")}，理解再次提交可能增加费用。
      </label>}
      <div className="row">
        {blocked && onBudget && <button className="btn small" type="button" onClick={onBudget}>调整预算</button>}
        {(unresolved.length > 0 || recovery.length > 0) && onOrders && <button className="btn small" type="button" onClick={onOrders}>查看订单</button>}
        {onRefreshQuote && <button className="btn small" type="button" disabled={busy} onClick={onRefreshQuote}>刷新报价</button>}
        <button className="btn primary" type="button" disabled={busy || blocked || (!!unresolved.length && !accepted)}
          onClick={() => onApprove(accepted)}>确认并开始生成</button>
      </div>
    </div>
  );
}
