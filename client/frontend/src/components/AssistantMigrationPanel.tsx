/**
 * c-agent-client-sync 1.5 / c-agent-runtime-sqlite 3.2b:
 * “账户 › 本机旧版本数据”内、三块迁移卡之外的独立固定「助手数据迁移」区。
 *
 * - 只读展示：GET /backup/db-migration/assistant（既有接口，不新增助手专用迁移入口）。
 * - 固定告知/结果/历次记录永久可读；不接提醒抑制/已阅/dismiss 的开关。
 * - “重试”只调用父级既有 /backup/db-migration/start 流程（onRetry），不在本组件里
 *   发任何 start 请求，也不提供第四块/复选框/独立迁移按钮。
 */

import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import {
  ASSISTANT_MIGRATION_BOUNDARY,
  ASSISTANT_MIGRATION_PREFACE,
  assistantMigrationCountsSentence,
  assistantMigrationHeadline,
  assistantMigrationRecordHeadline,
  assistantMigrationRecordRetryable,
  assistantMigrationRecordStatusLabel,
  assistantMigrationTimeLabel,
  assistantMigrationUnfinishedLabel,
  normalizeAssistantMigration,
  type AssistantMigrationRecord,
  type AssistantMigrationSummary,
} from "@/lib/assistantMigration";

export interface AssistantMigrationPanelProps {
  open: boolean;
  /** 父级迁移步骤/结果变化时强制重读（仍是同一个 assistant 读接口）。 */
  refreshKey?: string | number;
  /** 父级既有 start 流程；未传时仅展示，不显示“重试”。 */
  onRetry?: () => void | Promise<void>;
  retryDisabled?: boolean;
}

export default function AssistantMigrationPanel({
  open,
  refreshKey,
  onRetry,
  retryDisabled = false,
}: AssistantMigrationPanelProps) {
  const [summary, setSummary] = useState<AssistantMigrationSummary | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [unfinishedOpen, setUnfinishedOpen] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    let first = true;
    setLoading(true);
    const load = async () => {
      try {
        const res = await api.get("/backup/db-migration/assistant", { quiet: true });
        if (cancelled) return;
        if (res?.code !== 0) {
          throw new Error(res?.msg || "读取助手迁移记录失败");
        }
        const next = normalizeAssistantMigration(res?.data);
        setSummary(next);
        setLoadError(
          next.read_error ? `助手迁移记录读取失败：${next.read_error}` : null,
        );
      } catch (error) {
        if (cancelled) return;
        setLoadError(
          `助手迁移记录读取失败：${
            error instanceof Error && error.message ? error.message : "请稍后重试"
          }`,
        );
      } finally {
        if (!cancelled) {
          if (first) setLoading(false);
        }
      }
      first = false;
    };
    void load();
    // 迁移进行中/同页 action 刚结束都可能先读到旧 summary；有界轮询让“迁移中→
    // 成功/部分失败/失败/待补迁”在固定告知区自行收敛。open=false 即清理。
    const timer = window.setInterval(() => void load(), 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, refreshKey, reloadNonce]);

  const latest = summary?.latest ?? null;
  const latestKey = latest?.id || summary?.state || "none";
  useEffect(() => {
    setUnfinishedOpen(false);
  }, [latestKey]);

  const headline = useMemo(
    () => (summary ? assistantMigrationHeadline(summary) : null),
    [summary],
  );
  const showState = Boolean(summary) && !loadError;
  const showReadError = Boolean(loadError);
  const latestRetryable = Boolean(
    summary && (summary.retryable || (latest && assistantMigrationRecordRetryable(latest))),
  );
  const canRetry = Boolean(onRetry) && latestRetryable && !loadError;
  const unfinishedCount = latest?.unfinished_count ?? summary?.unfinished_count ?? 0;
  const unfinishedItems = latest?.unfinished ?? summary?.unfinished ?? [];
  const canViewUnfinished =
    Boolean(latest) &&
    (unfinishedCount > 0 || unfinishedItems.length > 0) &&
    !loadError;
  const records = summary?.records ?? [];

  if (!open) return null;

  return (
    <section
      className="assistant-migration-region"
      data-testid="assistant-migration-region"
      aria-label="助手数据迁移"
      style={{
        marginTop: 18,
        borderTop: "1px solid var(--line, #2a2a2a)",
        paddingTop: 12,
      }}
    >
      <h3
        data-testid="assistant-migration-title"
        style={{ fontSize: 14, fontWeight: 600, margin: "0 0 8px" }}
      >
        助手数据迁移
      </h3>
      <p
        data-testid="assistant-migration-preface"
        style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 6px" }}
      >
        {ASSISTANT_MIGRATION_PREFACE}
      </p>
      <p
        data-testid="assistant-migration-boundary"
        style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 10px" }}
      >
        {ASSISTANT_MIGRATION_BOUNDARY}
      </p>

      {loading && !summary && !loadError && (
        <p
          data-testid="assistant-migration-loading"
          style={{ fontSize: 12.5, color: "var(--muted)", margin: "0 0 8px" }}
        >
          正在读取助手迁移记录…
        </p>
      )}

      {showReadError && (
        <div
          data-testid="assistant-migration-load-error"
          style={{ fontSize: 12.5, color: "var(--err)", margin: "0 0 8px" }}
        >
          {loadError}
          <button
            type="button"
            className="btn btn-sm"
            data-testid="assistant-migration-reload"
            onClick={() => setReloadNonce((n) => n + 1)}
            style={{ marginLeft: 8 }}
          >
            重新读取
          </button>
        </div>
      )}

      {showState && summary && (
        <div
          data-testid="assistant-migration-state"
          data-status={summary.state}
          style={{ fontSize: 13, margin: "0 0 8px" }}
        >
          <p data-testid="assistant-migration-headline" style={{ margin: "0 0 6px" }}>
            {headline}
          </p>
          {summary.state === "succeeded" && latest?.retry_of_record_id && (
            <p
              data-testid="assistant-migration-counts"
              style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 6px" }}
            >
              助手数据迁移完成：{assistantMigrationCountsSentence(latest)}。
            </p>
          )}
          {latest?.error_message && summary.state === "partial_failed" && (
            <p style={{ fontSize: 12, color: "var(--muted)", margin: "0 0 6px" }}>
              原因：{latest.error_message}
            </p>
          )}
          {canViewUnfinished && (
            <button
              type="button"
              className="text-btn"
              data-testid="assistant-migration-unfinished-toggle"
              aria-expanded={unfinishedOpen}
              onClick={() => setUnfinishedOpen((v) => !v)}
            >
              {unfinishedOpen ? "收起未完成项" : "查看未完成项"}
            </button>
          )}
          {unfinishedOpen && (
            <ul
              data-testid="assistant-migration-unfinished-list"
              style={{
                margin: "6px 0 0",
                paddingLeft: 18,
                fontSize: 12,
                color: "var(--muted)",
              }}
            >
              {unfinishedItems.length === 0 ? (
                <li>未完成项详情暂不可读。</li>
              ) : (
                unfinishedItems.map((item, index) => (
                  <li
                    key={`${item.kind}-${item.source_id}-${index}`}
                    data-testid={`assistant-migration-unfinished-item-${index}`}
                  >
                    {assistantMigrationUnfinishedLabel(item)}
                  </li>
                ))
              )}
            </ul>
          )}
          {canRetry && (
            <div style={{ marginTop: 8 }}>
              <button
                type="button"
                className="btn btn-sm"
                data-testid="assistant-migration-retry"
                disabled={retryDisabled}
                onClick={() => void onRetry?.()}
              >
                重试
              </button>
            </div>
          )}
        </div>
      )}

      {summary && (
        <div
          data-testid="assistant-migration-records"
          style={{ marginTop: 12 }}
        >
          <h4
            style={{
              fontSize: 12.5,
              fontWeight: 500,
              margin: "0 0 2px",
              color: "var(--muted)",
            }}
          >
            迁移记录
          </h4>
          {records.length > 0 ? (
            <>
              <div
                data-testid="assistant-migration-records-total"
                style={{ fontSize: 11.5, color: "var(--muted)", margin: "0 0 6px" }}
              >
                共 {records.length} 次尝试
              </div>
              <ol style={{ listStyle: "none", margin: 0, padding: 0 }}>
                {records.map((record, index) => (
                  <AssistantMigrationRecordRow
                    key={record.id || `record-${index}`}
                    record={record}
                    index={index}
                  />
                ))}
              </ol>
            </>
          ) : (
            <p
              data-testid="assistant-migration-records-empty"
              style={{ fontSize: 11.5, color: "var(--muted)", margin: "0 0 6px" }}
            >
              暂无迁移记录。
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function AssistantMigrationRecordRow({
  record,
  index,
}: {
  record: AssistantMigrationRecord;
  index: number;
}) {
  return (
    <li
      data-testid={`assistant-migration-record-${index}`}
      data-status={record.status}
      style={{
        fontSize: 12,
        color: "var(--muted)",
        borderTop: "1px solid var(--line, #2a2a2a)",
        padding: "6px 0",
      }}
    >
      <div>
        <span data-testid={`assistant-migration-record-time-${index}`}>
          {assistantMigrationTimeLabel(record.started_at)}
          {record.finished_at ? ` → ${assistantMigrationTimeLabel(record.finished_at)}` : ""}
        </span>
        {" · "}
        <span data-testid={`assistant-migration-record-status-${index}`}>
          {assistantMigrationRecordStatusLabel(record.status)}
        </span>
        {record.attempt_seq != null ? ` · 第 ${record.attempt_seq} 次` : ""}
      </div>
      <div data-testid={`assistant-migration-record-counts-${index}`}>
        对话 {record.conversation_count} · 书级记忆 {record.memory_count} · 书级决策{" "}
        {record.decision_count} · 画像 {record.profile_count}
      </div>
      <div>
        {assistantMigrationRecordHeadline(record)}
      </div>
      <div data-testid={`assistant-migration-record-unfinished-${index}`}>
        未完成 {record.unfinished_count} 项{record.pending_count > 0 ? `（待补迁 ${record.pending_count} 项）` : ""}
      </div>
      {record.unfinished.length > 0 && (
        <ul
          data-testid={`assistant-migration-record-unfinished-items-${index}`}
          style={{ margin: "4px 0 0", paddingLeft: 18 }}
        >
          {record.unfinished.map((item, itemIndex) => (
            <li key={itemIndex}>{assistantMigrationUnfinishedLabel(item)}</li>
          ))}
        </ul>
      )}
      {record.error_message && (
        <div data-testid={`assistant-migration-record-error-${index}`}>
          原因：{record.error_message}
        </div>
      )}
    </li>
  );
}
