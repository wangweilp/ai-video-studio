import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const script = fileURLToPath(new URL("./e2e/server.py", import.meta.url));
const defaultPython = process.platform === "win32" ? "../.venv/Scripts/python.exe" : "../.venv/bin/python";
const venvPython = fileURLToPath(new URL(defaultPython, import.meta.url));
const python = process.env.STUDIO_E2E_PYTHON || (existsSync(venvPython) ? venvPython : "python");
const installedChrome = process.platform === "win32" && existsSync("C:/Program Files/Google/Chrome/Application/chrome.exe");

export default defineConfig({
  testDir: "./e2e",
  globalTeardown: "./e2e/stop-server.ts",
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  timeout: 120000,
  expect: { timeout: 8000 },
  use: {
    baseURL: "http://127.0.0.1:8788",
    channel: process.env.STUDIO_E2E_BROWSER || (installedChrome ? "chrome" : undefined),
    trace: "retain-on-failure",
  },
  webServer: {
    command: `"${python}" -u "${script}"`,
    url: "http://127.0.0.1:8788/api/health",
    reuseExistingServer: false,
    timeout: 30000,
  },
});
