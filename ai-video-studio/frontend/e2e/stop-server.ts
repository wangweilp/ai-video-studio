import { request, type FullConfig } from "@playwright/test";
import { setTimeout } from "node:timers/promises";

export default async function stopServer(config: FullConfig) {
  const baseURL = config.projects[0]?.use.baseURL;
  if (!baseURL) return;
  const http = await request.newContext({ baseURL, timeout: 3000 });
  try {
    const html = await (await http.get("/")).text();
    const token = html.match(/<meta name="studio-token" content="([^"]+)">/)?.[1];
    if (!token) return;
    await http.post("/api/__e2e_shutdown", { headers: { "X-Studio-Token": token } });
    for (let attempt = 0; attempt < 10; attempt++) {
      await setTimeout(150);
      try {
        await http.get("/api/health", { timeout: 500 });
      } catch {
        break;
      }
    }
  } finally {
    await http.dispose();
  }
}
