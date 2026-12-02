// assistantFill 纯函数：逐字/逐项/滑动/折叠展开/高亮/播报/取消。
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  FillAbortedError,
  animateNumber,
  announce,
  ensureVisible,
  flashField,
  revealList,
  streamText,
} from "@/lib/assistantFill";

function motion(reduced: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: reduced && q.includes("prefers-reduced-motion"),
    media: q,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));
}

function rafCollector() {
  const cbs: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    cbs.push(cb);
    return cbs.length;
  });
  vi.stubGlobal("cancelAnimationFrame", vi.fn());
  return cbs;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  document.body.innerHTML = "";
});

describe("assistantFill", () => {
  it("reduced-motion：文本/列表/数值都直接给终值", async () => {
    motion(true);
    const text: string[] = [];
    await streamText("新简介", (p) => text.push(p));
    expect(text).toEqual(["新简介"]);

    const lists: string[][] = [];
    await revealList(["甲", "乙"], (p) => lists.push(p));
    expect(lists).toEqual([["甲", "乙"]]);

    const nums: number[] = [];
    await animateNumber(3, 8, (n) => nums.push(n));
    expect(nums).toEqual([8]);
  });

  it("文本逐字：按帧推进，取消后 reject FillAbortedError", async () => {
    motion(false);
    const cbs = rafCollector();
    const chunks: string[] = [];
    const controller = new AbortController();
    const p = streamText("abcdefghij", (s) => chunks.push(s), {
      signal: controller.signal,
      duration: 100,
    });
    cbs[0](performance.now() + 50);
    expect(chunks[chunks.length - 1].length).toBeLessThan(10);
    cbs[cbs.length - 1](performance.now() + 500);
    await p;
    expect(chunks[chunks.length - 1]).toBe("abcdefghij");

    const aborted = streamText("abcdef", () => {}, { signal: controller.signal });
    controller.abort();
    await expect(aborted).rejects.toBeInstanceOf(FillAbortedError);
  });

  it("列表逐项：按间隔逐条给前缀", async () => {
    motion(false);
    vi.useFakeTimers();
    const lists: string[][] = [];
    const p = revealList(["a", "b", "c"], (x) => lists.push(x), { interval: 100 });
    expect(lists).toEqual([["a"]]);
    await vi.advanceTimersByTimeAsync(250);
    await p;
    expect(lists[lists.length - 1]).toEqual(["a", "b", "c"]);
  });

  it("ensureVisible：展开 details 并滚入；仍不可见返回 false", () => {
    const details = document.createElement("details");
    const el = document.createElement("div");
    details.appendChild(el);
    document.body.appendChild(details);
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    expect(ensureVisible(el)).toBe(true);
    expect(details.open).toBe(true);
    expect(el.scrollIntoView).toHaveBeenCalled();

    const hidden = document.createElement("div");
    Object.defineProperty(hidden, "getClientRects", { value: () => [] });
    hidden.style.display = "none";
    document.body.appendChild(hidden);
    expect(ensureVisible(hidden)).toBe(false);
    expect(ensureVisible(null)).toBe(false);
  });

  it("flashField 加类并在超时后移除；announce 写 aria-live 只播终值", () => {
    vi.useFakeTimers();
    const el = document.createElement("div");
    document.body.appendChild(el);
    flashField(el);
    expect(el.classList.contains("ai-fill-flash")).toBe(true);
    vi.advanceTimersByTime(1000);
    expect(el.classList.contains("ai-fill-flash")).toBe(false);

    announce("已写进简介。");
    const live = document.getElementById("ai-fill-announce");
    expect(live?.getAttribute("aria-live")).toBe("polite");
    expect(live?.textContent).toBe("已写进简介。");
  });
});

describe("IME 组合输入与中断文案", () => {
  it("composition 期间 whenCompositionEnds 等待结束才放行", async () => {
    const { whenCompositionEnds } = await import("@/lib/assistantFill");
    document.dispatchEvent(new Event("compositionstart"));
    let released = false;
    const pending = whenCompositionEnds(2000).then(() => {
      released = true;
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(released).toBe(false);
    document.dispatchEvent(new Event("compositionend"));
    await pending;
    expect(released).toBe(true);
  });

  it("中断错误对外是中文人话（不露 fill aborted）", () => {
    expect(new FillAbortedError().message).not.toContain("fill aborted");
    expect(new FillAbortedError().message).toContain("没有保存");
  });
});
