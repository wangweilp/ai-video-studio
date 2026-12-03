import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, fileUrl } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("工作台 API 客户端", () => {
  it("写请求从 meta 标签带上凭证并保留调用方请求头", async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ ok: true })));
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("document", { querySelector: () => ({ content: "example-token" }) });

    await api("/api/projects", { method: "POST", body: "{}", headers: { "X-Trace-ID": "trace" } });

    expect(fetch).toHaveBeenCalledOnce();
    const [, request] = fetch.mock.lastCall as unknown as [string, RequestInit];
    const headers = new Headers(request.headers);
    expect(headers.get("X-Studio-Token")).toBe("example-token");
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("X-Trace-ID")).toBe("trace");
  });

  it("保留 409 缺失清单及修订号", async () => {
    const data = { error: "先补齐镜头", missing: ["S02", "S03"], rev: 4 };
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify(data), { status: 409 }));
    const request = api("/api/projects/p/summary");
    await expect(request).rejects.toBeInstanceOf(ApiError);
    await expect(request).rejects.toMatchObject({ status: 409, data, message: "先补齐镜头\nS02\nS03" });
  });

  it("编码视频文件路径和项目 ID", () => {
    expect(fileUrl("项目 x", "03_视频/#镜头.mp4", true)).toBe(
      "/api/projects/%E9%A1%B9%E7%9B%AE%20x/file?path=03_%E8%A7%86%E9%A2%91%2F%23%E9%95%9C%E5%A4%B4.mp4&download=1",
    );
  });
});
