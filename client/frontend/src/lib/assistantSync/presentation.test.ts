import { describe, expect, it, vi } from "vitest";
import {
  createPresentationRegistry,
  presentationDomainForArtifact,
  presentationEffectForAdoptedArtifact,
} from "./presentation";

describe("语义目标 presentation 层", () => {
  it("semantic target 驱动页面 presenter，不依赖卡片 payload 分支", async () => {
    const streamSettingsField = vi.fn(async () => "已写入");
    const presentation = createPresentationRegistry({ streamSettingsField });
    const effect = presentationEffectForAdoptedArtifact({
      kind: "text",
      targetKey: "genre.core_promise",
      payload: { value: { value: "以弱破强", note: "靠规矩赢" } },
    });
    expect(effect).toMatchObject({
      target: "genre.core_promise",
      domain: "settings",
    });
    expect(await presentation.play(effect!)).toBe(true);
    expect(streamSettingsField).toHaveBeenCalledWith(
      "genre",
      "core_promise",
      { value: "以弱破强", note: "靠规矩赢" },
      "",
    );
  });

  it("简介多候选按选择项取语义值", () => {
    const effect = presentationEffectForAdoptedArtifact(
      {
        kind: "text",
        targetKey: "story.synopsis",
        payload: {
          candidates: [
            { synopsis: "第一条", label: "甲" },
            { synopsis: "第二条", label: "乙" },
          ],
        },
      },
      1,
    );
    expect(effect).toMatchObject({
      target: "story.synopsis",
      value: "第二条",
      label: "乙",
      domain: "settings",
    });
  });

  it("章节目标交给页面章节 presenter，并把旧字段名归一", async () => {
    const streamChapterFields = vi.fn(async () => "已呈现");
    const presentation = createPresentationRegistry({ streamChapterFields });
    const effect = presentationEffectForAdoptedArtifact({
      kind: "text",
      targetKey: "chapter:vol-1-ch-3",
      payload: { fills: { changes: "加冲突", mood: "紧张" } },
    });
    expect(effect?.domain).toBe("chapters");
    expect(await presentation.play(effect!)).toBe(true);
    expect(streamChapterFields).toHaveBeenCalledWith("vol-1-ch-3", {
      required_changes: "加冲突",
      primary_mood: "紧张",
    });
  });

  it("没有注册目标时返回 false，表现失败不伪造写入成功", async () => {
    const presentation = createPresentationRegistry({});
    const effect = presentationEffectForAdoptedArtifact({
      kind: "text",
      targetKey: "world.stage",
      payload: { topic: "世界舞台", draft: "宗门与异兽" },
    });
    expect(await presentation.play(effect!)).toBe(false);
    expect(presentationDomainForArtifact({
      kind: "text",
      targetKey: "chapter:vol-1-ch-2",
      payload: { fills: { mood: "冷" } },
    })).toBe("chapters");
  });
});
