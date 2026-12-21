import { describe, expect, it, vi } from "vitest";
import {
  createPendingPresentationQueue,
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

  it("角色 bootstrap 采纳用展示兼容形状选中新建角色卡并播放人设", async () => {
    const streamSettingsField = vi.fn(async () => "已呈现");
    const presentation = createPresentationRegistry({ streamSettingsField });
    const effect = presentationEffectForAdoptedArtifact({
      kind: "text",
      targetKey: "character:bootstrap",
      payload: {
        character_bootstrap: { name: "许渡", persona: "先替人扛事" },
        character_draft: { name: "许渡", personality: "先替人扛事" },
      },
    });
    expect(effect).toMatchObject({
      target: "character:bootstrap",
      domain: "settings",
      value: { name: "许渡", personality: "先替人扛事" },
    });
    expect(await presentation.play(effect!)).toBe(true);
    expect(streamSettingsField).toHaveBeenCalledWith(
      "chars",
      "draft",
      { name: "许渡", personality: "先替人扛事" },
      "",
    );
  });

  it("六域语义 target 都交给页面 presenter（简介/题材/世界/角色/主线/文风）", async () => {
    const streamSettingsField = vi.fn(async () => "已呈现");
    const streamStyleFields = vi.fn(async () => "已呈现");
    const presentation = createPresentationRegistry({
      streamSettingsField,
      streamStyleFields,
    });
    for (const [target, value] of [
      ["story.synopsis", "新简介"],
      ["genre.forbidden_list", ["抢戏"]],
      ["character:draft", { name: "林舟", personality: "冷静" }],
      ["story.arc", { fullstory: "新主线", ending: { tone: "苍凉" } }],
    ] as const) {
      const effect = presentationEffectForAdoptedArtifact({
        kind: "text",
        targetKey: target,
        payload: { value },
      });
      expect(effect, target).not.toBeNull();
      expect(await presentation.play(effect!), target).toBe(true);
    }
    expect(streamSettingsField).toHaveBeenCalledWith("story", "synopsis", "新简介", "");
    expect(streamSettingsField).toHaveBeenCalledWith("genre", "forbidden_list", ["抢戏"], "");
    const worldEffect = presentationEffectForAdoptedArtifact({
      kind: "text",
      targetKey: "world.stage",
      payload: { topic: "世界舞台", draft: "新舞台" },
    });
    expect(worldEffect).not.toBeNull();
    expect(await presentation.play(worldEffect!)).toBe(true);
    expect(streamSettingsField).toHaveBeenCalledWith("world", "stage", "新舞台", "世界舞台");
    expect(streamSettingsField).toHaveBeenCalledWith(
      "chars",
      "draft",
      { name: "林舟", personality: "冷静" },
      "",
    );
    expect(streamSettingsField).toHaveBeenCalledWith(
      "story",
      "arc",
      { fullstory: "新主线", ending: { tone: "苍凉" } },
      "",
    );
    expect(
      await presentation.play(
        presentationEffectForAdoptedArtifact({
          kind: "style_draft",
          targetKey: "style",
          payload: { role: "第三人称", rules: ["少形容"] },
        })!,
      ),
    ).toBe(true);
    expect(streamStyleFields).toHaveBeenCalledWith({
      role: "第三人称",
      rules: ["少形容"],
    });
  });

  it("隐藏页表现进入待播队列，页面可见后只补播一次且不重复", async () => {
    let visible = false;
    const play = vi.fn(async () => visible);
    const queue = createPendingPresentationQueue(play, () => visible);
    const effect = {
      target: "story.arc",
      value: { fullstory: "新主线" },
      label: "主线草稿",
      domain: "settings" as const,
    };
    expect(await queue.play(effect)).toBe(false);
    expect(queue.pendingCount()).toBe(1);
    await queue.replay(); // 仍隐藏：保留，不伪造
    expect(play).toHaveBeenCalledTimes(1);
    visible = true;
    await queue.replay();
    expect(play).toHaveBeenCalledTimes(2);
    expect(await queue.play(effect)).toBe(true);
    expect(play).toHaveBeenCalledTimes(3);
    expect(queue.pendingCount()).toBe(0);
    await queue.replay();
    expect(play).toHaveBeenCalledTimes(3);
  });

  it("目标可见但页面表现失败不缓存在队列里，也不重试冒充成功", async () => {
    const play = vi.fn(async () => false);
    const queue = createPendingPresentationQueue(play, () => true);
    const effect = {
      target: "world.stage",
      value: "x",
      domain: "settings" as const,
    };
    expect(await queue.play(effect)).toBe(false);
    expect(queue.pendingCount()).toBe(0);
    await queue.replay();
    expect(play).toHaveBeenCalledTimes(1);
  });

  it("同目标重复失败只保留一条待播，避免返回时重复播放", async () => {
    let visible = false;
    const play = vi.fn(async () => false);
    const queue = createPendingPresentationQueue(play, () => visible);
    const effect = {
      target: "style",
      value: { role: "第一人称" },
      domain: "settings" as const,
    };
    await queue.play(effect);
    await queue.play(effect);
    expect(queue.pendingCount()).toBe(1);
    visible = true;
    await queue.replay();
    expect(play).toHaveBeenCalledTimes(3); // 两次初始失败 + 返回补播尝试一次
  });

  it("隐藏期间同目标的新采纳覆盖旧 pending，返回后只补播最新值", async () => {
    let visible = false;
    const play = vi.fn(async () => visible);
    const queue = createPendingPresentationQueue(play, () => visible);
    const stale = {
      target: "style",
      value: { role: "旧文风" },
      domain: "settings" as const,
    };
    const latest = {
      target: "style",
      value: { role: "新文风" },
      domain: "settings" as const,
    };
    expect(await queue.play(stale)).toBe(false);
    expect(await queue.play(latest)).toBe(false);
    expect(queue.pendingCount()).toBe(1);
    visible = true;
    play.mockClear();
    await queue.replay();
    expect(play).toHaveBeenCalledTimes(1);
    expect(play).toHaveBeenCalledWith(latest);
    expect(queue.pendingCount()).toBe(0);
  });

  it("旧 pending 在新采纳成功后移除，不会在下次 replay 再播旧值", async () => {
    let visible = false;
    const play = vi.fn(async (_effect: { value: unknown }) => visible);
    const queue = createPendingPresentationQueue(play, () => visible);
    await queue.play({
      target: "style",
      value: { role: "旧文风" },
      domain: "settings",
    });
    expect(queue.pendingCount()).toBe(1);
    visible = true;
    const latest = {
      target: "style",
      value: { role: "新文风" },
      domain: "settings" as const,
    };
    expect(await queue.play(latest)).toBe(true);
    expect(queue.pendingCount()).toBe(0);
    play.mockClear();
    await queue.replay();
    expect(play).not.toHaveBeenCalled();
  });
});
