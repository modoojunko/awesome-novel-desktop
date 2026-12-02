// assistantFill——助手可见写入的共享动效原语（c-agent-visible-page-fill）。
// 纯函数、无 React 依赖：文本逐字、列表逐项、数值滑动、折叠展开、控件高亮、
// aria-live 终值播报。全部尊重 prefers-reduced-motion 与 AbortSignal。

export type FillKind = "text" | "list" | "rows" | "number" | "enum";

export interface FieldFillSpec {
  kind: FillKind;
  /** 文本/列表上限（超出截断，避免把超长值动画进控件）。 */
  maxLen?: number;
}

export interface FillTiming {
  /** 文本动画总时长；默认按字数 500–1600ms。 */
  duration?: number;
  /** 列表逐项间隔；默认 100ms。 */
  interval?: number;
  signal?: AbortSignal;
}

export class FillAbortedError extends Error {
  constructor() {
    // 会被卡片/面板的 catch 直接上屏：说人话，别露内部代号。
    super("这次写入中断了，没有保存——再点一次采纳就行");
    this.name = "FillAbortedError";
  }
}

// IME 组合输入跟踪：组合期间不启动逐字动画（先完成组合或取消），避免吞字。
let composing = false;
if (typeof document !== "undefined") {
  document.addEventListener("compositionstart", () => {
    composing = true;
  }, true);
  document.addEventListener("compositionend", () => {
    composing = false;
  }, true);
}

/** 等当前 IME 组合结束（无组合立即返回；最长 timeoutMs，防事件缺失挂死）。 */
export function whenCompositionEnds(timeoutMs = 3000): Promise<void> {
  if (!composing || typeof document === "undefined") return Promise.resolve();
  return new Promise((resolve) => {
    let timer: number | null = null;
    const done = () => {
      document.removeEventListener("compositionend", done, true);
      if (timer !== null) window.clearTimeout(timer);
      resolve();
    };
    document.addEventListener("compositionend", done, true);
    timer = window.setTimeout(done, timeoutMs);
  });
}

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
}

function raf(cb: FrameRequestCallback): number {
  if (typeof requestAnimationFrame === "function") return requestAnimationFrame(cb);
  return window.setTimeout(() => cb(performance.now()), 16);
}

function caf(id: number): void {
  if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
  else window.clearTimeout(id);
}

function abortError(): FillAbortedError {
  return new FillAbortedError();
}

/** 统一 AbortSignal 包装：abort 立即 reject，settle 后移除监听。 */
function abortable(
  signal: AbortSignal | undefined,
  exec: (settle: (ok: boolean) => void) => void,
): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    let settled = false;
    const onAbort = () => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", onAbort);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    const settle = (ok: boolean) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", onAbort);
      if (ok) resolve();
      else reject(abortError());
    };
    exec(settle);
  });
}

/** 文本逐字；reduced-motion 直接一次给全文。 */
export function streamText(
  text: string,
  onChunk: (partial: string) => void,
  timing: FillTiming = {},
): Promise<void> {
  if (timing.signal?.aborted) return Promise.reject(abortError());
  const full = String(text ?? "");
  if (!full) {
    onChunk("");
    return Promise.resolve();
  }
  if (prefersReducedMotion() || typeof performance === "undefined") {
    onChunk(full);
    return Promise.resolve();
  }
  return abortable(timing.signal, (settle) => {
    const started = performance.now();
    const duration = timing.duration ?? Math.min(1600, Math.max(500, full.length * 3.5));
    const signal = timing.signal;
    const tick = (now: number) => {
      if (signal?.aborted) return; // abort 监听已 reject
      const p = Math.min(1, (now - started) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      onChunk(full.slice(0, Math.max(1, Math.floor(full.length * eased))));
      if (p < 1) raf(tick);
      else {
        onChunk(full);
        settle(true);
      }
    };
    raf(tick);
  });
}

/** 列表/条目逐项；reduced-motion 直接给全量。 */
export function revealList<T>(
  items: readonly T[],
  onChunk: (partial: T[]) => void,
  timing: FillTiming = {},
): Promise<void> {
  if (timing.signal?.aborted) return Promise.reject(abortError());
  const list = [...items];
  if (prefersReducedMotion()) {
    onChunk(list);
    return Promise.resolve();
  }
  return abortable(timing.signal, (settle) => {
    const signal = timing.signal;
    const interval = timing.interval ?? 100;
    let index = 0;
    const step = () => {
      if (signal?.aborted) return; // abort 监听已 reject
      index += 1;
      onChunk(list.slice(0, index));
      if (index >= list.length) {
        settle(true);
        return;
      }
      window.setTimeout(step, interval);
    };
    if (list.length === 0) {
      onChunk([]);
      settle(true);
      return;
    }
    step();
  });
}

/** 数值滑动；reduced-motion 直接给终值。 */
export function animateNumber(
  from: number,
  to: number,
  onChunk: (value: number) => void,
  timing: FillTiming = {},
): Promise<void> {
  if (timing.signal?.aborted) return Promise.reject(abortError());
  if (prefersReducedMotion() || from === to) {
    onChunk(to);
    return Promise.resolve();
  }
  return abortable(timing.signal, (settle) => {
    const started = performance.now();
    const duration = timing.duration ?? 600;
    const signal = timing.signal;
    const tick = (now: number) => {
      if (signal?.aborted) return; // abort 监听已 reject
      const p = Math.min(1, (now - started) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      const value = Math.round(from + (to - from) * eased);
      onChunk(value);
      if (p < 1) raf(tick);
      else {
        onChunk(to);
        settle(true);
      }
    };
    raf(tick);
  });
}

/** 展开祖先 <details>/[data-collapsed="true"]，滚入视口；返回是否可见。 */
export function ensureVisible(el: Element | null): boolean {
  if (!el) return false;
  let parent: Element | null = el.parentElement;
  while (parent) {
    if (parent instanceof HTMLDetailsElement) parent.open = true;
    if (parent.getAttribute?.("data-collapsed") === "true") {
      parent.setAttribute("data-collapsed", "false");
    }
    parent = parent.parentElement;
  }
  el.scrollIntoView?.({ block: "center", inline: "nearest" });
  if (el.getClientRects().length > 0) return true;
  if (!el.isConnected) return false;
  // jsdom 无布局：已连接且祖先链没有显式隐藏（display:none/visibility:hidden）视为可见；
  // 真实浏览器里被隐藏的字段仍会被祖先样式拦下。
  let node: Element | null = el;
  while (node) {
    const style = window.getComputedStyle(node);
    if (style.display === "none" || style.visibility === "hidden") return false;
    node = node.parentElement;
  }
  return true;
}

/** 控件短暂高亮（只改颜色/阴影，不改尺寸）；reduced-motion 下静态高亮。 */
export function flashField(el: Element | null, ms = 900): void {
  if (!el) return;
  el.classList.remove("ai-fill-flash");
  // 强制重排，保证连续两次高亮都能播放
  void (el as HTMLElement).offsetWidth;
  el.classList.add("ai-fill-flash");
  window.setTimeout(() => el.classList.remove("ai-fill-flash"), ms);
}

const ANNOUNCE_ID = "ai-fill-announce";

/** aria-live 终值播报（只播一次；不逐字）。 */
export function announce(text: string): void {
  if (typeof document === "undefined" || !text) return;
  let node = document.getElementById(ANNOUNCE_ID);
  if (!node) {
    node = document.createElement("div");
    node.id = ANNOUNCE_ID;
    node.setAttribute("aria-live", "polite");
    node.setAttribute("aria-atomic", "true");
    node.style.position = "absolute";
    node.style.width = "1px";
    node.style.height = "1px";
    node.style.overflow = "hidden";
    node.style.clip = "rect(0 0 0 0)";
    node.style.whiteSpace = "nowrap";
    document.body.appendChild(node);
  }
  node.textContent = text;
}
