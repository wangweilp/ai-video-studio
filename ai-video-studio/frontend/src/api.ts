import type { Quote, SeedanceQuote } from "./types";

export interface ApiErrorData {
  error?: string;
  detail?: unknown;
  missing?: Array<string | { label?: string; detail?: string }>;
  rev?: number;
  current_rev?: number;
  quote?: Quote | SeedanceQuote;
}

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly data: ApiErrorData | null) {
    const detail = typeof data?.detail === "string" ? data.detail : undefined;
    const missing = data?.missing?.map((entry) => typeof entry === "string" ? entry : [entry.label, entry.detail].filter(Boolean).join(" · "));
    super([data?.error || detail || (status ? `请求失败 ${status}` : "后端未连接"), ...(missing || [])].join("\n"));
    this.name = "ApiError";
  }
}

const TOKEN_SELECTOR = 'meta[name="studio-token"]';

async function renewToken(current: string | null, signal?: AbortSignal | null) {
  try {
    const html = await fetch("/", { cache: "no-store", signal });
    if (!html.ok) return;
    const document = new DOMParser().parseFromString(await html.text(), "text/html");
    const token = document.querySelector<HTMLMetaElement>(TOKEN_SELECTOR)?.content;
    if (!token || token === current) return;
    const tag = window.document.querySelector<HTMLMetaElement>(TOKEN_SELECTOR);
    if (tag) tag.content = token;
    return token;
  } catch {
    return undefined;
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const writing = (init?.method || "GET").toUpperCase() !== "GET";
  if (writing) {
    const token = document.querySelector<HTMLMetaElement>(TOKEN_SELECTOR)?.content;
    if (token) headers.set("X-Studio-Token", token);
  }
  async function send() {
    let response: Response;
    try {
      response = await fetch(path, { ...init, headers, cache: "no-store" });
    } catch (error) {
      if (init?.signal?.aborted) throw error;
      throw new ApiError(0, null);
    }
    const data: unknown = await response.json().catch(() => null);
    return { response, data: data && typeof data === "object" ? data as ApiErrorData : null };
  }
  let { response, data } = await send();
  // The middleware rejects this before calling the endpoint, so a credential refresh can retry safely.
  if (writing && response.status === 403 && data?.detail === "工作台凭证无效，请刷新页面") {
    const token = await renewToken(headers.get("X-Studio-Token"), init?.signal);
    if (token) {
      headers.set("X-Studio-Token", token);
      ({ response, data } = await send());
    }
  }
  if (!response.ok || data == null) {
    const unavailableProxy = data == null && [502, 503, 504].includes(response.status);
    throw new ApiError(unavailableProxy ? 0 : response.ok ? 500 : response.status, data);
  }
  return data as T;
}

export function fileUrl(projectId: string, path: string, download = false): string {
  const suffix = download ? "&download=1" : "";
  return `/api/projects/${encodeURIComponent(projectId)}/file?path=${encodeURIComponent(path)}${suffix}`;
}
