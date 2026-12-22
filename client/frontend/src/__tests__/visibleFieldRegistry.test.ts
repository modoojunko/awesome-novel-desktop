// 可见写回注册表：projectId 隔离、精确命中、注销 identity、未命中返回 null。
import { describe, expect, it, vi } from "vitest";
import {
  createVisibleFieldRegistry,
  visibleTarget,
} from "@/lib/visibleFieldRegistry";

describe("visibleFieldRegistry", () => {
  it("按 projectId + 目标精确命中；未命中返回 null", async () => {
    const reg = createVisibleFieldRegistry();
    const fn = vi.fn().mockResolvedValue("已写进简介并保存。");
    reg.register(visibleTarget("p1", "settings", "story", "synopsis"), fn);

    const hit = await reg.apply(
      visibleTarget("p1", "settings", "story", "synopsis"),
      "新简介",
      { label: "甲" },
    );
    expect(hit).toBe("已写进简介并保存。");
    expect(fn).toHaveBeenCalledWith("新简介", { label: "甲" });

    // 另一本书不命中（跨书隔离）
    expect(
      await reg.apply(visibleTarget("p2", "settings", "story", "synopsis"), "x"),
    ).toBeNull();
    // 字段不同不命中
    expect(
      await reg.apply(visibleTarget("p1", "settings", "story", "arc"), "x"),
    ).toBeNull();
  });

  it("注销只在仍是该 fn 时删除（防 StrictMode 双挂误删）", async () => {
    const reg = createVisibleFieldRegistry();
    const target = visibleTarget("p1", "chapter", "vol-1-ch-1", "summary");
    const first = vi.fn().mockResolvedValue("first");
    const second = vi.fn().mockResolvedValue("second");
    const offFirst = reg.register(target, first);
    const offSecond = reg.register(target, second);
    offFirst(); // 旧的 cleanup 不应删掉新注册
    expect(reg.has(target)).toBe(true);
    expect(await reg.apply(target, "x")).toBe("second");
    offSecond();
    expect(reg.has(target)).toBe(false);
    expect(await reg.apply(target, "x")).toBeNull();
  });

  it("页面注册/注销会通知宿主，隐藏页采纳返回后能补播", async () => {
    const reg = createVisibleFieldRegistry();
    const events: string[] = [];
    const off = reg.onChange!(() => events.push("changed"));
    const target = visibleTarget("p1", "settings", "story", "arc");
    const unregister = reg.register(target, vi.fn().mockResolvedValue("已呈现"));
    expect(events).toEqual(["changed"]);
    unregister();
    expect(events).toEqual(["changed", "changed"]);
    off();
    reg.register(target, vi.fn());
    expect(events).toEqual(["changed", "changed"]);
  });
});
