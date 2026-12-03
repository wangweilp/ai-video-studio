import { expect, test } from "@playwright/test";

test("三个任务入口读取同一执行详情，并从上次序号恢复实时记录", async ({ page }) => {
  await page.goto("/");
  const token = await page.locator('meta[name="studio-token"]').getAttribute("content");
  const created = await page.request.post("/api/projects", {
    headers: { "X-Studio-Token": token! },
    data: { title: "浏览器测试 · 执行详情", budget_mode: "free_only" },
  });
  expect(created.ok()).toBe(true);
  const { project } = await created.json();
  const pid = project.id;
  const j = "execution-e2e-job";
  const taskId = "task_s03";
  const iso = (second: number) => `2026-12-02T04:00:${String(second).padStart(2, "0")}Z`;
  const job = { id: j, kind: "stage", label: "S03 执行演示", project_id: pid, stage: "keyframes", shot_id: "S03",
    progress: 0, status: "running", created_at: iso(0), started_at: iso(1), message: "正在准备镜头" };
  const terminal = { ...job, status: "cancelled", cancel_requested: true, finished_at: iso(8) };
  const event = (id: number, step: string, message: string, fields = {}) =>
    ({ id, job_id: j, step, message, ts: iso(id - 10), ...fields });
  const preflight = event(11, "preflight", "正在校验上游连接", { upstream: "local.test", configured_model: "配置候选" });
  const draft = event(12, "draft", "分镜公开草稿第 1 段", { tool: "claude", attempt_id: "a1", thread_id: "codex-thread-evidence" });
  const commit = event(13, "artifact_committed", "已记录正式分镜", { output_version: "board-rev-2", output_path: "03_视频/分镜.md" });
  const frameUrl = `/api/jobs/${j}/execution/frames/owned-frame`;
  const frame = event(14, "frame", "记录真实渲染帧", { frame: 7, completed: 2, total: 10, frame_id: "owned-frame", url: frameUrl });
  const cancel = event(15, "remote_unknown", "远端无法确认停止", { remote_state: "unknown" });
  let reconnectFinished = false;
  const observedCursors: number[] = [];
  const base = `/api/projects/${pid}`;
  await page.route(`**${base}/summary`, async (route) => {
    const response = await route.fetch();
    const current = await response.json();
    await route.fulfill({ response, json: { ...current, active_jobs: [job] } });
  });
  await page.route(`**${base}/image-tasks`, (route) => route.fulfill({ json: {
    tasks: [{ id: taskId, shot_id: "S03", status: "pending", target: "03_视频/首帧.png", job_id: j }],
  } }));
  await page.route(`**${base}/delivery`, (route) => route.fulfill({ json: {
    status: "pending", issues: [], shots: [{ id: "S03", missing: true, job_id: j }],
  } }));
  await page.route(`**${base}/execution?*`, (route) => route.fulfill({ json: { jobs: [terminal], next_before: null } }));
  await page.route(`**/api/jobs/${j}/execution?*`, (route) => {
    const since = Number(new URL(route.request().url()).searchParams.get("since"));
    observedCursors.push(since);
    if (!reconnectFinished && since === 0) {
      return route.fulfill({ json: { job, events: [preflight], last_id: 11 } });
    }
    reconnectFinished = true;
    const events = since > 0 ? [draft, commit, frame, cancel] : [preflight, draft, commit, frame, cancel];
    return route.fulfill({ json: { job: terminal, events, last_id: 15, artifacts: [
      { id: "scene", kind: "scene", name: "实际渲染.blend", url: `/api/jobs/${j}/execution/artifacts/scene` },
    ] } });
  });
  await page.route(`**/api/jobs/${j}/execution/stream?*`, (route) => route.fulfill({
    contentType: "text/event-stream",
    body: `id: 12\ndata: ${JSON.stringify({ job, events: [draft], last_id: 12 })}\n\n`,
  }));
  await page.route(`**${frameUrl}`, (route) => route.fulfill({
    contentType: "image/gif",
    body: Buffer.from("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7", "base64"),
  }));

  await page.reload();
  await page.getByRole("combobox", { name: "选择项目" }).selectOption(pid);
  await page.getByRole("button", { name: "查看执行", exact: true }).click();
  const drawer = page.getByRole("dialog", { name: "执行详情" });
  await expect(drawer.getByText("分镜公开草稿第 1 段", { exact: true })).toBeVisible();
  await expect(drawer.getByText("实际渲染帧", { exact: true })).toHaveCount(0);
  await expect(drawer.getByText("已记录正式分镜", { exact: true }).last()).toBeVisible({ timeout: 8000 });
  expect(observedCursors).toContain(12);
  await expect(drawer.locator('[data-event-seq="12"]')).toHaveCount(1);
  await expect(drawer.getByLabel("Codex 线程 ID", { exact: true })).toHaveValue("codex-thread-evidence");
  await expect(drawer.locator('a[href^="codex:"]')).toHaveCount(0);
  await expect(drawer.getByText("响应使用的实际模型尚未核实。", { exact: true })).toBeVisible();
  await expect(drawer.getByText(/本地任务取消|已取消.*远端停止状态未知/).first()).toBeVisible();
  await expect(drawer.getByText("当前帧 7 · 完成 2 帧 / 计划 10 帧", { exact: false })).toBeVisible();
  const renderedFrame = drawer.getByRole("img", { name: "实际渲染第 7 帧" });
  await expect.poll(async () => renderedFrame.evaluate((img) => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  await expect(drawer.getByRole("link", { name: "打开留存场景文件" })).toHaveAttribute("href", /\/execution\/artifacts\/scene$/);
  await drawer.getByRole("button", { name: "返回任务历史", exact: true }).click();
  const history = page.getByRole("dialog", { name: "任务历史" });
  await history.getByLabel("镜头", { exact: true }).fill("S03");
  const filtered = page.waitForRequest((request) => request.url().includes("/execution?") && request.url().includes("shot_id=S03"));
  await history.getByRole("button", { name: "应用筛选" }).click();
  await filtered;
  await history.getByRole("button", { name: "查看执行 S03 执行演示" }).click();
  await drawer.getByRole("button", { name: "打开产物目录", exact: true }).click();
  await expect(page.getByRole("navigation", { name: "当前目录" }).getByText("03_视频", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "图片队列", exact: true }).click();
  await page.locator(".task").getByRole("button", { name: "查看执行", exact: true }).click();
  await expect(drawer.getByLabel("工作台任务 ID")).toHaveValue(j);
  await drawer.getByRole("button", { name: "关闭执行详情" }).click();
  await page.getByRole("button", { name: "视频预览", exact: true }).click();
  await page.locator("#delivery-shot-S03").getByRole("button", { name: "查看执行", exact: true }).click();
  await expect(drawer.getByLabel("工作台任务 ID")).toHaveValue(j);
});
