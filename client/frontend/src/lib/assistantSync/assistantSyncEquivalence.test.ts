/**
 * c-agent-client-sync 5.1 / 6.2：同一份契约 fixture，经不同投递方式
 * （live / replay 页 / 重复 / 乱序 / 丢失补洞 / 服务端 snapshot_required）
 * 必须收敛到同一个最终 store。
 *
 * 用 `assistant_sync_contract.json` 里真实的后端形状：
 * - live：snapshot 后逐条 durable session event；
 * - replay：一次 session_events_page；
 * - duplicate：每条事件投递两次；
 * - out-of-order：倒序到达，由 reducer 缓冲后按 seq 排空；
 * - lost：缺一条事件，由 heartbeat 水位线发现缺口 → 重取 snapshot；
 * - snapshot_required：缺口页要求 snapshot，重取后必须与 live 一致。
 *
 * snapshot 重取的 store 与 live store 的唯一区别是 `lastTerminal`：
 * 服务端 snapshot 不携带“本页刚刚收到的终态通知”，重载后它会被清空。
 * 因此对账前把 `lastTerminal` 归一化为 null（它本来就不属于 durable 事实）。
 */

import { describe, expect, it } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import type {
  HeartbeatFrame,
  SessionEventEnvelope,
  SessionEventsPage,
  ThreadSnapshot,
  ThreadSnapshotResponse,
} from "./protocol";
import {
  createSyncStateFromThreadSnapshot,
  selectSession,
  syncReducer,
  type AssistantSyncState,
} from "./reducer";

interface ContractFixture {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
}

const fixture = fixtureJson as unknown as ContractFixture;

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function freshState(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

/** live：逐条按序应用全部 durable session 事件。 */
function liveState(): AssistantSyncState {
  let state = freshState();
  for (const event of fixture.session_events) {
    state = syncReducer(state, { type: "session_event", event: clone(event) }).state;
  }
  return state;
}

/** snapshot 重载后 `lastTerminal` 会被清空（它不属于 snapshot 事实）。 */
function durableProjection(state: AssistantSyncState): AssistantSyncState {
  const sessions: AssistantSyncState["sessions"] = {};
  for (const [id, session] of Object.entries(state.sessions)) {
    sessions[id] = { ...session, lastTerminal: null };
  }
  return { ...state, sessions };
}

function eventsPage(
  events: SessionEventEnvelope[],
  overrides: Partial<SessionEventsPage> = {},
): SessionEventsPage {
  const lastSeq = events.length ? events[events.length - 1]!.session_seq : 7;
  return {
    kind: "session_events",
    session_id: "s-current",
    events,
    after_seq: 7,
    next_after_seq: lastSeq,
    has_more: false,
    latest_seq: lastSeq,
    snapshot_required: false,
    reason: null,
    include_transient: false,
    limit: 200,
    cursor: { session_id: "s-current", session_seq: lastSeq },
    ...overrides,
  };
}

function heartbeat(latestSeq: number): HeartbeatFrame {
  return {
    kind: "heartbeat",
    channel: "thread_follow",
    user_id: "u1",
    novel_id: "n1",
    thread_key: "tab",
    session_id: "s-current",
    session_seq: 7,
    cursor: { session_id: "s-current", session_seq: 7 },
    latest_seq: latestSeq,
    run_id: "run-1",
    run_status: "running",
    run: null,
    queue_state: "paused",
    queue_reason: "user_stop",
    scope_cursors: {},
    heartbeat_interval_seconds: 15,
    generated_at: "2026-12-15T09:00:05",
  };
}

/**
 * 缺口修复后服务端在同一 session_seq=11 上返回的 snapshot：
 * messages 追加 m-a2，active_run/attempt 收口，计划项回到 pending。
 * 与 reducer.test.ts 的 laterSnapshot 同源，几何上与 4 条 event 等价。
 */
function repairedSnapshot(): ThreadSnapshot {
  const snapshot = clone(fixture.thread_snapshot.snapshot!) as ThreadSnapshot;
  snapshot.last_event_cursor = { session_id: "s-current", session_seq: 11 };
  snapshot.messages = [
    ...snapshot.messages,
    {
      id: "m-a2",
      seq: 2,
      role: "assistant",
      kind: "text",
      content: "先检查设定，再动笔。",
      payload: {},
      status: "done",
      run_id: "run-1",
      attempt_id: "att-1",
      tool_call_id: null,
      created_at: "2026-12-15T09:00:03",
      updated_at: "2026-12-15T09:00:03",
    },
  ];
  snapshot.active_run = null;
  snapshot.active_attempt = null;
  const planArtifact = snapshot.artifacts.find(
    (artifact) => artifact.id === "plan-art-1",
  )!;
  const payload = planArtifact.payload as unknown as {
    plan: { items: { status: string }[] };
  };
  payload.plan.items[1]!.status = "pending";
  return snapshot;
}

function repairedSnapshotResponse(): ThreadSnapshotResponse {
  const snapshot = repairedSnapshot();
  return {
    kind: "thread_snapshot",
    snapshot_required: false,
    reason: null,
    snapshot,
    cursor: snapshot.last_event_cursor,
    scope_cursors: clone(fixture.thread_snapshot.scope_cursors),
  };
}

describe("5.1/6.2 同一事件 fixture 的投递方式等价矩阵", () => {
  const reference = durableProjection(liveState());

  it("live 逐条事件：cursor 到 11、消息/计划/run 收口正确（基准）", () => {
    const session = selectSession(reference, "s-current")!;
    expect(session.cursor).toEqual({ session_id: "s-current", session_seq: 11 });
    expect(session.messages.map((message) => message.id)).toEqual([
      "m-u1",
      "m-a2",
    ]);
    expect(session.run).toBeNull();
    expect(session.attempt).toBeNull();
    expect(session.plan?.plan.items?.[1]?.status).toBe("pending");
    expect(reference.required).toBeNull();
    expect(reference.transient).toEqual({});
  });

  it("replay：一页 session_events_page 与 live 逐条应用完全一致（含 store 全等）", () => {
    const replayed = syncReducer(freshState(), {
      type: "session_events_page",
      page: eventsPage(clone(fixture.session_events)),
    });
    expect(replayed.required).toBeNull();
    expect(replayed.state).toEqual(liveState());
    expect(durableProjection(replayed.state)).toEqual(reference);
  });

  it("duplicate：每条事件投递两次仍收敛到同一状态，且不产生重复消息", () => {
    let state = freshState();
    for (const event of fixture.session_events) {
      state = syncReducer(state, { type: "session_event", event: clone(event) }).state;
      state = syncReducer(state, { type: "session_event", event: clone(event) }).state;
    }
    expect(state).toEqual(liveState());
    expect(selectSession(state, "s-current")!.messages).toHaveLength(2);
  });

  it("out-of-order：倒序逐条到达，缓冲排空后与 live 完全一致", () => {
    let state = freshState();
    for (const event of [...fixture.session_events].reverse()) {
      state = syncReducer(state, { type: "session_event", event: clone(event) }).state;
      expect(state.required).toBeNull();
    }
    expect(state).toEqual(liveState());
  });

  it("gap：一页缺条（8→10）触发 snapshot_required，重取 snapshot 后回到同一 durable store", () => {
    const [e8, , e10] = clone(fixture.session_events);
    const gap = syncReducer(freshState(), {
      type: "session_events_page",
      page: eventsPage([e8!, e10!], {
        after_seq: 7,
        next_after_seq: 10,
        latest_seq: 10,
      }),
    });
    expect(gap.required).toEqual({
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: "s-current",
      afterSeq: 8,
      latestSeq: 10,
    });
    // 缺口未修时后续事件被挡住，不会越过空洞应用。
    const blocked = syncReducer(gap.state, {
      type: "session_event",
      event: clone(fixture.session_events[3]!),
    });
    expect(blocked.changed).toBe(false);

    const repaired = syncReducer(gap.state, {
      type: "thread_snapshot",
      response: repairedSnapshotResponse(),
    });
    expect(repaired.required).toBeNull();
    expect(durableProjection(repaired.state)).toEqual(reference);
  });

  it("lost：丢中间一条，heartbeat 水位线暴露缺口 → 重取 snapshot 与 live 一致", () => {
    const [e8, e9, , e11] = clone(fixture.session_events);
    let state = freshState();
    for (const event of [e8!, e9!, e11!]) {
      state = syncReducer(state, { type: "session_event", event }).state;
    }
    // 11 悬在缺口后，不能被当作已消费。
    expect(state.required).toBeNull();
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(9);

    state = syncReducer(state, { type: "heartbeat", frame: heartbeat(11) }).state;
    expect(state.required).toEqual({
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: "s-current",
      afterSeq: 9,
      latestSeq: 11,
    });

    state = syncReducer(state, {
      type: "thread_snapshot",
      response: repairedSnapshotResponse(),
    }).state;
    expect(state.required).toBeNull();
    expect(durableProjection(state)).toEqual(reference);
  });

  it("snapshot_required：服务端显式要求重取，旧 snapshot 不清洞，新 snapshot 才收敛", () => {
    const [e8, e9] = clone(fixture.session_events);
    let state = freshState();
    for (const event of [e8!, e9!]) {
      state = syncReducer(state, { type: "session_event", event }).state;
    }
    state = syncReducer(state, {
      type: "snapshot_required",
      frame: {
        kind: "snapshot_required",
        reason: "session_cleared",
        generated_at: "2026-12-15T09:00:06",
        session_id: "s-current",
        after_seq: 9,
        latest_seq: 11,
        cursor: { session_id: "s-current", session_seq: 9 },
      },
    }).state;
    expect(state.required?.target).toBe("snapshot");
    expect(state.required?.reason).toBe("session_cleared");

    // 旧 snapshot（cursor=7）不能清掉 required。
    const stale = syncReducer(state, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    });
    expect(stale.state.required?.reason).toBe("session_cleared");

    const recovered = syncReducer(state, {
      type: "thread_snapshot",
      response: repairedSnapshotResponse(),
    });
    expect(recovered.required).toBeNull();
    expect(durableProjection(recovered.state)).toEqual(reference);
  });

  it("多窗口：两个独立 store 以不同投递顺序消费同一 fixture，最终 durable store 相同", () => {
    const windowA = syncReducer(freshState(), {
      type: "session_events_page",
      page: eventsPage(clone(fixture.session_events)),
    }).state;
    let windowB = freshState();
    for (const event of [...fixture.session_events].reverse()) {
      windowB = syncReducer(windowB, { type: "session_event", event: clone(event) }).state;
    }
    expect(durableProjection(windowA)).toEqual(durableProjection(windowB));
    expect(durableProjection(windowB)).toEqual(reference);
  });
});
