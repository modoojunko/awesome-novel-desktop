import { describe, expect, it } from "vitest";

import { stripToolMarkup } from "@/lib/stripToolMarkup";

describe("stripToolMarkup", () => {
  it("removes DSML blocks and keeps narration", () => {
    const text = [
      "作家问铁律，我先看现值。",
      "",
      "<｜｜DSML｜｜ calls>",
      '<｜｜DSML｜｜ invoke name="read_page_fields">',
      "</｜｜DSML｜｜ invoke>",
      "</｜｜DSML｜｜ calls>",
    ].join("\n");
    expect(stripToolMarkup(text)).toBe("作家问铁律，我先看现值。");
  });

  it("removes <tool_call> block including embedded JSON", () => {
    const text =
      '先读设定。\n<tool_call>{"name":"read_settings","arguments":{"area":"world"}}</tool_call>\n再回答。';
    const out = stripToolMarkup(text);
    expect(out).not.toContain("tool_call");
    expect(out).not.toContain('"name"');
    expect(out).toContain("先读设定。");
    expect(out).toContain("再回答。");
  });

  it("removes Qwen/Hermes XML blocks", () => {
    const text =
      "读一下。\n<function=read_settings><parameter=area>world</parameter></function>";
    expect(stripToolMarkup(text)).toBe("读一下。");
  });

  it("removes orphan closing fragments", () => {
    const text = "看完了。\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>";
    expect(stripToolMarkup(text)).toBe("看完了。");
  });

  it("keeps ordinary prose untouched", () => {
    const text = "这里的力量体系只有系统一个来源，没有第二套。";
    expect(stripToolMarkup(text)).toBe(text);
  });

  it("collapses extra blank lines left by removed blocks", () => {
    const text = "前文。\n\n<tool_call>{}</tool_call>\n\n后文。";
    expect(stripToolMarkup(text)).toBe("前文。\n\n后文。");
  });
});
