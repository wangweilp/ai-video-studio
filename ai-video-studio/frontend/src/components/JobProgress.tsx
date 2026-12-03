import { useState } from "react";
import { api } from "../api";
import { useOpenExecution } from "../executionContext";
import type { Job } from "../types";

const ACTIVE = new Set(["queued", "running"]);
const STATUS: Record<string, string> = {
  queued: "排队中", running: "运行中", done: "已完成", failed: "失败",
  interrupted: "已中断", cancelled: "已取消", resumed: "已恢复",
};

export function jobStatusLabel(status: string): string {
  return STATUS[status] || status;
}

export function isActiveJob(job?: Job): boolean {
  return !!job && ACTIVE.has(job.status);
}

export default function JobProgress({ job, onRefresh, onToast }: {
  job: Job;
  onRefresh: () => void;
  onToast: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const openExecution = useOpenExecution();
  async function action(name: "cancel" | "resume") {
    setBusy(true);
    try {
      await api(`/api/jobs/${encodeURIComponent(job.id)}/${name}`, { method: "POST" });
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="job-progress" aria-live="polite">
      <span><strong>{jobStatusLabel(job.status)}</strong> · {job.message || job.stage || job.kind}
        {job.error ? ` · ${job.error}` : ""}</span>
      {openExecution && <button className="btn small" type="button" onClick={() => openExecution({ jobId: job.id })}>查看执行</button>}
      {isActiveJob(job) && (
        <>
          <progress aria-label="任务进度" value={Math.max(0, Math.min(1, job.progress || 0))} max={1} />
          <button className="btn small" type="button" disabled={busy} onClick={() => void action("cancel")}>取消</button>
        </>
      )}
      {(job.resumable || (job.resumable == null && job.status === "interrupted")) && (
        <button className="btn small" type="button" disabled={busy} onClick={() => void action("resume")}>恢复</button>
      )}
    </div>
  );
}
