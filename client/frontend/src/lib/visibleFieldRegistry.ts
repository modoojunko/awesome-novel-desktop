// 可见写回注册表（c-agent-visible-page-fill）。
// 目标键含 projectId：A 书的写回不会命中 B 书页面；页面卸载/切换时注销。
// 同一个键重复注册以最后一次为准；cleanup 只在仍是该 fn 时才删（防 StrictMode 双挂）。

export type VisibleApply = (
  value: unknown,
  meta?: { label?: string; action?: string; auto?: boolean },
) => Promise<string | null>;

export type VisibleTargetKind = "settings" | "chapter" | "volume";

const SEP = "\u0001";

export function visibleTarget(
  projectId: string,
  kind: VisibleTargetKind,
  ...parts: string[]
): string {
  return [kind, projectId, ...parts].join(SEP);
}

export interface VisibleFieldRegistry {
  register(target: string, fn: VisibleApply): () => void;
  apply(target: string, value: unknown, meta?: { label?: string; action?: string; auto?: boolean }): Promise<string | null>;
  has(target: string): boolean;
  clear(): void;}

export function createVisibleFieldRegistry(): VisibleFieldRegistry {
  const map = new Map<string, VisibleApply>();
  return {
    register(target, fn) {
      map.set(target, fn);
      return () => {
        if (map.get(target) === fn) map.delete(target);
      };
    },
    async apply(target, value, meta) {
      const fn = map.get(target);
      if (!fn) return null;
      return await fn(value, meta);
    },
    has(target) {
      return map.has(target);
    },
    clear() {
      map.clear();
    },
  };
}
