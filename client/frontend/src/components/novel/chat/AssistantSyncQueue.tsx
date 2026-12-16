/**
 * c-agent-client-sync 3.3：v2 灰度路径的线程队列 UI（四态 + 编辑/移除/继续）。
 *
 * 只消费 store 中线程级唯一队列（ThreadQueueState）；不持有业务镜像：
 * - 摘要横幅/队列项文案由 assistantSyncQueue 纯函数按固定口径产出；
 * - queue_edit / queue_remove / continue_one / continue_all 都经调用方传入的
 *   postCommand（manager.postCommand）；命令 id 由队列项/快照稳定派生；
 * - 每次命令结束（成功或 409/失败）都要求 refresh 重取 snapshot/overview，
 *   按钮的可用状态只看最新 store，不在本地自造 held/自动继续。
 */

import { useEffect, useRef, useState, type Ref } from "react";
import {
  buildQueueContinueCommand,
  buildQueueEditCommand,
  buildQueueRemoveCommand,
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

  if (!summary && items.length === 0) return null;

  return (
    <div
      className="chatdock-queue"
      data-testid="aui2-queue"
      ref={containerRef}
      tabIndex={-1}
      data-queue-state={queue.state}
      data-queue-reason={queue.reason ?? ""}
    >
      <div className="chatdock-queue-head">
        <b data-testid="aui2-queue-title">
          待处理队列（{queue.pendingCount > 0 ? queue.pendingCount : items.length}）
        </b>
        {summary && (
          <span
            className="chatdock-queue-summary"
            data-testid="aui2-queue-summary"
            role="status"
          >
            {summary}
          </span>
        )}
      </div>
      {availability.count > 0 && (
        <div className="chatdock-queue-continue">
          <button
            type="button"
            className="cd-btn primary"
            data-testid="aui2-queue-continue-one"
            disabled={commandsDisabled || !availability.enabled}
            onClick={continueOne}
          >
            继续这一条
          </button>
          <button
            type="button"
            className="cd-btn"
            data-testid="aui2-queue-continue-all"
            disabled={commandsDisabled || !availability.enabled}
            onClick={continueAll}
          >
            全部继续（{availability.count} 条）
          </button>
          {availability.hasActiveRun && (
            <span className="cd-dim" data-testid="aui2-queue-continue-hint">
              当前回复还未结束，等它结束后再继续。
            </span>
          )}
        </div>
      )}
      {items.length > 0 && (
        <ol className="chatdock-queue-list" data-testid="aui2-queue-list">
          {items.map((item) => {
            const text = queueItemText(state, item);
            const editing = editingId === item.id;
            return (
              <li
                key={item.id}
                className="chatdock-queue-item"
                data-testid={`aui2-queue-item-${item.id}`}
                data-status={item.status}
                data-reason={item.status_reason ?? ""}
                data-session-id={item.session_id}
              >
                <div className="chatdock-queue-itemHead">
                  <span className="chatdock-queue-pos">#{item.position}</span>
                  <span
                    className="chatdock-queue-status"
                    data-testid={`aui2-queue-item-status-${item.id}`}
                  >
                    {queueItemStatusLabel(item)}
                  </span>
                </div>
                {editing ? (
                  <div className="chatdock-queue-edit">
                    <textarea
                      className="chatdock-queue-textarea"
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
                    <div className="chatdock-queue-itemActions">
                      <button
                        type="button"
                        className="cd-btn primary"
                        data-testid={`aui2-queue-edit-save-${item.id}`}
                        disabled={commandsDisabled || !editText.trim()}
                        onClick={() => saveEdit(item)}
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        className="cd-btn"
                        data-testid={`aui2-queue-edit-cancel-${item.id}`}
                        disabled={commandsDisabled}
                        onClick={() => {
                          setEditingId(null);
                          setEditText("");
                          setError(null);
                        }}
                      >
                        取消
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div
                      className="chatdock-queue-text"
                      data-testid={`aui2-queue-text-${item.id}`}
                    >
                      {text || "（这条待处理消息的内容尚未载入）"}
                    </div>
                    <div className="chatdock-queue-itemActions">
                      <button
                        type="button"
                        className="cd-btn"
                        data-testid={`aui2-queue-edit-${item.id}`}
                        disabled={commandsDisabled}
                        onClick={() => beginEdit(item)}
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        className="cd-btn"
                        data-testid={`aui2-queue-remove-${item.id}`}
                        disabled={commandsDisabled}
                        onClick={() => removeItem(item)}
                      >
                        移除
                      </button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {error && (
        <div className="chatdock-queue-error" data-testid="aui2-queue-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="chatdock-queue-notice" data-testid="aui2-queue-notice" role="status">
          {notice}
        </div>
      )}
    </div>
  );
}
