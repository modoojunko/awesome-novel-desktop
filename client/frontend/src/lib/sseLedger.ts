/** SSE 客户端账本（c-wkwebview-sse-sink-probe 调查型观测）。
 *
 * 双端对拍的客户端半边：读循环逐 chunk（计数/字节）与逐事件行（seq 指纹）
 * 记入 window.__sseLedger；诊断开关 VITE_SSE_LEDGER 烘焙期生效（默认关＝
 * 生产零行为变更）。真机 WKWebView 无 DevTools——账本经反向导出通道
 * （POST 后端 diagnostic 端点）出仓，与 service 侧 assistant_sse_out 对拍
 * 定位「服务端 write 完成 vs 客户端 read 到账」之间的吞点（12-12 案发盲区）。
 *
 * 纯观测零行为变更：记录失败静默（账本不成为新故障面）。
 */

import { getToken } from "./auth";

export type LedgerEntry = {
  /** wall clock 毫秒（Date.now——诊断对拍只求两端同钟可 diff，不追求单调） */
  t: number;
  kind: "chunk" | "event" | "flush" | "export";
  /** chunk：本次 read 字节数；event：事件 type */
  detail?: string;
  /** event 行：服务端 runId＋type＋steps 指纹（与服务侧账本 n 序对拍用） */
  run?: string;
  bytes?: number;
};

const MAX_ENTRIES = 5000;
const FLUSH_INTERVAL_MS = 10_000;
/** 单批上限——与后端 diagnostic 端点 entries[:500] 裁剪口径一致 */
const BATCH_MAX = 500;

declare global {
  interface Window {
    __sseLedger?: LedgerEntry[];
  }
}

export const sseLedgerEnabled: boolean = import.meta.env.VITE_SSE_LEDGER === "1";

function ledger(): LedgerEntry[] {
  if (typeof window === "undefined") return [];
  if (!window.__sseLedger) window.__sseLedger = [];
  return window.__sseLedger;
}

export function ledgerRecord(e: Omit<LedgerEntry, "t">): void {
  if (!sseLedgerEnabled) return;
  try {
    const arr = ledger();
    arr.push({ t: Date.now(), ...e });
    if (arr.length > MAX_ENTRIES) {
      const removed = arr.length - MAX_ENTRIES;
      arr.splice(0, removed);
      // 环形裁剪后导出游标同移，防止「裁掉的历史」被当作未导出重投
      exportCursor = Math.max(0, exportCursor - removed);
    }
  } catch {
    /* 观测静默 */
  }
}

/** 反向导出：批次 POST 到后端 diagnostic 端点（app 卡死时 console 不可达，
 * 后端拉取通道是唯一出仓路径——其可靠性本身是本调查的验证项之一）。
 * 游标推进（非截尾重投）：burst 模式下单轮 >500 条也不丢中间账。 */
let flushTimer: ReturnType<typeof setInterval> | null = null;
let flushApi: { apiBase: string; projectId: string } | null = null;
let exportCursor = 0;

function exportBatch(apiBase: string, projectId: string): void {
  try {
    const arr = ledger();
    if (arr.length <= exportCursor) return;
    const batch = arr.slice(exportCursor, exportCursor + BATCH_MAX);
    exportCursor += batch.length;
    const token = getToken();
    // Authorization 内联在 fetch 调用文本内（api-auth-guard 扫描面）；端点同
    // 鉴权面——漏带必 401（12-13 复核实锤）
    void fetch(`${apiBase}/novels/${projectId}/assistant/diagnostics/sse-ledger`, {
      method: "POST",
      headers: token
        ? { "Content-Type": "application/json", Authorization: `Bearer ${token}` }
        : { "Content-Type": "application/json" },
      body: JSON.stringify({ entries: batch }),
      keepalive: true,
    });
    ledgerRecord({ kind: "export", detail: `batch=${batch.length}` });
  } catch {
    /* 观测静默 */
  }
}

export function startLedgerFlush(apiBase: string, projectId: string): void {
  if (!sseLedgerEnabled) return;
  flushApi = { apiBase, projectId };
  if (flushTimer) return;
  flushTimer = setInterval(() => {
    if (flushApi) exportBatch(flushApi.apiBase, flushApi.projectId);
  }, FLUSH_INTERVAL_MS);
}

export function stopLedgerFlush(): void {
  if (flushTimer) {
    clearInterval(flushTimer);
    flushTimer = null;
  }
  // 收口补投：正常结束的短流也要把账本完整导出去（矩阵对拍每轮都要全账）
  if (flushApi) {
    const { apiBase, projectId } = flushApi;
    flushApi = null;
    exportBatch(apiBase, projectId);
  }
}
