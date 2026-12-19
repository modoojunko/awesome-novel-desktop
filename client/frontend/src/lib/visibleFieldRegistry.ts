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
  clear(): void;
  /** 页面注册/注销可见目标时通知宿主，供隐藏页采纳结果返回后补播。 */
  onChange?(listener: () => void): () => void;
}

export function createVisibleFieldRegistry(): VisibleFieldRegistry {
  const map = new Map<string, VisibleApply>();
  const listeners = new Set<() => void>();
  const notify = () => {
    for (const listener of [...listeners]) {
      try {
        listener();
      } catch {
        // 一个订阅者失败不影响注册表与其它订阅者。
      }
    }
  };
  return {
    register(target, fn) {
      map.set(target, fn);
      notify();
      return () => {
        if (map.get(target) === fn) {
          map.delete(target);
          notify();
        }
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
      notify();
    },
    onChange(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
