// useAssistantFieldFill：服务端写入后的可见呈现 + 4.2/4.4 本地草稿快照。
// 旧的 saveFields/record 字段级保存/回执撤销已随 v1 路径删除；hook 不写请求。
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import {
  FieldNotVisibleError,
  useAssistantFieldFill,
} from "@/hooks/useAssistantFieldFill";
import {
  clearAllLocalDraftSnapshots,
  getLocalDraftSnapshotState,
  loadLocalDraftSnapshot,
} from "@/lib/localDraftSnapshots";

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

function makeEl(tag: "div" | "textarea" = "div") {
  const el = document.createElement(tag);
  if (tag === "div") {
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
  } else {
    document.body.appendChild(el);
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
  }
  return el;
}

beforeEach(() => {
  motion(true);
  clearAllLocalDraftSnapshots();
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("useAssistantFieldFill · 可见呈现（不保存）", () => {
  it("可见写入呈现终值并返回回执，不写服务端、不登记本地撤销", async () => {
    const form = { current: { synopsis: "旧简介" } as Record<string, unknown> };
    const el = makeEl();
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        resolveElement: () => el,
      }),
    );
    let receipt = "";
    await act(async () => {
      receipt = await result.current.applyPatchVisible(
        { synopsis: "新简介" },
        { receipt: "已呈现简介。" },
      );
    });
    expect(receipt).toBe("已呈现简介。");
    expect(form.current.synopsis).toBe("新简介");
    expect(getLocalDraftSnapshotState().entries).toHaveLength(0);
  });

  it("目标不可见：抛 FieldNotVisibleError，不写表单", async () => {
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        resolveElement: () => null,
      }),
    );
    await expect(
      result.current.applyPatchVisible({ synopsis: "新" }, { receipt: "x" }),
    ).rejects.toBeInstanceOf(FieldNotVisibleError);
    expect(form.current.synopsis).toBe("旧");
  });

  it("resetKey 变化：中止在途动画，旧 Promise 落地，不写新页", async () => {
    motion(false);
    const rafCbs: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      rafCbs.push(cb);
      return rafCbs.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const el = makeEl();
    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        useAssistantFieldFill({
          specs: { synopsis: { kind: "text" } },
          read: () => form.current,
          write: (patch) => {
            form.current = { ...form.current, ...patch };
          },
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
  });

  it("填入期间目标控件 readOnly 防吞字；完成后恢复", async () => {
    const el = makeEl("textarea") as HTMLTextAreaElement;
    let readOnlyAtWrite: boolean | null = null;
    let writes = 0;
    const form = { current: { synopsis: "旧" } as Record<string, unknown> };
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          if (writes === 0) readOnlyAtWrite = el.readOnly;
          writes += 1;
          form.current = { ...form.current, ...patch };
        },
        resolveElement: () => el,
      }),
    );
    await act(async () => {
      await result.current.applyPatchVisible({ synopsis: "新" }, { receipt: "x" });
    });
    expect(readOnlyAtWrite).toBe(true);
    expect(el.readOnly).toBe(false);
  });
});

describe("useAssistantFieldFill · 4.2/4.4 草稿快照", () => {
  it("dirty 字段被服务端值覆盖前先快照；载入只回表单、仍 dirty、不写请求", async () => {
    const baseline = "原值";
    const form = { current: { synopsis: "作家正在改" } as Record<string, unknown> };
    const el = makeEl();
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        resolveElement: () => el,
        isFieldDirty: () => form.current.synopsis !== baseline,
      }),
    );

    await act(async () => {
      await result.current.applyPatchVisible(
        { synopsis: "服务端新值" },
        { receipt: "已写进简介并保存。", label: "简介" },
      );
    });
    expect(form.current.synopsis).toBe("服务端新值");
    const snapshot = getLocalDraftSnapshotState().entries[0]!;
    expect(snapshot.fields).toEqual(["synopsis"]);
    expect(snapshot.prompt).toContain("助手已更新「简介」");
    expect(snapshot.prompt).toContain("你没保存的草稿已在本页保留");
    expect(snapshot.helper).toContain("只把草稿放回表单");

    expect(loadLocalDraftSnapshot(snapshot.id)).toBe(true);
    expect(form.current.synopsis).toBe("作家正在改");
    expect(form.current.synopsis !== baseline).toBe(true); // 仍是 dirty
    expect(getLocalDraftSnapshotState().notice?.text).toBe(
      "已载入你的未保存草稿（还没有保存）。",
    );
  });

  it("一批里只 snapshot 被覆盖的 dirty 字段；干净字段不重复", async () => {
    const form = {
      current: { summary: "作家在改", challenge: "旧挑战" } as Record<string, unknown>,
    };
    const els: Record<string, HTMLElement> = {
      summary: makeEl(),
      challenge: makeEl(),
    };
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { summary: { kind: "text" }, challenge: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        resolveElement: (field) => els[field] ?? null,
        isFieldDirty: (field) => field === "summary",
      }),
    );

    await act(async () => {
      await result.current.applyPatchVisible(
        { summary: "AI 概要", challenge: "AI 挑战" },
        { receipt: "已写进章纲并保存。", label: "章纲" },
      );
    });

    expect(form.current).toMatchObject({ summary: "AI 概要", challenge: "AI 挑战" });
    const snap = getLocalDraftSnapshotState().entries[0]!;
    expect(snap.fields).toEqual(["summary"]);
    expect(snap.helper).toContain("不会撤销助手已写入的内容");
    expect(getLocalDraftSnapshotState().entries).toHaveLength(1);
  });

  it("干净字段呈现不产生草稿快照；已有的 dirty 草稿仍可 capture 且不保存", async () => {
    const form = { current: { synopsis: "已保存" } as Record<string, unknown> };
    const el = makeEl();
    const { result } = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => form.current,
        write: (patch) => {
          form.current = { ...form.current, ...patch };
        },
        resolveElement: () => el,
        resetKey: "book-a",
        isFieldDirty: () => form.current.synopsis !== "已保存",
      }),
    );
    await act(async () => {
      await result.current.applyPatchVisible(
        { synopsis: "服务端值" },
        { receipt: "已写进简介并保存。", label: "简介" },
      );
    });
    expect(getLocalDraftSnapshotState().entries).toHaveLength(0);
  });
});
