/**
 * c-agent-client-sync 3.3 / DSH 风格：线程队列紧贴输入框的 compact dock。
 *
 * 只消费 store 中线程级唯一队列（ThreadQueueState）；不持有业务镜像：
 * - 多条消息默认折叠成一条 count 头（暂停/暂挂需要操作时展开），单条直接显示；
 * - 行是 36px 单行预览 + edit/remove/继续图标，不再把队列做成聊天气泡；
 * - queue_edit / queue_remove / continue_one / continue_all 都经调用方传入的
 *   postCommand（manager.postCommand）；命令 id 由队列项/快照稳定派生；
 * - 每次命令结束（成功或 409/失败）都要求 refresh 重取 snapshot/overview。
 */

import { useEffect, useId, useRef, useState, type Ref } from "react";
import {
  buildQueueContinueCommand,
  buildQueueEditCommand,
  buildQueueRemoveCommand,
  isQueuePausedLike,
  pausedQueueCount,
  pendingQueueItems,
  queueContinueAvailability,
  queueItemStatusLabel,
  queueItemText,
  queueSummaryText,
} from "@/lib/assistantSync/assistantSyncQueue";
import type { AssistantSyncCommandEnvelope } from "@/lib/assistantSync/assistantSyncTransport";
import type { CommandReceipt } from "@/lib/assistantSync/protocol";
import type {
  AssistantSyncState,
  StoredQueueItem,
  ThreadQueueState,
} from "@/lib/assistantSync/reducer";

export interface AssistantSyncQueueProps {
  state: AssistantSyncState;
  queue: ThreadQueueState;
  /** 当前线程活跃 run（快照/overview 的 activeRun；非当前会话也按线程归属）。 */
  activeRunId: string | null;
  novelId: string;
  threadKey: string;
  postCommand(
    command: AssistantSyncCommandEnvelope,
  ): Promise<CommandReceipt | null>;
  /** 命令后重取线程 snapshot + overview/scope；失败也调用（库存为准）。 */
  refresh(): Promise<void>;
  containerRef?: Ref<HTMLDivElement>;
}

function QueueIcon() {
  return (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" aria-hidden="true">
      <path d="M3 4.25h10M3 8h7M3 11.75h5" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
    </svg>
  );
}
function SendIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
      <path d="M8 12.5V3.75M4.5 7.1 8 3.6l3.5 3.5" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
function EditIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
      <path d="M3 13l.6-3.1L10.7 2.8a1.2 1.2 0 0 1 1.7 0l.8.8a1.2 1.2 0 0 1 0 1.7l-7.1 7.1L3 13Z" stroke="currentColor" strokeWidth="1.25" strokeLinejoin="round" />
      <path d="m9.6 3.9 2.5 2.5" stroke="currentColor" strokeWidth="1.25" />
    </svg>
  );
}
function TrashIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
      <path d="M3.25 4.5h9.5M6 4.5V3.25h4V4.5M4.5 4.5l.55 8.25h5.9L11.5 4.5M6.75 7v3.25M9.25 7v3.25" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
function CheckIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
      <path d="m3.5 8.4 2.8 2.8 6.2-6.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
function CloseIcon() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
      <path d="m4 4 8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" />
    </svg>
  );
}
function ChevronIcon({ up }: { up: boolean }) {
  return (
    <svg viewBox="0 0 16 16" width="13" height="13" fill="none" aria-hidden="true">
      <path
        d={up ? "m4 9.5 4-4 4 4" : "m4 6.5 4 4 4-4"}
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function AssistantSyncQueue({
  state,
  queue,
  activeRunId,
  novelId,
  threadKey,
  postCommand,
  refresh,
  containerRef,
}: AssistantSyncQueueProps) {
  const items = pendingQueueItems(queue);
  const itemsKey = items.map((item) => item.id).join("|");
  const summary = queueSummaryText(queue);
  const availability = queueContinueAvailability(queue, activeRunId);
  const pausedCount = availability.count > 0 ? availability.count : pausedQueueCount(queue);
  const firstPausedId = items.find((item) => isQueuePausedLike(item.status))?.id ?? null;
  const listId = useId();

  // 自动排队的队列默认收起成 DSH 式 count 栏；暂停/暂挂需要作者选择
  // 「继续哪一条」时默认展开，避免把唯一可操作的按钮藏起来。
  const [collapsed, setCollapsed] = useState(queue.state === "queued");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // 切线程/换书：清掉本地编辑态与旧回执（队列项本身来自 store）。
  useEffect(() => {
    setEditingId(null);
    setEditText("");
    setError(null);
    setNotice(null);
  }, [novelId, threadKey]);

  // 排队（无需操作）→ 默认收起；转成 paused/held → 自动展开等待作者决定。
  useEffect(() => {
    setCollapsed(queue.state === "queued");
  }, [novelId, threadKey, queue.state]);

  // 被编辑项已被移除/消费/刷新掉：收起编辑框，避免对幽灵项发命令。
  useEffect(() => {
    if (editingId && !items.some((item) => item.id === editingId)) {
      setEditingId(null);
      setEditText("");
    }
    // items 由 itemsKey 代表（id 集合变化才重跑）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [itemsKey, editingId]);

  const run = async (
    key: string,
    command: AssistantSyncCommandEnvelope,
    successText: string | null,
    onSuccess?: () => void,
  ): Promise<void> => {
    if (busyKey) return;
    setBusyKey(key);
    setError(null);
    setNotice(null);
    try {
      const receipt = await postCommand(command);
      if (!receipt) throw new Error("队列操作尚未就绪，请稍后重试。");
      if (successText) setNotice(successText);
      onSuccess?.();
    } catch (caught) {
      setError((caught as Error)?.message || "队列操作没有成功，请稍后重试。");
    } finally {
      // 成功/迟到 409 都重取 snapshot + overview：按钮按最新 store 校准。
      try {
        await refresh();
      } catch {
        /* 刷新失败不覆盖命令回执；后续 follow/overview 仍会收敛 */
      }
      if (mountedRef.current) setBusyKey(null);
    }
  };

  const beginEdit = (item: StoredQueueItem) => {
    setEditingId(item.id);
    setEditText(queueItemText(state, item));
    setError(null);
    setNotice(null);
  };

  const saveEdit = (item: StoredQueueItem) => {
    const text = editText.trim();
    if (!text) {
      setError("待处理消息不能为空。");
      return;
    }
    void run(
      `edit:${item.id}`,
      buildQueueEditCommand(item, text),
      "已保存这条待处理消息。",
      () => {
        setEditingId(null);
        setEditText("");
      },
    );
  };

  const removeItem = (item: StoredQueueItem) => {
    void run(
      `remove:${item.id}`,
      buildQueueRemoveCommand(item),
      "已移除这条待处理消息。",
    );
  };

  const continueOne = () => {
    void run(
      "continue_one",
      buildQueueContinueCommand("continue_one", novelId, threadKey, queue),
      `已继续这一条；其余 ${Math.max(0, pausedCount - 1)} 条仍保持暂停，不会自动发送。`,
    );
  };

  const continueAll = () => {
    void run(
      "continue_all",
      buildQueueContinueCommand("continue_all", novelId, threadKey, queue),
      "已恢复队列，将按顺序自动发送。",
    );
  };

  const commandsDisabled = busyKey !== null;
  const interactionActive = editingId !== null || busyKey !== null;
  const multiple = items.length > 1;
  const expanded = !multiple || !collapsed || interactionActive;
  const listVisible = !multiple || expanded;

  if (!summary && items.length === 0) return null;

  const summaryIsQuiet = queue.state === "queued";

  return (
    <div
      className="chatdock-queue cdq"
      data-testid="aui2-queue"
      ref={containerRef}
      tabIndex={-1}
      data-queue-state={queue.state}
      data-queue-reason={queue.reason ?? ""}
      data-queue-collapsed={multiple && !expanded ? "true" : "false"}
    >
      <div className="cdq-panel">
        {multiple && (
          <button
            type="button"
            className="cdq-header"
            data-testid="aui2-queue-toggle"
            aria-controls={listId}
            aria-expanded={expanded}
            disabled={interactionActive}
            onClick={() => setCollapsed((value) => !value)}
            title={summary ?? undefined}
          >
            <span className="cdq-lead" aria-hidden="true"><QueueIcon /></span>
            <span className="cdq-count" data-testid="aui2-queue-title">
              {items.length} 条排队消息
            </span>
            {queue.state !== "queued" && (
              <span className="cdq-state-chip" data-testid="aui2-queue-state">
                {queue.state === "paused" ? "已暂停" : "已暂挂"}
              </span>
            )}
            <span className="cdq-chevron" aria-hidden="true">
              <ChevronIcon up={expanded} />
            </span>
          </button>
        )}
        <div
          className={`cdq-summary${summaryIsQuiet ? " cdq-sr" : ""}`}
          data-testid="aui2-queue-summary"
          role="status"
        >
          {summary}
        </div>
        {listVisible && items.length > 0 && (
          <ol id={listId} className="cdq-list" data-testid="aui2-queue-list">
            {items.map((item) => {
              const text = queueItemText(state, item);
              const editing = editingId === item.id;
              const pausedLike = isQueuePausedLike(item.status);
              return (
                <li
                  key={item.id}
                  className={`cdq-row${multiple ? "" : " cdq-row-single"}`}
                  data-testid={`aui2-queue-item-${item.id}`}
                  data-status={item.status}
                  data-reason={item.status_reason ?? ""}
                  data-session-id={item.session_id}
                >
                  {!multiple && (
                    <span className="cdq-lead" aria-hidden="true"><QueueIcon /></span>
                  )}
                  {editing ? (
                    <div className="cdq-edit">
                      <textarea
                        className="cdq-textarea"
                        data-testid={`aui2-queue-edit-input-${item.id}`}
                        aria-label="编辑待处理消息"
                        value={editText}
                        rows={2}
                        autoFocus
                        onChange={(event) => setEditText(event.target.value)}
                        onKeyDown={(event) => {
                          // 6.4：IME 组合期间不把 Enter 当保存（输入法候选确认键）。
                          if (event.nativeEvent.isComposing) return;
                          if (event.key === "Escape") {
                            event.preventDefault();
                            setEditingId(null);
                            setEditText("");
                            setError(null);
                            return;
                          }
                          if (
                            event.key === "Enter" &&
                            (event.metaKey || event.ctrlKey) &&
                            editText.trim()
                          ) {
                            event.preventDefault();
                            saveEdit(item);
                          }
                        }}
                      />
                      <div className="cdq-actions cdq-edit-actions">
                        <button
                          type="button"
                          className="cdq-action"
                          data-testid={`aui2-queue-edit-save-${item.id}`}
                          aria-label="保存排队消息"
                          title="保存（Ctrl/Cmd+Enter）"
                          disabled={commandsDisabled || !editText.trim()}
                          onClick={() => saveEdit(item)}
                        >
                          <CheckIcon />
                        </button>
                        <button
                          type="button"
                          className="cdq-action"
                          data-testid={`aui2-queue-edit-cancel-${item.id}`}
                          aria-label="取消编辑"
                          title="取消（Esc）"
                          disabled={commandsDisabled}
                          onClick={() => {
                            setEditingId(null);
                            setEditText("");
                            setError(null);
                          }}
                        >
                          <CloseIcon />
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <span className="cdq-pos cdq-sr">#{item.position}</span>
                      <span
                        className="cdq-preview"
                        data-testid={`aui2-queue-text-${item.id}`}
                        title={text || undefined}
                      >
                        {text || "（这条待处理消息的内容尚未载入）"}
                      </span>
                      <span
                        className="cdq-item-status cdq-sr"
                        data-testid={`aui2-queue-item-status-${item.id}`}
                        title={queueItemStatusLabel(item)}
                      >
                        {queueItemStatusLabel(item)}
                      </span>
                      <div className="cdq-actions">
                        {pausedLike && item.id === firstPausedId && (
                          <button
                            type="button"
                            className="cdq-action"
                            data-testid="aui2-queue-continue-one"
                            aria-label="继续这一条"
                            title="继续这一条"
                            disabled={commandsDisabled || !availability.enabled}
                            onClick={continueOne}
                          >
                            <SendIcon />
                            <span className="cdq-sr">继续这一条</span>
                          </button>
                        )}
                        <button
                          type="button"
                          className="cdq-action"
                          data-testid={`aui2-queue-edit-${item.id}`}
                          aria-label="编辑排队消息"
                          title="编辑"
                          disabled={commandsDisabled}
                          onClick={() => beginEdit(item)}
                        >
                          <EditIcon />
                          <span className="cdq-sr">编辑</span>
                        </button>
                        <button
                          type="button"
                          className="cdq-action"
                          data-testid={`aui2-queue-remove-${item.id}`}
                          aria-label="移除排队消息"
                          title="移除"
                          disabled={commandsDisabled}
                          onClick={() => removeItem(item)}
                        >
                          <TrashIcon />
                          <span className="cdq-sr">移除</span>
                        </button>
                      </div>
                    </>
                  )}
                </li>
              );
            })}
          </ol>
        )}
        {expanded && availability.count > 0 && (
          <div className="cdq-continue">
            <button
              type="button"
              className="cdq-pill"
              data-testid="aui2-queue-continue-all"
              disabled={commandsDisabled || !availability.enabled}
              onClick={continueAll}
            >
              全部继续（{availability.count} 条）
            </button>
            {availability.hasActiveRun && (
              <span className="cdq-continue-hint" data-testid="aui2-queue-continue-hint">
                当前回复还未结束，等它结束后再继续。
              </span>
            )}
          </div>
        )}
        {error && (
          <div className="cdq-error" data-testid="aui2-queue-error" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="cdq-notice" data-testid="aui2-queue-notice" role="status">
            {notice}
          </div>
        )}
      </div>
    </div>
  );
}
