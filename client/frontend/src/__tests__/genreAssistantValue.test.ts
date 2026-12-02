import { describe, expect, it } from "vitest";
import { normalizeGenreAssistantValue } from "@/components/novel/settings/GenreSettingForm";

describe("normalizeGenreAssistantValue（题材可见写回）", () => {
  it("core_promise：对象拆标签+句子；数组只拼句子", () => {
    expect(normalizeGenreAssistantValue("core_promise", { value: "以弱破强", note: "弱者翻盘" })).toEqual({
      core_promise: "以弱破强",
      promise_note: "弱者翻盘",
    });
    expect(normalizeGenreAssistantValue("core_promise", [{ note: "第一句" }, { note: "第二句" }])).toEqual({
      core_promise: "",
      promise_note: "第一句\n第二句",
    });
    expect(normalizeGenreAssistantValue("core_promise", "")).toBeNull();
  });

  it("forbidden_list：字符串/对象都归一；空列表拒写", () => {
    expect(normalizeGenreAssistantValue("forbidden_list", ["禁止圣母", { tagId: "t1" }])).toEqual({
      forbidden_list: [{ text: "禁止圣母" }, { tagId: "t1" }],
    });
    expect(normalizeGenreAssistantValue("forbidden_list", [])).toBeNull();
  });

  it("battlefield：tagId/text 归一成字符串", () => {
    expect(
      normalizeGenreAssistantValue("battlefield", [{ tagId: "权力" }, { text: "生存" }, "情感"]),
    ).toEqual({ battlefield: ["权力", "生存", "情感"] });
  });

  it("cost_ratio：1-10 取整；越界/非数拒写", () => {
    expect(normalizeGenreAssistantValue("cost_ratio", 8)).toEqual({ cost_ratio: 8 });
    expect(normalizeGenreAssistantValue("cost_ratio", 8.6)).toEqual({ cost_ratio: 9 });
    expect(normalizeGenreAssistantValue("cost_ratio", 0)).toBeNull();
    expect(normalizeGenreAssistantValue("cost_ratio", "abc")).toBeNull();
  });

  it("theme/sub_genre 空串拒写", () => {
    expect(normalizeGenreAssistantValue("theme", "游戏文")).toEqual({ theme: "游戏文" });
    expect(normalizeGenreAssistantValue("theme", " ")).toBeNull();
    expect(normalizeGenreAssistantValue("sub_genre", "游戏异界")).toEqual({
      sub_genre: "游戏异界",
    });
  });
});
