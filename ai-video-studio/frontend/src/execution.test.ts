import { describe, expect, it, vi } from "vitest";
import { executionMediaUrl, executionQuery, formatElapsed, mergeExecutionEvents, outputDirectory,
  type ExecutionEvent } from "./execution";

const event = (id: number): ExecutionEvent => ({ id, job_id: "j1", step: "preflight", ts: "2026-12-02T04:00:00Z" });

describe("任务执行记录", () => {
  it("重连增量记录按序号去重，并保留先前事件", () => {
    const merged = mergeExecutionEvents([event(2), event(4)], [event(1), event(2), event(7), event(0)]);
    expect(merged.map((entry) => entry.id)).toEqual([1, 2, 4, 7]);
  });

  it("历史筛选传真实阶段、镜头、任务和分页游标", () => {
    const query = new URLSearchParams(executionQuery({ stage: "keyframes", shotId: "S03", taskId: "task_1" }, 12));
    expect(Object.fromEntries(query)).toEqual({ limit: "30", stage: "keyframes", shot_id: "S03", task_id: "task_1", before: "12" });
  });

  it("缩略图只用同源 API，产物目录只用公开的项目相对路径", () => {
    vi.stubGlobal("window", { location: { origin: "http://127.0.0.1:8789" } });
    try {
      expect(executionMediaUrl("/api/jobs/j1/execution/frames/f1")).toBe("/api/jobs/j1/execution/frames/f1");
      expect(executionMediaUrl("https://elsewhere.example/picture.gif")).toBeUndefined();
      expect(outputDirectory("03_视频/S01/片段.mp4")).toBe("03_视频/S01");
      expect(outputDirectory(".studio/work/preview.png")).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("按开始结束时间计算固定耗时", () => {
    expect(formatElapsed("2026-12-02T04:00:00Z", "2026-12-02T04:02:07Z")).toBe("2 分 7 秒");
    expect(formatElapsed(undefined)).toBe("—");
  });
});
