import { describe, expect, it } from "vitest";
import { dataDomainForAssistantEffect } from "@/lib/assistantSync/assistantPageBridge";

describe("dataDomainForAssistantEffect", () => {
  it("把后端瞬态 refresh effect 映射到可刷新的数据总线域", () => {
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "chapters" })).toBe("chapters");
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "volumes" })).toBe("volumes");
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "settings" })).toBe("settings");
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "kb" })).toBe("kb");
  });

  it("非刷新动作与 ui/未知域不进入数据总线", () => {
    expect(dataDomainForAssistantEffect({ action: "navigate", domain: "ui" })).toBeNull();
    expect(dataDomainForAssistantEffect({ action: "focus_field", domain: "ui" })).toBeNull();
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "ui" })).toBeNull();
    expect(dataDomainForAssistantEffect({ action: "refresh", domain: "characters" })).toBeNull();
  });
});
