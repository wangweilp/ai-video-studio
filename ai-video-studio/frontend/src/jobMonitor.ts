import { useEffect, useState } from "react";
import { api } from "./api";
import type { Job } from "./types";

export function useJobMonitor(onToast: (message: string) => void) {
  const [job, setJob] = useState<Job>();
  const id = job?.id;
  const active = job?.status === "queued" || job?.status === "running";

  useEffect(() => {
    if (!id || !active) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function poll() {
      try {
        const { job } = await api<{ job: Job }>(`/api/jobs/${encodeURIComponent(id!)}`, { signal: controller.signal });
        if (!controller.signal.aborted) setJob(job);
      } catch (error) {
        if (!controller.signal.aborted) onToast((error as Error).message);
      }
      if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 1000);
    }
    timer = window.setTimeout(() => void poll(), 1000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [id, active, onToast]);

  return { job, setJob };
}
