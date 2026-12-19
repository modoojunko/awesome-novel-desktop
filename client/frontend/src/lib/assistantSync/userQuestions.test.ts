import { describe, expect, it } from "vitest";
import { createSyncStateFromThreadSnapshot, syncReducer } from "./reducer";
import type {
  SessionEventEnvelope,
  ThreadSnapshotResponse,
  UserQuestion,
} from "./protocol";
import { createChatSessionViewSelector } from "./conversationAssembler";
import {
  activeQuestionForSession,
  buildQuestionAnswerCommand,
  recommendedSelections,
} from "./userQuestions";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";

const fixture = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
};

function pendingQuestion(overrides: Partial<UserQuestion> = {}): UserQuestion {
  return {
    id: "q-1",
    session_id: "s-current",
    run_id: "run-1",
    tool_call_id: "call-1",
    message_id: "m-u1",
    status: "pending",
    revision: 1,
    questions: [
      {
        id: "q1",
        header: "主要看什么",
        question: "往哪个方向拉？",
        multiple: false,
        allow_custom: true,
        options: [
          { label: "算无遗策的掌控感", recommended: true },
          { label: "有代价的算计" },
        ],
      },
    ],
    answers: [],
    created_at: "2026-12-18T09:00:00",
    updated_at: "2026-12-18T09:00:00",
    answered_at: null,
    answered_by: null,
    ...overrides,
  };
}

function stateWith(question: UserQuestion) {
  const response = JSON.parse(JSON.stringify(fixture.thread_snapshot)) as ThreadSnapshotResponse;
  response.snapshot!.questions = [question];
  return createSyncStateFromThreadSnapshot(response);
}

describe("user question selectors / commands", () => {
  it("pending question 必须跟随当前 session 的当前 run；旧 run/别的 session 不抢输入区", () => {
    const current = pendingQuestion();
    const state = stateWith(current);
    expect(activeQuestionForSession(state, "s-current")?.id).toBe("q-1");
    expect(activeQuestionForSession(state, "other-session")).toBeNull();

    const oldRun = pendingQuestion({ id: "q-old", run_id: "run-old" });
    const oldState = stateWith(oldRun);
    expect(activeQuestionForSession(oldState, "s-current")).toBeNull();
  });

  it("问题已到但 run.started 尚未落到 store（active_run=null）时仍立即显示 pending 面板", () => {
    const state = stateWith(pendingQuestion());
    const session = state.sessions["s-current"]!;
    const withoutRun = {
      ...state,
      sessions: {
        ...state.sessions,
        "s-current": { ...session, run: null, lastTerminal: null },
      },
    };
    expect(activeQuestionForSession(withoutRun, "s-current")?.id).toBe("q-1");
  });

  it("推荐项默认选择：单选只选第一个 recommended，多选保留全部 recommended", () => {
    const item = pendingQuestion().questions[0]!;
    expect(recommendedSelections(item)).toEqual(["算无遗策的掌控感"]);
    expect(
      recommendedSelections({
        ...item,
        multiple: true,
        options: [
          { label: "a", recommended: true },
          { label: "b" },
          { label: "c", recommended: true },
        ],
      }),
    ).toEqual(["a", "c"]);
  });

  it("回答命令带稳定 command_id 与 revision/selected/custom", () => {
    const question = pendingQuestion();
    const answers = [
      { question_id: "q1", selected: ["有代价的算计"], custom: "再狠一点" },
    ];
    const first = buildQuestionAnswerCommand(question, answers, false);
    const second = buildQuestionAnswerCommand(question, answers, false);
    expect(first.command_type).toBe("question_answer");
    expect(first.command_id).toBe(second.command_id);
    expect(first.command_id).toMatch(/^qa_[0-9a-f]{16}$/);
    expect(first.payload).toEqual({
      question_id: "q-1",
      revision: 1,
      answers,
      skipped: false,
    });

    const changed = buildQuestionAnswerCommand(
      question,
      [{ question_id: "q1", selected: ["算无遗策的掌控感"] }],
      false,
    );
    expect(changed.command_id).not.toBe(first.command_id);
  });
});


describe("question.changed → store → conversation view", () => {
  it("pending 问题不进入消息流；answered 后在同锚点消息后出现回答卡", () => {
    const pending = pendingQuestion();
    const pendingState = stateWith(pending);
    const pendingView = createChatSessionViewSelector().select(
      pendingState,
      "s-current",
    );
    expect(pendingView.messages.some((m) => m.id.includes("question-answer"))).toBe(
      false,
    );

    const answered: UserQuestion = {
      ...pending,
      status: "answered",
      revision: 2,
      answers: [{ question_id: "q1", selected: ["算无遗策的掌控感"] }],
      answered_at: "2026-12-18T09:00:03",
    };
    const template = fixture.session_events[0]!;
    const event = {
      ...template,
      session_id: "s-current",
      session_seq: 8,
      run_id: "run-1",
      type: "question.changed",
      payload: answered,
      created_at: "2026-12-18T09:00:03",
    } as SessionEventEnvelope;
    const state = syncReducer(pendingState, {
      type: "session_event",
      event,
    }).state;
    expect(state.questions["q-1"]?.status).toBe("answered");
    expect(activeQuestionForSession(state, "s-current")).toBeNull();

    const view = createChatSessionViewSelector().select(state, "s-current");
    const anchor = view.messages.findIndex((m) => m.id === "m-u1");
    const answerIndex = view.messages.findIndex(
      (m) => m.id === "adapter:question-answer:q-1",
    );
    expect(answerIndex).toBe(anchor + 1);
    const message = view.messages[answerIndex]!;
    expect(message.cards?.[0]?.code).toBe("question_answer");
    expect(
      (message.cards?.[0]?.data as { question: UserQuestion }).question.id,
    ).toBe("q-1");
  });
});
