/**
 * 4.4：把可撤销 write effect 的轻量身份缓存到本机 localStorage。
 *
 * 写 effect 本身仍是服务端 agent_write_effects 事实；缓存只让“页面卸载/刷新后
 * 从回执再次撤销”仍能找到 effect_id/version/undoable，不含授权语义。
 * 撤销/冲突后以服务端回执与最新 state 为准；缓存失败静默（不影响主流程）。
 */
import type { WriteEffectState } from "./reducer";

const PREFIX = "ai-novel:write-effects:";

export function writeEffectsStorageKey(projectId: string): string {
  return `${PREFIX}${projectId}`;
}

export function loadPersistedWriteEffects(projectId: string): WriteEffectState[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(writeEffectsStorageKey(projectId));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is WriteEffectState =>
        Boolean(item) &&
        typeof item === "object" &&
        typeof (item as { id?: unknown }).id === "string" &&
        typeof (item as { novelId?: unknown }).novelId === "string" &&
        typeof (item as { entityType?: unknown }).entityType === "string",
    );
  } catch {
    return [];
  }
}

export function savePersistedWriteEffects(
  projectId: string,
  effects: WriteEffectState[],
): void {
  if (typeof window === "undefined") return;
  try {
    const undoable = effects.filter(
      (effect) =>
        effect.novelId === projectId &&
        effect.undoable &&
        !effect.undoneAt,
    );
    window.localStorage.setItem(
      writeEffectsStorageKey(projectId),
      JSON.stringify(undoable),
    );
  } catch {
    /* localStorage 不可用/配额满：不影响服务端 effect 与当前页撤销 */
  }
}

export function clearPersistedWriteEffects(projectId: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(writeEffectsStorageKey(projectId));
  } catch {
    /* ignore */
  }
}
