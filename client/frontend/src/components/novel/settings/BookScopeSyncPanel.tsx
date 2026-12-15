// 书级知识同步面板（c-agent-kb-memory 1.5）：唯一书级知识同步入口内容。
// 只读 preview → 作者显式勾选/冲突逐条选择 → sync-apply。默认不应用；
// 不把账号知识库/官方基线更新混进本书副本同步。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  kbApi,
  type BookScopeSyncPreview,
  type BookSyncApplyResult,
  type BookSyncDecision,
  type BookSyncGroupKey,
  type BookSyncItem,
} from "@/lib/kbApi";

export type BookScopeSummary = { summary: string; hasChanges: boolean };

export const BOOK_SYNC_GROUP_ORDER: BookSyncGroupKey[] = [
  "added",
  "updated",
  "source_removed",
  "hidden",
  "restored",
  "conflict",
];

export const BOOK_SYNC_GROUP_LABELS: Record<BookSyncGroupKey, string> = {
  added: "新增",
  updated: "有更新",
  source_removed: "来源不再提供（保留本地副本）",
  hidden: "隐藏",
  restored: "恢复",
  conflict: "本地已修改 · 需选择",
};

const GROUP_DESC: Record<BookSyncGroupKey, string> = {
  added: "来源中新增、尚未复制进本书的条目。",
  updated: "来源版本比上次同步基线新；确认后才更新本书副本。",
  source_removed: "来源已删除；本地副本保留，不自动删除。",
  hidden:
    "来源当前不可见（保留本地副本）——官方来源不可见时，已复制的副本仍可读、可检索、可用于写作与助手，不会自动删除。",
  restored: "来源重新可见或恢复；确认后才恢复书内副本的可见状态。",
  conflict:
    "本地改过的副本永不被自动覆盖或删除；请逐条明确选择处理方式。",
};

const CONTENT_FIELD_ORDER = [
  "title",
  "instruction",
  "definition",
  "example",
  "negative_example",
  "genre",
  "concept",
  "concept_id",
  "evidence",
  "payload",
  "when",
  "evidence_json",
];
const CONTENT_FIELD_LABELS: Record<string, string> = {
  title: "标题",
  instruction: "写法说明",
  definition: "定义",
  example: "示例",
  negative_example: "反例",
  genre: "题材",
  concept: "概念",
  concept_id: "概念 ID",
  evidence: "依据",
  payload: "结构化内容",
  when: "适用条件",
  evidence_json: "证据",
};
const CONFLICT_ACTION_LABELS: Array<[string, string]> = [
  ["keep_local", "保留本地"],
  ["adopt_source", "采用新源"],
  ["save_as_new", "另存新源"],
];

function errorText(error: unknown, fallback: string): string {
  if (error && typeof error === "object" && "message" in error) {
    const msg = (error as { message?: unknown }).message;
    if (typeof msg === "string" && msg.trim()) return msg;
  }
  return fallback;
}

function sourceLayerLabel(layer: string): string {
  if (layer === "baseline") return "官方基线";
  if (layer === "account") return "账号知识库";
  return layer || "未知来源";
}

function valueText(value: unknown): string {
  if (value === null || value === undefined || value === "") return "（空）";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function sortedContentKeys(content: Record<string, unknown>): string[] {
  const keys = Object.keys(content);
  return [
    ...CONTENT_FIELD_ORDER.filter((key) => keys.includes(key)),
    ...keys.filter((key) => !CONTENT_FIELD_ORDER.includes(key)),
  ];
}

function ContentSnapshot({
  title,
  content,
  testId,
}: {
  title: string;
  content: Record<string, unknown>;
  testId: string;
}) {
  const keys = sortedContentKeys(content);
  return (
    <div
      data-testid={testId}
      className="rounded border border-[var(--border)] p-2"
      style={{ fontSize: 12 }}
    >
      <div className="font-medium">{title}</div>
      {keys.length === 0 ? (
        <div className="text-[var(--muted)]">（空）</div>
      ) : (
        <dl style={{ margin: "6px 0 0" }}>
          {keys.map((key) => (
            <div key={key} className="mb-1">
              <dt className="text-[var(--muted)]">
                {CONTENT_FIELD_LABELS[key] ?? key}
              </dt>
              <dd style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                {valueText(content[key])}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function defaultAction(item: BookSyncItem): string {
  return item.actions[0] ?? "";
}

export default function BookScopeSyncPanel({
  projectId,
  onSummaryChange,
}: {
  projectId: string;
  onSummaryChange?: (summary: BookScopeSummary | null) => void;
}) {
  const [preview, setPreview] = useState<BookScopeSyncPreview | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [reloadSeq, setReloadSeq] = useState(0);
  const [openGroups, setOpenGroups] = useState<Set<BookSyncGroupKey>>(new Set());
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [conflictChoices, setConflictChoices] = useState<Record<string, string>>({});
  const [applying, setApplying] = useState(false);
  const applyingRef = useRef(false);
  const [applyError, setApplyError] = useState("");
  const [receipt, setReceipt] = useState<BookSyncApplyResult | null>(null);

  const summaryRef = useRef(onSummaryChange);
  useEffect(() => {
    summaryRef.current = onSummaryChange;
  }, [onSummaryChange]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setLoadError("");
    (async () => {
      try {
        const data = await kbApi.bookScopeSyncPreview(projectId);
        if (!alive) return;
        setPreview(data);
        setSelected(new Set());
        setConflictChoices({});
        summaryRef.current?.({
          summary:
            data.summary ||
            (data.pending_count > 0
              ? `有 ${data.pending_count} 条来源变化待确认`
              : "暂无更新"),
          hasChanges:
            data.has_changes === undefined
              ? data.pending_count > 0
              : Boolean(data.has_changes),
        });
      } catch (error) {
        if (!alive) return;
        setPreview(null);
        setLoadError(
          errorText(error, "预览读取失败，书内副本没有变化，请稍后重试。"),
        );
        summaryRef.current?.(null);
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [projectId, reloadSeq]);

  const groups = useMemo(() => {
    const byKey = new Map<BookSyncGroupKey, { count: number; items: BookSyncItem[] }>();
    for (const group of preview?.groups ?? []) {
      byKey.set(group.key, { count: group.count, items: group.items });
    }
    return BOOK_SYNC_GROUP_ORDER.map((key) => ({
      key,
      label: BOOK_SYNC_GROUP_LABELS[key],
      count: byKey.get(key)?.count ?? 0,
      items: byKey.get(key)?.items ?? [],
    }));
  }, [preview]);

  const selectableItems = useMemo(
    () =>
      groups
        .filter((group) => group.key !== "conflict")
        .flatMap((group) => group.items),
    [groups],
  );
  const allSelected =
    selectableItems.length > 0 &&
    selectableItems.every((item) => selected.has(item.id));
  const chosenConflictCount = Object.keys(conflictChoices).length;
  const selectedCount = selected.size + chosenConflictCount;

  const toggleGroup = (key: BookSyncGroupKey) => {
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleAll = () => {
    if (allSelected) {
      setSelected(new Set());
      return;
    }
    setSelected(new Set(selectableItems.map((item) => item.id)));
  };

  const toggleItem = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const chooseConflict = (id: string, action: string) => {
    setConflictChoices((prev) => ({ ...prev, [id]: action }));
  };

  const buildDecisions = useCallback((): BookSyncDecision[] => {
    const decisions: BookSyncDecision[] = [];
    for (const group of groups) {
      for (const item of group.items) {
        if (group.key === "conflict") {
          const action = conflictChoices[item.id];
          if (!action || !item.copy_id) continue;
          decisions.push({ copy_id: item.copy_id, action });
          continue;
        }
        if (!selected.has(item.id)) continue;
        const action = defaultAction(item);
        if (!action) continue;
        if (item.copy_id) decisions.push({ copy_id: item.copy_id, action });
        else decisions.push({ source_key: item.source_key, action });
      }
    }
    return decisions;
  }, [conflictChoices, groups, selected]);

  const applySelected = async () => {
    if (applyingRef.current) return;
    const decisions = buildDecisions();
    if (decisions.length === 0) return;
    applyingRef.current = true;
    setApplying(true);
    setApplyError("");
    setReceipt(null);
    try {
      const result = await kbApi.bookScopeSyncApply(projectId, decisions);
      setReceipt(result);
      setSelected(new Set());
      setConflictChoices({});
      setReloadSeq((n) => n + 1);
    } catch (error) {
      // 失败保留旧副本与作者当前选择；不显示成功回执。
      setApplyError(
        errorText(error, "同步没有完成，旧副本保持不变，请重试。"),
      );
    } finally {
      applyingRef.current = false;
      setApplying(false);
    }
  };

  const previewSummary = preview
    ? preview.summary ||
      (preview.pending_count > 0
        ? `有 ${preview.pending_count} 条来源变化待确认`
        : "暂无更新")
    : "";

  return (
    <section
      data-testid="book-scope-sync-panel"
      className="book-scope-sync-panel"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 style={{ fontSize: 16, fontWeight: 600 }}>书级知识同步</h3>
        <span data-testid="book-scope-sync-summary" className="text-[12px]">
          {previewSummary || (loading ? "正在读取预览…" : "")}
        </span>
        <button
          type="button"
          className="rounded-md border border-[var(--border)] px-2 py-1 text-[12px]"
          data-testid="book-scope-sync-reload"
          onClick={() => setReloadSeq((n) => n + 1)}
          disabled={loading || applying}
        >
          刷新预览
        </button>
      </div>
      <p className="text-[12px] text-[var(--muted)]" style={{ marginTop: 4 }}>
        这里只同步这本书的知识副本。账号知识库与官方基线更新在「知识库」页；它们不会自动改写本书，本书的同步也不会改写账号库或其它书。预览只读，确认「应用所选」前书内副本不变。
      </p>

      {preview && (preview.include_baseline === false || groups.some((g) => g.key === "hidden" && g.count > 0)) && (
        <div
          className="mt-2 rounded border border-[var(--border)] p-2 text-[12px]"
          data-testid="book-scope-hidden-notice"
        >
          官方来源当前不可见：已复制到本书的副本仍可读、可检索、可用于写作与助手，不会自动删除，也不会进入待同步的“新增/有更新”。
        </div>
      )}

      {loadError && (
        <div
          role="alert"
          data-testid="book-scope-sync-load-error"
          className="mt-2 text-[12px] text-[var(--err)]"
        >
          预览读取失败：{loadError} 书内副本没有变化。
          <button
            type="button"
            className="text-btn"
            data-testid="book-scope-sync-load-retry"
            onClick={() => setReloadSeq((n) => n + 1)}
          >
            重试
          </button>
        </div>
      )}

      {loading && !preview && (
        <div data-testid="book-scope-sync-loading" className="text-[12px]">
          正在读取来源变化…
        </div>
      )}

      {applyError && (
        <div
          role="alert"
          data-testid="book-scope-sync-error"
          className="mt-2 text-[12px] text-[var(--err)]"
        >
          同步未完成：{applyError} 旧副本保持不变，请重试。
        </div>
      )}

      {receipt && (
        <div
          role="status"
          data-testid="book-scope-sync-result"
          className="mt-2 rounded border border-[var(--border)] p-2 text-[12px]"
        >
          {receipt.message ||
            `已同步 ${receipt.synced} 条；保留本地 ${receipt.kept_local} 条；另存 ${receipt.saved_as_new} 条`}
          {receipt.saved_as_new_names?.length > 0 && (
            <div data-testid="book-scope-sync-saved-names">
              {receipt.saved_as_new_names.join("、")}
            </div>
          )}
        </div>
      )}

      {preview && (
        <>
          <div
            className="mt-3 flex flex-wrap items-center gap-2 text-[12px]"
            data-testid="book-scope-sync-controls"
          >
            <label>
              <input
                type="checkbox"
                aria-label="全选可同步项"
                data-testid="book-scope-select-all"
                checked={allSelected}
                disabled={
                  loading ||
                  applying ||
                  selectableItems.length === 0
                }
                onChange={toggleAll}
              />{" "}
              全选可同步项
            </label>
            <span data-testid="book-scope-selected-count">
              已选 {selectedCount} 条
            </span>
            <span className="text-[var(--muted)]">
              冲突项不默认选中，需逐条选择，不参与全选。
            </span>
            <button
              type="button"
              className="rounded-md border border-[var(--accent)] px-2 py-1 text-[var(--accent)] disabled:opacity-50"
              data-testid="book-scope-sync-apply"
              disabled={applying || selectedCount === 0}
              onClick={() => void applySelected()}
            >
              {applying ? "正在应用…" : "应用所选"}
            </button>
          </div>

          <div data-testid="book-sync-groups" className="mt-2">
            {groups.map((group) => {
              const open = openGroups.has(group.key);
              return (
                <div
                  key={group.key}
                  data-testid={`book-sync-group-section-${group.key}`}
                  className="rounded border border-[var(--border)]"
                  style={{ marginBottom: 6 }}
                >
                  <button
                    type="button"
                    className="flex w-full items-center gap-2 px-2 py-2 text-left text-[12px]"
                    aria-expanded={open}
                    data-testid={`book-sync-group-${group.key}`}
                    onClick={() => toggleGroup(group.key)}
                  >
                    <span data-testid={`book-sync-group-label-${group.key}`}>
                      {group.label}
                    </span>
                    <span data-testid={`book-sync-group-count-${group.key}`}>
                      {group.count}
                    </span>
                    <span>条</span>
                    <span className="text-[var(--muted)]">
                      {open ? "收起" : "查看"}
                    </span>
                  </button>
                  {open && (
                    <div
                      data-testid={`book-sync-group-body-${group.key}`}
                      className="px-2 pb-2"
                    >
                      <p className="text-[12px] text-[var(--muted)]">
                        {GROUP_DESC[group.key]}
                      </p>
                      {group.items.length === 0 ? (
                        <p className="text-[12px] text-[var(--muted)]">
                          这一组暂无条目。
                        </p>
                      ) : (
                        group.items.map((item) => (
                          <BookSyncItemView
                            key={item.id}
                            item={item}
                            groupKey={group.key}
                            selected={selected.has(item.id)}
                            conflictChoice={conflictChoices[item.id] ?? ""}
                            onToggleSelected={() => toggleItem(item.id)}
                            onChooseConflict={(action) =>
                              chooseConflict(item.id, action)
                            }
                          />
                        ))
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}

function BookSyncItemView({
  item,
  groupKey,
  selected,
  conflictChoice,
  onToggleSelected,
  onChooseConflict,
}: {
  item: BookSyncItem;
  groupKey: BookSyncGroupKey;
  selected: boolean;
  conflictChoice: string;
  onToggleSelected: () => void;
  onChooseConflict: (action: string) => void;
}) {
  const isConflict = groupKey === "conflict";
  const hidden = item.source_state === "source_hidden";
  const removed = item.source_state === "source_removed";
  return (
    <div
      data-testid={`book-sync-item-${groupKey}-${item.id}`}
      data-group={groupKey}
      data-source-state={item.source_state}
      data-source-layer={item.source_layer}
      data-source-version={item.source_version}
      data-baseline-version={item.baseline_version}
      data-local-modified={item.local_modified ? "true" : "false"}
      className="mt-2 rounded border border-[var(--border)] p-2"
      style={{ fontSize: 12 }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b data-testid={`book-sync-item-title-${item.id}`}>
          {item.title || "未命名条目"}
        </b>
        {isConflict && (
          <span data-testid={`book-sync-conflict-badge-${item.id}`}>
            本地已修改 · 需选择
          </span>
        )}
        {hidden && (
          <span data-testid={`book-sync-hidden-badge-${item.id}`}>
            来源当前不可见（保留本地副本）
          </span>
        )}
        {removed && (
          <span data-testid={`book-sync-removed-badge-${item.id}`}>
            来源不再提供（保留本地副本）
          </span>
        )}
      </div>
      <div data-testid={`book-sync-item-meta-${item.id}`} className="text-[var(--muted)]">
        来源层：{sourceLayerLabel(item.source_layer)} · 来源版本：v
        {item.source_version}（上次基线 v{item.baseline_version}）
      </div>
      {isConflict && (
        <div
          role="radiogroup"
          aria-label={`${item.title || "条目"} 本地冲突处理`}
          data-testid={`book-sync-conflict-choices-${item.id}`}
          className="mt-1 flex flex-wrap gap-2"
        >
          {CONFLICT_ACTION_LABELS.map(([value, label]) => (
            <label key={value}>
              <input
                type="radio"
                name={`book-sync-conflict-${item.id}`}
                value={value}
                checked={conflictChoice === value}
                data-testid={`book-sync-conflict-${item.id}-${value}`}
                onChange={() => onChooseConflict(value)}
              />{" "}
              {label}
            </label>
          ))}
        </div>
      )}
      {!isConflict && (
        <label className="mt-1 block">
          <input
            type="checkbox"
            checked={selected}
            data-testid={`book-sync-select-${item.id}`}
            aria-label={`选择 ${item.title || "条目"}`}
            onChange={onToggleSelected}
          />{" "}
          应用这一项
        </label>
      )}
      <div className="mt-2 grid gap-2">
        {item.before !== null && item.before !== undefined && (
          <ContentSnapshot
            title="变化前 · 上次基线"
            content={item.before}
            testId={`book-sync-item-before-${item.id}`}
          />
        )}
        {item.after !== null && item.after !== undefined && (
          <ContentSnapshot
            title="变化后 · 当前来源"
            content={item.after}
            testId={`book-sync-item-after-${item.id}`}
          />
        )}
        {item.after === null && (hidden || removed) && (
          <div data-testid={`book-sync-item-no-after-${item.id}`}>
            当前来源：{hidden ? "来源当前不可见（保留本地副本）" : "来源不再提供（保留本地副本）"}
          </div>
        )}
        {item.local !== null && item.local !== undefined && (
          <ContentSnapshot
            title="本地副本（当前）"
            content={item.local}
            testId={`book-sync-item-local-${item.id}`}
          />
        )}
      </div>
    </div>
  );
}
