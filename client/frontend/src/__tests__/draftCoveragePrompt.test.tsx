/** c-agent-client-sync 4.2/4.4：覆盖提示的本地草稿快照（仅内存/挂载期）与两动作分离。 */
// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import DraftCoveragePrompt from "@/components/novel/settings/DraftCoveragePrompt";
import {
  captureLocalDraftSnapshotBeforeUndo,
  captureLocalDraftSnapshotsForRefresh,
  clearAllLocalDraftSnapshots,
  getLocalDraftSnapshotState,
} from "@/lib/localDraftSnapshots";

function motion(reduced: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: reduced && q.includes("prefers-reduced-motion"),
    media: q, onchange: null, addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  motion(true);
  clearAllLocalDraftSnapshots();
  window.localStorage.clear();
  window.sessionStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
  clearAllLocalDraftSnapshots();
});

function setup() {
  let baseline = "已保存";
  const form = { current: { synopsis: "作家旧草稿" } as Record<string, unknown> };
  const save = vi.fn(async (fields: Record<string, unknown>) => {
    baseline = String(fields.synopsis ?? "");
  });
  const el = document.createElement("div");
  Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
  el.scrollIntoView = vi.fn();
  const hook = renderHook(() =>
    useAssistantFieldFill({
      specs: { synopsis: { kind: "text" } },
      read: () => form.current,
      write: (patch) => {
        form.current = { ...form.current, ...patch };
      },
      saveFields: save,
      resolveElement: () => el,
      isFieldDirty: () => form.current.synopsis !== baseline,
    }),
  );
  return { form, save, hook, getBaseline: () => baseline };
}

describe("DraftCoveragePrompt · 本地草稿快照与载入", () => {
  it("dirty 覆盖前快照并展示非阻塞提示；载入只回表单、不保存、仍 dirty；卸载重挂后动作消失", async () => {
    const prompt = render(<DraftCoveragePrompt />);
    const { form, save, hook } = setup();
    await act(async () => {
      await hook.result.current.applyPatchVisible(
        { synopsis: "助手新值" },
        { receipt: "写进简介。", label: "简介", source: "auto" },
      );
    });
    await waitFor(() =>
      expect(screen.getByTestId("draft-coverage-prompt").textContent).toContain(
        "助手已更新「简介」。你没保存的草稿已在本页保留。",
      ),
    );
    expect(screen.getByTestId("draft-coverage-prompt").textContent).toContain(
      "只把草稿放回表单，不会撤销助手已写入的内容",
    );
    // 本组件不造第二个“撤销助手这次更新”入口；那是对话 effect 卡的动作。
    expect(screen.queryByRole("button", { name: "撤销助手这次更新" })).toBeNull();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    expect(form.current.synopsis).toBe("助手新值");
    expect(save).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "载入我的未保存草稿" }));
    await waitFor(() => expect(form.current.synopsis).toBe("作家旧草稿"));
    expect(save).toHaveBeenCalledTimes(1); // 只写表单，不发第二次保存/请求
    expect(form.current.synopsis).not.toBe("助手新值"); // 仍是未保存草稿（未 save）
    expect(screen.getByTestId("draft-coverage-notice").textContent).toBe(
      "已载入你的未保存草稿（还没有保存）。",
    );

    // 再产生一个 dirty 覆盖快照，然后卸载 hook（切页/刷新语义）：动作随页面挂载期消失。
    await act(async () => {
      await hook.result.current.applyPatchVisible(
        { synopsis: "助手再写" },
        { receipt: "写进简介。", label: "简介", source: "auto" },
      );
    });
    await waitFor(() => expect(getLocalDraftSnapshotState().entries.length).toBe(1));
    hook.unmount();
    await waitFor(() => expect(screen.queryByTestId("draft-coverage-prompt")).toBeNull());
    expect(getLocalDraftSnapshotState().entries).toEqual([]);
    // 重挂（新表单实例）也不会把旧快照带回来。
    const next = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => ({ synopsis: "助手再写" }),
        write: () => {},
        saveFields: async () => {},
        resolveElement: () => document.createElement("div"),
      }),
    );
    expect(screen.queryByText("载入我的未保存草稿")).toBeNull();
    next.unmount();
    prompt.unmount();
  });

  it("resetKey 改变（切页/切书）清掉旧草稿动作；mounted 期间其它状态不落持久存储", async () => {
    const prompt = render(<DraftCoveragePrompt />);
    const form = { current: { synopsis: "作家旧草稿" } as Record<string, unknown> };
    const el = document.createElement("div");
    Object.defineProperty(el, "getClientRects", { value: () => [{ width: 1, height: 1 }] });
    el.scrollIntoView = vi.fn();
    const options = {
      specs: { synopsis: { kind: "text" as const } },
      read: () => form.current,
      write: (patch: Record<string, unknown>) => {
        form.current = { ...form.current, ...patch };
      },
      saveFields: async () => {},
      resolveElement: () => el,
      resetKey: "book-a",
      isFieldDirty: () => true,
    };
    const hook = renderHook((props: typeof options) => useAssistantFieldFill(props), {
      initialProps: options,
    });
    await act(async () => {
      await hook.result.current.applyPatchVisible(
        { synopsis: "助手新值" },
        { receipt: "写进简介。", label: "简介", source: "auto" },
      );
    });
    await waitFor(() => expect(screen.getByText("载入我的未保存草稿")).toBeTruthy());
    hook.rerender({ ...options, resetKey: "book-b" });
    await waitFor(() => expect(screen.queryByText("载入我的未保存草稿")).toBeNull());
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    prompt.unmount();
    hook.unmount();
  });

  it("撤销助手这次更新之前 capture 当前仍有 dirty 的字段：只快照、不保存、可回表单", async () => {
    // setup 的 form 相对已保存基线仍是 dirty（即已载入草稿的同类场景）。
    const { form, save, hook } = setup();
    expect(form.current.synopsis).toBe("作家旧草稿");
    expect(captureLocalDraftSnapshotBeforeUndo("卷纲 · title")).toBe(1);
    const entry = getLocalDraftSnapshotState().entries[0]!;
    expect(entry.prompt).toContain("助手已更新「卷纲 · title」");
    expect(entry.prompt).toContain("你没保存的草稿已在本页保留");
    expect(save).not.toHaveBeenCalled();
    const prompt = render(<DraftCoveragePrompt />);
    fireEvent.click(screen.getByRole("button", { name: "载入我的未保存草稿" }));
    await waitFor(() => expect(form.current.synopsis).toBe("作家旧草稿"));
    expect(save).not.toHaveBeenCalled();
    prompt.unmount();
    hook.unmount();
  });

  it("effect-refresh dirty snapshot 跨越 DataEnter 重挂：新 hook 接管，载入只写新表单且不保存", async () => {
    const prompt = render(<DraftCoveragePrompt />);
    const oldForm = { current: { synopsis: "作家旧草稿" } as Record<string, unknown> };
    const oldHook = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => oldForm.current,
        write: (patch) => {
          oldForm.current = { ...oldForm.current, ...patch };
        },
        saveFields: async () => {},
        resolveElement: () => document.createElement("div"),
        resetKey: "project-a",
        isFieldDirty: () => true,
      }),
    );
    // 模拟 effect-refresh 入口：settings 域 scope 只抓当前设置表单。
    let captured = 0;
    act(() => {
      captured = captureLocalDraftSnapshotsForRefresh("设定", "project-a");
    });
    expect(captured).toBe(1);
    expect(screen.getByTestId("draft-coverage-prompt").textContent).toContain(
      "助手已更新「设定」。你没保存的草稿已在本页保留。",
    );
    // 旧 DataEnter 子实例卸载；detached snapshot 不能被 owner cleanup 清掉。
    oldHook.unmount();
    expect(screen.getByTestId("draft-coverage-prompt")).toBeTruthy();

    const newForm = { current: { synopsis: "助手新值" } as Record<string, unknown> };
    const newSave = vi.fn(async () => {});
    const newHook = renderHook(() =>
      useAssistantFieldFill({
        specs: { synopsis: { kind: "text" } },
        read: () => newForm.current,
        write: (patch) => {
          newForm.current = { ...newForm.current, ...patch };
        },
        saveFields: newSave,
        resolveElement: () => document.createElement("div"),
        resetKey: "project-a",
        isFieldDirty: () => newForm.current.synopsis !== "助手新值",
      }),
    );
    // 新 hook mount 后 adopt snapshot，仍可从同一提示里载入旧草稿。
    fireEvent.click(screen.getByRole("button", { name: "载入我的未保存草稿" }));
    await waitFor(() => expect(newForm.current.synopsis).toBe("作家旧草稿"));
    expect(newSave).not.toHaveBeenCalled();
    expect(newForm.current.synopsis).not.toBe("助手新值"); // 只回表单，仍 dirty
    expect(screen.getByTestId("draft-coverage-notice").textContent).toBe(
      "已载入你的未保存草稿（还没有保存）。",
    );
    newHook.unmount();
    await waitFor(() => expect(screen.queryByTestId("draft-coverage-prompt")).toBeNull());
    prompt.unmount();
  });
});
