// 圈字段（c-agent-field-point）：把某格指给作家——滚动过去＋红框闪动。
// 各页面注册 focus 目标（visibleRegistry 复用，target 后缀 "focus"）时共用本
// helper：打开折叠区（<details>）→ 居中滚动 → 重播闪动动画。元素找不到返回
// false，调用方静默放弃（agent 的话术兜底位置描述，不谎报「已圈上」）。

const FLASH_CLASS = "ai-field-flash";
const FLASH_MS = 2400;
// 每元素登记在途定时器：同格连圈先取消旧圈——否则旧定时器到点摘类会把
// 新动画砍掉一半（review 2026-12-11 P3）。
const flashTimers = new WeakMap<Element, number>();

export function revealAndFlashField(el: Element | null | undefined): boolean {
  if (!el) return false;
  const details = el.closest("details");
  if (details && !details.open) details.open = true;
  // jsdom 未实现 scrollIntoView（判例：prosemirror 同款 unhandled）——有才滚
  if (typeof el.scrollIntoView === "function") {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  // 先移除再强制重排后加回：同格连点/连续圈也能重播动画
  el.classList.remove(FLASH_CLASS);
  void (el as HTMLElement).offsetWidth;
  el.classList.add(FLASH_CLASS);
  const prev = flashTimers.get(el);
  if (prev !== undefined) window.clearTimeout(prev);
  const handle = window.setTimeout(() => {
    el.classList.remove(FLASH_CLASS);
    flashTimers.delete(el);
  }, FLASH_MS);
  flashTimers.set(el, handle);
  return true;
}
