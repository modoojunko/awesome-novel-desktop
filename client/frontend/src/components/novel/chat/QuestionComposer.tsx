/**
 * 输入区上方的问答面板（ask_user_question）。只渲染一个 pending 问题批次：
 * 一题一屏、单选/多选、其他输入、跳过、分页；提交走 question_answer 命令，
 * 等待服务端 question.changed/snapshot 把状态转成 answered/skipped 后卸载。
 */
import { useEffect, useMemo, useState } from "react";
import type { AssistantSyncCommandEnvelope } from "@/lib/assistantSync/assistantSyncTransport";
import type {
  CommandReceipt,
  UserQuestion,
  UserQuestionAnswer,
  UserQuestionItem,
} from "@/lib/assistantSync/protocol";
import {
  buildQuestionAnswerCommand,
  recommendedSelections,
} from "@/lib/assistantSync/userQuestions";

export interface QuestionComposerProps {
  question: UserQuestion;
  postCommand(
    command: AssistantSyncCommandEnvelope,
  ): Promise<CommandReceipt | null>;
  /** 提交成功后 merge 一次 snapshot 兜底（通常 store 事件已先到）。 */
  onRefresh?: () => Promise<void> | void;
}

function initialSelections(question: UserQuestion): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const item of question.questions) {
    const selected = recommendedSelections(item);
    if (selected.length) out[item.id] = selected;
  }
  return out;
}

function currentHasValue(
  item: UserQuestionItem,
  selected: string[] | undefined,
  custom: string | undefined,
): boolean {
  return Boolean((selected && selected.length) || (custom ?? "").trim());
}

function PagerChevron({ down = false }: { down?: boolean }) {
  return (
    <svg
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
      style={down ? { transform: "rotate(180deg)" } : undefined}
    >
      <path
        d="M3.5 5.8 8 10.3l4.5-4.5"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function ArrowRight() {
  return (
    <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.2 8h9.1M8.3 4.1 12.3 8l-4 3.9"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function QuestionComposer({
  question,
  postCommand,
  onRefresh,
}: QuestionComposerProps) {
  const items = question.questions;
  const [index, setIndex] = useState(0);
  const [collapsed, setCollapsed] = useState(false);
  const [selections, setSelections] = useState<Record<string, string[]>>(
    () => initialSelections(question),
  );
  const [customs, setCustoms] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 同一 question id／revision 的重试保留草稿；换了批次才重置。
  useEffect(() => {
    setIndex(0);
    setCollapsed(false);
    setSelections(initialSelections(question));
    setCustoms({});
    setBusy(false);
    setSent(false);
    setError(null);
  }, [question.id, question.revision]);

  const current = items[Math.min(index, Math.max(0, items.length - 1))];
  const isLast = index >= items.length - 1;
  const currentSelected = current ? selections[current.id] ?? [] : [];
  const currentCustom = current ? customs[current.id] ?? "" : "";
  const currentValue = current
    ? currentHasValue(current, currentSelected, currentCustom)
    : false;

  const answeredCount = useMemo(
    () =>
      items.filter((item) =>
        currentHasValue(item, selections[item.id], customs[item.id]),
      ).length,
    [items, selections, customs],
  );

  if (!current) return null;

  const buildAnswers = (): UserQuestionAnswer[] => {
    const answers: UserQuestionAnswer[] = [];
    for (const item of items) {
      const selected = selections[item.id] ?? [];
      const custom = (customs[item.id] ?? "").trim();
      if (!selected.length && !custom) continue;
      answers.push({
        question_id: item.id,
        selected,
        ...(custom ? { custom } : {}),
      });
    }
    return answers;
  };

  const submit = async (skipped = false): Promise<void> => {
    if (busy || sent) return;
    const answers = skipped ? [] : buildAnswers();
    if (!skipped && answers.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const command = buildQuestionAnswerCommand(question, answers, skipped);
      const receipt = await postCommand(command);
      if (!receipt) throw new Error("回答入口尚未就绪，请稍后重试。");
      if ((receipt as { ok?: boolean }).ok === false) {
        throw new Error("回答没有提交成功，请重试。");
      }
      // 不本地改 status：等服务端 question.changed / snapshot 收口；面板
      // 保持“已提交”态期间用户看到的仍是这道题，不会误以为已作答。
      setSent(true);
      void Promise.resolve(onRefresh?.()).catch(() => {
        /* 事件/snapshot 兜底失败不丢回执结果；follow 重连会再收敛 */
      });
    } catch (caught) {
      setBusy(false);
      setError(
        (caught as Error)?.message
          ? `回答没有提交成功：${(caught as Error).message}`
          : "回答没有提交成功，请重试。",
      );
      // revision/state 冲突时拉一次 merge snapshot，沿同一个问题继续显示
      // 最新状态；普通网络错误也不会清掉已选草稿。
      void Promise.resolve(onRefresh?.()).catch(() => undefined);
    }
  };

  const selectOption = (item: UserQuestionItem, label: string): void => {
    if (busy || sent) return;
    setError(null);
    setSelections((previous) => {
      const before = previous[item.id] ?? [];
      let next: string[];
      if (item.multiple) {
        next = before.includes(label)
          ? before.filter((entry) => entry !== label)
          : [...before, label];
      } else {
        next = [label];
      }
      return { ...previous, [item.id]: next };
    });
  };

  const skipCurrent = (): void => {
    if (busy || sent) return;
    setError(null);
    setSelections((previous) => ({ ...previous, [current.id]: [] }));
    setCustoms((previous) => ({ ...previous, [current.id]: "" }));
    if (!isLast) {
      setIndex((value) => value + 1);
      return;
    }
    // 最后一题跳过：把前面已答的题一并提交；如果全空就是整批 skipped。
    const answers: UserQuestionAnswer[] = [];
    for (const item of items) {
      const selected = item.id === current.id ? [] : selections[item.id] ?? [];
      const custom =
        item.id === current.id ? "" : (customs[item.id] ?? "").trim();
      if (!selected.length && !custom) continue;
      answers.push({
        question_id: item.id,
        selected,
        ...(custom ? { custom } : {}),
      });
    }
    if (answers.length === 0) {
      void submit(true);
      return;
    }
    setBusy(true);
    setError(null);
    void (async () => {
      try {
        const receipt = await postCommand(
          buildQuestionAnswerCommand(question, answers, false),
        );
        if (!receipt || (receipt as { ok?: boolean }).ok === false) {
          throw new Error("回答没有提交成功，请重试。");
        }
        setSent(true);
        void Promise.resolve(onRefresh?.()).catch(() => undefined);
      } catch (caught) {
        setBusy(false);
        setError(
          (caught as Error)?.message
            ? `回答没有提交成功：${(caught as Error).message}`
            : "回答没有提交成功，请重试。",
        );
        void Promise.resolve(onRefresh?.()).catch(() => undefined);
      }
    })();
  };

  const primaryLabel = sent
    ? "已提交，等待确认…"
    : busy
      ? "提交中…"
      : isLast
        ? "提交回答"
        : "下一步";

  return (
    <section
      className={`cd-question-panel${collapsed ? " collapsed" : ""}`}
      data-testid="question-composer"
      aria-label="需要你回答的问题"
    >
      <div className="cd-question-head">
        <span className="cd-question-kicker">
          <span className="cd-question-mark" aria-hidden="true">
            ?
          </span>
          需要你选一下
        </span>
        <span className="cd-question-tools">
          <span className="cd-question-progress">
            {index + 1} / {items.length}
          </span>
          <button
            type="button"
            className="cd-question-icon-btn"
            aria-label={collapsed ? "展开问题面板" : "收起问题面板"}
            aria-expanded={!collapsed}
            title={collapsed ? "展开问题" : "收起问题"}
            onClick={() => setCollapsed((value) => !value)}
          >
            <PagerChevron down={collapsed} />
          </button>
        </span>
      </div>

      {!collapsed && (
        <>
          <div className="cd-question-scroll">
            <h3 className="cd-question-title">
              {current.header ? (
                <span className="cd-question-topic">{current.header}</span>
              ) : null}
              {current.question}
            </h3>
            {current.detail ? (
              <p className="cd-question-detail">{current.detail}</p>
            ) : null}
            <p className="cd-question-sub">
              {current.multiple ? "可以选多项；" : "单选；"}
              {current.allow_custom === false
                ? "也可以跳过本题。"
                : "也可以写你自己的答案，或跳过本题。"}
            </p>
            <div
              className="cd-question-options"
              role={current.multiple ? "group" : "radiogroup"}
              aria-label={current.question}
            >
              {(current.options ?? []).map((option) => {
                const selected = currentSelected.includes(option.label);
                return (
                  <button
                    key={option.label}
                    type="button"
                    className={`cd-question-option${selected ? " selected" : ""}`}
                    aria-pressed={selected}
                    disabled={busy || sent}
                    data-testid={`question-option-${current.id}-${option.label}`}
                    onClick={() => selectOption(current, option.label)}
                  >
                    <span
                      className={`cd-question-radio${current.multiple ? " multi" : ""}`}
                      aria-hidden="true"
                    />
                    <span className="cd-question-option-text">
                      <span className="cd-question-option-title">
                        {option.label}
                        {option.recommended ? (
                          <span className="cd-question-recommended">推荐</span>
                        ) : null}
                      </span>
                      {option.description ? (
                        <span className="cd-question-option-desc">
                          {option.description}
                        </span>
                      ) : null}
                    </span>
                  </button>
                );
              })}
            </div>
            {current.allow_custom !== false && (
              <label className="cd-question-other">
                <span>其他</span>
                <input
                  type="text"
                  value={currentCustom}
                  disabled={busy || sent}
                  data-testid={`question-custom-${current.id}`}
                  placeholder="不在这些里？直接写一句你自己的方向"
                  onChange={(event) =>
                    setCustoms((previous) => ({
                      ...previous,
                      [current.id]: event.target.value,
                    }))
                  }
                />
              </label>
            )}
            {error ? (
              <div className="cd-question-error" role="alert">
                {error}
              </div>
            ) : null}
          </div>
          <div className="cd-question-foot">
            <button
              type="button"
              className="cd-question-skip"
              disabled={busy || sent}
              data-testid="question-skip"
              onClick={skipCurrent}
            >
              跳过本题
            </button>
            <span className="cd-question-foot-right">
              <span className="cd-question-picked">
                {currentValue
                  ? current.multiple
                    ? `已选 ${currentSelected.length || 1} 项`
                    : "已选 1 项"
                  : answeredCount > 0
                    ? `已答 ${answeredCount} 题`
                    : "尚未选择"}
              </span>
              <button
                type="button"
                className="cd-question-primary"
                data-testid="question-next"
                disabled={busy || sent || !currentValue}
                onClick={() => {
                  if (!isLast) {
                    setIndex((value) => value + 1);
                    setError(null);
                    return;
                  }
                  void submit();
                }}
              >
                {primaryLabel}
                {!sent && <ArrowRight />}
              </button>
            </span>
          </div>
        </>
      )}
    </section>
  );
}
