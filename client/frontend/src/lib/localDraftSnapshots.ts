/**
 * c-agent-client-sync 4.2/4.4：本地未保存字段快照（仅当前页面挂载期内存）。
 *
 * - 只在 assistant 覆盖前由 useAssistantFieldFill 记录 dirty 字段；绝不写
 *   localStorage/sessionStorage/服务端/队列/备份/单书交付。
 * - 每条记录绑 ownerId（hook 实例），owner 卸载或 resetKey 变化（切页/切书/
 *   刷新）立即清掉；整页卸载后这些回调不再存在。
 * - “载入我的未保存草稿”只调用 restore（把值写回表单，不保存、不调 API）。
 */
export interface LocalDraftSnapshot {
  id: string;
  ownerId: string;
  fields: string[];
  prompt: string;
  helper: string;
  restore: () => void;
}

export interface LocalDraftSnapshotNotice {
  ownerId: string;
  text: string;
}

export interface LocalDraftSnapshotState {
  entries: LocalDraftSnapshot[];
  notice: LocalDraftSnapshotNotice | null;
}

export const DRAFT_LOADED_NOTICE = "已载入你的未保存草稿（还没有保存）。";
export const DRAFT_LOAD_HELPER =
  "“载入我的未保存草稿”只把草稿放回表单，不会撤销助手已写入的内容。若这次写入可撤销，对话回执里的“撤销助手这次更新”是另一个独立动作。";

let seq = 0;
let state: LocalDraftSnapshotState = { entries: [], notice: null };
const listeners = new Set<() => void>();
type LocalDraftCapture = (label?: string) => { fields: string[]; restore: () => void } | null;
const captureRegistry = new Map<string, LocalDraftCapture>();

function publish(next: LocalDraftSnapshotState): void {
  state = next;
  for (const listener of [...listeners]) listener();
}

export function subscribeLocalDraftSnapshots(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getLocalDraftSnapshotState(): LocalDraftSnapshotState {
  return state;
}

/** 当前挂载页面的 hook 注册“读当前 dirty 字段并只写回表单”的 capture。 */
export function registerLocalDraftCapture(
  ownerId: string,
  capture: LocalDraftCapture,
): () => void {
  captureRegistry.set(ownerId, capture);
  return () => {
    if (captureRegistry.get(ownerId) === capture) captureRegistry.delete(ownerId);
  };
}

/** 4.4：点“撤销助手这次更新”前，先把当前表单仍 dirty 的字段再快照一次。 */
export function captureLocalDraftSnapshotBeforeUndo(label?: string): number {
  let count = 0;
  for (const [ownerId, capture] of captureRegistry) {
    const captured = capture(label);
    if (!captured || captured.fields.length === 0) continue;
    pushLocalDraftSnapshot({
      ownerId,
      fields: captured.fields,
      prompt: `助手已更新「${label?.trim() || captured.fields.join("、")}」。你没保存的草稿已在本页保留。`,
      restore: captured.restore,
    });
    count += 1;
  }
  return count;
}

export function pushLocalDraftSnapshot(input: {
  ownerId: string;
  fields: string[];
  prompt: string;
  restore: () => void;
}): LocalDraftSnapshot {
  seq += 1;
  const entry: LocalDraftSnapshot = {
    id: `draft-${seq}`,
    ownerId: input.ownerId,
    fields: [...input.fields],
    prompt: input.prompt,
    helper: DRAFT_LOAD_HELPER,
    restore: input.restore,
  };
  publish({ entries: [...state.entries, entry], notice: state.notice });
  return entry;
}

/** 卸载/切页/切书：该 owner 的所有条目及成功提示都消失（含旧闭包）。 */
export function clearLocalDraftSnapshotsForOwner(ownerId: string): void {
  const entries = state.entries.filter((entry) => entry.ownerId !== ownerId);
  const notice =
    state.notice && state.notice.ownerId === ownerId ? null : state.notice;
  if (entries.length === state.entries.length && notice === state.notice) return;
  publish({ entries, notice });
}

/** “载入我的未保存草稿”：只执行 restore（不 save、不发请求），并显示固定提示。 */
export function loadLocalDraftSnapshot(id: string): boolean {
  const entry = state.entries.find((item) => item.id === id);
  if (!entry) return false;
  try {
    entry.restore();
  } catch {
    return false;
  }
  publish({
    entries: state.entries.filter((item) => item.id !== id),
    notice: { ownerId: entry.ownerId, text: DRAFT_LOADED_NOTICE },
  });
  return true;
}

/** 测试/卸载清理用：全部丢弃（仅内存）。 */
export function clearAllLocalDraftSnapshots(): void {
  publish({ entries: [], notice: null });
}
