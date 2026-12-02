import { describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useDirtyState } from "@/hooks/useDirtyState";

describe("useDirtyState.isDirty", () => {
  it("快照就绪前为 false；current 偏离快照后变 true", () => {
    const { result, rerender } = renderHook(
      ({ v }: { v: { scenes: string } }) => useDirtyState(v, undefined),
      { initialProps: { v: { scenes: "" } } },
    );
    // 初始：无快照，不报脏
    expect(result.current.isDirty).toBe(false);

    // 快照就绪（与当前值一致）→ 不脏
    act(() => result.current.snapshotLoaded({ scenes: "" }));
    expect(result.current.isDirty).toBe(false);

    // 编辑 → 偏离快照 → 脏
    rerender({ v: { scenes: "边境城邦" } });
    expect(result.current.isDirty).toBe(true);
  });

  it("snapshotLoaded / markSaved 均复位 isDirty", () => {
    const { result, rerender } = renderHook(
      ({ v }: { v: { scenes: string } }) => useDirtyState(v, undefined),
      { initialProps: { v: { scenes: "" } } },
    );
    act(() => result.current.snapshotLoaded({ scenes: "" }));
    rerender({ v: { scenes: "x" } });
    expect(result.current.isDirty).toBe(true);

    // 重新加载（如切换角色）→ 复位
    act(() => result.current.snapshotLoaded({ scenes: "x" }));
    expect(result.current.isDirty).toBe(false);

    // 再编辑 → 脏
    rerender({ v: { scenes: "y" } });
    expect(result.current.isDirty).toBe(true);

    // 保存 → 复位
    act(() => result.current.markSaved());
    expect(result.current.isDirty).toBe(false);
  });
});

  it("markDirty：save 成功但 confirm 400 时强制回到 dirty（D14/O-4）", () => {
    const { result, rerender } = renderHook(
      ({ v }: { v: { scenes: string } }) => useDirtyState(v, undefined),
      { initialProps: { v: { scenes: "" } } },
    );
    act(() => result.current.snapshotLoaded({ scenes: "" }));
    rerender({ v: { scenes: "x" } });
    act(() => result.current.markSaved());
    expect(result.current.isDirty).toBe(false);

    act(() => result.current.markDirty());
    expect(result.current.isDirty).toBe(true);
  });

it("markDirty 只保留本地 dirty，不向宿主报「未保存」（采纳写回重载不被挡）", () => {
  const notify = vi.fn();
  const { result } = renderHook(() => useDirtyState("", notify));
  act(() => result.current.snapshotLoaded(""));
  act(() => result.current.markDirty());
  // 本地仍是「未确认」脏态（O-4），但内容已落库——不上报未保存，否则宿主
  // 的 dirty 守卫会拒绝重载，采纳写回的简介显示不出来。
  expect(result.current.isDirty).toBe(true);
  expect(notify.mock.calls.some(([d]) => d === true)).toBe(false);
});

it("markDirty 后真正编辑仍上报未保存；markSaved 清掉强制脏", () => {
  const notify = vi.fn();
  const { result, rerender } = renderHook(
    ({ v }: { v: string }) => useDirtyState(v, notify),
    { initialProps: { v: "" } },
  );
  act(() => result.current.snapshotLoaded(""));
  act(() => result.current.markDirty());
  notify.mockClear();

  rerender({ v: "新简介" });
  expect(notify).toHaveBeenCalledWith(true);

  act(() => result.current.markSaved());
  expect(result.current.isDirty).toBe(false);
  expect(notify).toHaveBeenCalledWith(false);
});
