// chatApi——助手 SSE 流式客户端（c-writing-agent 批E）。
// 事件契约对齐后端 assistant/loop.py；解析骨架沿用 lib/ai.ts（sawTerminal 判死
// ＋401 认证统一出口），事件幂等交给 useChatSession（本层只转发）。

import { getToken } from "./auth";
import { getApiBaseUrl } from "./env";
import { handleAuthExpiry } from "./api";
import { detailMessage } from "./ai";
// 客户端账本（c-wkwebview-sse-sink-probe 调查观测）：诊断开关默认关，零行为变更
import { ledgerRecord, startLedgerFlush, stopLedgerFlush } from "./sseLedger";

const API_BASE = `${getApiBaseUrl()}/api`;

/** 后端 assistant/loop.py 事件契约（批E 前端消费面）。 */
export type AgentEvent = {
  type:
    | "run_start"
    | "clear"
    | "step_start"
    | "step_end"
    | "thinking"
    | "narration"
    | "narration_delta"
    | "artifact"
    | "permission_required"
    | "gate"
    | "gate_result"
    | "run_end"
    | "effect"
    | "plan"
    | "error";
  runId?: string;
  stepId?: string;
  tool?: string;
  domain?: string;
  label?: string;
  resultNote?: string;
  /** 本步工具入参（step_end）——工具卡展开的参数预览 */
  args?: Record<string, unknown>;
  /** 本步是否成功（step_end）——过程泡泡绿勾/红叉 */
  ok?: boolean;
  /** 本步内模型 API 调用记录（coding agent 反馈口径，boss 拍板 2026-11-15） */
  apiCalls?: { op: string; model: string; ms: number; tokens_in: number; tokens_out: number; ok: boolean }[];
  text?: string;
  cardId?: string;
  kind?: string;
  payload?: unknown;
  gateId?: string;
  preview?: unknown;
  humanOnly?: boolean;
  reason?: string;
  feature?: string;
  tierRequired?: string;
  tier_required?: string;
  approved?: boolean;
  refusal?: string;
  message?: string;
  usage?: string;
  steps?: number;
  toolCalls?: number;
  degraded?: boolean;
  /** 任务计划快照（c-agent-action-contract；plan 事件与 run_end 最终态） */
  plan?: unknown;
  planIncomplete?: number;
  /** run_end 携带本轮写操作 effects（NovelWorkspace 按域刷新） */
  effects?: { action: string; domain: string; target?: string; description?: string }[];
  /** 单条即时 effect 事件（c-agent-nav：navigate 中途翻页，不等 run_end） */
  action?: string;
  target?: string;
  description?: string;
};

export interface AssistantStreamHandlers {
  onEvent: (event: AgentEvent) => void;
  onError: (message: string, kind?: string) => void;
  onDone?: () => void;
  /** 停滞自愈（c-agent-sse-stall-selfheal）：读流 40s 无任何活动被判定停滞并
   *  中止后回调——调用方 SHALL 走会话层拉平（GET /session）补齐终态 */
  onStall?: () => void;
}

/** 停滞检测窗：≈2–3 个服务端心跳间隔（15s），40s 无活动即判停滞 */
const STALL_WINDOW_MS = 40_000;
/** 检测节拍（watchdog 轮询粒度，非判定窗） */
const STALL_CHECK_MS = 5_000;

/** 助手能力面（c-agent-dialog-prose）：前端按 dialog_prose 切正文「生成正文」chip
 *  形态——true=command 型进对话框编排；false=env 熔断（ASSISTANT_PROSE_FLOW=off）
 *  直开。探测失败 fail-open（缺省开启；旧后端没有该端点也不挡直开）。 */
export async function getAssistantCapabilities(
  projectId: string,
): Promise<{ dialog_prose: boolean }> {
  try {
    const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/capabilities`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    });
    if (!r.ok) return { dialog_prose: true };
    const j = await r.json();
    return { dialog_prose: j?.dialog_prose !== false };
  } catch {
    return { dialog_prose: true };
  }
}

/** 后端 AssistantSession 序列化（GET /session 回看）。 */
export interface AssistantSessionMessage {
  id: string;
  seq: number;
  role: string;
  page: string;
  content: string;
  cardKind: string;
  status: string;
  payload: Record<string, unknown>;
  createdAt: string;
}

export interface AssistantContextUsage {
  estTokens: number;
  window: number;
  pct: number;
}

export async function loadAssistantSession(
  projectId: string,
  thread = "",
  signal?: AbortSignal,
): Promise<{
  sessionId: string;
  pageCursor: string;
  grants: Record<string, unknown>;
  context?: AssistantContextUsage;
  messages: AssistantSessionMessage[];
}> {
  const q = thread ? `?thread=${encodeURIComponent(thread)}` : "";
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/session${q}`, {
    headers: { Authorization: `Bearer ${getToken()}` },
    // 停滞自愈轮询（c-agent-sse-stall-selfheal）：单拍超时即 abort，释放同域
    // 连接（后端 hang 时挂起 fetch 累积会打满浏览器连接池）
    signal,
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "会话读取失败"));
  return await r.json();
}

export async function resetAssistantSession(projectId: string, thread = ""): Promise<void> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/session/reset`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ thread }),
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "重置失败"));
}

/** 产物卡采纳回执落库（重开书后「已采纳」徽标与 stale 防护不丢）。 */
export async function adoptAssistantMessage(projectId: string, cardId: string): Promise<void> {
  await apiJsonWithAuth(
    `${API_BASE}/novels/${projectId}/assistant/messages/${encodeURIComponent(cardId)}/adopt`,
    {},
  );
}

export async function approveGate(
  projectId: string,
  gateId: string,
  decision: "approved" | "denied",
): Promise<void> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ gateId, decision }),
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "批复失败"));
}

export async function setPermissionTier(
  projectId: string,
  tier: "confirm_each" | "allow_book" | "allow_all",
): Promise<void> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/permission-tier`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ tier }),
  });
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "档位设置失败"));
}

/** 停止当前线程的在跑 run（服务端协同取消——已产出保留；openworker 停止语义）。 */
export async function stopAssistantRun(projectId: string, thread: string): Promise<void> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ thread }),
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "停止失败"));
}

/**
 * 助手对话流：POST /assistant/chat（SSE）。返回 abort 函数（中断＝已产出保留）。
 * 终态口径：run_end｜error 见过才算干净结束；两者皆无＝服务端异常中止，按失败收尾
 * （c-prose-stream-silent-hang 同口径——SHALL NOT 静默永挂）。
 */
export function streamAssistantChat(
  projectId: string,
  body: {
    message: string;
    page: string;
    thread?: string;
    focus?: { ref: string };
    tool_hint?: { tool: string; args: Record<string, unknown> };
    /** 页面态（c-agent-page-ops）：unsaved 进提示词；prose_text 只进工具上下文
     *  （c-agent-prose-checks：read_prose_checks 现算用），绝不进提示词 */
    page_state?: { unsaved?: string[]; prose_text?: string };
    /** 深度思考开关（c-agent-thinking-bubbles）：显式覆盖 API 配置的思考开关 */
    thinking?: boolean;
    /** 助手本轮按次模型覆盖对（c-agent-thinking-bubbles）：不改本书绑定 */
    api_config_id?: string;
    model?: string;
  },
  handlers: AssistantStreamHandlers,
): () => void {
  const controller = new AbortController();
  // 停滞判定触发的中止标记（.catch 与读循环共享作用域——用户主动 stop 不置位）
  let stallFired = false;
  fetch(`${API_BASE}/novels/${projectId}/assistant/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify(body),
    signal: controller.signal,
  })
    .then(async (response) => {
      if (!response.ok) {
        if (response.status === 401) {
          handleAuthExpiry();
          handlers.onError("登录状态已失效，请重新登录");
          return;
        }
        const err = await response.json().catch(() => ({ detail: response.statusText }));
        handlers.onError(`${detailMessage(err?.detail, "助手出错")}（HTTP ${response.status}）`);
        return;
      }
      const reader = response.body?.getReader();
      if (!reader) {
        handlers.onError("无法读取响应流");
        return;
      }
      const decoder = new TextDecoder();
      let buffer = "";
      let sawTerminal = false;
      // 停滞检测（c-agent-sse-stall-selfheal）：任意传输活动（字节/心跳行）刷新
      // lastActivity；40s 无活动＝停滞 → abort 读流交调用方走会话层拉平。
      // 服务端停车期每 15s 发 `: ping` 注释行（合法静默不误判）。
      let lastActivity = Date.now();
      const stallTimer = setInterval(() => {
        if (Date.now() - lastActivity > STALL_WINDOW_MS) {
          stallFired = true;
          clearInterval(stallTimer);
          ledgerRecord({ kind: "event", detail: "stall" });
          try {
            controller.abort();
          } catch {
            /* 已断开 */
          }
        }
      }, STALL_CHECK_MS);
      // 客户端账本（c-wkwebview-sse-sink-probe）：chunk 级+行级双粒度，诊断
      // 开关（VITE_SSE_LEDGER）默认关＝零行为变更；反向导出与 stop 同生命周期
      startLedgerFlush(API_BASE, projectId);
      try {
        while (true) {
          const { done, value } = await reader.read();
          lastActivity = Date.now();
          if (done) break;
          ledgerRecord({ kind: "chunk", bytes: value?.byteLength ?? 0 });
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";
          for (const line of lines) {
            if (line.startsWith(":")) {
              // SSE 心跳注释行（服务端停车/长静默期 15s 一条）：记账本供对拍，
              // 不作业务事件
              ledgerRecord({ kind: "event", detail: "ping" });
              continue;
            }
            if (!line.startsWith("data: ")) continue;
            try {
              const data = JSON.parse(line.slice(6)) as AgentEvent;
              ledgerRecord({
                kind: "event",
                detail: String(data.type ?? "?"),
                run: String((data as Record<string, unknown>).runId ?? "-"),
                bytes: line.length,
              });
              if (data.type === "run_end" || data.type === "error") sawTerminal = true;
              handlers.onEvent(data);
            } catch {
              /* 非 JSON 行跳过 */
            }
          }
        }
      } finally {
        clearInterval(stallTimer);
      }
      stopLedgerFlush();
      if (!sawTerminal) {
        handlers.onError("连接中断——已产出的内容都保留着，重发即可继续。");
      } else {
        handlers.onDone?.();
      }
    })
    .catch((e: unknown) => {
      if ((e as Error)?.name === "AbortError") {
        // 停滞判定触发的中止 → 交调用方走会话层拉平（自愈）；用户主动停止静默
        if (stallFired) {
          stopLedgerFlush();
          handlers.onStall?.();
        }
        return;
      }
      handlers.onError((e as Error)?.message || "连接失败");
    });
  return () => controller.abort();
}

/** 助手人格（顶栏控制中心入口；作家可查看/编辑/恢复默认——boss 拍板 2026-11-15）。 */
export interface AssistantPersona {
  identity: Record<string, string>;
  customized: boolean;
}

export async function loadAssistantPersona(
  projectId: string,
): Promise<AssistantPersona> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/persona`, {
    headers: { Authorization: `Bearer ${getToken()}` },
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "人格读取失败"));
  return await r.json();
}

export async function updateAssistantPersona(
  projectId: string,
  identity: Record<string, string>,
): Promise<AssistantPersona> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/persona`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify({ identity }),
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "人格保存失败"));
  return await r.json();
}

export async function clearAssistantPersona(projectId: string): Promise<void> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/persona`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${getToken()}` },
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "恢复默认失败"));
}

// ── c-agent-kb-memory 3.5：书级记忆 / 画像管理投影 ──────────────────────
export interface MemorySource {
  kind: string;
  message_id?: string | null;
  interaction_id?: string | null;
  consent_kind?: string | null;
}
export interface BookMemoryItem {
  id: string;
  kind: string;
  content: string;
  effective: boolean;
  status: string;
  status_label: string;
  cleared: boolean;
  disabled: boolean;
  cleared_at: string | null;
  disabled_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  revision: string;
  version: string;
  updated_version: string;
  source: MemorySource;
  source_message_id?: string | null;
  source_interaction_id?: string | null;
  consent_kind?: string | null;
  actions: string[];
  locator: string;
  anchor: string;
  reason?: string | null;
}
export interface BookMemoryGroup {
  key: string;
  label: string;
  description?: string;
  kind?: string;
  count: number;
  items?: BookMemoryItem[];
  subgroups?: Array<{
    key: string;
    label: string;
    kind?: string;
    count: number;
    items: BookMemoryItem[];
  }>;
}
export interface BookMemoryProfileSummary {
  entry?: { key?: string; label?: string };
  status?: string;
  paused?: boolean;
  cleared?: boolean;
  cleared_at?: string | null;
  has_content?: boolean;
  pending_proposal_count?: number;
  actions?: Record<string, string>;
}
export interface BookMemoryManagement {
  ok?: boolean;
  novel_id: string;
  entry: { key: string; label: string; always_visible?: boolean; tab?: string; section?: string };
  main_entry: { key: string; label: string; always_visible?: boolean; tab?: string; section?: string };
  groups: BookMemoryGroup[];
  inactive: BookMemoryGroup;
  counts: { for_body: number; notes: number; decisions: number; inactive: number };
  clear_groups: Array<{ key: string; label: string; kind: string; enabled: boolean }>;
  profile_entry?: { key?: string; label?: string };
  profile?: BookMemoryProfileSummary;
}
export interface ProfilePendingProposal {
  id: string;
  kind: string;
  status: string;
  revision: number;
  original_text: string | null;
  final_text: string | null;
  source_message_id: string | null;
  source_run_id: string | null;
  consent_kind: string | null;
  consent_message_id: string | null;
  created_at: string | null;
  decided_at: string | null;
  decided_by: string | null;
  superseded_by_id: string | null;
}
export interface WriterProfileManagement {
  entry?: { key?: string; label?: string };
  status: string;
  has_content: boolean;
  paused: boolean;
  cleared: boolean;
  cleared_at: string | null;
  updated_at: string | null;
  sections: Record<string, unknown>;
  pending_proposals: ProfilePendingProposal[];
  actions?: { update?: string; pause?: string; clear?: string };
}

async function assistantJsonWithAuth<T>(
  url: string,
  init: RequestInit,
  fallback: string,
): Promise<T> {
  const r = await fetch(url, {
    ...init,
    headers: {
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      Authorization: `Bearer ${getToken()}`,
      ...(init.headers ?? {}),
    },
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) {
    throw new Error(
      detailMessage((await r.json().catch(() => null))?.detail, fallback),
    );
  }
  return (await r.json()) as T;
}

/** “设定 › 写作记忆”服务端投影（用于正文 / 只用于对话 / 停用或已清）。 */
export async function loadBookMemoryManagement(
  projectId: string,
): Promise<BookMemoryManagement> {
  return await assistantJsonWithAuth<BookMemoryManagement>(
    `${API_BASE}/novels/${projectId}/assistant/memory`,
    {},
    "记忆读取失败",
  );
}

/** 逐条停用/恢复（只改当前书条目；不经旧 memory API）。 */
export async function setBookMemoryDisabled(
  projectId: string,
  memoryId: string,
  disabled: boolean,
): Promise<{ ok: boolean; item?: BookMemoryItem; disabled: boolean }> {
  return await assistantJsonWithAuth(
    `${API_BASE}/novels/${projectId}/assistant/memory/${encodeURIComponent(memoryId)}/${disabled ? "disable" : "enable"}`,
    { method: "POST", body: JSON.stringify({ disabled }) },
    disabled ? "停用失败" : "恢复失败",
  );
}

export async function deleteBookMemory(
  projectId: string,
  memoryId: string,
): Promise<{ ok: boolean; id: string; deleted: boolean }> {
  return await assistantJsonWithAuth(
    `${API_BASE}/novels/${projectId}/assistant/memory/${encodeURIComponent(memoryId)}`,
    { method: "DELETE" },
    "删除失败",
  );
}

export async function clearBookMemoryGroup(
  projectId: string,
  group: "clear_writing_rules" | "clear_notes",
): Promise<{ ok?: boolean; [key: string]: unknown }> {
  return await assistantJsonWithAuth(
    `${API_BASE}/novels/${projectId}/assistant/memory/clear`,
    { method: "POST", body: JSON.stringify({ group }) },
    "清空失败",
  );
}

/** 画像管理投影：状态、清空水位 + 敏感 profile_proposal pending（独立接口）。 */
export async function loadProfileManagement(
  projectId: string,
): Promise<WriterProfileManagement> {
  return await assistantJsonWithAuth<WriterProfileManagement>(
    `${API_BASE}/novels/${projectId}/assistant/profile/management`,
    {},
    "画像读取失败",
  );
}

export async function loadWriterProfile(
  projectId: string,
): Promise<{ sections: Record<string, unknown>; paused: boolean }> {
  const r = await fetch(`${API_BASE}/novels/${projectId}/assistant/profile`, {
    headers: { Authorization: `Bearer ${getToken()}` },
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "画像读取失败"));
  return await r.json();
}

export async function updateWriterProfile(
  projectId: string,
  updates: Record<string, unknown>,
): Promise<void> {
  await apiJsonWithAuth(`${API_BASE}/novels/${projectId}/assistant/profile/update`, {
    updates,
  });
}

export async function clearWriterProfile(projectId: string): Promise<void> {
  await apiJsonWithAuth(`${API_BASE}/novels/${projectId}/assistant/profile/clear`, {});
}

export async function pauseWriterProfile(
  projectId: string,
  paused: boolean,
): Promise<void> {
  await apiJsonWithAuth(`${API_BASE}/novels/${projectId}/assistant/profile/pause`, {
    paused,
  });
}

async function apiJsonWithAuth(url: string, data: unknown): Promise<void> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` },
    body: JSON.stringify(data),
  });
  if (r.status === 401) {
    handleAuthExpiry();
    throw new Error("登录状态已失效，请重新登录");
  }
  if (!r.ok) throw new Error(detailMessage((await r.json().catch(() => null))?.detail, "操作失败"));
}

/** 上下文容量：tokens → 「万」口语刻度（128000 → 「12.8万」；9999 → 「9999」）。 */
export function formatWan(n: number): string {
  if (n >= 10000) {
    const v = (n / 10000).toFixed(1).replace(/\.0$/, "");
    return `${v}万`;
  }
  return String(Math.max(0, Math.round(n)));
}
