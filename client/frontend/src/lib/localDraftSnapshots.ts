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
type LocalDraftCapture = (label?: string) => {
  fields: string[];
  values: Record<string, unknown>;
  restore: () => void;
  scope: string;
} | null;
const captureRegistry = new Map<string, LocalDraftCapture>();
type LocalDraftValueApplier = {
  fields: string[];
  writeValues: (values: Record<string, unknown>) => void;
};
const applierRegistry = new Map<string, LocalDraftValueApplier>();
/** 跨 DataEnter 重挂的刷新快照：先挂此 owner，新 hook 挂载后 adopt 回自己的 owner。 */
export const REFRESH_DRAFT_OWNER = "__assistant-refresh__";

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

/** hook 注册“给定 field 值与 restore 均可写回当前挂载表单”的 applier。 */
export function registerLocalDraftApplier(
  ownerId: string,
  applier: LocalDraftValueApplier,
): () => void {
  applierRegistry.set(ownerId, applier);
  return () => {
    if (applierRegistry.get(ownerId) === applier) applierRegistry.delete(ownerId);
  };
}

function applyLocalDraftValues(
  fields: string[],
  values: Record<string, unknown>,
): void {
  for (const applier of applierRegistry.values()) {
    if (!fields.every((field) => applier.fields.includes(field))) continue;
    const patch: Record<string, unknown> = {};
    for (const field of fields) patch[field] = values[field];
    applier.writeValues(patch);
    return;
  }
  // 新表单尚未挂载/字段不在当前表单：保留快照，等待可应用的挂载实例。
  throw new Error("当前表单尚未挂载，无法载入草稿");
}

/**
 * 4.2：settingsDirty 时 effect-refresh 前调用：深拷贝所有仍 dirty 的字段并
 * 转成可跨 DataEnter 重挂的 detached snapshot（owner=REFRESH_DRAFT_OWNER）。
 * 新 hook 挂载后通过 adoptRefreshDraftSnapshots 接管 owner；restore 动态找
 * 当前 applier 写入表单，不会调用旧实例的 write 或 saveFields。
 */
export function captureLocalDraftSnapshotsForRefresh(
  label?: string,
  scope?: string,
): number {
  clearLocalDraftSnapshotsForOwner(REFRESH_DRAFT_OWNER);
  let count = 0;
  for (const capture of captureRegistry.values()) {
    const captured = capture(label);
    if (!captured || captured.fields.length === 0) continue;
    // 4.2 的 settings effect-refresh 只抓当前设置页的 hook；隐藏的卷/章表单
    // 不因 settings 域刷新被误 snapshot。
    if (scope !== undefined && captured.scope !== scope) continue;
    const values = captured.values;
    pushLocalDraftSnapshot({
      ownerId: REFRESH_DRAFT_OWNER,
      fields: captured.fields,
      prompt: `助手已更新「${label?.trim() || captured.fields.join("、")}」。你没保存的草稿已在本页保留。`,
      restore: () => applyLocalDraftValues(captured.fields, values),
    });
    count += 1;
  }
  return count;
}

/** 刷新重挂后的新 hook 接管匹配 fields 的 detached snapshot（之后卸载会清它）。 */
export function adoptRefreshDraftSnapshots(
  ownerId: string,
  supportedFields: string[],
): void {
  let changed = false;
  const entries = state.entries.map((entry) => {
    if (
      entry.ownerId !== REFRESH_DRAFT_OWNER ||
      !entry.fields.every((field) => supportedFields.includes(field))
    ) {
      return entry;
    }
    changed = true;
    return { ...entry, ownerId };
  });
  if (changed) publish({ entries, notice: state.notice });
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
