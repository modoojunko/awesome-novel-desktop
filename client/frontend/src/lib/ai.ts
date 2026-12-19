import { getToken } from "./auth";
import { getApiBaseUrl } from "./env";
import { handleAuthExpiry } from "./api";
import type { ModelSelection } from "../types/api-config";

const API_BASE = `${getApiBaseUrl()}/api`;

/** 归一化后端 detail：字符串直接用；对象取 message（防 `[object Object]`）。 */
export function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail) return detail;
  if (detail && typeof detail === "object") {
    const m = (detail as { message?: unknown }).message;
    if (typeof m === "string" && m) return m;
  }
  return fallback;
}

export interface StreamCallbacks {
  onChunk: (text: string) => void;
  /** meta：done 事件附带的完工检查（ai-prompt-crafting 三工序③） */
  onDone: (fullText: string, meta?: StreamDoneMeta) => void;
  /** kind：错误类别（c-thinking-display）——thinking_timeout＝首字守卫判死，
   *  前端据此转超时卡保留已到达的思考内容；其余失败不携带。 */
  onError: (error: string, kind?: string) => void;
  /** 生成阶段（c-prose-gen-phases）：首字前的真实阶段（assemble|prompt|model）。
   *  旧后端不下发＝不触发（等待呈现停在首步、至首字到达）。 */
  onPhase?: (phase: string) => void;
  /** 思考增量（c-thinking-display）：与正文分流的独立通道；旧后端不下发＝不触发。 */
  onThinking?: (text: string) => void;
}

/** 字数校验（目标 ±10% 口径；below_limit = 低于目标 90%） */
export interface WordCheck {
  target: number;
  actual: number;
  below_limit: boolean;
  message?: string;
}

/** 叙事自查命中的规则（提示性质，非阻断） */
export interface SelfCheckIssue {
  rule: string;
  excerpts: string[];
}

export interface StreamDoneMeta {
  word_check?: WordCheck;
  self_check?: SelfCheckIssue[];
}

// ---------------------------------------------------------------------------
// Streaming SSE helpers
// ---------------------------------------------------------------------------

/** 正文流式生成的按次附加载荷（c-agent-dialog-prose）：
 *  kbPicks 键存在（空数组也算）＝agent 模式——写法块按助手挑选条目组装，
 *  跳过规则选择器；未传＝旧路径（规则选块）。 */
export interface ProseWriteExtras {
  kbPicks?: Array<{ entry_id: string; reason?: string }>;
}

export function streamChapterWrite(
  projectId: string,
  chapterRef: string,
  callbacks: StreamCallbacks,
  promptOverride?: string,
  modelSelection?: ModelSelection,
  extras?: ProseWriteExtras,
): AbortController {
  // promptOverride：方案卡/AI 弹窗定稿的提示词覆盖（空串/未传 = 后端自动组装）
  // modelSelection：按次模型对（c-prose-model-select；未传 = 本书模型）
  // extras.kbPicks：agent 模式闸（键存在即发，空数组也发）——三覆盖皆缺时不带 body，
  // 与旧链路逐字一致
  const body: Record<string, unknown> = {};
  if (promptOverride) body.prompt = promptOverride;
  if (modelSelection) {
    body.api_config_id = modelSelection.api_config_id;
    body.model = modelSelection.model;
  }
  if (extras?.kbPicks !== undefined) {
    body.kb_picks = extras.kbPicks.map((p) =>
      p.reason ? { entry_id: p.entry_id, reason: p.reason } : { entry_id: p.entry_id },
    );
  }
  return doStreamFetch(
    `${API_BASE}/novels/${projectId}/chapters/${chapterRef}/write`,
    Object.keys(body).length ? body : undefined,
    callbacks,
  );
}

/** 本书生效模型名（c-thinking-display：思考面板呈现用）。
 *  失败返回空串——面板降级为不显模型名，不阻塞思考流。 */
export async function fetchEffectiveModel(projectId: string): Promise<string> {
  try {
    const r = await fetch(`${API_BASE}/v1/novels/${projectId}/ai-model`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    });
    if (!r.ok) return "";
    const j = await r.json();
    return typeof j?.effective_model === "string" ? j.effective_model : "";
  } catch {
    return "";
  }
}

/** 字数不足一键续写（c-shortfall-refill）：POST /write/refill，无参数体。
 *  事件契约与 /write 同款（phase→chunk*→done｜error），done.full_text＝合并后整章。*/
export function streamChapterRefill(
  projectId: string,
  chapterRef: string,
  callbacks: StreamCallbacks,
): AbortController {
  return doStreamFetch(
    `${API_BASE}/novels/${projectId}/chapters/${chapterRef}/write/refill`,
    undefined,
    callbacks,
  );
}

function doStreamFetch(
  url: string,
  body: Record<string, unknown> | undefined,
  callbacks: StreamCallbacks,
): AbortController {
  const controller = new AbortController();
  const token = getToken();

  const init: RequestInit & { signal: AbortSignal } = {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
    },
    signal: controller.signal,
  };

  if (body !== undefined) {
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  fetch(url, init)
    .then(async (response) => {
      if (!response.ok) {
        // 401 走认证失效统一出口（c-fetch-unify）：SSE 流式无法复用 request()，
        // 但踢出语义必须与主栈一致（原实现只报一条文案、人留在原页）
        if (response.status === 401) {
          handleAuthExpiry();
          callbacks.onError("登录状态已失效，请重新登录");
          return;
        }
        const err = await response.json().catch(() => ({ detail: response.statusText }));
        // 状态码随文案下发：路由错位/网关错误等非业务失败不再只剩一句「Not Found」
        // （qa-night 2026-09-19 P1 附加项：AI 生成失败必须可读、可感知）
        callbacks.onError(
          `${detailMessage(err?.detail, "写作出错")}（HTTP ${response.status}）`,
        );
        return;
      }

      const reader = response.body?.getReader();
      if (!reader) {
        callbacks.onError("无法读取响应流");
        return;
      }

      const decoder = new TextDecoder();
      let buffer = "";
      // 终态事件（done/error）是否出现过：流干净结束却未见终态＝服务端异常中止
      // （c-prose-stream-silent-hang 路径①）——必须按失败收尾，SHALL NOT 静默永挂
      let sawTerminal = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          try {
            const data = JSON.parse(line.slice(6));
            if (data.type === "chunk") {
              callbacks.onChunk(data.text);
            } else if (data.type === "thinking") {
              callbacks.onThinking?.(String(data.text ?? ""));
            } else if (data.type === "done") {
              sawTerminal = true;
              callbacks.onDone(data.full_text, {
                word_check: data.word_check,
                self_check: data.self_check,
              });
            } else if (data.type === "error") {
              sawTerminal = true;
              callbacks.onError(data.error, typeof data.kind === "string" ? data.kind : undefined);
            } else if (data.type === "phase") {
              callbacks.onPhase?.(String(data.phase ?? ""));
            }
          } catch {
            // Skip malformed lines
          }
        }
      }

      // 无终态事件即收流：按失败收尾（已收到内容由调用方按「停止」语义保留）
      if (!sawTerminal) {
        callbacks.onError(
          "生成中断：未收到完成信号（可能被中断或服务异常）；已生成的部分会保留，可点「生成正文」重试",
        );
      }
    })
    .catch((err) => {
      if (err.name !== "AbortError") {
        callbacks.onError(err.message || "网络错误");
      }
    });

  return controller;
}

// ---------------------------------------------------------------------------
// Non-streaming AI helpers
// ---------------------------------------------------------------------------

export type GenreAiField =
  | "core_promise"
  | "forbidden_list"
  | "cost_ratio"
  | "battlefield";

// ---------------------------------------------------------------------------
// 简介 AI 四能力（体检/补缺失/润色沿 genre-signup-redesign；起草 c-intro-ai-draft）
// ---------------------------------------------------------------------------

export type IntroAiAction = "introspect" | "fill" | "polish" | "draft";

/** AI 前置失败的可分派原因（与后端 ai_state / detail.reason 同枚举）。 */
export type AiBlockReason = "member_required" | "no_key" | "missing_model" | "invalid";

/** 从错误里取分派原因；顺序 member_required → no_key → missing_model（invalid 归 missing_model 处理）。 */
export function aiBlockReason(e: unknown): AiBlockReason | null {
  const r = (e as { reason?: string })?.reason;
  if (r === "member_required" || r === "no_key" || r === "missing_model" || r === "invalid") {
    return r;
  }
  return null;
}

// ---------------------------------------------------------------------------
// 世界设定 v2（world-setting-v2）：只保留页面展示/校验用类型；AI 能力已统一到助手工具。
// ---------------------------------------------------------------------------

export type WorldAiField = string;

export interface WorldFaction {
  name: string;
  note: string;
}

