// ProfileModal——作家画像轻量弹窗（c-writing-agent 批G 3.5 前端入口）。
// 四条件（spec §作家画像）：可查看/可编辑/可清空/可暂停——全部在本弹窗内闭环；
// c-agent-kb-memory 3.5：状态/清空水位/敏感 profile_proposal 走服务端 management 投影。
// 分区：命名口味/雷点/节奏/文风（list 用换行分隔编辑）＋自由记录（整段文本）。

import { useCallback, useEffect, useState } from "react";

import Modal from "@/components/design/Modal";
import {
  clearWriterProfile,
  loadProfileManagement,
  pauseWriterProfile,
  updateWriterProfile,
  type ProfilePendingProposal,
  type WriterProfileManagement,
} from "@/lib/chatApi";
import {
  buildInteractionApproveCommand,
  buildInteractionDenyCommand,
  buildInteractionWithdrawCommand,
  interactionCommandResult,
  interactionConfirmLabel,
  interactionConfirmReceipt,
  interactionDenyLabel,
  isAlreadyHandledOutcome,
} from "@/lib/assistantSync/assistantSyncInteraction";
import { getAssistantSyncRuntime } from "@/lib/assistantSync/assistantSyncManager";

const SECTIONS: { key: string; name: string; hint: string }[] = [
  { key: "naming", name: "命名口味", hint: "爱用的名字风格、忌讳的字（一行一条）" },
  { key: "pet_peeves", name: "雷点", hint: "讨厌的桥段、烂俗套路（一行一条）" },
  { key: "pacing", name: "节奏偏好", hint: "爽点密度、更新习惯（一段话）" },
  { key: "style", name: "文风偏好", hint: "喜欢的叙事质感（一段话）" },
  { key: "freeform", name: "自由记录", hint: "其他想让我长期记住的事（一段话）" },
];

const STATUS_LABELS: Record<string, string> = {
  active: "有效",
  paused: "已暂停学习",
  cleared: "已清空",
  empty: "暂无内容",
};

const listToText = (v: unknown): string =>
  Array.isArray(v) ? v.map(String).join("\n") : typeof v === "string" ? v : "";
const textToList = (t: string): string[] =>
  t.split("\n").map((x) => x.trim()).filter(Boolean);

function proposalText(proposal: ProfilePendingProposal): string {
  return proposal.final_text ?? proposal.original_text ?? "";
}

function proposalKindLabel(kind: string): string {
  return kind === "profile_proposal" ? "敏感画像提案" : "记忆确认";
}

export default function ProfileModal({
  projectId,
  open,
  onClose,
}: {
  projectId: string;
  open: boolean;
  onClose: () => void;
}) {
  const [sections, setSections] = useState<Record<string, unknown>>({});
  const [paused, setPaused] = useState(false);
  const [management, setManagement] = useState<WriterProfileManagement | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const data = await loadProfileManagement(projectId);
      setSections(data.sections ?? {});
      setPaused(Boolean(data.paused));
      setManagement(data);
      setDrafts({});
    } catch {
      setNotice("画像读取失败，稍后再试。");
    }
  }, [projectId]);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  /** 子卡完成 interaction 命令后重拉画像管理投影（含 pending 与状态）。 */
  const reloadAfterProposal = useCallback(
    async (message?: string) => {
      await load();
      if (message) setNotice(message);
    },
    [load],
  );

  const save = useCallback(
    async (updates: Record<string, unknown>) => {
      setBusy(true);
      try {
        await updateWriterProfile(projectId, updates);
        await load();
        setNotice("已保存。");
      } catch {
        setNotice("保存失败，稍后再试。");
      } finally {
        setBusy(false);
      }
    },
    [projectId, load],
  );

  const saveDrafts = useCallback(async () => {
    // 列表分区（命名口味/雷点）按行拆列表——直存整段字符串会被后端 agent 的
    // list 更新整体替换（review 判例 2026-11-14：曾绕过本函数直存原文）
    const updates: Record<string, unknown> = {};
    for (const s of SECTIONS) {
      const text = drafts[s.key];
      if (text === undefined) continue;
      if (s.key === "pacing" || s.key === "style" || s.key === "freeform") {
        updates[s.key] = text;
      } else {
        updates[s.key] = textToList(text);
      }
    }
    if (Object.keys(updates).length === 0) {
      setNotice("没有改动。");
      return;
    }
    await save(updates);
  }, [drafts, save]);

  const clearAll = useCallback(async () => {
    setBusy(true);
    try {
      await clearWriterProfile(projectId);
      setSections({});
      setDrafts({});
      await load();
      setNotice("画像已清空。");
    } catch {
      setNotice("清空失败，稍后再试。");
    } finally {
      setBusy(false);
    }
  }, [projectId, load]);

  const togglePause = useCallback(async () => {
    setBusy(true);
    try {
      const next = !paused;
      await pauseWriterProfile(projectId, next);
      setPaused(next);
      await load();
      setNotice(next ? "画像学习已暂停（已有内容保留）。" : "画像学习已恢复。");
    } catch {
      setNotice("操作失败，稍后再试。");
    } finally {
      setBusy(false);
    }
  }, [paused, projectId, load]);

  const sectionText = (key: string): string => {
    if (drafts[key] !== undefined) return drafts[key];
    const v = sections[key];
    return listToText(v);
  };

  const pending = management?.pending_proposals ?? [];
  const statusLabel = STATUS_LABELS[management?.status ?? ""] ?? management?.status ?? "";

  return (
    <Modal open={open} onClose={onClose} title="作家画像">
      <div className="profile-modal" data-testid="profile-modal">
        <p className="pm-hint">
          这是我长期记住的「你的口味」——起草和发散都会照着来；不进入正文生成。
          随时可改、可清空；打开「暂停学习」我就不再自动更新它。
        </p>
        {management && (
          <div
            className="pm-status"
            data-testid="profile-status-row"
            style={{ fontSize: 12 }}
          >
            <span data-testid="profile-status">画像状态：{statusLabel}</span>
            <span data-testid="profile-paused-state">
              {management.paused ? "学习已暂停" : "学习开启"}
            </span>
            <span data-testid="profile-cleared-at">
              清除水位：{management.cleared_at ?? "暂无记录"}
            </span>
          </div>
        )}
        {SECTIONS.map((s) => (
          <div key={s.key} className="pm-section">
            <b>{s.name}</b>
            <span className="pm-hint-s">{s.hint}</span>
            <textarea
              rows={s.key === "naming" || s.key === "pet_peeves" ? 3 : 2}
              value={sectionText(s.key)}
              onChange={(e) =>
                setDrafts((d) => ({ ...d, [s.key]: e.target.value }))
              }
              data-testid={`profile-${s.key}`}
            />
          </div>
        ))}
        <div className="pm-acts">
          <button
            type="button"
            className="cd-btn primary"
            disabled={busy}
            onClick={() => {
              void saveDrafts();
            }}
          >
            保存画像
          </button>
          <button
            type="button"
            className="cd-btn"
            disabled={busy}
            onClick={() => void clearAll()}
          >
            一键清空
          </button>
          <button type="button" className="cd-btn" disabled={busy} onClick={() => void togglePause()}>
            {paused ? "恢复画像学习" : "暂停画像学习"}
          </button>
        </div>

        <section
          data-testid="profile-pending-proposals"
          aria-label="敏感画像提案"
          style={{ marginTop: 12 }}
        >
          <h4 style={{ fontSize: 13, fontWeight: 600 }}>
            敏感画像提案{ pending.length > 0 ? `（${pending.length}）` : ""}
          </h4>
          <p className="pm-hint-s" data-testid="profile-proposal-hint">
            这些信息先让你确认；确认前不会写入作家画像。确认后只用于后续助手起草，不进入正文生成。
          </p>
          {pending.length === 0 ? (
            <p className="pm-hint-s" data-testid="profile-proposal-empty">
              暂无待确认的敏感画像提案。
            </p>
          ) : (
            pending.map((proposal) => (
              <ProfileProposalCard
                key={proposal.id}
                projectId={projectId}
                proposal={proposal}
                disabled={busy}
                onReload={reloadAfterProposal}
              />
            ))
          )}
        </section>

        {notice && (
          <p className="pm-notice" data-testid="profile-notice">
            {notice}
          </p>
        )}
      </div>
    </Modal>
  );
}

function ProfileProposalCard({
  projectId,
  proposal,
  disabled,
  onReload,
}: {
  projectId: string;
  proposal: ProfilePendingProposal;
  disabled: boolean;
  onReload: (message?: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(proposalText(proposal));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const source = { interactionId: proposal.id, revision: proposal.revision };
  const currentText = proposalText(proposal);

  const run = async (action: "approve" | "deny" | "withdraw", finalText?: string) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const command =
        action === "approve"
          ? buildInteractionApproveCommand(source, finalText)
          : action === "deny"
            ? buildInteractionDenyCommand(source)
            : buildInteractionWithdrawCommand(source);
      const receipt = await getAssistantSyncRuntime(projectId).manager.postCommand(command);
      const result = interactionCommandResult(receipt);
      const outcome = result?.outcome ?? receipt.outcome ?? null;
      const applied = result ? result.applied : receipt.applied === true;
      if (!applied && !isAlreadyHandledOutcome(outcome)) {
        throw new Error("操作没有生效，请稍后重试。");
      }
      const message = applied
        ? interactionConfirmReceipt(proposal.kind, action) ?? "已处理。"
        : "这条提案已在别处处理或已失效，已按服务端最新状态刷新。";
      setEditing(false);
      await onReload(message);
    } catch (caught) {
      setError((caught as Error)?.message || "操作没有成功，请重试。");
    } finally {
      setBusy(false);
    }
  };

  const confirm = () => {
    if (editing) {
      const next = draft.trim();
      if (!next) {
        setError("修改后的内容不能为空。");
        return;
      }
      void run("approve", next !== currentText ? next : undefined);
      return;
    }
    void run("approve");
  };

  const isDisabled = busy || disabled;
  return (
    <div
      data-testid={`profile-proposal-${proposal.id}`}
      data-status={proposal.status}
      className="rounded border border-[var(--border)] p-2"
      style={{ fontSize: 12, marginTop: 8 }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b>{proposalKindLabel(proposal.kind)}</b>
        <span data-testid={`profile-proposal-status-${proposal.id}`}>待确认</span>
        {proposal.source_message_id && (
          <span data-testid={`profile-proposal-source-${proposal.id}`}>
            来源消息：{proposal.source_message_id}
          </span>
        )}
      </div>
      {editing ? (
        <div>
          <textarea
            rows={3}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            disabled={isDisabled}
            aria-label="修改敏感画像提案"
            data-testid={`profile-proposal-input-${proposal.id}`}
            style={{ width: "100%" }}
          />
          <p className="pm-hint-s">
            你可以改到满意再确认；确认后以你修改后的文字为准。
          </p>
        </div>
      ) : (
        <p data-testid={`profile-proposal-text-${proposal.id}`}>{currentText}</p>
      )}
      <div className="pm-acts">
        <button
          type="button"
          className="cd-btn primary"
          disabled={isDisabled}
          data-testid={`profile-proposal-confirm-${proposal.id}`}
          onClick={confirm}
        >
          {interactionConfirmLabel(proposal.kind, editing)}
        </button>
        {editing ? (
          <button
            type="button"
            className="cd-btn"
            disabled={isDisabled}
            data-testid={`profile-proposal-cancel-edit-${proposal.id}`}
            onClick={() => {
              setEditing(false);
              setDraft(currentText);
              setError("");
            }}
          >
            取消编辑
          </button>
        ) : (
          <>
            <button
              type="button"
              className="cd-btn"
              disabled={isDisabled}
              data-testid={`profile-proposal-edit-${proposal.id}`}
              onClick={() => {
                setDraft(currentText);
                setEditing(true);
                setError("");
              }}
            >
              修改
            </button>
            <button
              type="button"
              className="cd-btn"
              disabled={isDisabled}
              data-testid={`profile-proposal-deny-${proposal.id}`}
              onClick={() => void run("deny")}
            >
              {interactionDenyLabel(proposal.kind)}
            </button>
            <button
              type="button"
              className="cd-btn"
              disabled={isDisabled}
              data-testid={`profile-proposal-withdraw-${proposal.id}`}
              onClick={() => void run("withdraw")}
            >
              撤下
            </button>
          </>
        )}
      </div>
      {error && (
        <p className="pm-notice" role="alert" data-testid={`profile-proposal-error-${proposal.id}`}>
          {error}
        </p>
      )}
      <p className="pm-hint-s">这类信息会先让你确认；确认前不会写入作家画像。</p>
    </div>
  );
}
