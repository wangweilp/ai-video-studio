import { readFileSync } from "node:fs";
import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";

const tokenFile = new URL("../.runtime/token", import.meta.url);

const proxy: Record<string, ProxyOptions> = {
  "/api": {
    target: "http://127.0.0.1:8789",
    changeOrigin: true,
    configure(server) {
      server.on("proxyReq", (request, outgoing) => {
        if (outgoing.method === "GET") return;
        try {
          request.setHeader("X-Studio-Token", readFileSync(tokenFile, "utf8").trim());
        } catch {
          request.removeHeader("X-Studio-Token");
        }
      });
    },
  },
};

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy },
  preview: { host: "127.0.0.1", port: 5173, strictPort: true, proxy },
});
