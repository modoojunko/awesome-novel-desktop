// 全局数据刷新总线（c-volume-tree-refresh）：写侧只声明「哪类数据变了」，
// 数据源（两套卷章树/章数据/设定面板/角色 stale）各自订阅自刷。
// 取代三套并存的刷新机制：chapter:archived 特殊 window 事件、onEffects 域分支
// 手写消费、seq counter 各处自转——新增数据源只加订阅，写侧零改动。

export type DataDomain = "volumes" | "chapters" | "settings" | "kb";

const EVENT = "app:data-changed";

/** 写侧调用：声明哪些类别的数据变了（调用方不需要知道谁在消费）。 */
export function notifyDataChanged(domains: DataDomain[]): void {
  if (!domains.length) return;
  window.dispatchEvent(new CustomEvent(EVENT, { detail: { domains } }));
}

/** 数据源订阅：返回退订函数（useEffect cleanup 直接用）。
 *  收到的 domains 为本次变化的全集，按需各自判断要不要刷。 */
export function onDataChanged(handler: (domains: DataDomain[]) => void): () => void {
  const onEvent = (e: Event) => {
    const domains = (e as CustomEvent<{ domains?: DataDomain[] }>).detail?.domains ?? [];
    if (domains.length) handler(domains);
  };
  window.addEventListener(EVENT, onEvent);
  return () => window.removeEventListener(EVENT, onEvent);
}
