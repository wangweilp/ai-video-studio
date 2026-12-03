import type { Job } from "./types";

export interface ExecutionEvent {
  id: number;
  job_id: string;
  project_id?: string | null;
  ts: string;
  step: string;
  message?: string;
  attempt_id?: string | number;
  provider?: string;
  tool?: string;
  stage?: string;
  shot_id?: string;
  task_id?: string;
  frame_id?: string;
  frame?: number;
  total?: number;
  completed?: number;
  url?: string;
  [key: string]: unknown;
}

export interface ExecutionArtifact {
  id: string;
  kind: string;
  url?: string;
  path?: string;
  output_path?: string;
  artifact_hash?: string;
  output_version?: string;
  available?: boolean;
  name?: string;
  sha256?: string;
  version?: string;
  frame?: number;
  total?: number;
  mime?: string;
  [key: string]: unknown;
}

export interface ExecutionAttempt {
  id: string | number;
  kind?: "job" | "tool";
  job_id?: string;
  attempt_id?: string;
  metadata?: Record<string, unknown>;
  attempt_no?: number;
  started_at?: string;
  finished_at?: string;
  status?: string;
  provider?: string;
  tool?: string;
}

export interface ExecutionSnapshot {
  job: Job & Record<string, unknown>;
  events: ExecutionEvent[];
  last_id: number;
  has_more?: boolean;
  attempts?: ExecutionAttempt[];
  artifacts?: ExecutionArtifact[];
}

export interface ExecutionFilter {
  stage?: string;
  shotId?: string;
  taskId?: string;
  kind?: string;
  status?: string;
}

export type ExecutionTarget = ExecutionFilter & { jobId?: string };

export function mergeExecutionEvents(previous: ExecutionEvent[], next: ExecutionEvent[]) {
  if (!next.length) return previous;
  const unique = new Map<number, ExecutionEvent>();
  for (const event of [...previous, ...next]) {
    if (Number.isSafeInteger(event.id) && event.id > 0) unique.set(event.id, event);
  }
  return [...unique.values()].sort((a, b) => a.id - b.id);
}

export function executionQuery(filter: ExecutionFilter, before?: number) {
  const query = new URLSearchParams({ limit: "30" });
  for (const [key, value] of Object.entries({
    stage: filter.stage, shot_id: filter.shotId, task_id: filter.taskId,
    kind: filter.kind, status: filter.status, before,
  })) {
    if (value) query.set(key, String(value));
  }
  return query.toString();
}

export function executionMediaUrl(value?: string | null) {
  if (!value || !value.startsWith("/api/") || value.includes("\\")) return undefined;
  try {
    const url = new URL(value, window.location.origin);
    if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/")) return undefined;
    return url.pathname + url.search;
  } catch {
    return undefined;
  }
}

export function formatElapsed(start?: string | null, end?: string | null, now = Date.now()) {
  if (!start) return "—";
  const startMs = Date.parse(start);
  const endMs = end ? Date.parse(end) : now;
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) return "—";
  const seconds = Math.max(0, Math.floor((endMs - startMs) / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  return `${Math.floor(seconds / 3600)} 时 ${Math.floor(seconds % 3600 / 60)} 分`;
}

export function outputDirectory(path?: string) {
  if (!path || !path.includes("/") || path.includes("\\") || path.startsWith("/")) return undefined;
  const parts = path.split("/");
  if (parts.some((part) => !part || part.startsWith(".") || part.includes(":") || [...part].some((char) => char.charCodeAt(0) < 32))) return undefined;
  return parts.slice(0, -1).join("/");
}
