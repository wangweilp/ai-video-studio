import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { mergeExecutionEvents, type ExecutionSnapshot } from "./execution";

type Connection = "connecting" | "live" | "reconnecting" | "finished";

export function useExecutionTrace(jobId: string, refreshKey: string) {
  const [snapshot, setSnapshot] = useState<ExecutionSnapshot>();
  const [error, setError] = useState("");
  const [connection, setConnection] = useState<Connection>("connecting");
  const cursorRef = useRef({ jobId: "", id: 0 });

  useEffect(() => {
    let cursor = cursorRef.current.jobId === jobId ? cursorRef.current.id : 0;
    let source: EventSource | undefined;
    let timer: number | undefined;
    const abort = new AbortController();
    const base = `/api/jobs/${encodeURIComponent(jobId)}/execution`;

    function apply(next: ExecutionSnapshot) {
      if (abort.signal.aborted || next.job?.id !== jobId) return;
      cursor = Math.max(cursor, next.last_id || 0, ...next.events.map((event) => event.id));
      cursorRef.current = { jobId, id: cursor };
      setSnapshot((previous) => {
        const current = previous?.job.id === jobId ? previous : undefined;
        return {
          ...current,
          ...next,
          last_id: cursor,
          events: mergeExecutionEvents(current?.events || [], next.events || []),
        };
      });
      setError("");
    }

    function close() {
      source?.close();
      source = undefined;
    }

    async function sync() {
      if (abort.signal.aborted) return;
      try {
        const before = cursor;
        const next = await api<ExecutionSnapshot>(`${base}?since=${cursor}`, { signal: abort.signal });
        if (abort.signal.aborted) return;
        apply(next);
        if (next.has_more && cursor > before) {
          void sync();
          return;
        }
        if (next.job.status !== "running" && next.job.status !== "queued") {
          setConnection("finished");
          return;
        }
        connect();
      } catch (error) {
        if (abort.signal.aborted) return;
        setError((error as Error).message);
        if (error instanceof ApiError && error.status === 404) {
          setConnection("finished");
          return;
        }
        setConnection("reconnecting");
        timer = window.setTimeout(() => void sync(), 3500);
      }
    }

    function connect() {
      if (abort.signal.aborted) return;
      close();
      source = new EventSource(`${base}/stream?since=${cursor}`);
      source.addEventListener("open", () => setConnection("live"));
      source.addEventListener("message", (event) => {
        try {
          const next = JSON.parse(event.data) as ExecutionSnapshot;
          apply(next);
          if (next.job?.id === jobId && !next.has_more && next.job.status !== "running" && next.job.status !== "queued") {
            close();
            setConnection("finished");
          }
        } catch {
          // Keep the last valid cursor, so a reconnect can recover missed events.
        }
      });
      source.addEventListener("error", () => {
        if (abort.signal.aborted || !source) return;
        close();
        setConnection("reconnecting");
        timer = window.setTimeout(() => void sync(), 2500);
      });
    }

    void sync();
    return () => {
      abort.abort();
      close();
      window.clearTimeout(timer);
    };
  }, [jobId, refreshKey]);

  return { snapshot, connection, error };
}
