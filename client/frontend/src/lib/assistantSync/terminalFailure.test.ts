import { describe, expect, it } from "vitest";
import { createChatSessionViewSelector } from "./conversationAssembler";
import {
  createSyncStateFromThreadSnapshot,
  syncReducer,
} from "./reducer";
import type { SessionEventEnvelope, ThreadSnapshotResponse } from "./protocol";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";

const fixture = fixtureJson as unknown as {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
};

describe("failed run before first attempt", () => {
  it("run.terminal 留下失败原因，并补独立终态卡（队列由无消息终态的一次 merge snapshot 收回）", () => {
    const response = JSON.parse(
      JSON.stringify(fixture.thread_snapshot),
    ) as ThreadSnapshotResponse;
    const inbox = response.snapshot!.queue.items[0]!;
    inbox.id = "inbox-consumed";
    inbox.status = "queued";
    const before = createSyncStateFromThreadSnapshot(response);
    const session = before.sessions["s-current"]!;
    expect(
      Object.values(before.threads).find((thread) => thread.scopeId === session.threadScopeId)!
        .queue.items.some((item) => item.id === "inbox-consumed"),
    ).toBe(true);

    const template = fixture.session_events.find(
      (event) => event.type === "run.terminal",
    )!;
    const event = {
      ...template,
      session_seq: 8,
      cursor: { session_id: "s-current", session_seq: 8 },
      run_id: "run-1",
      payload: {
        run_id: "run-1",
        status: "failed",
        status_reason: "model_client_unavailable",
        inbox_id: "inbox-consumed",
        ended_at: "2026-12-18T10:43:52.453000",
      },
    } as SessionEventEnvelope;
    const state = syncReducer(before, { type: "session_event", event }).state;
    const thread = Object.values(state.threads).find(
      (candidate) => candidate.scopeId === session.threadScopeId,
    )!;
    // 纯 reducer 不推演 scope 队列；live 侧只对无消息终态补一次 merge snapshot。
    expect(state.sessions["s-current"]?.lastTerminal).toMatchObject({
      status: "failed",
      statusReason: "model_client_unavailable",
    });

    const view = createChatSessionViewSelector().select(state, "s-current");
    const notice = view.messages.find((message) => message.id.startsWith("adapter:terminal-status:"));
    expect(notice).toBeTruthy();
    expect(notice?.meta.kind).toBe("terminal_notice");
    expect(notice?.cards?.[0]?.code).toBe("terminal_notice");
    expect((notice?.cards?.[0]?.data as { statusReason: string }).statusReason).toBe(
      "model_client_unavailable",
    );
  });
});
