import { useState } from "react";
import { api, ApiError } from "../api";
import QuoteCard from "./QuoteCard";
import type { ProjectNavigate, Quote } from "../types";

export default function ShotRegenerate({ projectId, shotId, disabled, onRefresh, onToast, navigate }: {
  projectId: string;
  shotId: string;
  disabled: boolean;
  onRefresh: () => void;
  onToast: (message: string) => void;
  navigate: ProjectNavigate;
}) {
  const [quote, setQuote] = useState<Quote>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(confirm: boolean, accept_unresolved = false) {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ quote?: Quote }>(`/api/projects/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/regenerate`, {
        method: "POST",
        body: JSON.stringify({ confirm, quote_id: confirm ? quote?.quote_id : undefined, accept_unresolved }),
      });
      if (result.quote) setQuote(result.quote);
      else if (confirm) {
        setQuote(undefined);
        onToast(`${shotId} 的返工任务已提交`);
        onRefresh();
      }
    } catch (error) {
      if (error instanceof ApiError && error.data?.quote && "total" in error.data.quote) setQuote(error.data.quote);
      setError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    {!quote && <button className="btn small" type="button" disabled={disabled || busy}
      aria-label={`重新生成镜头 ${shotId}`} onClick={() => void submit(false)}>重新生成这一镜</button>}
    {error && <p className="callout warn" role="alert">{error}</p>}
    {quote && <div className="shot-quote">
      <QuoteCard quote={quote} busy={disabled || busy} onApprove={(accept) => void submit(true, accept)}
        onRefreshQuote={() => void submit(false)}
        onOrders={() => navigate("settings", "billing-orders")} onBudget={() => navigate("settings", "project-settings")} />
      <button type="button" className="btn small" onClick={() => setQuote(undefined)}>关闭此镜报价</button>
    </div>}
  </>;
}
