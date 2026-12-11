// 圈字段（c-agent-field-point）：把某格指给作家——滚动过去＋红框闪动。
// 各页面注册 focus 目标（visibleRegistry 复用，target 后缀 "focus"）时共用本
// helper：打开折叠区（<details>）→ 居中滚动 → 重播闪动动画。元素找不到返回
// false，调用方静默放弃（agent 的话术兜底位置描述，不谎报「已圈上」）。

const FLASH_CLASS = "ai-field-flash";
const FLASH_MS = 2400;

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
  window.setTimeout(() => el.classList.remove(FLASH_CLASS), FLASH_MS);
  return true;
}
