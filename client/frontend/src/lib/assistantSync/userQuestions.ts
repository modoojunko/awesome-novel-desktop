/**
 * ask_user_question 的纯 selector / 命令构造（无 React）。
 * pending 问题只跟随当前 session 的当前 run：stale pending 不挡住输入框。
 */
import type { AssistantSyncCommandEnvelope } from "./assistantSyncTransport";
import type {
  CommandType,
  UserQuestion,
  UserQuestionAnswer,
  UserQuestionItem,
} from "./protocol";
import type { AssistantSyncState } from "./reducer";

export function sessionQuestions(
  state: AssistantSyncState,
  sessionId: string | null,
): UserQuestion[] {
  if (!sessionId) return [];
  return Object.values(state.questions ?? {})
    .filter((question) => question.session_id === sessionId)
    .sort((a, b) => {
      const left = a.created_at ?? "";
      const right = b.created_at ?? "";
      return left.localeCompare(right) || a.id.localeCompare(b.id);
    });
}

export const selectActiveQuestion = activeQuestionForSession;

export function activeQuestionForSession(
  state: AssistantSyncState,
  sessionId: string | null,
): UserQuestion | null {
  if (!sessionId) return null;
  const session = state.sessions[sessionId];
  if (!session) return null;
  const pendingAll = sessionQuestions(state, sessionId).filter(
    (question) => question.status === "pending",
  );
  if (!pendingAll.length) return null;
  // run.started 与 question.changed 同走 durable 事件；即使当前快照里
  // active_run 还是 null、或 run.started 尚未落到 store，pending 问题也应
  // 立即显示，不能卡在“先证明 run 存在”的旧门禁上。只有已经收口了旧
  // run（lastTerminal）时排除该旧 run 的迟到 pending，避免卡住新输入。
  const pending = session.run
    ? pendingAll.filter((question) => question.run_id === session.run?.id)
    : pendingAll.filter(
        (question) => question.run_id !== session.lastTerminal?.runId,
      );
  return pending[0] ?? null;
}

/** 推荐项在视觉上预选，但提交前不改写服务端状态。 */
export function recommendedSelections(question: UserQuestionItem): string[] {
  const recommended = (question.options ?? [])
    .filter((option) => option.recommended === true)
    .map((option) => option.label);
  if (question.multiple) return recommended;
  return recommended.slice(0, 1);
}

function hashText(text: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    h1 ^= code;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= code + index;
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  const hex = (value: number) => (value >>> 0).toString(16).padStart(8, "0");
  return `${hex(h1)}${hex(h2)}`;
}

export function buildQuestionAnswerCommand(
  question: UserQuestion,
  answers: UserQuestionAnswer[],
  skipped: boolean,
): AssistantSyncCommandEnvelope {
  const payloadCore = {
    question_id: question.id,
    revision: question.revision,
    answers,
    skipped,
  };
  const commandType = "question_answer" as CommandType;
  return {
    command_type: commandType,
    command_id: `qa_${hashText(JSON.stringify(payloadCore))}`,
    payload: payloadCore as unknown as AssistantSyncCommandEnvelope["payload"],
  };
}
