import { expect, test } from "@playwright/test";

test("静帧动效检查、首帧定位、报价、成片和复核", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "选择一个项目开始" })).toBeVisible();
  await page.getByRole("button", { name: "新建项目", exact: true }).click();
  await page.getByLabel("片名").fill("浏览器测试 · 银河");
  await page.getByLabel("最初的想法").fill("用固定镜头记录深蓝色银河");
  await page.getByLabel("视频预算方式").selectOption("free_only");
  await page.getByRole("button", { name: "创建项目", exact: true }).click();
  await page.getByRole("button", { name: /静帧动效（ffmpeg）/ }).click();

  const run = page.getByRole("button", { name: "运行当前阶段", exact: true });
  const next = page.getByRole("button", { name: "下一步 →", exact: true });

  for (const stage of ["剧情", "分镜", "画风与设定图"]) {
    await expect(page.getByRole("button", { name: `重新生成：${stage}`, exact: true })).toBeVisible();
    await run.click();
    await expect(next).toBeEnabled();
    await next.click();
  }

  await run.click();
  await expect(page.getByRole("heading", { name: "等待图片", exact: true })).toBeVisible();
  const checks = page.getByRole("heading", { name: "本阶段检查" }).locator("../..");
  await expect(checks.getByText("· 缺少素材", { exact: true })).toBeVisible();
  await expect(checks.getByText(/S03 缺首帧/)).toBeVisible();
  await expect(next).toBeDisabled();
  const pid = await page.getByRole("combobox", { name: "选择项目" }).inputValue();
  const token = await page.locator('meta[name="studio-token"]').getAttribute("content");
  const base = `/api/projects/${pid}`;
  const rejected = await page.request.post(`${base}/next`, { headers: { "X-Studio-Token": token! }, data: {} });
  expect(rejected.status()).toBe(409);
  expect(JSON.stringify(await rejected.json())).toContain("S03");
  await checks.getByRole("button", { name: "去图片队列", exact: true }).click();
  const imageTask = page.locator("#image-shot-S03");
  await expect(imageTask).toBeFocused();
  await expect(imageTask.getByText(/02_图片\/待生成/)).toBeVisible();
  await imageTask.locator('input[type="file"]').setInputFiles({
    name: "first.png",
    mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j1ioAAAAASUVORK5CYII=", "base64"),
  });
  await expect(page.getByText("图片已回填", { exact: true }).last()).toBeVisible();
  await page.getByRole("button", { name: "导演台", exact: true }).click();
  await expect(checks.getByText("S03 首帧已就绪", { exact: true })).toBeVisible();
  await expect(next).toBeEnabled();
  await next.click();

  await expect(page.getByRole("button", { name: "重新生成：视频提示词", exact: true })).toBeVisible();
  await run.click();
  await expect(next).toBeEnabled();
  await next.click();
  await expect(page.getByRole("button", { name: "重新生成：生成视频", exact: true })).toBeVisible();
  await run.click();
  await expect(page.getByRole("heading", { name: "确认免费生成", exact: true })).toBeVisible();
  const quote = page.getByLabel("视频报价", { exact: true });
  await expect(quote.getByText("¥0.00", { exact: true }).first()).toBeVisible();
  await quote.getByRole("button", { name: "确认并开始生成", exact: true }).click();
  await expect(next).toBeEnabled({ timeout: 35000 });
  await next.click();

  await expect(page.getByRole("button", { name: "重新生成：后期", exact: true })).toBeVisible();
  await run.click();
  await expect(next).toBeEnabled({ timeout: 35000 });
  await next.click();
  await expect(page.getByRole("button", { name: "重新生成：成片复核", exact: true })).toBeVisible();
  await run.click();
  await expect(page.getByRole("button", { name: "05_成片/复核报告.md", exact: true })).toBeVisible({ timeout: 35000 });
  await expect(next).toBeDisabled();

  async function checkCollage() {
    const collage = page.getByRole("link", { name: "查看抽帧拼图", exact: true });
    await expect(collage).toBeVisible();
    const href = await collage.getAttribute("href");
    expect(href).toContain("path=05_%E6%88%90%E7%89%87%2F%E5%A4%8D%E6%A0%B8%E6%8A%BD%E5%B8%A7.jpg");
    const image = await page.request.get(href!);
    expect(image.ok()).toBe(true);
    expect(image.headers()["content-type"]).toContain("image/jpeg");
    expect((await image.body()).byteLength).toBeGreaterThan(1000);
  }

  await page.getByRole("button", { name: "05_成片/复核报告.md", exact: true }).click();
  await checkCollage();
  await page.getByRole("button", { name: "关闭文档", exact: true }).click();
  await page.getByRole("button", { name: "项目文件", exact: true }).click();
  await page.getByRole("button", { name: "05_成片 /", exact: true }).click();
  await page.getByRole("button", { name: "复核报告.md", exact: true }).click();
  await checkCollage();

  await page.getByRole("button", { name: "视频预览", exact: true }).click();
  await expect(page.getByRole("heading", { name: "成片验收 · 需人工复查" })).toBeVisible();
  await page.getByRole("checkbox", { name: /请查看成片、分镜与抽帧/ }).check();
  await expect(page.getByRole("button", { name: "确认所选复查项" })).toBeDisabled();
  await page.getByLabel("复查理由").fill("复核已检查固定镜头、分镜和成片抽帧。");
  await page.getByRole("button", { name: "确认所选复查项" }).click();
  await expect(page.getByRole("heading", { name: "成片验收 · 通过" })).toBeVisible();
  const shotCard = page.locator("#delivery-shot-S03");
  await expect(shotCard.getByRole("img", { name: /抽帧/ })).toHaveCount(0);
  await shotCard.getByText("比较镜头 S03 的抽帧", { exact: true }).click();
  const samples = shotCard.getByRole("img", { name: /S03 · (10|50|90)% 抽帧/ });
  await expect(samples).toHaveCount(3);
  await expect.poll(async () => samples.evaluateAll((images) =>
    images.every((image) => (image as HTMLImageElement).naturalWidth > 0))).toBe(true);
  const execution = shotCard.getByText("实际渲染记录", { exact: true });
  await execution.click();
  await expect(execution.locator("..").getByText("模型", { exact: true })).toBeVisible();

  const delivery = await (await page.request.get(`${base}/delivery`)).json();
  const generationId = delivery.shots.find((entry: { id: string }) => entry.id === "S03").job_id;
  expect(generationId).toBeTruthy();
  await shotCard.getByRole("button", { name: "查看执行", exact: true }).click();
  const trace = page.getByRole("dialog", { name: "执行详情" });
  await expect(trace.getByLabel("工作台任务 ID")).toHaveValue(generationId);
  await expect(trace.getByText("准备镜头生成", { exact: true })).toBeVisible();
  await expect(trace.getByText("输入版本", { exact: true }).first()).toBeVisible();
  await expect(trace.getByRole("heading", { name: "输出产物" })).toBeVisible();
  await trace.getByRole("button", { name: "关闭执行详情" }).click();
  await page.getByRole("button", { name: "查看后期执行", exact: true }).click();
  await expect(trace.getByLabel("工作台任务 ID")).toHaveValue(delivery.final.post_job_id);
  await trace.getByRole("button", { name: "关闭执行详情" }).click();

  async function waitJob(kind: string) {
    await expect.poll(async () => {
      const { jobs } = await (await page.request.get(`${base}/jobs`)).json();
      return jobs.find((job: { kind: string }) => job.kind === kind)?.status;
    }, { timeout: 35000 }).toBe("done");
  }

  await page.getByRole("button", { name: "重新生成镜头 S03", exact: true }).click();
  await expect(page.getByRole("heading", { name: "确认免费生成", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "确认并开始生成", exact: true }).click();
  await waitJob("shot_regenerate");
  const updateFinal = page.getByRole("button", { name: "更新成片", exact: true });
  const rebuilt = page.waitForResponse((response) => response.url().endsWith("/stages/post/rerun") && response.request().method() === "POST");
  await updateFinal.click();
  expect((await rebuilt).status()).toBe(202);
  await waitJob("rerun");
  const history = page.getByRole("heading", { name: "历史成片", exact: true });
  await expect(history).toBeVisible({ timeout: 35000 });
  const historic = await page.locator('video[aria-label^="播放历史成片"]').first().getAttribute("src");
  expect(historic).toContain("/delivery/history/");
  const file = await page.request.get(historic!);
  expect(file.ok()).toBe(true);
  expect(file.headers()["content-type"]).toContain("video/mp4");
  const reviewed = page.waitForResponse((response) => response.url().endsWith("/stages/review/rerun") && response.request().method() === "POST");
  await page.getByRole("button", { name: "更新复核报告", exact: true }).click();
  const reviewResponse = await reviewed;
  expect(reviewResponse.status()).toBe(202);
  const review = await reviewResponse.json();
  await expect.poll(async () => {
    const { job } = await (await page.request.get(`/api/jobs/${review.job.id}`)).json();
    return job.status;
  }, { timeout: 35000 }).toBe("done");
  await expect(page.getByRole("button", { name: "打开复核报告", exact: true })).toBeVisible({ timeout: 35000 });

  await page.getByRole("button", { name: "分镜编辑", exact: true }).click();
  const prompt = page.getByLabel("S03 提示词");
  await prompt.fill("S03 保留的离线草稿");
  const shotsUrl = `**${base}/shots`;
  await page.context().setOffline(true);
  try {
    await page.getByRole("button", { name: "保存分镜", exact: true }).click();
    await expect(page.getByRole("alert").filter({ hasText: "草稿已保留" })).toBeVisible();
    await page.getByRole("button", { name: "导演台", exact: true }).click();
    await page.getByRole("button", { name: "分镜编辑", exact: true }).click();
    await expect(page.getByText(/分镜草稿已保留/)).toBeVisible();
  } finally {
    await page.context().setOffline(false);
  }
  await page.getByRole("button", { name: "重试读取", exact: true }).click();
  await expect(prompt).toHaveValue("S03 保留的离线草稿");

  const other = await page.context().newPage();
  try {
    await other.goto("/");
    await other.getByRole("combobox", { name: "选择项目" }).selectOption(pid);
    await other.getByRole("button", { name: "分镜编辑", exact: true }).click();
    await other.getByLabel("S03 提示词").fill("S03 另一窗口修改");
    await other.getByRole("button", { name: "保存分镜", exact: true }).click();
    await expect(other.getByText("已保存本次提交的分镜修改", { exact: true })).toBeVisible();
  } finally {
    await other.close();
  }
  const conflict = page.getByRole("alert").filter({ hasText: "服务器与本地草稿修改了同一字段" });
  await expect(conflict.getByText("S03 提示词", { exact: true })).toBeVisible();
  await expect(conflict.getByText("服务器值 S03 另一窗口修改", { exact: true })).toBeVisible();
  await expect(conflict.getByText("草稿值 S03 保留的离线草稿", { exact: true })).toBeVisible();
  await conflict.getByRole("button", { name: "基于最新版本保留我的修改" }).click();

  let release: () => void = () => {};
  const awaitSave = new Promise<void>((resolve) => { release = resolve; });
  let seen: () => void = () => {};
  const seenSave = new Promise<void>((resolve) => { seen = resolve; });
  const delayWrite = async (route: import("@playwright/test").Route) => {
    if (route.request().method() === "PUT") {
      seen();
      await awaitSave;
    }
    await route.continue();
  };
  await page.route(shotsUrl, delayWrite);
  // A restarted backend issues a different write credential.
  await page.locator('meta[name="studio-token"]').evaluate((tag) => { (tag as HTMLMetaElement).content = "stale-client-token"; });
  try {
    await page.getByRole("button", { name: "保存分镜", exact: true }).click();
    await seenSave;
    await prompt.fill("提交以后继续写的 S03");
  } finally {
    release();
  }
  await expect(page.getByText("已保存本次提交的分镜修改", { exact: true })).toBeVisible();
  await expect(prompt).toHaveValue("提交以后继续写的 S03");
  await page.unroute(shotsUrl, delayWrite);
  await page.getByRole("button", { name: "导演台", exact: true }).click();
  await expect(page.getByText("已过期", { exact: true }).first()).toBeVisible();
  const stored = await (await page.request.get(`${base}/shots`)).json();
  expect(stored.shots[0].prompt).toBe("S03 保留的离线草稿");
});
