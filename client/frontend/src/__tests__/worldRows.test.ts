import { describe, expect, it } from "vitest";
import {
  coerceWorldBool,
  mergeWorldRows,
} from "@/components/novel/settings/world/WorldSettingPanel";

describe("mergeWorldRows（世界可见写回）", () => {
  it("势力按 name 去重追加，保留上限 6", () => {
    const current = [{ name: "旧势力", note: "旧" }];
    const merged = mergeWorldRows("factions", current, [
      { name: "新势力", note: "新" },
      { name: "旧势力", note: "重名" },
    ]);
    expect(merged).toEqual([
      { name: "旧势力", note: "旧" },
      { name: "新势力", note: "新" },
    ]);
  });

  it("铁律按 key 去重；字符串/对象都归一", () => {
    const current = [{ key: "铁律一", value: "旧" }];
    const merged = mergeWorldRows("constraints", current, [
      "铁律二",
      { key: "铁律一", value: "新" },
      { key: "铁律三", value: "三" },
    ]);
    expect(merged).toEqual([
      { key: "铁律一", value: "旧" },
      { key: "铁律二", value: "" },
      { key: "铁律三", value: "三" },
    ]);
  });

  it("空 key/空名丢弃；超过上限截断", () => {
    const merged = mergeWorldRows("factions", [], [
      "",
      { name: "", note: "无主" },
      ...Array.from({ length: 10 }, (_, i) => ({ name: `势力${i}`, note: "" })),
    ]);
    expect(merged.length).toBe(6);
  });
});

describe("coerceWorldBool（no_power 可见写回）", () => {
  it("与后端同口径：中文是/开与 true 系列为真", () => {
    for (const v of [true, 1, "true", "1", "yes", "是", "开", " 是 "]) {
      expect(coerceWorldBool(v)).toBe(true);
    }
    for (const v of [false, 0, "false", "0", "no", "否", "关", ""]) {
      expect(coerceWorldBool(v)).toBe(false);
    }
  });
});
