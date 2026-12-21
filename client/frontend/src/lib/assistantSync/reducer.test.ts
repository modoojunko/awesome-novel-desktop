/**
 * c-agent-client-sync 3.1：纯 reducer / store 的契约测试。
 *
 * fixture 形状对齐 `client/backend/tests/test_agent_sync_api.py` 与
 * `agent_sync_contract.py` 的真实字段名（snake_case / scope_event / cursor 等）。
 * 只断言 reducer 能从 snapshot + 事件重建的规范事实；不测 React 接线。
 */

import { describe, expect, it } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import type {
  AgentRun,
  BookOverviewResponse,
  CommandReceipt,
  HeartbeatFrame,
  JsonObject,
  JsonValue,
  ScopeCursor,
  ScopeEventEnvelope,
  ScopeEventsPage,
  ScopeType,
  SessionCursor,
  SessionEventEnvelope,
  SessionEventsPage,
  ThreadSnapshot,
  ThreadSnapshotResponse,
  TransientFrame,
} from "./protocol";
import {
  createAssistantSyncStore,
  createEmptySyncState,
  createSyncStateFromBookOverview,
  createSyncStateFromThreadSnapshot,
  mergeSyncCursors,
  selectAccountState,
  selectActiveRun,
  selectAttemptText,
  selectGrants,
  selectPendingInteractions,
  selectProfilePaused,
  selectReceipt,
  selectSession,
  selectSessionApprovals,
  selectSessionInteractions,
  selectThread,
  selectTransientText,
  selectTransientThinking,
  syncReducer,
  UI_EFFECT_HISTORY_LIMIT,
  type AssistantSyncState,
} from "./reducer";

interface ContractFixture {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
  scope_events: ScopeEventEnvelope[];
  book_overview: BookOverviewResponse;
}

const fixture = fixtureJson as unknown as ContractFixture;

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function freshSnapshotState(): AssistantSyncState {
  return createSyncStateFromThreadSnapshot(clone(fixture.thread_snapshot));
}

function applySessionEvents(
  state: AssistantSyncState,
  events: SessionEventEnvelope[],
): AssistantSyncState {
  let next = state;
  for (const event of events) {
    next = syncReducer(next, { type: "session_event", event: clone(event) }).state;
  }
  return next;
}

function applyScopeEvents(
  state: AssistantSyncState,
  events: ScopeEventEnvelope[],
): AssistantSyncState {
  let next = state;
  for (const event of events) {
    next = syncReducer(next, { type: "scope_event", event: clone(event) }).state;
  }
  return next;
}

function scopeEvent(
  scopeType: ScopeType,
  scopeId: string,
  scopeSeq: number,
  type: string,
  payload: JsonValue,
  threadKey: string | null = null,
): ScopeEventEnvelope {
  return {
    kind: "scope_event",
    session_id: null,
    session_seq: null,
    scope_type: scopeType,
    scope_id: scopeId,
    scope_seq: scopeSeq,
    thread_key: threadKey,
    global_id: 9000 + scopeSeq,
    run_id: null,
    type,
    payload,
    created_at: "2026-12-15T10:00:00",
    durable: true,
    cursor: { scope_type: scopeType, scope_id: scopeId, scope_seq: scopeSeq },
  };
}

function sessionEvent(
  sessionSeq: number,
  type: string,
  payload: JsonValue,
  runId: string | null = null,
): SessionEventEnvelope {
  return {
    kind: "session_event",
    session_id: "s-current",
    session_seq: sessionSeq,
    scope_type: null,
    scope_id: null,
    scope_seq: null,
    thread_key: null,
    global_id: 1000 + sessionSeq,
    run_id: runId,
    type,
    payload,
    created_at: "2026-12-15T10:00:00",
    durable: true,
    cursor: { session_id: "s-current", session_seq: sessionSeq },
  };
}

function sessionEventsPage(
  events: SessionEventEnvelope[],
  overrides: Partial<SessionEventsPage> = {},
): SessionEventsPage {
  const lastSeq = events.length
    ? events[events.length - 1]!.session_seq
    : 7;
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

function scopeEventsPage(
  scopeType: ScopeType,
  scopeId: string,
  events: ScopeEventEnvelope[],
  overrides: Partial<ScopeEventsPage> = {},
): ScopeEventsPage {
  const lastSeq = events.length
    ? events[events.length - 1]!.scope_seq
    : 0;
  return {
    kind: "scope_events",
    scope_type: scopeType,
    scope_id: scopeId,
    thread_key: scopeType === "thread" ? "tab" : null,
    events,
    after_seq: 2,
    next_after_seq: lastSeq,
    has_more: false,
    latest_seq: lastSeq,
    version: lastSeq,
    snapshot_required: false,
    reason: null,
    limit: 200,
    cursor: { scope_type: scopeType, scope_id: scopeId, scope_seq: lastSeq },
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

function transientFrame(
  type: string,
  seq: number,
  offset: number,
  text: string,
): TransientFrame {
  return {
    kind: "transient",
    type,
    phase: type === "assistant.thinking" ? "thinking" : "text",
    session_id: "s-current",
    run_id: "run-1",
    attempt_id: "att-1",
    message_id: null,
    seq,
    offset,
    payload: { text },
    durable: false,
    cursor: null,
    created_at: "2026-12-15T09:00:01",
    user_id: "u1",
    novel_id: "n1",
    thread_key: "tab",
  };
}

describe("snapshot → normalized state", () => {
  it("loads canonical messages, run/attempt, queue, approvals, artifacts/plan, context, cursors", () => {
    const state = freshSnapshotState();
    expect(state.required).toBeNull();

    const user = state.users.u1!;
    expect(user.scopeCursor).toEqual({
      scope_type: "user",
      scope_id: "u1",
      scope_seq: 2,
    });
    expect(user.profilePaused).toBe(false);
    expect(user.profilePausedConfigured).toBe(true);
    expect(user.accountState?.deleted).toBe(false);

    const book = state.books.n1!;
    expect(book.scopeCursor.scope_seq).toBe(2);
    expect(book.grants.tier).toBe("confirm_each");
    expect(book.grants.configured).toBe(false);

    const thread = selectThread(state, "n1", "tab")!;
    expect(thread.scopeCursor.scope_seq).toBe(3);
    expect(thread.currentSessionId).toBe("s-current");
    expect(thread.currentSession?.id).toBe("s-current");
    expect(thread.queue.state).toBe("paused");
    expect(thread.queue.reason).toBe("user_stop");
    expect(thread.queue.pendingCount).toBe(4);
    expect(thread.queue.counts).toEqual({
      queued: 1,
      paused: 1,
      held_after_restart: 1,
      held_after_logout: 1,
    });
    expect(thread.queue.items.map((item) => item.status)).toEqual([
      "queued",
      "paused",
      "held_after_restart",
      "held_after_logout",
    ]);
    expect(thread.queue.items.every((item) => item.payloadLoaded)).toBe(true);
    expect(thread.modelOverride).toBe("model-x");
    expect(thread.thinkingOverride).toEqual({ budget: 2048 });
    expect(thread.activeRun?.id).toBe("run-1");
    expect(thread.history.loaded).toBe(true);
    expect(thread.history.sessions.map((item) => item.is_current)).toEqual([
      true,
      false,
    ]);

    const session = selectSession(state, "s-current")!;
    expect(session.cursor).toEqual({ session_id: "s-current", session_seq: 7 });
    expect(session.messages.map((message) => message.id)).toEqual(["m-u1"]);
    expect(session.run?.id).toBe("run-1");
    expect(session.attempt?.id).toBe("att-1");
    expect(session.attempt?.content).toBe("先检查");
    expect(session.artifacts.map((artifact) => artifact.id)).toEqual([
      "art-draft",
      "plan-art-1",
    ]);
    expect(session.plan?.plan.id).toBe("plan-1");
    expect(session.plan?.artifactId).toBe("plan-art-1");
    expect(session.plan?.plan.items?.map((item) => item.status)).toEqual([
      "done",
      "active",
    ]);
    expect(session.contextCapacity?.window).toBe(128000);
    expect(session.contextCapacity?.should_compact).toBe(false);
    expect(session.isCurrent).toBe(true);
    expect(session.readOnly).toBe(false);

    // approvals: pending / superseded + old→new link
    const approvals = selectSessionApprovals(state, "s-current");
    expect(approvals.map((approval) => approval.id)).toEqual(["ap-old", "ap-new"]);
    expect(approvals[0]!.status).toBe("superseded");
    expect(approvals[0]!.superseded_by_approval_id).toBe("ap-new");
    expect(approvals[0]!.actionable).toBe(false);
    expect(approvals[1]!.status).toBe("pending");
    expect(approvals[1]!.supersedes_approval_id).toBe("ap-old");
    expect(approvals[1]!.actionable).toBe(true);

    // interactions: six states, normalized by id (pending_interactions deduped)
    const interactions = selectSessionInteractions(state, "s-current");
    expect(interactions).toHaveLength(6);
    expect(new Set(interactions.map((item) => item.status))).toEqual(
      new Set([
        "pending",
        "approved",
        "denied",
        "expired",
        "superseded",
        "withdrawn",
      ]),
    );
    expect(Object.keys(state.interactions)).toHaveLength(6);
    expect(selectPendingInteractions(state, "n1").map((item) => item.id)).toEqual([
      "it-pending",
    ]);
    expect(state.interactions["it-superseded"]!.superseded_by_id).toBe(
      "it-pending",
    );
    expect(selectGrants(state, "n1")?.tier).toBe("confirm_each");
    expect(selectAccountState(state, "u1")?.deleted).toBe(false);
    expect(selectProfilePaused(state, "u1")).toBe(false);
    expect(selectActiveRun(state, "s-current")?.id).toBe("run-1");
  });

  it("snapshot_required response becomes an explicit required action", () => {
    const response: ThreadSnapshotResponse = {
      kind: "thread_snapshot",
      snapshot_required: true,
      reason: "session_cursor_stale",
      snapshot: null,
      cursor: null,
      scope_cursors: null,
    };
    const transition = syncReducer(createEmptySyncState(), {
      type: "thread_snapshot",
      response,
    });
    expect(transition.required).toEqual({
      target: "snapshot",
      reason: "session_cursor_stale",
    });
    expect(transition.state.required).toEqual(transition.required);
  });
});

describe("durable session events replay", () => {
  function laterSnapshot(): ThreadSnapshot {
    const snapshot = clone(fixture.thread_snapshot.snapshot!) as ThreadSnapshot;
    snapshot.last_event_cursor = {
      session_id: "s-current",
      session_seq: 11,
    };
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

  it("snapshot + durable events equals the later snapshot projection (and page path agrees)", () => {
    const base = freshSnapshotState();
    const replayed = applySessionEvents(base, fixture.session_events);
    expect(replayed.required).toBeNull();

    const session = selectSession(replayed, "s-current")!;
    expect(session.cursor).toEqual({ session_id: "s-current", session_seq: 11 });
    expect(session.messages.map((message) => message.id)).toEqual([
      "m-u1",
      "m-a2",
    ]);
    expect(session.messages[1]).toMatchObject({
      seq: 2,
      role: "assistant",
      kind: "text",
      content: "先检查设定，再动笔。",
      status: "done",
      run_id: "run-1",
      attempt_id: "att-1",
    });
    expect(session.run).toBeNull();
    expect(session.attempt).toBeNull();
    expect(session.plan?.plan.items?.[1]?.status).toBe("pending");
    expect(session.lastTerminal?.status).toBe("completed");

    const later = laterSnapshot();
    const laterState = createSyncStateFromThreadSnapshot({
      kind: "thread_snapshot",
      snapshot_required: false,
      reason: null,
      snapshot: later,
      cursor: later.last_event_cursor,
      scope_cursors: clone(fixture.thread_snapshot.scope_cursors),
    });
    const laterSession = selectSession(laterState, "s-current")!;
    expect(session.messages).toEqual(laterSession.messages);
    expect(session.cursor).toEqual(laterSession.cursor);
    expect(session.run).toEqual(laterSession.run);
    expect(session.attempt).toEqual(laterSession.attempt);
    expect(session.plan).toEqual(laterSession.plan);
    expect(selectActiveRun(replayed, "s-current")).toBeNull();

    // 同一个 durable 页走 page 入口也必须收敛到同一状态。
    const page = sessionEventsPage(
      clone(fixture.session_events).map((event) => ({
        ...event,
        global_id: event.global_id,
      })),
    );
    const byPage = syncReducer(base, {
      type: "session_events_page",
      page,
    }).state;
    expect(byPage).toEqual(replayed);
  });

  it("reapplying an event is idempotent (same state reference, no duplicate message)", () => {
    const afterFirst = applySessionEvents(
      freshSnapshotState(),
      fixture.session_events,
    );
    const again = syncReducer(afterFirst, {
      type: "session_event",
      event: clone(fixture.session_events[2]!),
    });
    expect(again.changed).toBe(false);
    expect(again.state).toBe(afterFirst);
    expect(selectSession(again.state, "s-current")!.messages).toHaveLength(2);
  });

  it("out-of-order events are buffered then drained without losing the segment", () => {
    const ordered = applySessionEvents(
      freshSnapshotState(),
      fixture.session_events,
    );
    const events = clone(fixture.session_events);
    let state = freshSnapshotState();
    // 11, 10, 9, 8 —— 全部先于前置序号到达。
    for (const event of [events[3]!, events[2]!, events[1]!, events[0]!]) {
      state = syncReducer(state, { type: "session_event", event }).state;
      if (event.session_seq !== 8) {
        expect(state.required).toBeNull();
        expect(state.sessions["s-current"]!.cursor.session_seq).toBe(7);
      }
    }
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(11);
    expect(state).toEqual(ordered);
  });

  it("keeps and drains buffered events that are newer than a reloaded snapshot boundary", () => {
    let state = syncReducer(freshSnapshotState(), {
      type: "session_event",
      event: clone(fixture.session_events[1]!), // seq 9 buffered (8 missing)
    }).state;
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(7);

    const fresh = clone(fixture.thread_snapshot);
    fresh.snapshot!.last_event_cursor = {
      session_id: "s-current",
      session_seq: 8,
    };
    fresh.cursor = { session_id: "s-current", session_seq: 8 };
    fresh.snapshot!.active_attempt = {
      ...fresh.snapshot!.active_attempt!,
      content: "先检查设定，再动笔。",
      content_length: 10,
    };
    state = syncReducer(state, { type: "thread_snapshot", response: fresh }).state;
    expect(state.required).toBeNull();
    // snapshot 到 8 之后，缓冲的 9 立刻接上，不能丢段。
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(9);
    expect(state.sessions["s-current"]!.attempt?.message_id).toBe("m-a2");
    expect(state.sessions["s-current"]!.attempt?.status).toBe("done");
  });

  it("a late terminal event for another run does not close the current active run", () => {
    const state = syncReducer(freshSnapshotState(), {
      type: "session_event",
      event: sessionEvent(
        8,
        "run.terminal",
        { run_id: "run-old", status: "cancelled", status_reason: "user_stop" },
        "run-old",
      ),
    }).state;
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(8);
    expect(state.sessions["s-current"]!.run?.id).toBe("run-1");
    expect(state.sessions["s-current"]!.lastTerminal).toBeNull();
  });
});

describe("scope events: multi-window convergence and cursor dedupe", () => {
  const USER_EVENTS = fixture.scope_events.filter((event) => event.scope_type === "user");
  const BOOK_EVENTS = fixture.scope_events.filter((event) => event.scope_type === "book");
  const THREAD_EVENTS = fixture.scope_events.filter(
    (event) => event.scope_type === "thread",
  );

  it("applies grants / current session / queue / profile / account / interaction / fence / memory", () => {
    const state = applyScopeEvents(freshSnapshotState(), fixture.scope_events);

    const user = state.users.u1!;
    expect(user.scopeCursor.scope_seq).toBe(6);
    expect(user.profilePaused).toBe(true);
    expect(user.profileClearedAt).toBe("2026-12-15T09:30:00");
    expect(user.accountState).toMatchObject({
      user_id: "u1",
      deleted: true,
      cleanup_status: "pending",
      cleanup_attempts: 1,
      signal_version: 1,
      needs_cleanup: true,
      cleanup_done: false,
    });
    expect(user.activeFence).toMatchObject({
      id: "fence-1",
      scopeId: "u1",
      generation: 1,
      status: "active",
    });
    expect(user.maintenanceGeneration).toBe(1);

    const book = state.books.n1!;
    expect(book.scopeCursor.scope_seq).toBe(5);
    expect(book.grants).toMatchObject({
      tier: "allow_book",
      raw_tier: "allow_book",
      configured: true,
      legacy_mapped: false,
      updated_at: "2026-12-15T09:02:00",
    });
    expect(book.memoryChangedAt).toBe("2026-12-15T09:04:00");
    expect(book.memoryChangedSeq).toBe(5);

    const thread = state.threads["n1:tab"]!;
    expect(thread.scopeCursor.scope_seq).toBe(8);
    expect(thread.currentSessionId).toBe("s-archived");
    expect(thread.currentSession?.id).toBe("s-archived");
    expect(thread.queue.state).toBe("queued");
    expect(thread.queue.reason).toBe("thread_busy");
    expect(thread.queue.pendingCount).toBe(4);
    expect(thread.queue.counts).toEqual({
      queued: 4,
      paused: 0,
      held_after_restart: 0,
      held_after_logout: 0,
    });
    expect(thread.queue.items.map((item) => item.status)).toEqual([
      "queued",
      "queued",
      "queued",
      "queued",
    ]);
    expect(thread.queue.queueLimit).toBe(50);
    expect(thread.queue.userLimit).toBe(2);
    expect(thread.queue.bookLimit).toBe(1);
    expect(thread.queue.runTokenBudget).toBe(200000);
    expect(thread.queue.runCostBudget).toBe(5);
    // 队列 item 被 scope 事件改写后仍标注 payload 未从事件获得。
    expect(thread.queue.items[1]!.payloadLoaded).toBe(true);

    const original = state.sessions["s-current"]!;
    expect(original.isCurrent).toBe(false);
    expect(original.readOnly).toBe(true);
    expect(original.summary?.is_current).toBe(false);
    // 切到归档会话后，旧 current 的 pending 授权不再可操作。
    expect(state.approvals["ap-new"]!.actionable).toBe(false);
    expect(thread.history.sessions.find((item) => item.id === "s-archived")!.is_current).toBe(
      true,
    );
    expect(thread.history.sessions.find((item) => item.id === "s-current")!.is_current).toBe(
      false,
    );

    const interaction = state.interactions["it-pending"]!;
    expect(interaction.status).toBe("approved");
    expect(interaction.is_pending).toBe(false);
    expect(interaction.revision).toBe(2);
    expect(interaction.decided_by).toBe("u1");
    expect(selectPendingInteractions(state, "n1")).toHaveLength(0);
  });

  it("duplicates are ignored and out-of-order scope events converge to the same state", () => {
    const ordered = applyScopeEvents(freshSnapshotState(), fixture.scope_events);

    const duplicate = syncReducer(ordered, {
      type: "scope_event",
      event: clone(fixture.scope_events[4]!), // grants seq 3
    });
    expect(duplicate.changed).toBe(false);
    expect(duplicate.state).toBe(ordered);

    const shuffled = clone(fixture.scope_events);
    // 各 scope 内的 seq 交错到达（包括先到 8 再到 4 的情况）。
    const order = [11, 1, 6, 2, 9, 0, 8, 4, 10, 3, 7, 5];
    let state = freshSnapshotState();
    for (const index of order) {
      state = syncReducer(state, {
        type: "scope_event",
        event: shuffled[index]!,
      }).state;
      expect(state.required).toBeNull();
    }
    expect(state).toEqual(ordered);

    // second window independent state replayed in another order converges identically
    let other = freshSnapshotState();
    for (const event of [...fixture.scope_events].reverse()) {
      other = syncReducer(other, { type: "scope_event", event: clone(event) }).state;
    }
    expect(other).toEqual(ordered);
  });

  it("scope pages match single-event application and keep cursors dense", () => {
    const byEvent = applyScopeEvents(freshSnapshotState(), fixture.scope_events);
    let state = freshSnapshotState();
    state = syncReducer(state, {
      type: "scope_events_page",
      page: scopeEventsPage("user", "u1", clone(USER_EVENTS), {
        after_seq: 2,
        next_after_seq: 6,
        latest_seq: 6,
        version: 6,
        cursor: { scope_type: "user", scope_id: "u1", scope_seq: 6 },
      }),
    }).state;
    state = syncReducer(state, {
      type: "scope_events_page",
      page: scopeEventsPage("book", "n1", clone(BOOK_EVENTS), {
        after_seq: 2,
        next_after_seq: 5,
        latest_seq: 5,
        version: 5,
        cursor: { scope_type: "book", scope_id: "n1", scope_seq: 5 },
      }),
    }).state;
    state = syncReducer(state, {
      type: "scope_events_page",
      page: scopeEventsPage("thread", "n1:tab", clone(THREAD_EVENTS), {
        after_seq: 3,
        next_after_seq: 8,
        latest_seq: 8,
        version: 8,
        cursor: { scope_type: "thread", scope_id: "n1:tab", scope_seq: 8 },
      }),
    }).state;
    expect(state).toEqual(byEvent);
  });

  it("keeps and drains buffered thread-scope events beyond a reloaded snapshot version", () => {
    let state = syncReducer(freshSnapshotState(), {
      type: "scope_event",
      event: clone(THREAD_EVENTS[1]!), // queue_changed seq 5 buffered (4 missing)
    }).state;
    expect(state.threads["n1:tab"]!.scopeCursor.scope_seq).toBe(3);
    expect(state.threads["n1:tab"]!.queue.items[1]!.status).toBe("paused");

    const fresh = clone(fixture.thread_snapshot);
    fresh.snapshot!.scopes.thread.version = 4;
    fresh.snapshot!.thread.scope.version = 4;
    fresh.snapshot!.scope_versions.thread = 4;
    state = syncReducer(state, { type: "thread_snapshot", response: fresh }).state;
    expect(state.required).toBeNull();
    // snapshot 到 4 后，缓冲的 5 立即应用（queue item 收敛）。
    expect(state.threads["n1:tab"]!.scopeCursor.scope_seq).toBe(5);
    expect(state.threads["n1:tab"]!.queue.items[1]!.status).toBe("queued");
    expect(state.threads["n1:tab"]!.queue.items[1]!.status_reason).toBe(
      "thread_busy",
    );
  });

  it("recomputes approval/interaction actionable flags when the current pointer flips", () => {
    const base = freshSnapshotState();
    expect(base.approvals["ap-new"]!.actionable).toBe(true);
    expect(base.interactions["it-pending"]!.actionable).toBe(true);

    let state = applyScopeEvents(base, [clone(THREAD_EVENTS[0]!)]);
    expect(state.approvals["ap-new"]!.actionable).toBe(false);
    expect(state.interactions["it-pending"]!.actionable).toBe(false);

    state = syncReducer(state, {
      type: "scope_event",
      event: scopeEvent(
        "thread",
        "n1:tab",
        5,
        "thread.current_session_changed",
        {
          action: "switched",
          session_id: "s-current",
          current_session_id: "s-current",
          previous_session_id: "s-archived",
        },
        "tab",
      ),
    }).state;
    expect(state.approvals["ap-new"]!.actionable).toBe(true);
    expect(state.interactions["it-pending"]!.actionable).toBe(true);
  });

  it("updates current/readOnly flags and history current markers from the server pointer", () => {
    const state = freshSnapshotState();
    const switched = applyScopeEvents(state, [clone(THREAD_EVENTS[0]!)]);
    const session = switched.sessions["s-current"]!;
    expect(session.isCurrent).toBe(false);
    expect(session.readOnly).toBe(true);
    expect(session.summary?.is_current).toBe(false);
    expect(switched.threads["n1:tab"]!.currentSessionId).toBe("s-archived");
    expect(switched.threads["n1:tab"]!.currentSession?.id).toBe("s-archived");
  });
});

describe("queue four states", () => {
  it("applies thread.queue_state_changed for queued/paused/held_after_restart/held_after_logout", () => {
    let state = freshSnapshotState();
    const cases: Array<{ seq: number; state: string; reason: string }> = [
      { seq: 4, state: "held_after_restart", reason: "app_restart" },
      { seq: 5, state: "held_after_logout", reason: "account_switch" },
      { seq: 6, state: "paused", reason: "budget_exhausted" },
      { seq: 7, state: "queued", reason: "concurrency_wait" },
    ];
    for (const item of cases) {
      state = syncReducer(state, {
        type: "scope_event",
        event: scopeEvent(
          "thread",
          "n1:tab",
          item.seq,
          "thread.queue_state_changed",
          {
            queue_state: item.state,
            queue_reason: item.reason,
            pending_count: 2,
            counts: {
              queued: item.state === "queued" ? 2 : 0,
              paused: item.state === "paused" ? 2 : 0,
              held_after_restart: item.state === "held_after_restart" ? 2 : 0,
              held_after_logout: item.state === "held_after_logout" ? 2 : 0,
            },
            active_run_id: null,
            next_position: 5,
          },
          "tab",
        ),
      }).state;
      const queue = selectThread(state, "n1", "tab")!.queue;
      expect(queue.state).toBe(item.state);
      expect(queue.reason).toBe(item.reason);
      expect(queue.pendingCount).toBe(2);
    }
  });

  it("queue_changed removes terminal items and marks edited payload stale", () => {
    let state = freshSnapshotState();
    state = syncReducer(state, {
      type: "scope_event",
      event: scopeEvent(
        "thread",
        "n1:tab",
        4,
        "thread.queue_changed",
        {
          action: "removed",
          inbox_id: "inbox-2",
          session_id: "s-current",
          position: 2,
          status: "removed",
          status_reason: null,
          run_id: null,
          maintenance_generation: 0,
          previous_status: "paused",
          previous_reason: "user_stop",
        },
        "tab",
      ),
    }).state;
    let ids = selectThread(state, "n1", "tab")!.queue.items.map((item) => item.id);
    expect(ids).toEqual(["inbox-1", "inbox-3", "inbox-4"]);

    state = syncReducer(state, {
      type: "scope_event",
      event: scopeEvent(
        "thread",
        "n1:tab",
        5,
        "thread.queue_changed",
        {
          action: "edited",
          inbox_id: "inbox-1",
          session_id: "s-current",
          position: 1,
          status: "queued",
          status_reason: "thread_busy",
          run_id: null,
          maintenance_generation: 0,
        },
        "tab",
      ),
    }).state;
    const edited = selectThread(state, "n1", "tab")!.queue.items.find(
      (item) => item.id === "inbox-1",
    )!;
    expect(edited.payloadLoaded).toBe(false);
    ids = selectThread(state, "n1", "tab")!.queue.items.map((item) => item.id);
    expect(ids).toEqual(["inbox-1", "inbox-3", "inbox-4"]);
  });
});

describe("transient frames stay out of durable history and cursors", () => {
  it("overlays by offset, tolerates out-of-order/duplicate frames, then settlement replaces", () => {
    let state = freshSnapshotState();
    // 乱序：先送 offset 5，再送 offset 3；旁路 thinking 也按 offset 拼。
    for (const frame of [
      transientFrame("assistant.text_delta", 2, 5, "，再"),
      transientFrame("assistant.thinking", 3, 1, "一下"),
      transientFrame("assistant.text_delta", 1, 3, "设定"),
      transientFrame("assistant.thinking", 4, 0, "想"),
      transientFrame("assistant.text_delta", 1, 3, "设定"), // duplicate
    ]) {
      state = syncReducer(state, { type: "transient", frame }).state;
    }
    expect(state.required).toBeNull();
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(7);
    expect(state.sessions["s-current"]!.messages).toHaveLength(1);
    expect(selectTransientText(state, "s-current", "run-1", "att-1")).toBe(
      "先检查设定，再",
    );
    expect(selectTransientThinking(state, "s-current", "run-1", "att-1")).toBe(
      "想一下",
    );
    expect(selectAttemptText(state, "s-current")).toBe("先检查设定，再");

    // reducer 必须是纯的：应用新帧不能改写旧 state 的嵌套 transient。
    const previousOverlay = state.transient["s-current"]!["run-1:att-1"]!;
    const previousTextSegments = { ...previousOverlay.textSegments };
    const added = syncReducer(state, {
      type: "transient",
      frame: transientFrame("assistant.text_delta", 5, 7, "动笔。"),
    }).state;
    expect(previousOverlay.textSegments).toEqual(previousTextSegments);
    expect(selectTransientText(added, "s-current", "run-1", "att-1")).toBe(
      "先检查设定，再动笔。",
    );
    state = added;

    // legacy durable row of a transient type is ignored (no cursor, no history).
    const legacy = sessionEvent(8, "assistant.text_delta", { text: "不该进历史" }, "run-1");
    const afterLegacy = syncReducer(state, {
      type: "session_event",
      event: legacy,
    });
    expect(afterLegacy.changed).toBe(false);
    expect(afterLegacy.state).toBe(state);
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(7);

    state = applySessionEvents(state, fixture.session_events.slice(0, 2));
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(9);
    expect(state.transient["s-current"]).toBeUndefined();
    expect(state.sessions["s-current"]!.attempt?.content).toBe(
      "先检查设定，再动笔。",
    );
    // settlement 用 durable attempt 替换后，展示文本不再依赖暂态 overlay。
    expect(selectAttemptText(state, "s-current")).toBe("先检查设定，再动笔。");

    state = applySessionEvents(state, [fixture.session_events[2]!]);
    expect(state.transient["s-current"]).toBeUndefined();
    expect(state.sessions["s-current"]!.messages[1]!.content).toBe(
      "先检查设定，再动笔。",
    );
    expect(selectTransientText(state, "s-current", "run-1", "att-1")).toBe("");
  });
});

describe("duplicates / out-of-order / gaps → snapshot_required", () => {
  it("page gaps, cursor beyond latest, after_seq ahead, and snapshot_required flag", () => {
    const base = freshSnapshotState();

    const [e8, , e10] = clone(fixture.session_events);
    const gapPage = sessionEventsPage([e8!, e10!], {
      after_seq: 7,
      next_after_seq: 10,
      latest_seq: 10,
    });
    const gap = syncReducer(base, {
      type: "session_events_page",
      page: gapPage,
    });
    expect(gap.required).toEqual({
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: "s-current",
      afterSeq: 8,
      latestSeq: 10,
    });
    expect(gap.state.sessions["s-current"]!.cursor.session_seq).toBe(8);
    // While required, further durable events are not applied.
    const blocked = syncReducer(gap.state, {
      type: "session_event",
      event: clone(fixture.session_events[3]!),
    });
    expect(blocked.changed).toBe(false);
    expect(blocked.state).toBe(gap.state);
    // Receiving a fresh snapshot (at least as new as the partially consumed
    // cursor) clears the requirement. An older snapshot (cursor 7) cannot.
    const olderSnapshot = syncReducer(gap.state, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    });
    expect(olderSnapshot.required?.reason).toBe("session_cursor_stale");
    const fresh = clone(fixture.thread_snapshot);
    fresh.snapshot!.last_event_cursor = {
      session_id: "s-current",
      session_seq: 10,
    };
    fresh.cursor = { session_id: "s-current", session_seq: 10 };
    const recovered = syncReducer(gap.state, {
      type: "thread_snapshot",
      response: fresh,
    });
    expect(recovered.required).toBeNull();
    expect(recovered.state.sessions["s-current"]!.cursor.session_seq).toBe(10);

    const stale = syncReducer(base, {
      type: "session_events_page",
      page: sessionEventsPage([], {
        after_seq: 7,
        next_after_seq: 7,
        latest_seq: 6,
      }),
    });
    expect(stale.required?.reason).toBe("session_cursor_stale");
    expect(stale.required?.target).toBe("snapshot");

    const ahead = syncReducer(base, {
      type: "session_events_page",
      page: sessionEventsPage([], {
        after_seq: 9,
        next_after_seq: 9,
        latest_seq: 9,
      }),
    });
    expect(ahead.required?.reason).toBe("session_cursor_stale");

    const cleared = syncReducer(base, {
      type: "session_events_page",
      page: sessionEventsPage([], {
        after_seq: 7,
        next_after_seq: 7,
        latest_seq: 0,
        snapshot_required: true,
        reason: "session_cleared",
      }),
    });
    expect(cleared.required).toEqual({
      target: "snapshot",
      reason: "session_cleared",
      sessionId: "s-current",
      afterSeq: 7,
      latestSeq: 0,
    });
  });

  it("scope page gaps request overview/snapshot by scope type", () => {
    const base = freshSnapshotState();
    const threadEvent = clone(
      fixture.scope_events.find(
        (event) => event.scope_type === "thread" && event.scope_seq === 5,
      )!,
    );
    // seq 5 arrives first → buffered; then a page claiming next_after_seq=5 with
    // after_seq=3 still leaves seq 4 missing.
    let state = syncReducer(base, {
      type: "scope_event",
      event: threadEvent,
    }).state;
    expect(state.required).toBeNull();
    expect(state.threads["n1:tab"]!.scopeCursor.scope_seq).toBe(3);
    state = syncReducer(state, {
      type: "scope_events_page",
      page: scopeEventsPage("thread", "n1:tab", [threadEvent], {
        after_seq: 3,
        next_after_seq: 5,
        latest_seq: 8,
        version: 8,
        has_more: true,
        cursor: { scope_type: "thread", scope_id: "n1:tab", scope_seq: 5 },
      }),
    }).state;
    expect(state.required).toMatchObject({
      target: "snapshot",
      reason: "scope_cursor_stale",
      scopeType: "thread",
      scopeId: "n1:tab",
    });

    const userGap = syncReducer(freshSnapshotState(), {
      type: "scope_events_page",
      page: scopeEventsPage(
        "user",
        "u1",
        [
          scopeEvent("user", "u1", 4, "user.profile_paused_changed", {
            paused: true,
          }),
        ],
        {
          after_seq: 2,
          next_after_seq: 4,
          latest_seq: 6,
          version: 6,
          cursor: { scope_type: "user", scope_id: "u1", scope_seq: 4 },
        },
      ),
    });
    expect(userGap.required).toMatchObject({
      target: "overview",
      reason: "scope_cursor_stale",
      scopeType: "user",
      scopeId: "u1",
    });

    const requiredFrame = syncReducer(freshSnapshotState(), {
      type: "snapshot_required",
      frame: {
        kind: "snapshot_required",
        reason: "scope_cursor_stale",
        generated_at: "2026-12-15T09:00:06",
        scope: {
          scope_type: "book",
          scope_id: "n1",
          thread_key: null,
          after_seq: 2,
          latest_seq: 9,
          cursor: { scope_type: "book", scope_id: "n1", scope_seq: 2 },
        },
      },
    });
    expect(requiredFrame.required).toMatchObject({
      target: "overview",
      reason: "scope_cursor_stale",
      scopeType: "book",
      scopeId: "n1",
      afterSeq: 2,
      latestSeq: 9,
    });
  });

  it("heartbeat watermark + buffered future event confirms a session gap", () => {
    let state = freshSnapshotState();
    state = syncReducer(state, {
      type: "session_event",
      event: clone(fixture.session_events[1]!), // seq 9, missing 8
    }).state;
    expect(state.required).toBeNull();
    const gap = syncReducer(state, { type: "heartbeat", frame: heartbeat(9) });
    expect(gap.required).toEqual({
      target: "snapshot",
      reason: "session_cursor_stale",
      sessionId: "s-current",
      afterSeq: 7,
      latestSeq: 9,
    });
  });

  it("finishing a page with an unresolved buffered hole requires snapshot", () => {
    const base = freshSnapshotState();
    // e9 buffered (missing 8), then a page that officially ends at 7.
    let state = syncReducer(base, {
      type: "session_event",
      event: clone(fixture.session_events[1]!),
    }).state;
    state = syncReducer(state, {
      type: "session_events_page",
      page: sessionEventsPage([], {
        after_seq: 7,
        next_after_seq: 7,
        latest_seq: 7,
        has_more: false,
      }),
    }).state;
    expect(state.required?.reason).toBe("session_cursor_stale");
  });
});

describe("cursor merge & stale snapshot guards", () => {
  function cursor(
    scopeType: ScopeType,
    scopeId: string,
    seq: number,
  ): ScopeCursor {
    return { scope_type: scopeType, scope_id: scopeId, scope_seq: seq };
  }

  it("mergeSyncCursors advances only when newer and never regresses", () => {
    const base = freshSnapshotState();
    const same = mergeSyncCursors(base, {
      session: { session_id: "s-current", session_seq: 7 },
      scopes: [cursor("user", "u1", 2), cursor("book", "n1", 2), cursor("thread", "n1:tab", 3)],
    });
    expect(same).toBe(base);

    const advanced = mergeSyncCursors(base, {
      session: { session_id: "s-current", session_seq: 9 },
      scopes: [
        cursor("user", "u1", 5),
        cursor("book", "n1", 4),
        cursor("thread", "n1:tab", 6),
      ],
    });
    expect(advanced.sessions["s-current"]!.cursor.session_seq).toBe(9);
    expect(advanced.users.u1!.scopeCursor.scope_seq).toBe(5);
    expect(advanced.books.n1!.scopeCursor.scope_seq).toBe(4);
    expect(advanced.threads["n1:tab"]!.scopeCursor.scope_seq).toBe(6);

    const older = mergeSyncCursors(advanced, {
      session: { session_id: "s-current", session_seq: 8 },
      scopes: [cursor("user", "u1", 3), cursor("thread", "n1:tab", 4)],
    });
    expect(older).toBe(advanced);
  });

  it("an older thread snapshot is ignored instead of rolling back local cursors/state", () => {
    const state = applySessionEvents(
      freshSnapshotState(),
      fixture.session_events,
    );
    const older = clone(fixture.thread_snapshot);
    const ignored = syncReducer(state, {
      type: "thread_snapshot",
      response: older,
    });
    expect(ignored.changed).toBe(false);
    expect(ignored.state).toBe(state);
    expect(ignored.state.sessions["s-current"]!.cursor.session_seq).toBe(11);
  });

  it("an older overview after scope events is ignored instead of regressing them", () => {
    const state = applyScopeEvents(freshSnapshotState(), fixture.scope_events);
    const ignored = syncReducer(state, {
      type: "book_overview",
      response: clone(fixture.book_overview),
    });
    expect(ignored.changed).toBe(false);
    expect(ignored.state).toBe(state);
    expect(ignored.state.users.u1!.scopeCursor.scope_seq).toBe(6);
  });
});

describe("book overview, history and read-only", () => {
  it("overview seeds user/book scopes and thread queue/current summaries without duplicating session state", () => {
    const state = createSyncStateFromBookOverview(clone(fixture.book_overview));
    expect(state.required).toBeNull();
    expect(state.sessions).toEqual({});
    expect(Object.keys(state.threads).sort()).toEqual(["n1:chat", "n1:tab"]);

    const tab = state.threads["n1:tab"]!;
    expect(tab.currentSessionId).toBe("s-current");
    expect(tab.currentSession?.id).toBe("s-current");
    expect(tab.queue.state).toBe("queued");
    expect(tab.queue.reason).toBe("thread_busy");
    expect(tab.queue.items).toEqual([]);
    expect(tab.queue.counts.queued).toBe(1);
    expect(tab.activeRun?.id).toBe("run-1");
    expect(tab.scopeCursor.scope_seq).toBe(3);
    expect(tab.pendingApprovalCount).toBe(1);
    expect(tab.pendingInteractionCount).toBe(1);
    expect(tab.hasOverview).toBe(true);
    expect(tab.hasSnapshot).toBe(false);

    const chat = state.threads["n1:chat"]!;
    expect(chat.queue.state).toBe("paused");
    expect(chat.queue.reason).toBe("user_stop");
    expect(chat.currentSessionId).toBe("s-chat");
    expect(chat.activeRun).toBeNull();

    expect(state.users.u1!.scopeCursor.scope_seq).toBe(2);
    expect(state.books.n1!.scopeCursor.scope_seq).toBe(2);
    expect(state.approvals["ap-new"]?.status).toBe("pending");
    expect(state.interactions["it-pending"]?.status).toBe("pending");

    // A later thread snapshot keeps overview metadata and gains queue items.
    const merged = syncReducer(state, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    }).state;
    const loadedTab = merged.threads["n1:tab"]!;
    expect(loadedTab.hasSnapshot).toBe(true);
    expect(loadedTab.hasOverview).toBe(true);
    expect(loadedTab.queue.items).toHaveLength(4);
    expect(merged.sessions["s-current"]).toBeDefined();
  });

  it("overview snapshot_required becomes an overview requirement; success clears it only for overview", () => {
    const required = syncReducer(createEmptySyncState(), {
      type: "book_overview",
      response: {
        kind: "book_overview",
        snapshot_required: true,
        reason: "thread_cursor_stale",
        overview: null,
        scope_cursors: null,
      },
    });
    expect(required.required).toEqual({
      target: "overview",
      reason: "thread_cursor_stale",
    });
    const cleared = syncReducer(required.state, {
      type: "book_overview",
      response: clone(fixture.book_overview),
    });
    expect(cleared.required).toBeNull();
  });

  it("book_overview success does not clear an unrelated pending snapshot requirement", () => {
    const base = freshSnapshotState();
    const requiredState: AssistantSyncState = {
      ...base,
      required: {
        target: "snapshot",
        reason: "session_cursor_stale",
        sessionId: "s-current",
      },
    };
    const overview = syncReducer(requiredState, {
      type: "book_overview",
      response: clone(fixture.book_overview),
    });
    expect(overview.required).toEqual(requiredState.required);

    // 同一 session 的 thread snapshot 才应完成该重取要求。
    const snapshot = syncReducer(overview.state, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    });
    expect(snapshot.required).toBeNull();
  });

  it("unrelated thread snapshot does not clear another session's snapshot requirement", () => {
    const base = freshSnapshotState();
    const requiredState: AssistantSyncState = {
      ...base,
      required: {
        target: "snapshot",
        reason: "session_cursor_stale",
        sessionId: "s-other",
      },
    };
    const snapshot = syncReducer(requiredState, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    });
    expect(snapshot.required).toEqual(requiredState.required);
  });

  it("archived snapshot is read-only and does not move the thread's current pointer", () => {
    const archived = clone(fixture.thread_snapshot);
    archived.snapshot!.session = {
      ...archived.snapshot!.session!,
      id: "s-archived",
      is_current: false,
      read_only: true,
    };
    archived.snapshot!.read_only = true;
    archived.snapshot!.last_event_cursor = {
      session_id: "s-archived",
      session_seq: 3,
    };

    const state = createSyncStateFromThreadSnapshot(archived);
    const session = state.sessions["s-archived"]!;
    expect(session.readOnly).toBe(true);
    expect(session.isCurrent).toBe(false);
    expect(session.summary?.read_only).toBe(true);
    expect(state.threads["n1:tab"]!.currentSessionId).toBe("s-current");
    expect(state.threads["n1:tab"]!.currentSession?.id).toBe("s-current");
    expect(state.threads["n1:tab"]!.history.sessions.map((item) => item.is_current)).toEqual([
      true,
      false,
    ]);

    // current_session_changed switches to archived; flags flip on the same session.
    const switched = applyScopeEvents(state, [
      clone(
        fixture.scope_events.find(
          (event) =>
            event.type === "thread.current_session_changed" && event.scope_seq === 4,
        )!,
      ),
    ]);
    const nowCurrent = switched.sessions["s-archived"]!;
    expect(nowCurrent.isCurrent).toBe(true);
    expect(nowCurrent.readOnly).toBe(false);
    expect(nowCurrent.summary?.is_current).toBe(true);
    expect(switched.threads["n1:tab"]!.currentSessionId).toBe("s-archived");
    expect(
      switched.threads["n1:tab"]!.history.sessions.find(
        (item) => item.id === "s-current",
      )!.is_current,
    ).toBe(false);
  });
});

describe("request receipt helper (1.1 static contract)", () => {
  it("records a CommandReceipt mapping without touching durable messages/cursors", () => {
    const receipt: CommandReceipt = {
      ok: true,
      command_id: "cmd-1",
      request_id: "req-1",
      command_type: "submit_input",
      type: "submit_input",
      user_id: "u1",
      scope: { novel_id: "n1", thread_key: "tab", session_id: "s-current" },
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      payload: { text: "继续写" } as JsonObject,
      result: {},
      replayed: false,
      persisted: true,
      inbox_id: "inbox-1",
      run_id: null,
      message_id: "m-u1",
      assistant_message_id: null,
      status: "queued",
      status_reason: "thread_busy",
      dispatch: null,
      outcome: "accepted",
      applied: true,
      mapping: {
        request_id: "req-1",
        inbox_id: "inbox-1",
        run_id: null,
        message_id: "m-u1",
        assistant_message_id: null,
      },
    };
    const base = freshSnapshotState();
    const next = syncReducer(base, { type: "command_receipt", receipt });
    expect(next.state.receipts["req-1"]).toBe(receipt);
    expect(selectReceipt(next.state, "req-1")?.mapping.inbox_id).toBe("inbox-1");
    expect(next.state.sessions["s-current"]!.messages).toBe(
      base.sessions["s-current"]!.messages,
    );
    expect(next.state.sessions["s-current"]!.cursor).toBe(
      base.sessions["s-current"]!.cursor,
    );
  });
});

describe("framework-agnostic store container", () => {
  it("getState/dispatch/subscribe share one reducer-backed state, no React required", () => {
    const store = createAssistantSyncStore();
    const seen: number[] = [];
    const unsubscribe = store.subscribe((transition) => {
      seen.push(transition.state.sessions["s-current"]?.cursor.session_seq ?? -1);
    });
    const first = store.dispatch({
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    });
    expect(first.changed).toBe(true);
    expect(store.getState()).toBe(first.state);
    expect(seen).toEqual([7]);

    const noop = store.dispatch({
      type: "session_event",
      event: clone(fixture.session_events[3]!), // seq 11: buffered, cursor stays 7
    });
    expect(noop.changed).toBe(true); // buffer mutation changes state
    expect(store.getState().sessions["s-current"]!.cursor.session_seq).toBe(7);
    expect(seen).toHaveLength(2);

    const duplicate = store.dispatch({
      type: "session_event",
      event: clone(fixture.session_events[3]!),
    });
    expect(duplicate.changed).toBe(false);
    expect(store.getState()).toBe(noop.state);
    expect(seen).toHaveLength(2);

    unsubscribe();
    store.dispatch({
      type: "clear_required",
    });
    expect(seen).toHaveLength(2);
  });
});

describe("3.8 账号 scope 隔离", () => {
  it("user scope 事件只改目标账号，不把 A 的画像/账号状态串给 B；重复 seq 幂等", () => {
    const base = freshSnapshotState();
    const u1 = base.users.u1!;
    const u2 = {
      ...u1,
      id: "u2",
      scopeCursor: { scope_type: "user" as const, scope_id: "u2", scope_seq: 0 },
      pendingScopeEvents: {},
      profilePaused: false,
      profileClearedAt: null,
      accountState: null,
    };
    const two: AssistantSyncState = {
      ...base,
      users: { ...base.users, u1, u2 },
    };
    let state = syncReducer(two, {
      type: "scope_event",
      event: scopeEvent("user", "u2", 1, "user.profile_paused_changed", {
        paused: true,
      }),
    }).state;
    expect(state.users.u2?.profilePaused).toBe(true);
    expect(state.users.u1?.profilePaused).toBe(u1.profilePaused);
    expect(state.users.u1?.scopeCursor).toEqual(u1.scopeCursor);

    state = syncReducer(state, {
      type: "scope_event",
      event: scopeEvent("user", "u2", 2, "account.state_changed", {
        deleted: true,
        cleanup_status: "pending",
      }),
    }).state;
    expect(state.users.u2?.accountState?.deleted).toBe(true);
    expect(state.users.u2?.accountState?.cleanup_status).toBe("pending");
    expect(state.users.u1?.accountState).toEqual(u1.accountState);
    expect(state.users.u1?.scopeCursor).toEqual(u1.scopeCursor);

    // 重复/迟到 seq 不能再改状态。
    const duplicate = syncReducer(state, {
      type: "scope_event",
      event: scopeEvent("user", "u2", 2, "user.profile_paused_changed", {
        paused: false,
      }),
    });
    expect(duplicate.changed).toBe(false);
    expect(duplicate.state).toBe(state);
  });
});

describe("3.5 interaction command_receipt：用 commands 结果补齐终态/终稿", () => {
  function interactionReceipt(
    commandType: string,
    result: Record<string, unknown>,
  ): CommandReceipt {
    return {
      ok: true,
      command_id: `cmd-${commandType}`,
      request_id: null,
      command_type: commandType,
      type: commandType,
      user_id: "u1",
      scope: { novel_id: "n1", thread_key: "tab", session_id: "s-current" },
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      payload: {},
      result,
      replayed: false,
      persisted: true,
      inbox_id: null,
      run_id: null,
      message_id: null,
      assistant_message_id: null,
      status: null,
      status_reason: null,
      dispatch: null,
      outcome: null,
      applied: true,
      mapping: {
        request_id: null,
        inbox_id: null,
        run_id: null,
        message_id: null,
        assistant_message_id: null,
      },
    } as unknown as CommandReceipt;
  }

  it("interaction_approve 回执：置 approved、更新 revision，并把 final_text 合并进 payload 保留原提案", () => {
    let state = freshSnapshotState();
    state = {
      ...state,
      interactions: {
        ...state.interactions,
        "it-pending": {
          ...state.interactions["it-pending"]!,
          payload: { original_text: "原提案", final_text: "原提案" },
        },
      },
    };
    const receipt = interactionReceipt("interaction_approve", {
      interaction_id: "it-pending",
      status: "approved",
      revision: 2,
      applied: true,
      outcome: "applied",
      previous_status: "pending",
      decided_at: "2026-12-15T10:00:00",
      decided_by: "u1",
      superseded_by_id: null,
      final_text: "作者改后的终稿",
    });
    const result = syncReducer(state, { type: "command_receipt", receipt });
    expect(result.changed).toBe(true);
    const interaction = result.state.interactions["it-pending"]!;
    expect(interaction.status).toBe("approved");
    expect(interaction.is_pending).toBe(false);
    expect(interaction.revision).toBe(2);
    expect(interaction.decided_at).toBe("2026-12-15T10:00:00");
    expect(interaction.payload).toMatchObject({
      original_text: "原提案",
      final_text: "作者改后的终稿",
    });
    expect(result.state.receipts[receipt.command_id]).toBe(receipt);
  });

  it("already_processed 回执仍按服务端真实 status 刷新；非 interaction_* / 未知 id 不改交互", () => {
    const state = freshSnapshotState();
    const already = interactionReceipt("interaction_deny", {
      interaction_id: "it-pending",
      status: "denied",
      revision: 1,
      applied: false,
      outcome: "already_processed",
      final_text: null,
    });
    const denied = syncReducer(state, { type: "command_receipt", receipt: already });
    expect(denied.state.interactions["it-pending"]!.status).toBe("denied");
    expect(denied.state.interactions["it-pending"]!.is_pending).toBe(false);

    const queue = interactionReceipt("queue_remove", {
      interaction_id: "it-pending",
      status: "approved",
      revision: 9,
      applied: true,
      outcome: "applied",
    });
    const queueResult = syncReducer(state, { type: "command_receipt", receipt: queue });
    expect(queueResult.state.interactions).toBe(state.interactions);

    const missing = interactionReceipt("interaction_approve", {
      interaction_id: "it-ghost",
      status: "approved",
      revision: 2,
      applied: true,
      outcome: "applied",
    });
    expect(syncReducer(state, { type: "command_receipt", receipt: missing }).state.interactions).toBe(
      state.interactions,
    );
  });
});

describe("3.4 授权卡按服务端事件更新", () => {
  it("approval.decided 事件把 pending 变为 approved；superseded 关联旧→新不被客户端推测", () => {
    const base = createSyncStateFromThreadSnapshot(
      JSON.parse(JSON.stringify(fixtureJson.thread_snapshot)) as ThreadSnapshotResponse,
    );
    expect(base.approvals["ap-new"]!.status).toBe("pending");
    const decidedEvent: SessionEventEnvelope = {
      kind: "session_event",
      session_id: "s-current",
      session_seq: 8,
      scope_type: null,
      scope_id: null,
      scope_seq: null,
      thread_key: null,
      global_id: 9901,
      run_id: "run-1",
      type: "approval.decided",
      payload: {
        approval_id: "ap-new",
        status: "approved",
        action: "approved",
        origin: "runtime",
        run_id: "run-1",
        decided_at: "2026-12-15T10:00:00",
        decided_by: "u1",
      },
      created_at: "2026-12-15T10:00:00",
      durable: true,
      cursor: { session_id: "s-current", session_seq: 8 },
    };
    const afterDecided = syncReducer(base, {
      type: "session_event",
      event: decidedEvent,
    }).state;
    expect(afterDecided.approvals["ap-new"]!.status).toBe("approved");
    expect(afterDecided.approvals["ap-new"]!.is_pending).toBe(false);
    expect(afterDecided.approvals["ap-new"]!.actionable).toBe(false);
    expect(afterDecided.approvals["ap-new"]!.decided_at).toBe("2026-12-15T10:00:00");

    const supersededEvent: SessionEventEnvelope = {
      ...decidedEvent,
      session_seq: 9,
      global_id: 9902,
      type: "approval.superseded",
      payload: {
        approval_id: "ap-new",
        status: "superseded",
        action: "superseded",
        origin: "runtime",
        run_id: "run-1",
        superseded_by_approval_id: "ap-newer",
        superseded_at: "2026-12-15T10:01:00",
      },
      cursor: { session_id: "s-current", session_seq: 9 },
    };
    const afterSuperseded = syncReducer(afterDecided, {
      type: "session_event",
      event: supersededEvent,
    }).state;
    expect(afterSuperseded.approvals["ap-new"]!.status).toBe("superseded");
    expect(afterSuperseded.approvals["ap-new"]!.superseded_by_approval_id).toBe("ap-newer");
    expect(afterSuperseded.approvals["ap-new"]!.actionable).toBe(false);
  });
});

describe("tool.artifact 持久 artifact 字段（1.4）", () => {
  it("事件用 artifact_id 对齐 snapshot 主键并带服务端 status/adopted/target；重复合并去重", () => {
    const base = freshSnapshotState();
    const payload = {
      artifact_id: "art-tool",
      cardId: "run-0-1",
      kind: "text",
      payload: {
        topic: "世界舞台",
        draft: "新舞台内容",
        origin: "divergent",
        value: null,
        shape: "text",
      },
      status: "draft",
      adoptable: true,
      stale: false,
      target_key: "world.stage",
      target_version: "2",
      adopted_at: null,
      origin: "runtime",
      created_at: "2026-12-15T10:00:00",
    };
    const created = syncReducer(base, {
      type: "session_event",
      event: sessionEvent(8, "tool.artifact", payload, "run-0"),
    }).state;
    const session = selectSession(created, "s-current")!;
    const artifact = session.artifacts.find((item) => item.id === "art-tool")!;
    expect(artifact.id).toBe("art-tool");
    expect(artifact.payload).toEqual(payload.payload);
    expect(artifact.status).toBe("draft");
    expect(artifact.adoptable).toBe(true);
    expect(artifact.stale).toBe(false);
    expect(artifact.target_key).toBe("world.stage");
    expect(artifact.target_version).toBe("2");
    expect(session.artifacts.some((item) => item.id === "run-0-1")).toBe(false);

    const adopted = syncReducer(created, {
      type: "session_event",
      event: sessionEvent(
        9,
        "tool.artifact",
        {
          ...payload,
          status: "adopted",
          adoptable: false,
          stale: false,
          adopted_at: "2026-12-15T10:00:05",
        },
        "run-0",
      ),
    }).state;
    const adoptedSession = selectSession(adopted, "s-current")!;
    const same = adoptedSession.artifacts.filter((item) => item.id === "art-tool");
    expect(same).toHaveLength(1);
    expect(same[0]!.status).toBe("adopted");
    expect(same[0]!.adoptable).toBe(false);
    expect(same[0]!.adopted_at).toBe("2026-12-15T10:00:05");
    expect(adoptedSession.artifacts).toHaveLength(session.artifacts.length);
  });
});

describe("4.4/4.5 write.effect / write.effect.undone 与 undo_effect 回执", () => {
  function undoReceipt(result: Record<string, unknown>): CommandReceipt {
    return {
      ok: true,
      command_id: "undo-cmd-1",
      request_id: null,
      command_type: "undo_effect",
      type: "undo_effect",
      user_id: "u1",
      scope: { novel_id: "n1", thread_key: "tab", session_id: "s-current" },
      novel_id: "n1",
      thread_key: "tab",
      session_id: "s-current",
      payload: { effect_id: "eff-1" },
      result,
      replayed: false,
      persisted: true,
      inbox_id: null,
      run_id: null,
      message_id: null,
      assistant_message_id: null,
      status: null,
      status_reason: null,
      dispatch: null,
      outcome: "undone",
      applied: false,
      mapping: {
        request_id: null,
        inbox_id: null,
        run_id: null,
        message_id: null,
        assistant_message_id: null,
      },
    } as unknown as CommandReceipt;
  }

  it("write.effect 保存 effectId/实体/field/before/after/版本/undoable/receipt identity", () => {
    const state = applySessionEvents(freshSnapshotState(), [
      sessionEvent(8, "write.effect", {
        effect_id: "eff-1",
        run_id: "run-1",
        tool_call_id: "call-1",
        entity_type: "volume",
        entity_id: "vol-1",
        field_path: "title",
        before: "旧卷名",
        after: "新卷名",
        version_before: 2,
        version_after: 3,
        undoable: true,
        receipt_message_id: "receipt-1",
      }),
    ]);
    expect(state.writeEffects["eff-1"]).toMatchObject({
      id: "eff-1",
      novelId: "n1",
      sessionId: "s-current",
      entityType: "volume",
      entityId: "vol-1",
      fieldPath: "title",
      before: "旧卷名",
      after: "新卷名",
      versionBefore: 2,
      versionAfter: 3,
      undoable: true,
      receiptMessageId: "receipt-1",
      undoneAt: null,
    });
    expect(state.sessions["s-current"]!.cursor.session_seq).toBe(8);
  });

  it("write.effect.undone 标记原 effect；undo_effect 成功回执也立即标已撤销（不依赖事件先到）", () => {
    const withEffect = applySessionEvents(freshSnapshotState(), [
      sessionEvent(8, "write.effect", {
        effect_id: "eff-1", entity_type: "volume", entity_id: "vol-1", field_path: "title",
        before: "a", after: "b", version_before: 1, version_after: 2,
        undoable: true, receipt_message_id: "receipt-1",
      }),
    ]);
    const withReceipt = syncReducer(withEffect, {
      type: "command_receipt",
      receipt: undoReceipt({ effect_id: "eff-1", outcome: "undone", receipt_message_id: "undo-msg-1", undone_at: "2026-12-16T00:00:00" }),
    }).state.writeEffects["eff-1"]!;
    expect(withReceipt.undoneAt).toBe("2026-12-16T00:00:00");
    expect(withReceipt.undoReceiptMessageId).toBe("undo-msg-1");

    const fromEvent = applySessionEvents(withEffect, [
      sessionEvent(9, "write.effect.undone", {
        effect_id: "eff-1", undo_of_effect_id: "eff-1", undo_receipt_message_id: "undo-msg-1",
        restored: "a", replaced: "b", version_before: 2, version_after: 3,
      }),
    ]).writeEffects["eff-1"]!;
    expect(fromEvent.undoReceiptMessageId).toBe("undo-msg-1");
    expect(fromEvent.undoneAt).toBeTruthy();
  });

  it("hydrate_write_effects（页面刷新本机缓存）只补缺、不覆盖已有状态", () => {
    const base = freshSnapshotState();
    const persisted = {
      id: "eff-persist", novelId: "n1", sessionId: "s-current", runId: "run-1",
      toolCallId: "call-1", entityType: "volume", entityId: "vol-1", fieldPath: "title",
      before: "a", after: "b", versionBefore: 1, versionAfter: 2, undoable: true,
      receiptMessageId: "m1", createdAt: "2026-12-16T00:00:00", undoneAt: null,
      undoReceiptMessageId: null,
    };
    const hydrated = syncReducer(base, { type: "hydrate_write_effects", effects: [persisted] });
    expect(hydrated.state.writeEffects["eff-persist"]).toMatchObject({ versionAfter: 2, receiptMessageId: "m1" });
    const again = syncReducer(hydrated.state, {
      type: "hydrate_write_effects",
      effects: [{ ...persisted, versionAfter: 999 }],
    });
    expect(again.state.writeEffects["eff-persist"]!.versionAfter).toBe(2);
  });

  it("非 undo_effect 回执或未带 effect 的事件不误生成 effect / 已撤销状态", () => {
    const base = freshSnapshotState();
    const noEffect = syncReducer(base, {
      type: "command_receipt",
      receipt: { ...undoReceipt({ effect_id: "eff-1", outcome: "undone" }), command_type: "approve", type: "approve" },
    }).state;
    expect(noEffect.writeEffects).toEqual({});
    expect(syncReducer(base, { type: "session_event", event: sessionEvent(8, "write.effect", { entity_type: "volume" }) }).state.writeEffects).toEqual({});
  });
});

describe("assistant.effect 瞬态 UI 效果（client-sync）", () => {
  function assistantEffectFrame(
    seq: number,
    payload: JsonObject,
    extra: Partial<TransientFrame> = {},
  ): TransientFrame {
    return {
      ...transientFrame("assistant.effect", seq, seq, ""),
      phase: "tool",
      payload,
      ...extra,
    };
  }

  it("记录 action/domain/target/description，按 seq 排序，不碰 durable 消息/游标", () => {
    const before = freshSnapshotState();
    const cursor = before.sessions["s-current"]!.cursor.session_seq;
    const messages = before.sessions["s-current"]!.messages.length;
    const f20 = assistantEffectFrame(20, {
      action: "navigate",
      domain: "ui",
      target: "workbench:vol-1-ch-2:prose",
      description: "去正文",
    });
    const once = syncReducer(before, { type: "transient", frame: f20 });
    expect(once.state.uiEffects).toHaveLength(1);
    expect(once.state.uiEffects[0]).toMatchObject({
      seq: 20,
      action: "navigate",
      domain: "ui",
      target: "workbench:vol-1-ch-2:prose",
      description: "去正文",
      sessionId: "s-current",
      runId: "run-1",
      attemptId: "att-1",
    });
    expect(once.state.sessions["s-current"]!.cursor.session_seq).toBe(cursor);
    expect(once.state.sessions["s-current"]!.messages).toHaveLength(messages);

    const f10 = assistantEffectFrame(10, {
      action: "focus_field",
      domain: "ui",
      target: "world.power",
    });
    const sorted = syncReducer(once.state, { type: "transient", frame: f10 }).state;
    expect(sorted.uiEffects.map((item) => item.seq)).toEqual([10, 20]);

    // 同帧重复 dispatch 完全 no-op（同 reference、无重复效果）。
    const duplicate = syncReducer(sorted, { type: "transient", frame: clone(f20) });
    expect(duplicate.changed).toBe(false);
    expect(duplicate.state).toBe(sorted);
    expect(duplicate.state.uiEffects).toHaveLength(2);

    // 非 ui 的 domain 也保留（host 自行忽略），但不会伪装成 durable message。
    const refresh = assistantEffectFrame(21, {
      action: "refresh",
      domain: "chapters",
    });
    const next = syncReducer(sorted, { type: "transient", frame: refresh }).state;
    expect(next.uiEffects.at(-1)).toMatchObject({
      action: "refresh",
      domain: "chapters",
      target: null,
      description: null,
    });
  });

  it("只保留最近 cap 条 uiEffects（旧信号有界丢弃）", () => {
    let state = freshSnapshotState();
    for (let seq = 1; seq <= UI_EFFECT_HISTORY_LIMIT + 5; seq += 1) {
      state = syncReducer(state, {
        type: "transient",
        frame: assistantEffectFrame(seq, { action: "refresh", domain: "ui" }),
      }).state;
    }
    expect(state.uiEffects).toHaveLength(UI_EFFECT_HISTORY_LIMIT);
    expect(state.uiEffects[0]!.seq).toBe(6);
    expect(state.uiEffects.at(-1)!.seq).toBe(UI_EFFECT_HISTORY_LIMIT + 5);
  });
});


describe("assistant.message 事件即时合并 durable payload", () => {
  it("事件带 process/思考时，消息立即拥有过程卡数据（不用等重载快照）", () => {
    const events = clone(fixture.session_events);
    const idx = events.findIndex((event) => event.type === "assistant.message");
    expect(idx).toBeGreaterThanOrEqual(0);
    const event = events[idx]!;
    const payload = event.payload as { message_id: string } & JsonObject;
    payload.payload = {
      process: [{ kind: "thinking", text: "先想清楚再回答" }],
    };
    const state = applySessionEvents(freshSnapshotState(), events);
    const message = state.sessions["s-current"]!.messages.find(
      (m) => m.id === payload.message_id,
    );
    expect(message).toBeTruthy();
    expect(message!.payload).toMatchObject({
      process: [{ kind: "thinking", text: "先想清楚再回答" }],
    });
  });
});

describe("liveProcess：运行中累积 thinking/tool 暂态过程卡", () => {
  function toolFrame(type: string, seq: number, payload: Record<string, unknown>): TransientFrame {
    return {
      ...transientFrame(type, seq, 0, ""),
      phase: "tool",
      payload: payload as TransientFrame["payload"],
    };
  }

  it("thinking/tool.step 帧按序累积，attempt 切换不清，终态清空", () => {
    let state = freshSnapshotState();
    for (const frame of [
      transientFrame("assistant.thinking", 1, 0, "先想"),
      transientFrame("assistant.thinking", 2, 2, "一下"),
      toolFrame("tool.step_started", 3, {
        stepId: "step-1",
        tool: "read_page_fields",
        label: "读题材",
        tool_call_id: "call-1",
      }),
      toolFrame("tool.step_finished", 4, {
        stepId: "step-1",
        tool: "read_page_fields",
        resultNote: "读到了",
        ok: true,
        args: { area: "genre" },
        tool_call_id: "call-1",
      }),
      transientFrame("assistant.thinking", 5, 0, "再想"),
    ]) {
      state = syncReducer(state, { type: "transient", frame }).state;
    }
    const live = state.liveProcesses?.["s-current"]?.["run-1"]!;
    expect(live.runId).toBe("run-1");
    expect(live.items.map((it) => it.kind)).toEqual(["thinking", "tool", "thinking"]);
    expect(live.items[0]).toMatchObject({ text: "先想一下", running: false });
    expect(live.items[1]).toMatchObject({
      tool: "read_page_fields",
      label: "读题材",
      note: "读到了",
      ok: true,
      running: false,
    });
    expect((live.items[1] as { args?: string }).args).toContain('"genre"');
    expect(live.items[2]).toMatchObject({ text: "再想", running: true });

    const base = clone(fixture.session_events[0]!);
    const attemptStarted = {
      ...base,
      session_seq: 8,
      type: "assistant.attempt_started",
      payload: { attempt_id: "att-2", status: "streaming" },
      cursor: { session_id: "s-current", session_seq: 8 },
      run_id: "run-1",
    } as SessionEventEnvelope;
    state = syncReducer(state, { type: "session_event", event: attemptStarted }).state;
    expect(state.liveProcesses?.["s-current"]?.["run-1"]?.items).toHaveLength(3);

    const terminal = {
      ...base,
      session_seq: 9,
      type: "run.terminal",
      payload: { run_id: "run-1", status: "completed" },
      cursor: { session_id: "s-current", session_seq: 9 },
      run_id: "run-1",
    } as SessionEventEnvelope;
    state = syncReducer(state, { type: "session_event", event: terminal }).state;
    expect(state.liveProcesses?.["s-current"]?.["run-1"]).toBeUndefined();
  });

  it("merge snapshot 清空 transient 后，同一节点的 thinking 仍合并不再新建卡", () => {
    const thinkingFrame = (seq: number, text: string): TransientFrame => ({
      ...transientFrame("assistant.thinking", seq, 0, text),
      payload: {
        text,
        nodeId: "run-1:process:0",
        orderKey: "000000",
      },
    });
    let state = freshSnapshotState();
    state = syncReducer(state, {
      type: "transient",
      frame: thinkingFrame(1, "先"),
    }).state;
    expect(
      state.liveProcesses?.["s-current"]?.["run-1"]?.items,
    ).toHaveLength(1);

    // 合并 snapshot 是合法事件（工具 durable resync 等），会清 transient overlay。
    state = syncReducer(state, {
      type: "thread_snapshot",
      response: clone(fixture.thread_snapshot),
    }).state;
    expect(state.transient["s-current"]).toBeUndefined();

    state = syncReducer(state, {
      type: "transient",
      frame: thinkingFrame(2, "想"),
    }).state;
    const live = state.liveProcesses?.["s-current"]?.["run-1"];
    expect(live?.items).toHaveLength(1);
    expect(live?.items[0]).toMatchObject({
      kind: "thinking",
      nodeId: "run-1:process:0",
      text: "先想",
    });
  });

  it("tool.progress 只更新匹配的运行中工具节点标签，不新建节点", () => {
    let state = freshSnapshotState();
    for (const frame of [
      toolFrame("tool.step_started", 1, {
        stepId: "step-1",
        tool: "draft_style",
        tool_call_id: "call-1",
      }),
      toolFrame("tool.progress", 2, {
        stepId: "step-1",
        tool_call_id: "call-1",
        label: "正在起草文风三区…",
      }),
      toolFrame("tool.progress", 3, {
        stepId: "unknown-step",
        tool_call_id: "unknown-call",
        label: "别的阶段",
      }),
    ]) {
      state = syncReducer(state, { type: "transient", frame }).state;
    }
    const live = state.liveProcesses?.["s-current"]?.["run-1"]!;
    expect(live.items).toHaveLength(1);
    expect(live.items[0]).toMatchObject({
      kind: "tool",
      stepId: "step-1",
      toolCallId: "call-1",
      tool: "draft_style",
      running: true,
      label: "正在起草文风三区…",
    });
  });
});
