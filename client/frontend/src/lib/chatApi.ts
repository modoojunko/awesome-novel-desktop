// chatApi——助手管理接口客户端（人格 / 记忆 / 画像 / 能力面）。
// 旧 v1 对话 SSE、旧 session/adopt/approve/permission-tier/stop 端点已随后端退役删除；
// v2 对话发送/命令由 assistantSync 模块负责。

import { getToken } from "./auth";
import { getApiBaseUrl } from "./env";
import { handleAuthExpiry } from "./api";
import { detailMessage } from "./ai";

const API_BASE = `${getApiBaseUrl()}/api`;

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
