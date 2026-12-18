import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { QuestionComposer } from "@/components/novel/chat/QuestionComposer";
import type { CommandReceipt, UserQuestion } from "@/lib/assistantSync/protocol";

function questionBatch(): UserQuestion {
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
        id: "main",
        header: "主要看什么",
        question: "往哪个方向拉？",
        multiple: false,
        allow_custom: true,
        options: [
          {
            label: "算无遗策的掌控感",
            description: "把信息、资源和规则都算进局里。",
            recommended: true,
          },
          { label: "有代价的算计", description: "赢也赢得疼。" },
        ],
      },
      {
        id: "cost",
        header: "吃苦指数",
        question: "主角得到好处要付多大代价？",
        multiple: true,
        allow_custom: true,
        options: [
          { label: "6 分", description: "稳步加码。" },
          { label: "7 分", description: "折寿十年，换一次出手。", recommended: true },
          { label: "8 分", description: "每一步都在刀尖上。" },
        ],
      },
    ],
    answers: [],
    created_at: "2026-12-18T09:00:00",
    updated_at: "2026-12-18T09:00:00",
    answered_at: null,
    answered_by: null,
  };
}

function receipt(): CommandReceipt {
  return { ok: true, command_id: "cmd" } as CommandReceipt;
}

describe("QuestionComposer", () => {
  it("推荐项预选、改选、下一步、提交答案后保持已提交态并 refresh", async () => {
    const postCommand = vi.fn(async (_command?: unknown) => receipt());
    const onRefresh = vi.fn(async () => {});
    render(
      <QuestionComposer
        question={questionBatch()}
        postCommand={postCommand}
        onRefresh={onRefresh}
      />,
    );
    expect(screen.getByTestId("question-composer")).toBeTruthy();
    expect(screen.getByText("算无遗策的掌控感")).toBeTruthy();
    const firstOption = screen.getByTestId("question-option-main-算无遗策的掌控感");
    expect(firstOption.className).toContain("selected");
    fireEvent.click(screen.getByTestId("question-option-main-有代价的算计"));
    expect(screen.getByTestId("question-option-main-有代价的算计").className).toContain(
      "selected",
    );
    fireEvent.click(screen.getByTestId("question-next"));
    expect(screen.getByText("主角得到好处要付多大代价？")).toBeTruthy();
    expect(screen.getByText("7 分")).toBeTruthy();
    fireEvent.click(screen.getByText("8 分"));
    fireEvent.click(screen.getByText("提交回答"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as unknown as {
      command_type: string;
      command_id: string;
      payload: { question_id: string; revision: number; answers: unknown[]; skipped: boolean };
    };
    expect(command.command_type).toBe("question_answer");
    expect(command.command_id).toMatch(/^qa_[0-9a-f]{16}$/);
    expect(command.payload.question_id).toBe("q-1");
    expect(command.payload.revision).toBe(1);
    expect(command.payload.answers).toEqual([
      { question_id: "main", selected: ["有代价的算计"] },
      { question_id: "cost", selected: ["7 分", "8 分"] },
    ]);
    expect(command.payload.skipped).toBe(false);
    expect(await screen.findByText("已提交，等待确认…")).toBeTruthy();
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("跳过当前题会进入下一题；全是跳过时提交 skipped=true", async () => {
    const postCommand = vi.fn(async (_command?: unknown) => receipt());
    render(
      <QuestionComposer question={questionBatch()} postCommand={postCommand} />,
    );
    fireEvent.click(screen.getByTestId("question-skip"));
    expect(screen.getByText("主角得到好处要付多大代价？")).toBeTruthy();
    fireEvent.click(screen.getByTestId("question-skip"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as unknown as {
      payload: { skipped: boolean; answers: unknown[] };
    };
    expect(command.payload.skipped).toBe(true);
    expect(command.payload.answers).toEqual([]);
  });

  it("自定义回答随所选选项一并提交", async () => {
    const postCommand = vi.fn(async (_command?: unknown) => receipt());
    render(
      <QuestionComposer question={questionBatch()} postCommand={postCommand} />,
    );
    fireEvent.change(screen.getByTestId("question-custom-main"), {
      target: { value: "再加一个反向翻盘" },
    });
    fireEvent.click(screen.getByTestId("question-next"));
    fireEvent.click(screen.getByText("提交回答"));
    await waitFor(() => expect(postCommand).toHaveBeenCalledTimes(1));
    const command = postCommand.mock.calls[0]![0] as unknown as {
      payload: { answers: unknown[]; skipped: boolean };
    };
    expect(command.payload.skipped).toBe(false);
    expect(command.payload.answers).toEqual([
      {
        question_id: "main",
        selected: ["算无遗策的掌控感"],
        custom: "再加一个反向翻盘",
      },
      { question_id: "cost", selected: ["7 分"] },
    ]);
  });
});
