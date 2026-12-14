/**
 * 章节默认字数模块（c-chapter-default-words）：归一 / 缓存读写 / 变更订阅 /
 * 后端 book-prefs 读写。覆盖率契约文件（coverage-contract.ts）——四支 100%。
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const apiState = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiState }));

import {
  CHAPTER_WORD_TARGET_DEFAULT,
  CHAPTER_WORD_TARGET_MAX,
  CHAPTER_WORD_TARGET_MIN,
  cacheChapterWordTarget,
  chapterWordTargetIssue,
  getCachedChapterWordTarget,
  isBelowChapterFloor,
  loadChapterWordTarget,
  normalizeChapterWordTarget,
  plotCountHint,
  saveChapterWordTarget,
  subscribeChapterWordTarget,
  wordTargetFloor,
} from "@/lib/chapterTarget";

beforeEach(() => {
  localStorage.clear();
  apiState.get.mockReset();
  apiState.put.mockReset();
});

describe("normalizeChapterWordTarget", () => {
  it("合法值原样（含字符串形态），四舍五入到整字", () => {
    expect(normalizeChapterWordTarget(3000)).toBe(3000);
    expect(normalizeChapterWordTarget("2800")).toBe(2800);
    expect(normalizeChapterWordTarget(2500.4)).toBe(2500);
    expect(normalizeChapterWordTarget(CHAPTER_WORD_TARGET_MIN)).toBe(500);
    expect(normalizeChapterWordTarget(CHAPTER_WORD_TARGET_MAX)).toBe(6000);
  });

  it("空/非数/越界一律回落缺省 2500", () => {
    expect(normalizeChapterWordTarget(undefined)).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget(null)).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget("")).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget("abc")).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget(NaN)).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget(400)).toBe(CHAPTER_WORD_TARGET_DEFAULT);
    expect(normalizeChapterWordTarget(6001)).toBe(CHAPTER_WORD_TARGET_DEFAULT);
  });
});

describe("缓存读写与订阅", () => {
  it("未缓存 → 缺省；缓存值 → 归一读回", () => {
    expect(getCachedChapterWordTarget("p1")).toBe(2500);
    localStorage.setItem("pref.book.p1.chapter_words", "3200");
    expect(getCachedChapterWordTarget("p1")).toBe(3200);
    localStorage.setItem("pref.book.p1.chapter_words", "99999");
    expect(getCachedChapterWordTarget("p1")).toBe(2500);
  });

  it("localStorage 读取抛错 → 缺省（隐私模式兜底）", () => {
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    expect(getCachedChapterWordTarget("p1")).toBe(2500);
    spy.mockRestore();
  });

  it("cacheChapterWordTarget 写缓存并派发变更事件（订阅者收到）", () => {
    const seen: number[] = [];
    const off = subscribeChapterWordTarget(() => seen.push(1));
    const safe = cacheChapterWordTarget("p1", 3000);
    expect(safe).toBe(3000);
    expect(localStorage.getItem("pref.book.p1.chapter_words")).toBe("3000");
    expect(seen).toHaveLength(1);
    off();
    cacheChapterWordTarget("p1", 2600);
    expect(seen).toHaveLength(1);
  });

  it("跨页签 storage 事件同样触发订阅回调", () => {
    const fn = vi.fn();
    const off = subscribeChapterWordTarget(fn);
    window.dispatchEvent(new StorageEvent("storage"));
    expect(fn).toHaveBeenCalledTimes(1);
    off();
  });

  it("localStorage 写入抛错 → 事件照常派发＋本会话读取由内存覆盖接管（评审 2026-10-10）", () => {
    // 预置旧缓存值：落盘失败后读取 MUST 取新值而非残留旧值（隐私模式防「旧值冒充最新」）
    localStorage.setItem("pref.book.p-mem.chapter_words", "2500");
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("quota");
    });
    const fn = vi.fn();
    const off = subscribeChapterWordTarget(fn);
    expect(cacheChapterWordTarget("p-mem", 3000)).toBe(3000);
    expect(fn).toHaveBeenCalledTimes(1); // 吞事件会让工作台文案与真值劈叉
    expect(getCachedChapterWordTarget("p-mem")).toBe(3000); // 非 localStorage 里的 2500
    off();
    spy.mockRestore();
    // 落盘恢复成功 → 覆盖清除，读取回归 localStorage 单源
    cacheChapterWordTarget("p-mem", 2800);
    expect(localStorage.getItem("pref.book.p-mem.chapter_words")).toBe("2800");
    expect(getCachedChapterWordTarget("p-mem")).toBe(2800);
  });

  it("内存覆盖只接管网写失败的本会话：正常项目读取不受影响", () => {
    localStorage.setItem("pref.book.p-other.chapter_words", "2600");
    cacheChapterWordTarget("p-other", 3200);
    expect(getCachedChapterWordTarget("p-other")).toBe(3200);
  });
});

describe("后端读写", () => {
  it("load 读回后端值并回灌缓存", async () => {
    apiState.get.mockResolvedValue({ chapter_word_target: 3000 });
    await expect(loadChapterWordTarget("p1")).resolves.toBe(3000);
    expect(apiState.get).toHaveBeenCalledWith("/novels/p1/settings/book-prefs");
    expect(localStorage.getItem("pref.book.p1.chapter_words")).toBe("3000");
  });

  it("load 空态（未设置/响应缺字段）→ 缺省并回灌", async () => {
    apiState.get.mockResolvedValue({});
    await expect(loadChapterWordTarget("p1")).resolves.toBe(2500);
    apiState.get.mockResolvedValue(null);
    await expect(loadChapterWordTarget("p1")).resolves.toBe(2500);
  });

  it("save PUT 归一值，成功后才更新缓存", async () => {
    apiState.put.mockResolvedValue({ chapter_word_target: 3200 });
    await expect(saveChapterWordTarget("p1", "3200")).resolves.toBe(3200);
    expect(apiState.put).toHaveBeenCalledWith("/novels/p1/settings/book-prefs", {
      chapter_word_target: 3200,
    });
    expect(localStorage.getItem("pref.book.p1.chapter_words")).toBe("3200");
  });

  it("save 越界值先归一为本档缺省再提交", async () => {
    apiState.put.mockResolvedValue({ chapter_word_target: 2500 });
    await expect(saveChapterWordTarget("p1", 99999)).resolves.toBe(2500);
    expect(apiState.put).toHaveBeenCalledWith("/novels/p1/settings/book-prefs", {
      chapter_word_target: 2500,
    });
  });

  it("save 响应缺字段 → 用提交值回写缓存", async () => {
    apiState.put.mockResolvedValue({});
    await expect(saveChapterWordTarget("p1", 2800)).resolves.toBe(2800);
    expect(localStorage.getItem("pref.book.p1.chapter_words")).toBe("2800");
  });

  it("save 失败抛错且不动缓存（调用方保持可重试）", async () => {
    localStorage.setItem("pref.book.p1.chapter_words", "2600");
    apiState.put.mockRejectedValue(new Error("500"));
    await expect(saveChapterWordTarget("p1", 3000)).rejects.toThrow("500");
    expect(localStorage.getItem("pref.book.p1.chapter_words")).toBe("2600");
  });
});

describe("chapterWordTargetIssue（弹窗保存前校验，评审 2026-10-10）", () => {
  it("空/纯空白＝回落缺省，放行", () => {
    expect(chapterWordTargetIssue("")).toBeNull();
    expect(chapterWordTargetIssue("   ")).toBeNull();
  });

  it("区间内整数（含首尾空白）放行", () => {
    expect(chapterWordTargetIssue(String(CHAPTER_WORD_TARGET_MIN))).toBeNull();
    expect(chapterWordTargetIssue(String(CHAPTER_WORD_TARGET_MAX))).toBeNull();
    expect(chapterWordTargetIssue(" 3200 ")).toBeNull();
  });

  it("越界/非整数给出区间文案（拦截保存，不静默改写成缺省）", () => {
    expect(chapterWordTargetIssue("6500")).toBe(
      `章节默认字数需在 ${CHAPTER_WORD_TARGET_MIN}-${CHAPTER_WORD_TARGET_MAX} 之间`,
    );
    expect(chapterWordTargetIssue("499")).toMatch(/之间$/);
    expect(chapterWordTargetIssue("12.5")).toMatch(/之间$/);
    expect(chapterWordTargetIssue("abc")).toMatch(/之间$/);
  });
});

describe("plotCountHint（c-scene-density，与后端 ai_plot.plot_count_hint 同档对拍）", () => {
  it("密度带 330–500 字/条，单调爬升到存储上限 12（档位不提前饱和）", () => {
    expect(plotCountHint(500)).toBe("4–6 条场景");
    expect(plotCountHint(1500)).toBe("4–6 条场景");
    expect(plotCountHint(2000)).toBe("6–8 条场景");
    expect(plotCountHint(2400)).toBe("6–8 条场景");
    expect(plotCountHint(2500)).toBe("6–8 条场景");
    expect(plotCountHint(2999)).toBe("6–8 条场景");
    expect(plotCountHint(3000)).toBe("8–10 条场景");
    expect(plotCountHint(3999)).toBe("8–10 条场景");
    expect(plotCountHint(4000)).toBe("10–12 条场景");
    expect(plotCountHint(6000)).toBe("10–12 条场景");
  });
});

describe("wordTargetFloor（与后端 write/chapter_writer.word_target_floor 同口径）", () => {
  it("目标 -10%，向下取整", () => {
    expect(wordTargetFloor(2500)).toBe(2250);
    expect(wordTargetFloor(3000)).toBe(2700);
    expect(wordTargetFloor(999)).toBe(899);
    expect(wordTargetFloor(500)).toBe(450);
    expect(wordTargetFloor(6000)).toBe(5400);
  });
});

describe("isBelowChapterFloor（续写入口常驻判定）", () => {
  it("按本章有效目标判，不固定用本书默认 2500", () => {
    expect(isBelowChapterFloor(2300, 4000)).toBe(true); // 4000 下限 3600
    expect(isBelowChapterFloor(2300, 2500)).toBe(false); // 2500 下限 2250
    expect(isBelowChapterFloor(1300, 1500)).toBe(true); // 1500 下限 1350
    expect(isBelowChapterFloor(1400, 1500)).toBe(false);
    expect(isBelowChapterFloor(0, 2500)).toBe(false);
  });
});
