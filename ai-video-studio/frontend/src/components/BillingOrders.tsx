import { useState } from "react";
import { api } from "../api";
import { useResource } from "../resource";
import { BudgetBalance } from "./QuoteCard";
import type { Billing } from "../types";

interface Order {
  id: string;
  shot_id: string;
  provider: string;
  remote_id?: string;
  approved?: number;
  reserved?: number;
  settled?: number;
  delivery_state: string;
  settlement_state: string;
  can_resume?: boolean;
  can_reconcile?: boolean;
}

interface BillingData extends Billing {
  orders: Order[];
}

const STATES: Record<string, string> = {
  reserved: "已预留", spent: "已估算发生", settled: "已记录", released: "已释放",
  pending: "待核对", reconciliation_required: "待核对", needs_reconciliation: "待核对",
  unknown: "待核对", pending_reconciliation: "待核对", submitted: "已提交",
  completed: "已完成", delivered: "已交付", failed: "失败", rejected: "被拒绝",
  cancelled: "已取消", ready: "结果已就绪", downloading: "下载中", linked: "已绑定",
  accepted: "远端已受理", submitting: "正在提交", remote_completed: "远端已完成",
  unknown_submission: "提交状态未知", closed: "已关闭", estimated: "已估算发生",
};
type Disposition = "charged" | "not_charged" | "attach";

export default function BillingOrders({ projectId, refreshKey, onRefresh, onToast, initial, title = "视频预算与订单" }: {
  projectId: string; refreshKey: string | number; onRefresh: () => void; onToast: (message: string) => void; initial?: Billing; title?: string;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/billing`;
  const { value, error } = useResource<BillingData>(base, refreshKey);
  const billing = value || initial;
  const [review, setReview] = useState<{ order: Order; disposition: Disposition }>();
  const [remoteId, setRemoteId] = useState("");
  const [busy, setBusy] = useState("");
  const [actionError, setActionError] = useState("");

  async function submit(order: Order, action: "resume" | "reconcile", body?: object) {
    setBusy(order.id);
    setActionError("");
    try {
      await api(`${base}/${encodeURIComponent(order.id)}/${action}`, {
        method: "POST", body: body && JSON.stringify(body),
      });
      setReview(undefined);
      onToast(action === "resume" ? "已提交取回远端结果任务" : "订单核对已更新");
      onRefresh();
    } catch (error) {
      setActionError((error as Error).message);
      onRefresh();
    } finally {
      setBusy("");
    }
  }

  return <div className="panel settings-section" id={title === "视频预算与订单" ? "billing-orders" : undefined}>
    <div className="panel-head"><h3>{title}</h3></div>
    {billing && <BudgetBalance value={billing} />}
    {error && <p className="callout warn" role="alert">{error}</p>}
    {actionError && <p className="callout warn" role="alert">{actionError}</p>}
    {value?.orders.length === 0 && <p className="hint">当前没有付费订单。</p>}
    {value?.orders.map((order) => {
      const reconcile = order.can_reconcile ?? ["pending", "reconciliation_required", "needs_reconciliation", "pending_reconciliation", "unknown"].includes(order.settlement_state);
      const resume = order.can_resume ?? (!!order.remote_id && !["delivered", "completed", "cancelled", "rejected"].includes(order.delivery_state));
      return <div className="billing-order" key={order.id}>
        <div><strong>{order.shot_id} · {order.provider}</strong> <span className="hint">订单 {order.id}</span></div>
        <div>{STATES[order.delivery_state] || order.delivery_state} · {STATES[order.settlement_state] || order.settlement_state}</div>
        <div className="hint">批准 ¥{Number(order.approved || 0).toFixed(2)} · 预留 ¥{Number(order.reserved || 0).toFixed(2)}
          {order.remote_id && ` · 远端编号 ${order.remote_id}`}</div>
        <div className="row">
          {resume && <button className="btn small" type="button" disabled={!!busy}
            onClick={() => void submit(order, "resume")}>取回远端结果</button>}
          {reconcile && <button className="btn small" type="button" disabled={!!busy}
            onClick={() => { setRemoteId(""); setReview({ order, disposition: order.remote_id ? "charged" : "attach" }); }}>核对订单</button>}
        </div>
        {review?.order.id === order.id && <form className="callout warn" onSubmit={(e) => {
          e.preventDefault();
          void submit(order, "reconcile", { confirm: true, disposition: review.disposition,
            remote_id: review.disposition === "attach" ? remoteId.trim() : undefined });
        }}>
          <label>服务商订单核对
            <select value={review.disposition} onChange={(e) => setReview({ order, disposition: e.target.value as Disposition })}>
              <option value="attach">绑定已存在的远端订单编号</option>
              <option value="charged">已产生费用</option>
              <option value="not_charged">确认未产生费用</option>
            </select>
          </label>
          {review.disposition === "attach" && <label>远端编号<input required value={remoteId} onChange={(e) => setRemoteId(e.target.value)} /></label>}
          <p className="hint">请根据服务商订单记录确认。</p>
          <div className="row">
            <button className="btn primary" type="submit" disabled={!!busy}>确认核对结果</button>
            <button className="btn" type="button" onClick={() => setReview(undefined)}>取消核对</button>
          </div>
        </form>}
      </div>;
    })}
  </div>;
}
