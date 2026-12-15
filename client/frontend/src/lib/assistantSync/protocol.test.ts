/**
 * c-agent-client-sync 1.1：静态契约 fixture 的形状校验。
 *
 * fixture 的字段名/层级对齐
 * `client/backend/assistant/agent_sync_contract.py`、`agent_sync_service.py`、
 * `agent_snapshot_service.py` 与 `client/backend/tests/test_agent_sync_api.py`。
 * 后端后续可以用同一份 JSON 生成跨端契约测试（在 backend 侧读取该文件）。
 */

import { describe, expect, it } from "vitest";
import fixtureJson from "./__fixtures__/assistant_sync_contract.json";
import {
  SNAPSHOT_REQUIRED_REASONS,
  TRANSIENT_SESSION_EVENT_TYPES,
  isTransientSessionEventType,
  type BookOverviewResponse,
  type ScopeEventEnvelope,
  type SessionEventEnvelope,
  type ThreadSnapshotResponse,
} from "./protocol";

interface ContractFixture {
  thread_snapshot: ThreadSnapshotResponse;
  session_events: SessionEventEnvelope[];
  scope_events: ScopeEventEnvelope[];
  book_overview: BookOverviewResponse;
}

const fixture = fixtureJson as unknown as ContractFixture;

describe("assistant sync contract fixture", () => {
  it("thread_snapshot envelope & snapshot fields match the backend read model", () => {
    const response = fixture.thread_snapshot;
    expect(response.kind).toBe("thread_snapshot");
    expect(response.snapshot_required).toBe(false);
    expect(response.reason).toBeNull();
    expect(response.cursor).toEqual(response.snapshot!.last_event_cursor);
    expect(response.scope_cursors?.user?.scope_type).toBe("user");
    expect(response.scope_cursors?.book?.scope_id).toBe("n1");
    expect(response.scope_cursors?.thread?.scope_id).toBe("n1:tab");

    const snapshot = response.snapshot!;
    // 后端 snapshot 聚合字段：一个都不能少（test_agent_sync_api 同款断言集）。
    for (const key of [
      "active_run",
      "active_attempt",
      "queue",
      "pending_approvals",
      "approval_history",
      "session_interactions",
      "pending_interactions",
      "artifacts",
      "artifacts_page",
      "context_capacity",
      "grants",
      "account_state",
      "history_sessions",
      "scope_versions",
      "scopes",
      "maintenance",
    ]) {
      expect(snapshot).toHaveProperty(key);
    }
    expect(snapshot.messages_page.mode).toBe("latest");
    expect(snapshot.messages.map((message) => message.seq)).toEqual([1]);
    expect(snapshot.active_run?.status).toBe("running");
    expect(snapshot.active_attempt?.content).toBe("先检查");
    expect(snapshot.queue.state).toBe("paused");
    expect(snapshot.queue.reason).toBe("user_stop");
    expect(snapshot.queue.items).toHaveLength(4);
    expect(snapshot.queue.counts).toEqual({
      queued: 1,
      paused: 1,
      held_after_restart: 1,
      held_after_logout: 1,
    });
    expect(snapshot.scope_versions).toEqual({ user: 2, book: 2, thread: 3 });
    expect(snapshot.scopes.thread.scope_id).toBe("n1:tab");
    expect(snapshot.history_sessions.some((item) => item.is_current)).toBe(true);
    expect(snapshot.context_capacity?.window).toBeGreaterThan(0);
    // 计划是 kind=plan_snapshot 的 artifact，而不是另一个顶层字段。
    const planArtifact = snapshot.artifacts.find(
      (artifact) => artifact.kind === "plan_snapshot",
    );
    expect(planArtifact?.status).toBe("read_only");
    expect(planArtifact?.adopted_at).toBeNull();
  });

  it("approval links/status and interaction six-state fields are present", () => {
    const snapshot = fixture.thread_snapshot.snapshot!;
    const old = snapshot.approval_history.find((item) => item.id === "ap-old")!;
    const next = snapshot.approval_history.find((item) => item.id === "ap-new")!;
    expect(old.status).toBe("superseded");
    expect(old.superseded_by_approval_id).toBe("ap-new");
    expect(next.supersedes_approval_id).toBe("ap-old");
    expect(next.status).toBe("pending");
    expect(next.is_pending).toBe(true);
    expect(snapshot.pending_approvals.map((item) => item.id)).toEqual(["ap-new"]);

    const statuses = new Set(
      snapshot.session_interactions.map((item) => item.status),
    );
    expect(statuses).toEqual(
      new Set([
        "pending",
        "approved",
        "denied",
        "expired",
        "superseded",
        "withdrawn",
      ]),
    );
    const superseded = snapshot.session_interactions.find(
      (item) => item.status === "superseded",
    )!;
    expect(superseded.superseded_by_id).toBe("it-pending");
    expect(snapshot.pending_interactions.every((item) => item.status === "pending")).toBe(
      true,
    );
  });

  it("session event envelopes carry dense session_seq and a matching cursor (global_id may gap)", () => {
    const events = fixture.session_events;
    expect(events.map((event) => event.session_seq)).toEqual([8, 9, 10, 11]);
    events.forEach((event, index) => {
      expect(event.kind).toBe("session_event");
      expect(event.session_id).toBe("s-current");
      expect(event.scope_type).toBeNull();
      expect(event.scope_id).toBeNull();
      expect(event.scope_seq).toBeNull();
      expect(event.thread_key).toBeNull();
      expect(event.session_seq).toBe(8 + index);
      expect(event.durable).toBe(true);
      expect(event.cursor).toEqual({
        session_id: "s-current",
        session_seq: event.session_seq,
      });
      expect(typeof event.global_id).toBe("number");
      expect(event.global_id).toBeGreaterThan(0);
    });
    // global_id 允许有空洞，不能当游标。
    expect(events[3]!.global_id - events[2]!.global_id).toBe(2);
    expect(events.every((event) => !isTransientSessionEventType(event.type))).toBe(true);
  });

  it("scope events are dense per scope and start after the snapshot scope versions", () => {
    const snapshot = fixture.thread_snapshot.snapshot!;
    const expectedStart: Record<string, number> = {
      user: snapshot.scopes.user.version,
      book: snapshot.scopes.book.version,
      thread: snapshot.scopes.thread.version,
    };
    for (const scopeType of ["user", "book", "thread"] as const) {
      const events = fixture.scope_events.filter(
        (event) => event.scope_type === scopeType,
      );
      const seqs = events.map((event) => event.scope_seq);
      expect(seqs[0]).toBe(expectedStart[scopeType]! + 1);
      seqs.forEach((seq, index) => {
        expect(seq).toBe(seqs[0]! + index);
      });
      for (const event of events) {
        expect(event.kind).toBe("scope_event");
        expect(event.session_id).toBeNull();
        expect(event.session_seq).toBeNull();
        expect(event.scope_seq).toBeGreaterThan(0);
        expect(event.durable).toBe(true);
        expect(event.cursor).toEqual({
          scope_type: event.scope_type,
          scope_id: event.scope_id,
          scope_seq: event.scope_seq,
        });
      }
    }
    const threadEvents = fixture.scope_events.filter(
      (event) => event.scope_type === "thread",
    );
    expect(threadEvents.every((event) => event.thread_key === "tab")).toBe(true);
    const scopeTypes = new Set(fixture.scope_events.map((event) => event.type));
    for (const required of [
      "grants.changed",
      "thread.current_session_changed",
      "thread.queue_state_changed",
      "thread.queue_changed",
      "user.profile_paused_changed",
      "user.profile_cleared",
      "book.memory_changed",
      "interaction.changed",
      "fence.changed",
      "account.state_changed",
    ]) {
      expect(scopeTypes.has(required)).toBe(true);
    }
  });

  it("book_overview has per-thread queue summaries without queue items", () => {
    const response = fixture.book_overview;
    expect(response.kind).toBe("book_overview");
    expect(response.snapshot_required).toBe(false);
    const overview = response.overview!;
    expect(overview.threads.map((thread) => thread.thread_key)).toEqual([
      "tab",
      "chat",
    ]);
    for (const thread of overview.threads) {
      expect(thread).toHaveProperty("queue_state");
      expect(thread).toHaveProperty("queue_reason");
      expect(thread.queue).not.toHaveProperty("items");
      expect(thread.current_session_id).toBeTruthy();
      expect(thread.current_session?.id).toBe(thread.current_session_id);
      expect(thread.scope.scope_type).toBe("thread");
    }
    expect(overview.threads[0]!.queue_state).toBe("queued");
    expect(overview.threads[0]!.queue_reason).toBe("thread_busy");
    expect(overview.threads[1]!.queue_state).toBe("paused");
    expect(overview.threads[1]!.queue_reason).toBe("user_stop");
    expect(response.scope_cursors?.threads?.tab?.scope_id).toBe("n1:tab");
  });

  it("static enums mirror backend reason/transient constants", () => {
    expect(SNAPSHOT_REQUIRED_REASONS).toEqual([
      "session_cursor_stale",
      "scope_cursor_stale",
      "session_cleared",
      "session_unavailable",
      "thread_cursor_stale",
    ]);
    expect(TRANSIENT_SESSION_EVENT_TYPES).toEqual([
      "assistant.thinking",
      "assistant.text_delta",
    ]);
    expect(isTransientSessionEventType("assistant.thinking")).toBe(true);
    expect(isTransientSessionEventType("assistant.message")).toBe(false);
    expect(isTransientSessionEventType("future.unknown.type")).toBe(false);
  });
});
