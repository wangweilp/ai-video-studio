import { useEffect, useState } from "react";
import { api, ApiError } from "./api";
import type { ChatMessage, LastIds, StudioEvent, Summary } from "./types";

export function useProjectSummary(projectId: string, retry: number) {
  const [result, setResult] = useState<{ id: string; value: Summary }>();
  const [error, setError] = useState<{ id: string; value: ApiError }>();

  useEffect(() => {
    if (!projectId) return;
    const base = `/api/projects/${encodeURIComponent(projectId)}`;
    const controller = new AbortController();
    let loading = false;
    let dirty = false;

    async function load() {
      if (controller.signal.aborted) return;
      if (loading) {
        dirty = true;
        return;
      }
      loading = true;
      try {
        const value = await api<Summary>(`${base}/summary`, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setResult({ id: projectId, value });
          setError(undefined);
        }
      } catch (reason) {
        if (!controller.signal.aborted && reason instanceof ApiError) setError({ id: projectId, value: reason });
      } finally {
        loading = false;
        if (dirty) {
          dirty = false;
          void load();
        }
      }
    }

    void load();
    let timer: number | undefined;
    const source = new EventSource(`${base}/stream`);
    source.addEventListener("message", () => void load());
    source.addEventListener("open", () => {
      window.clearInterval(timer);
      timer = undefined;
    });
    source.addEventListener("error", () => {
      if (timer == null) timer = window.setInterval(() => void load(), 5000);
    });
    return () => {
      source.close();
      window.clearInterval(timer);
      controller.abort();
    };
  }, [projectId, retry]);

  return {
    summary: result?.id === projectId ? result.value : undefined,
    error: error?.id === projectId ? error.value : undefined,
  };
}

interface Logs {
  chat: ChatMessage[];
  events: StudioEvent[];
}

interface LogState extends Logs {
  id: string;
  cursors: LastIds;
}

const EMPTY: Logs = { chat: [], events: [] };

export function useProjectLogs(projectId: string, lastIds?: LastIds) {
  const [logs, setLogs] = useState<LogState>();
  const chatCursor = logs?.id === projectId ? logs.cursors.chat : 0;
  const eventsCursor = logs?.id === projectId ? logs.cursors.events : 0;
  const targetChat = lastIds?.chat || 0;
  const targetEvents = lastIds?.events || 0;

  useEffect(() => {
    if (!projectId || (chatCursor >= targetChat && eventsCursor >= targetEvents)) return;
    const controller = new AbortController();
    const base = `/api/projects/${encodeURIComponent(projectId)}`;
    const init = { signal: controller.signal };
    Promise.allSettled([
      chatCursor < targetChat ? api<{ chat: ChatMessage[] }>(`${base}/chat?since=${chatCursor}`, init) : undefined,
      eventsCursor < targetEvents ? api<{ events: StudioEvent[] }>(`${base}/events?since=${eventsCursor}`, init) : undefined,
    ]).then(([chat, events]) => {
      if (controller.signal.aborted) return;
      const nextChat = chat.status === "fulfilled" ? chat.value?.chat || [] : [];
      const nextEvents = events.status === "fulfilled" ? events.value?.events || [] : [];
      if (!nextChat.length && !nextEvents.length) return;
      setLogs((previous) => {
        const current = previous?.id === projectId ? previous : EMPTY;
        return {
          id: projectId,
          chat: [...current.chat, ...nextChat.filter((entry) => entry.id > chatCursor)].slice(-500),
          events: [...current.events, ...nextEvents.filter((entry) => entry.id > eventsCursor)].slice(-180),
          cursors: {
            chat: nextChat.at(-1)?.id ?? chatCursor,
            events: nextEvents.at(-1)?.id ?? eventsCursor,
          },
        };
      });
    });
    return () => controller.abort();
  }, [projectId, chatCursor, eventsCursor, targetChat, targetEvents]);

  return logs?.id === projectId ? logs : EMPTY;
}
