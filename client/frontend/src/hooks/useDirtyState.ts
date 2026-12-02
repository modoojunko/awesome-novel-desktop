import { useCallback, useEffect, useRef, useState } from "react";

/**
 * P2-1 脏状态跟踪：current 偏离上次「加载/保存」快照时通知 onDirtyChange(true)。
 * 父组件（AdvancedSettingsView）据此在切换面板前弹确认，避免未保存输入被静默丢弃。
 *
 * 用法：
 *   const { isDirty, snapshotLoaded, markSaved } = useDirtyState(currentShape, onDirtyChange);
 *   // 挂载 fetch 落库后：
 *   snapshotLoaded(normalizedPayload);
 *   // 保存成功后：
 *   markSaved();
 *
 * isDirty 为 state 值（每次渲染重建，勿放 effect deps）；
 * snapshotLoaded / markSaved 为稳定引用（useCallback），可安全放入 effect deps。
 */
export function useDirtyState(
  current: unknown,
  onDirtyChange: ((dirty: boolean) => void) | undefined,
) {
  const [isDirty, setIsDirty] = useState(false);
  const snapshotRef = useRef<string | null>(null);
  /** O-4 强制脏（save 成功但 confirm 400）：本地保留「未确认」，内容本身已落库。 */
  const forcedDirtyRef = useRef(false);
  const currentRef = useRef(current);
  currentRef.current = current;
  const notifyRef = useRef(onDirtyChange);
  notifyRef.current = onDirtyChange;

  // 每次渲染对比；快照未就绪（null，仍在加载）不报。
  // 上行只报「有未保存的改动」——forced dirty 是「未确认」不是「未保存」：报给宿主
  // 会挡住 agent 采纳写回后的面板重载（真机：简介采纳成功、输入框仍空，随后存草稿
  // 又把采纳内容覆盖成空）。快照未就绪时的强制脏仍上报（与旧行为一致，防丢编辑）。
  useEffect(() => {
    if (snapshotRef.current === null) {
      if (forcedDirtyRef.current) notifyRef.current?.(true);
      return;
    }
    const changed = JSON.stringify(currentRef.current) !== snapshotRef.current;
    setIsDirty(changed || forcedDirtyRef.current);
    notifyRef.current?.(changed);
  });

  const snapshotLoaded = useCallback((value: unknown) => {
    forcedDirtyRef.current = false;
    snapshotRef.current = JSON.stringify(value);
    setIsDirty(false);
    notifyRef.current?.(false);
  }, []);

  const markSaved = useCallback(() => {
    forcedDirtyRef.current = false;
    snapshotRef.current = JSON.stringify(currentRef.current);
    setIsDirty(false);
    notifyRef.current?.(false);
  }, []);

  /** 强制回到 dirty（O-4：save 成功但 confirm 400 时，不假装已确认）。
   *  只翻本地 isDirty，不向宿主报「未保存」——内容已落库，报上去会误挡采纳刷新。 */
  const markDirty = useCallback(() => {
    forcedDirtyRef.current = true;
    setIsDirty(true);
  }, []);

  /** 读取当前快照（banned-words-into-style：commit 服务端并入禁用词后，调用方
   *  基于旧快照局部替换两键再 snapshotLoaded——用户未保存的其他编辑保持 dirty）。 */
  const getSnapshot = useCallback((): unknown | null => {
    if (snapshotRef.current === null) return null;
    try {
      return JSON.parse(snapshotRef.current);
    } catch {
      return null;
    }
  }, []);

  return { isDirty, snapshotLoaded, markSaved, markDirty, getSnapshot };
}
