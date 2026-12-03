import { describe, expect, it } from "vitest";
import { confirmSubmission, conflictFields, editField, rebaseDraft } from "./drafts";

describe("结构化草稿", () => {
  it("只报告本地和服务端都修改的字段", () => {
    const fields = { prompt: "原提示词", duration: 4 };
    const first = editField(undefined, 1, fields, "prompt", "本地提示词");
    const draft = editField(first, 1, fields, "duration", 6);
    expect(conflictFields(draft, { prompt: "服务器提示词", duration: 4 })).toEqual(["prompt"]);
    expect(rebaseDraft(draft, 2, { prompt: "服务器提示词", duration: 4 })).toEqual({
      rev: 2,
      edits: { prompt: { before: "服务器提示词", after: "本地提示词" }, duration: { before: 4, after: 6 } },
    });
  });

  it("保存返回后只清理提交版本，保留等待期间输入的内容", () => {
    const fields = { prompt: "", duration: 4 };
    const first = editField(undefined, 1, fields, "prompt", "已提交");
    const sent = editField(first, 1, fields, "duration", 6)!;
    const duringSave = editField(sent, 1, fields, "prompt", "继续编辑");
    expect(confirmSubmission(duringSave, sent, 2, { prompt: "已提交", duration: 6 })).toEqual({
      rev: 2, edits: { prompt: { before: "已提交", after: "继续编辑" } },
    });
  });
});
