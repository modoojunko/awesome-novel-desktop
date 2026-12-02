// useAssistantFieldFill：字段级保存、回执撤销、不可见回退、串行队列。
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import {
  AutoWriteSkippedError,
  FieldNotVisibleError,
  useAssistantFieldFill,
} from "@/hooks/useAssistantFieldFill";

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

beforeEach(() => motion(true));
afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("useAssistantFieldFill", () => {
  it("填入最终值→字段级保存→回执撤销再保存", async () => {
    const form = { current: { synopsis: "旧简介" } as Record<string, unknown> };
    const save = vi.fn().mockResolvedValue(undefined);
    const record = vi.fn();
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();

    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        saveFields: save,
        record,
        resolveElement: () => el,
      }),
    );

    let receipt = "";
    await act(async () => {
      receipt = await result.current.applyPatchVisible(
        { synopsis: "新简介" },
        { receipt: "已写进简介并保存。" },
      );
    });
    expect(receipt).toBe("已写进简介并保存。");
    expect(form.current.synopsis).toBe("新简介");
    expect(save).toHaveBeenCalledWith({ synopsis: "新简介" });
    expect(record).toHaveBeenCalledTimes(1);
    expect(record.mock.calls[0][0]).toBe("已写进简介并保存。");

    await act(async () => {
      await record.mock.calls[0][1]();
    });
    expect(form.current.synopsis).toBe("旧简介");
    expect(save).toHaveBeenLastCalledWith({ synopsis: "旧简介" });
  });

  it("目标不可见：抛 FieldNotVisibleError，不保存", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => ({ synopsis: "旧" }),
        write: () => {},
        saveFields: save,
        resolveElement: () => null,
      }),
    );
    await expect(
      result.current.applyPatchVisible({ synopsis: "新" }, { receipt: "x" }),
    ).rejects.toBeInstanceOf(FieldNotVisibleError);
    expect(save).not.toHaveBeenCalled();
  });

  it("连续两次 apply 串行（后一次等待前一次保存完成）", async () => {
    const order: string[] = [];
    let release: (() => void) | null = null;
    const save = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            release = () => {
              order.push("save-1");
              resolve();
            };
          }),
      )
      .mockImplementationOnce(async () => {
        order.push("save-2");
      });
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    const form = { current: { synopsis: "" } as Record<string, unknown> };
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        saveFields: save,
        resolveElement: () => el,
      }),
    );

    let first: Promise<string>;
    let second: Promise<string>;
    act(() => {
      first = result.current.applyPatchVisible({ synopsis: "第一版" }, { receipt: "1" });
      second = result.current.applyPatchVisible({ synopsis: "第二版" }, { receipt: "2" });
    });
    await vi.waitFor(() => expect(release).not.toBeNull());
    await act(async () => {
      release?.();
      await first!;
    });
    await act(async () => {
      await second!;
    });
    expect(order).toEqual(["save-1", "save-2"]);
    expect(form.current.synopsis).toBe("第二版");
  });
});

describe("useAssistantFieldFill · 切书/切章取消", () => {
  it("resetKey 变化：中止动画、Promise 落地、不再保存", async () => {
    motion(false);
    const rafCbs: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      rafCbs.push(cb);
      return rafCbs.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const save = vi.fn().mockResolvedValue(undefined);
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();

    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        useAssistantFieldFill({
          specs: { synopsis: { kind: "text" } },
          read: () => form.current,
          write: (patch) => {
            form.current = { ...form.current, ...patch };
          },
          saveFields: save,
          resetKey,
          resolveElement: () => el,
        }),
      { initialProps: { resetKey: "p1" } },
    );

    let pending: Promise<string> | null = null;
    act(() => {
      pending = result.current.applyPatchVisible({ synopsis: "新简介" }, { receipt: "x" });
    });
    await vi.waitFor(() => expect(rafCbs.length).toBeGreaterThan(0));
    rerender({ resetKey: "p2" });
    await expect(pending).rejects.toBeInstanceOf(Error);
    expect(save).not.toHaveBeenCalled();
  });
});

describe("useAssistantFieldFill · 排队项随 resetKey 作废", () => {
  it("切章时后一个排队 apply 不落到新页面：拒绝且不保存", async () => {
    motion(true);
    let release: (() => void) | null = null;
    const save = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            release = resolve;
          }),
      )
      .mockResolvedValue(undefined);
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();

    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        useAssistantFieldFill({
          specs: { synopsis: { kind: "text" } },
          read: () => form.current,
          write: (patch) => {
            form.current = { ...form.current, ...patch };
          },
          saveFields: save,
          resetKey,
          resolveElement: () => el,
        }),
      { initialProps: { resetKey: "p1:vol-1-ch-1" } },
    );

    let first: Promise<string> | null = null;
    let second: Promise<string> | null = null;
    act(() => {
      first = result.current.applyPatchVisible({ synopsis: "旧章补丁" }, { receipt: "1" });
      second = result.current.applyPatchVisible({ synopsis: "排队补丁" }, { receipt: "2" });
    });
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));

    // 正在保存旧章时切章：排队项必须作废，不能拿旧补丁写新章。
    rerender({ resetKey: "p1:vol-1-ch-2" });
    await act(async () => {
      release?.();
      await first!;
    });
    await expect(second!).rejects.toBeInstanceOf(Error);
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).not.toHaveBeenCalledWith({ synopsis: "排队补丁" });
  });
});

describe("useAssistantFieldFill · 填入期间目标控件只读", () => {
  it("锁 readOnly 防吞字；完成后恢复", async () => {
    motion(true);
    const el = document.createElement("textarea");
    document.body.appendChild(el);
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    let readOnlyDuringSave: boolean | null = null;
    const save = vi.fn().mockImplementation(async () => {
      readOnlyDuringSave = el.readOnly;
    });
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => ({ synopsis: "旧" }),
        write: () => {},
        saveFields: save,
        resolveElement: () => el,
      }),
    );
    await act(async () => {
      await result.current.applyPatchVisible({ synopsis: "新" }, { receipt: "x" });
    });
    expect(readOnlyDuringSave).toBe(true);
    expect(el.readOnly).toBe(false);
  });
});

describe("useAssistantFieldFill · 自动授权写不抢聚焦字段", () => {
  it("source=auto 遇聚焦字段：抛 AutoWriteSkippedError、不保存；显式采纳照常", async () => {
    motion(true);
    const save = vi.fn().mockResolvedValue(undefined);
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const el = document.createElement("textarea");
    document.body.appendChild(el);
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    el.focus();

    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        saveFields: save,
        resolveElement: () => el,
      }),
    );

    await expect(
      result.current.applyPatchVisible(
        { synopsis: "自动写" },
        { receipt: "x", source: "auto" },
      ),
    ).rejects.toBeInstanceOf(AutoWriteSkippedError);
    expect(save).not.toHaveBeenCalled();

    let receipt: string | null = null;
    await act(async () => {
      receipt = await result.current.applyPatchVisible(
        { synopsis: "采纳写" },
        { receipt: "已写进。", source: "adopt" },
      );
    });
    expect(receipt).toBe("已写进。");
    expect(form.current.synopsis).toBe("采纳写");
    expect(save).toHaveBeenCalledWith({ synopsis: "采纳写" });
  });
});

describe("useAssistantFieldFill · 自动授权写不抢有未保存编辑的字段", () => {
  it("source=auto 且字段 dirty：跳过；显式采纳照常", async () => {
    motion(true);
    const save = vi.fn().mockResolvedValue(undefined);
    const form = { current: { synopsis: "作家正在改" } as Record<string, unknown> };
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        saveFields: save,
        resolveElement: () => el,
        isFieldDirty: () => true,
      }),
    );
    await expect(
      result.current.applyPatchVisible(
        { synopsis: "自动写" },
        { receipt: "x", source: "auto" },
      ),
    ).rejects.toBeInstanceOf(AutoWriteSkippedError);
    expect(save).not.toHaveBeenCalled();

    await act(async () => {
      await result.current.applyPatchVisible(
        { synopsis: "采纳写" },
        { receipt: "已写进。", source: "adopt" },
      );
    });
    expect(form.current.synopsis).toBe("采纳写");
    expect(save).toHaveBeenCalledWith({ synopsis: "采纳写" });
  });
});

describe("useAssistantFieldFill · 自动写按字段让位（同批不整批放弃）", () => {
  it("一脏一净：净字段照常落入并保存，脏字段不动，回执点名", async () => {
    motion(true);
    const save = vi.fn().mockResolvedValue(undefined);
    const record = vi.fn();
    const form = {
      current: { summary: "作家在改", challenge: "旧挑战" } as Record<string, unknown>,
    };
    const mk = () => {
      const el = document.createElement("div");
      Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
      el.scrollIntoView = vi.fn();
      return el;
    };
    const els: Record<string, HTMLElement> = { summary: mk(), challenge: mk() };
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { summary: { kind: "text" }, challenge: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        saveFields: save,
        record,
        resolveElement: (field) => els[field] ?? null,
        isFieldDirty: (field) => field === "summary",
      }),
    );

    let receipt = "";
    await act(async () => {
      receipt = await result.current.applyPatchVisible(
        { summary: "AI 概要", challenge: "AI 挑战" },
        { receipt: "已写进章纲并保存。", source: "auto" },
      );
    });

    expect(form.current.summary).toBe("作家在改");
    expect(form.current.challenge).toBe("AI 挑战");
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith({ challenge: "AI 挑战" });
    expect(receipt).toContain("另有 1 格你正在改");
    expect(record).toHaveBeenCalledWith(receipt, expect.any(Function));
  });
});
