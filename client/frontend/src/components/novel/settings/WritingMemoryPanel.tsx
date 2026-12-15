/**
 * c-agent-kb-memory 3.5/4.2：设定 › 写作记忆常驻管理页。
 *
 * 数据唯一来源：GET /api/novels/{id}/assistant/memory。
 * - 用于正文 = 有效 writing_rule（只此组影响正文）；只用于对话 = note + 项目决定；
 * - 停用/已清 = 服务端 inactive 投影；项目决定只逐条停用/删除，无批量清空。
 * - 写操作全部走服务端投影接口，成功后重拉，不在本地猜有效状态。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  clearBookMemoryGroup,
  deleteBookMemory,
  loadBookMemoryManagement,
  setBookMemoryDisabled,
  type BookMemoryGroup,
  type BookMemoryItem,
  type BookMemoryManagement,
} from "@/lib/chatApi";

const KIND_LABEL: Record<string, string> = {
  writing_rule: "写作规矩",
  note: "笔记",
  decision: "项目决定",
};
const STATUS_LABEL: Record<string, string> = {
  active: "有效",
  disabled: "停用",
  cleared: "已清除",
};
const PROFILE_STATUS_LABEL: Record<string, string> = {
  active: "画像有效",
  paused: "已暂停学习",
  cleared: "已清空",
  empty: "暂无画像",
};
const SOURCE_LABEL: Record<string, string> = {
  user_message: "用户消息",
  interaction: "确认交互",
  book_decisions: "项目决定档案",
  unknown: "来源未知",
};

function errorText(error: unknown, fallback: string): string {
  if (error && typeof error === "object" && "message" in error) {
    const message = (error as { message?: unknown }).message;
    if (typeof message === "string" && message.trim()) return message;
  }
  return fallback;
}

function sourceText(item: BookMemoryItem): string {
  const source = item.source;
  const kind = SOURCE_LABEL[source?.kind ?? ""] ?? source?.kind ?? "来源未知";
  if (source?.kind === "interaction" || source?.interaction_id || item.source_interaction_id) {
    const id = source?.interaction_id ?? item.source_interaction_id;
    return `来源：${kind}${id ? `（${id}）` : ""}`;
  }
  const id = source?.message_id ?? item.source_message_id;
  return `来源：${kind}${id ? `（${id}）` : ""}`;
}

function ItemCard({
  item,
  busy,
  onDisable,
  onEnable,
  onDelete,
  confirmingDelete,
  onConfirmDelete,
  onCancelDelete,
  highlighted,
  onLocate,
}: {
  item: BookMemoryItem;
  busy: boolean;
  onDisable: (item: BookMemoryItem) => void;
  onEnable: (item: BookMemoryItem) => void;
  onDelete: (item: BookMemoryItem) => void;
  confirmingDelete: boolean;
  onConfirmDelete: (item: BookMemoryItem) => void;
  onCancelDelete: () => void;
  highlighted: boolean;
  onLocate: (item: BookMemoryItem) => void;
}) {
  const canDisable = item.actions.includes("disable");
  const canEnable = item.actions.includes("enable");
  const canDelete = item.actions.includes("delete");
  const status = item.status_label || STATUS_LABEL[item.status] || item.status;
  return (
    <div
      id={item.anchor}
      data-testid={`writing-memory-item-${item.id}`}
      data-kind={item.kind}
      data-status={item.status}
      data-effective={item.effective ? "true" : "false"}
      data-locator={item.locator}
      className="rounded border border-[var(--border)] p-2"
      style={{
        fontSize: 12,
        marginTop: 8,
        outline: highlighted ? "2px solid var(--accent)" : undefined,
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b>{KIND_LABEL[item.kind] ?? item.kind}</b>
        <span data-testid={`writing-memory-item-status-${item.id}`}>
          当前：{status}
        </span>
        {!item.effective && <span>不再有效</span>}
        <span data-testid={`writing-memory-item-version-${item.id}`}>
          版本 v{item.version}
        </span>
      </div>
      <div
        data-testid={`writing-memory-item-content-${item.id}`}
        style={{ marginTop: 4, whiteSpace: "pre-wrap", wordBreak: "break-word" }}
      >
        {item.content}
      </div>
      {item.reason && (
        <div data-testid={`writing-memory-item-reason-${item.id}`}>
          原因：{item.reason}
        </div>
      )}
      <div
        data-testid={`writing-memory-item-source-${item.id}`}
        className="text-[var(--muted)]"
        style={{ marginTop: 4 }}
      >
        {sourceText(item)}
        {item.updated_at ? ` · 更新于 ${item.updated_at}` : ""}
      </div>
      <div className="mt-1 flex flex-wrap gap-2">
        {canDisable && (
          <button
            type="button"
            className="rounded-md border border-[var(--border)] px-2 py-1"
            data-testid={`writing-memory-disable-${item.id}`}
            disabled={busy}
            onClick={() => onDisable(item)}
          >
            停用
          </button>
        )}
        {canEnable && (
          <button
            type="button"
            className="rounded-md border border-[var(--border)] px-2 py-1"
            data-testid={`writing-memory-enable-${item.id}`}
            disabled={busy}
            onClick={() => onEnable(item)}
          >
            恢复
          </button>
        )}
        {canDelete && (
          <button
            type="button"
            className="rounded-md border border-[var(--border)] px-2 py-1"
            data-testid={`writing-memory-delete-${item.id}`}
            disabled={busy}
            onClick={() => onDelete(item)}
          >
            删除
          </button>
        )}
        <button
          type="button"
          className="rounded-md border border-[var(--border)] px-2 py-1"
          data-testid={`writing-memory-locate-${item.id}`}
          onClick={() => onLocate(item)}
        >
          定位
        </button>
      </div>
      {confirmingDelete && (
        <div
          role="alertdialog"
          aria-label="删除记忆确认"
          data-testid={`writing-memory-confirm-delete-${item.id}`}
          className="mt-2 rounded border border-[var(--border)] p-2"
        >
          确定删除这条记忆吗？删除后不再出现在管理页，也不会再用于后续生成。
          <div className="mt-1 flex gap-2">
            <button
              type="button"
              className="rounded-md border border-[var(--accent)] px-2 py-1 text-[var(--accent)]"
              data-testid={`writing-memory-confirm-delete-yes-${item.id}`}
              disabled={busy}
              onClick={() => onConfirmDelete(item)}
            >
              确认删除
            </button>
            <button
              type="button"
              className="rounded-md border border-[var(--border)] px-2 py-1"
              data-testid={`writing-memory-confirm-delete-no-${item.id}`}
              disabled={busy}
              onClick={onCancelDelete}
            >
              取消
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function ClearControl({
  groupKey,
  label,
  confirming,
  busy,
  onAsk,
  onCancel,
  onConfirm,
}: {
  groupKey: "clear_writing_rules" | "clear_notes";
  label: string;
  confirming: boolean;
  busy: boolean;
  onAsk: () => void;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  if (confirming) {
    return (
      <div
        role="alertdialog"
        aria-label={`${label}确认`}
        data-testid={`writing-memory-confirm-clear-${groupKey}`}
        className="mt-2 rounded border border-[var(--border)] p-2"
        style={{ fontSize: 12 }}
      >
        {groupKey === "clear_writing_rules"
          ? "只清空「用于正文」的写作规矩；笔记、项目决定、作家画像、知识、书稿都不受影响。已确认卡片的历史回执保留。"
          : "只清空「对话笔记」；项目决定、写作规矩、作家画像、知识、书稿都不受影响。"}
        <div className="mt-1 flex gap-2">
          <button
            type="button"
            className="rounded-md border border-[var(--accent)] px-2 py-1 text-[var(--accent)]"
            data-testid={`writing-memory-confirm-clear-yes-${groupKey}`}
            disabled={busy}
            onClick={onConfirm}
          >
            确认清空
          </button>
          <button
            type="button"
            className="rounded-md border border-[var(--border)] px-2 py-1"
            data-testid={`writing-memory-confirm-clear-no-${groupKey}`}
            disabled={busy}
            onClick={onCancel}
          >
            取消
          </button>
        </div>
      </div>
    );
  }
  return (
    <button
      type="button"
      className="rounded-md border border-[var(--border)] px-2 py-1 text-[12px]"
      data-testid={`writing-memory-clear-${groupKey}`}
      disabled={busy}
      onClick={onAsk}
    >
      {label}
    </button>
  );
}

function MemoryItemList({
  items,
  confirmDeleteId,
  ...rest
}: {
  items: BookMemoryItem[];
  busy: boolean;
  confirmDeleteId: string | null;
  highlightedId: string | null;
  onDisable: (item: BookMemoryItem) => void;
  onEnable: (item: BookMemoryItem) => void;
  onDelete: (item: BookMemoryItem) => void;
  onConfirmDelete: (item: BookMemoryItem) => void;
  onCancelDelete: () => void;
  onLocate: (item: BookMemoryItem) => void;
}) {
  if (items.length === 0) {
    return (
      <p className="text-[12px] text-[var(--muted)]">
        这一组暂无条目。
      </p>
    );
  }
  return (
    <>
      {items.map((item) => (
        <ItemCard
          key={item.id}
          item={item}
          busy={rest.busy}
          onDisable={rest.onDisable}
          onEnable={rest.onEnable}
          onDelete={rest.onDelete}
          confirmingDelete={confirmDeleteId === item.id}
          onConfirmDelete={rest.onConfirmDelete}
          onCancelDelete={rest.onCancelDelete}
          highlighted={rest.highlightedId === item.id}
          onLocate={rest.onLocate}
        />
      ))}
    </>
  );
}

export default function WritingMemoryPanel({
  projectId,
  onOpenWriterProfile,
}: {
  projectId: string;
  onOpenWriterProfile?: () => void;
}) {
  const [data, setData] = useState<BookMemoryManagement | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState<
    "clear_writing_rules" | "clear_notes" | null
  >(null);
  const [highlightedId, setHighlightedId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const next = await loadBookMemoryManagement(projectId);
      setData(next);
    } catch (caught) {
      setLoadError(errorText(caught, "记忆读取失败，请稍后重试。"));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  const forBody = useMemo(
    () => data?.groups.find((group) => group.key === "for_body"),
    [data],
  );
  const forChat = useMemo(
    () => data?.groups.find((group) => group.key === "for_chat"),
    [data],
  );
  const notesGroup = forChat?.subgroups?.find((group) => group.key === "notes");
  const decisionsGroup = forChat?.subgroups?.find((group) => group.key === "decisions");
  const inactive = data?.inactive;
  const clearLabels = useMemo(() => {
    const map: Record<string, string> = {};
    for (const group of data?.clear_groups ?? []) map[group.key] = group.label;
    return map;
  }, [data]);

  const clearLabel = (key: "clear_writing_rules" | "clear_notes"): string =>
    clearLabels[key] ||
    (key === "clear_writing_rules" ? "清空用于正文的规矩" : "清空对话笔记");

  const runAction = useCallback(
    async (
      action: () => Promise<unknown>,
      success: string,
      fallback: string,
    ): Promise<void> => {
      if (busy) return;
      setBusy(true);
      setError("");
      setNotice("");
      try {
        await action();
        setConfirmDeleteId(null);
        setConfirmClear(null);
        setNotice(success);
        await load();
      } catch (caught) {
        setError(errorText(caught, fallback));
      } finally {
        setBusy(false);
      }
    },
    [busy, load],
  );

  const onDisable = (item: BookMemoryItem) => {
    if (busy) return;
    setConfirmDeleteId(null);
    void runAction(
      () => setBookMemoryDisabled(projectId, item.id, true),
      "已停用这条记忆；后续生成不再使用。",
      "停用失败，请重试。",
    );
  };
  const onEnable = (item: BookMemoryItem) => {
    if (busy) return;
    setConfirmDeleteId(null);
    void runAction(
      () => setBookMemoryDisabled(projectId, item.id, false),
      "已恢复这条记忆。",
      "恢复失败，请重试。",
    );
  };
  const onDelete = (item: BookMemoryItem) => {
    if (busy) return;
    setConfirmDeleteId(item.id);
    setConfirmClear(null);
  };
  const onDeleteConfirm = (item: BookMemoryItem) => {
    if (busy) return;
    void runAction(
      () => deleteBookMemory(projectId, item.id),
      "已删除这条记忆。",
      "删除失败，请重试。",
    );
  };
  const onClearConfirm = (key: "clear_writing_rules" | "clear_notes") => {
    if (busy) return;
    void runAction(
      () => clearBookMemoryGroup(projectId, key),
      key === "clear_writing_rules"
        ? "已清空用于正文的写作规矩。"
        : "已清空对话笔记。",
      "清空失败，请重试。",
    );
  };
  const onLocate = (item: BookMemoryItem) => {
    setHighlightedId(item.id);
    const node = document.getElementById(item.anchor);
    node?.scrollIntoView?.({ block: "center" });
  };

  const renderItems = (group: BookMemoryGroup | undefined) => (
    <MemoryItemList
      items={group?.items ?? []}
      busy={busy}
      confirmDeleteId={confirmDeleteId}
      highlightedId={highlightedId}
      onDisable={onDisable}
      onEnable={onEnable}
      onDelete={onDelete}
      onConfirmDelete={onDeleteConfirm}
      onCancelDelete={() => setConfirmDeleteId(null)}
      onLocate={onLocate}
    />
  );

  return (
    <section
      data-testid="writing-memory-panel"
      className="writing-memory-panel"
      aria-label="写作记忆"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 style={{ fontSize: 16, fontWeight: 600 }}>写作记忆</h3>
        <span className="text-[12px] text-[var(--muted)]">
          这里只管理本书的记忆副本，不改写知识库、书稿或作家画像。
        </span>
        <button
          type="button"
          className="rounded-md border border-[var(--border)] px-2 py-1 text-[12px]"
          data-testid="writing-memory-reload"
          disabled={loading || busy}
          onClick={() => void load()}
        >
          刷新
        </button>
      </div>

      {loading && !data && (
        <div data-testid="writing-memory-loading" className="text-[12px]">
          正在读取写作记忆…
        </div>
      )}
      {loadError && (
        <div
          role="alert"
          data-testid="writing-memory-load-error"
          className="mt-2 text-[12px] text-[var(--err)]"
        >
          记忆读取失败：{loadError}
          <button
            type="button"
            className="text-btn"
            data-testid="writing-memory-load-retry"
            onClick={() => void load()}
          >
            重试
          </button>
        </div>
      )}
      {error && (
        <div
          role="alert"
          data-testid="writing-memory-error"
          className="mt-2 text-[12px] text-[var(--err)]"
        >
          {error}
        </div>
      )}
      {notice && (
        <div
          role="status"
          data-testid="writing-memory-notice"
          className="mt-2 text-[12px]"
        >
          {notice}
        </div>
      )}

      {data && (
        <>
          <div
            className="mt-2 text-[12px] text-[var(--muted)]"
            data-testid="writing-memory-summary"
          >
            用于正文 {data.counts.for_body} 条 · 笔记 {data.counts.notes} 条 · 项目决定{" "}
            {data.counts.decisions} 条 · 停用/已清 {data.counts.inactive} 条
          </div>
          <p className="text-[12px] text-[var(--muted)]" data-testid="writing-memory-confirm-note">
            写作规矩与敏感画像的确认卡仍在对话中处理；确认后的记忆会出现在这里。清空或停用只影响后续生成，原确认卡的历史回执保留。
          </p>

          <div
            data-testid="writing-memory-group-for_body"
            className="mt-3 rounded border border-[var(--border)] p-2"
          >
            <div className="flex flex-wrap items-center gap-2">
              <b data-testid="writing-memory-group-label-for_body">
                {forBody?.label ?? "用于正文"}
              </b>
              <span data-testid="writing-memory-group-count-for_body">
                {forBody?.count ?? data.counts.for_body}
              </span>
              <span>条</span>
              <ClearControl
                groupKey="clear_writing_rules"
                label={clearLabel("clear_writing_rules")}
                confirming={confirmClear === "clear_writing_rules"}
                busy={busy}
                onAsk={() => {
                  setConfirmClear("clear_writing_rules");
                  setConfirmDeleteId(null);
                  setError("");
                }}
                onCancel={() => setConfirmClear(null)}
                onConfirm={() => onClearConfirm("clear_writing_rules")}
              />
            </div>
            {forBody?.description && (
              <p className="text-[12px] text-[var(--muted)]">{forBody.description}</p>
            )}
            {renderItems(forBody)}
          </div>

          <div
            data-testid="writing-memory-group-for_chat"
            className="mt-3 rounded border border-[var(--border)] p-2"
          >
            <div className="flex flex-wrap items-center gap-2">
              <b data-testid="writing-memory-group-label-for_chat">
                {forChat?.label ?? "只用于对话"}
              </b>
              <span data-testid="writing-memory-group-count-for_chat">
                {forChat?.count ?? data.counts.notes + data.counts.decisions}
              </span>
              <span>条</span>
            </div>
            {forChat?.description && (
              <p className="text-[12px] text-[var(--muted)]">{forChat.description}</p>
            )}

            <div
              data-testid="writing-memory-subgroup-notes"
              className="mt-2"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span data-testid="writing-memory-subgroup-label-notes">
                  {notesGroup?.label ?? "笔记"}
                </span>
                <span data-testid="writing-memory-subgroup-count-notes">
                  {notesGroup?.count ?? data.counts.notes}
                </span>
                <span>条</span>
                <ClearControl
                  groupKey="clear_notes"
                  label={clearLabel("clear_notes")}
                  confirming={confirmClear === "clear_notes"}
                  busy={busy}
                  onAsk={() => {
                    setConfirmClear("clear_notes");
                    setConfirmDeleteId(null);
                    setError("");
                  }}
                  onCancel={() => setConfirmClear(null)}
                  onConfirm={() => onClearConfirm("clear_notes")}
                />
              </div>
              {renderItems(notesGroup as BookMemoryGroup | undefined)}
            </div>

            <div
              data-testid="writing-memory-subgroup-decisions"
              className="mt-2"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span data-testid="writing-memory-subgroup-label-decisions">
                  {decisionsGroup?.label ?? "项目决定"}
                </span>
                <span data-testid="writing-memory-subgroup-count-decisions">
                  {decisionsGroup?.count ?? data.counts.decisions}
                </span>
                <span>条</span>
                <span className="text-[12px] text-[var(--muted)]">
                  只逐条停用/删除，无批量清空
                </span>
              </div>
              {renderItems(decisionsGroup as BookMemoryGroup | undefined)}
            </div>
          </div>

          <div
            data-testid="writing-memory-group-inactive"
            className="mt-3 rounded border border-[var(--border)] p-2"
          >
            <div className="flex flex-wrap items-center gap-2">
              <b data-testid="writing-memory-group-label-inactive">
                {inactive?.label ?? "已停用/已清除（不再注入）"}
              </b>
              <span data-testid="writing-memory-group-count-inactive">
                {inactive?.count ?? data.counts.inactive}
              </span>
              <span>条</span>
            </div>
            {renderItems(inactive)}
          </div>

          <ProfileSummary
            profile={data.profile}
            onOpenWriterProfile={onOpenWriterProfile}
          />
        </>
      )}
    </section>
  );
}

function ProfileSummary({
  profile,
  onOpenWriterProfile,
}: {
  profile: BookMemoryManagement["profile"];
  onOpenWriterProfile?: () => void;
}) {
  if (!profile) return null;
  const status =
    PROFILE_STATUS_LABEL[profile.status ?? ""] ?? profile.status ?? "未知";
  return (
    <div
      data-testid="writing-memory-profile"
      className="mt-3 rounded border border-[var(--border)] p-2"
      style={{ fontSize: 12 }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b>作家画像</b>
        <span data-testid="writing-memory-profile-status">{status}</span>
        <span data-testid="writing-memory-profile-paused">
          {profile.paused ? "学习已暂停" : "学习开启"}
        </span>
        {profile.cleared && (
          <span data-testid="writing-memory-profile-cleared">已清空</span>
        )}
        <span data-testid="writing-memory-profile-cleared-at">
          清除水位：{profile.cleared_at ?? "暂无记录"}
        </span>
        {(profile.pending_proposal_count ?? 0) > 0 && (
          <span data-testid="writing-memory-profile-pending-count">
            有 {profile.pending_proposal_count} 条敏感画像提案待确认
          </span>
        )}
      </div>
      <p className="text-[var(--muted)]" style={{ marginTop: 4 }}>
        画像只用于助手起草/发散，不进入正文生成；修改、暂停、清空在「控制中心 › 作家画像」。
      </p>
      <button
        type="button"
        className="rounded-md border border-[var(--border)] px-2 py-1"
        data-testid="writing-memory-profile-open"
        disabled={!onOpenWriterProfile}
        onClick={onOpenWriterProfile}
      >
        打开作家画像
      </button>
    </div>
  );
}
