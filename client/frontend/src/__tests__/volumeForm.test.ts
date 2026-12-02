import { describe, expect, it } from "vitest";
import { volumeFieldsToPayload } from "@/components/novel/volume/form";

describe("volumeFieldsToPayload（助手可见写回）", () => {
  it("只转本次传入字段；未知键忽略", () => {
    expect(
      volumeFieldsToPayload({ title: "新卷名", summary: "新概要", unknown: "x" }),
    ).toEqual({ title: "新卷名", summary: "新概要" });
  });

  it("chapter_target：空 → null；非法 → 抛错", () => {
    expect(volumeFieldsToPayload({ chapter_target: "" })).toEqual({
      chapter_target: null,
    });
    expect(volumeFieldsToPayload({ chapter_target: "12" })).toEqual({
      chapter_target: 12,
    });
    expect(() => volumeFieldsToPayload({ chapter_target: "0" })).toThrow(/1-9999/);
    expect(() => volumeFieldsToPayload({ chapter_target: "abc" })).toThrow(/1-9999/);
  });

  it("antagonist_type 空串 → null（清空通道）", () => {
    expect(volumeFieldsToPayload({ antagonist_type: " " })).toEqual({
      antagonist_type: null,
    });
  });
});
