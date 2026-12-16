import { afterEach, describe, expect, it, vi } from "vitest";

import {
  clearAssistantPersona,
  clearWriterProfile,
  clearBookMemoryGroup,
  deleteBookMemory,
  loadAssistantPersona,
  loadBookMemoryManagement,
  loadProfileManagement,
  pauseWriterProfile,
  setBookMemoryDisabled,
  updateAssistantPersona,
  updateWriterProfile,
} from "@/lib/chatApi";

const jsonOk = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const jsonErr = (detail: string, status = 400) =>
  new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("persona 三件", () => {
  it("load：200 返回 identity＋customized；401/!ok 抛错", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(jsonOk({ identity: { name: "老编" }, customized: true }))));
    const out = await loadAssistantPersona("b1");
    expect(out.customized).toBe(true);
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("{}", { status: 401 }))));
    await expect(loadAssistantPersona("b1")).rejects.toThrow("登录状态已失效");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("not-json", { status: 500 }))));
    await expect(loadAssistantPersona("b1")).rejects.toThrow("人格读取失败");
  });
  it("update：PUT 带 identity；200 返回；!ok 抛错", async () => {
    const fetchMock = vi.fn((..._a: unknown[]) => Promise.resolve(jsonOk({ identity: { name: "新" }, customized: true })));
    vi.stubGlobal("fetch", fetchMock);
    const out = await updateAssistantPersona("b1", { name: "新" });
    expect(out.identity.name).toBe("新");
    expect((fetchMock.mock.calls[0] as unknown[])[1] ? ((fetchMock.mock.calls[0][1] ?? {}) as { method?: string }).method : undefined).toBe("PUT");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("{}", { status: 401 }))));
    await expect(updateAssistantPersona("b1", { name: "x" })).rejects.toThrow("登录状态已失效");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("not-json", { status: 500 }))));
    await expect(updateAssistantPersona("b1", { name: "x" })).rejects.toThrow("人格保存失败");
  });
  it("clear：DELETE；!ok 抛错", async () => {
    const fetchMock = vi.fn((..._a: unknown[]) => Promise.resolve(jsonOk({ ok: true })));
    vi.stubGlobal("fetch", fetchMock);
    await expect(clearAssistantPersona("b1")).resolves.toBeUndefined();
    expect((fetchMock.mock.calls[0][1] as { method?: string }).method).toBe("DELETE");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("{}", { status: 401 }))));
    await expect(clearAssistantPersona("b1")).rejects.toThrow("登录状态已失效");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("not-json", { status: 500 }))));
    await expect(clearAssistantPersona("b1")).rejects.toThrow("恢复默认失败");
  });
});

describe("writer profile 三件", () => {
  it("update/clear/pause：apiJsonWithAuth 三态", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(jsonOk({ ok: true }))));
    await expect(updateWriterProfile("b1", { naming: {} })).resolves.toBeUndefined();
    await expect(clearWriterProfile("b1")).resolves.toBeUndefined();
    await expect(pauseWriterProfile("b1", true)).resolves.toBeUndefined();
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("{}", { status: 401 }))));
    await expect(updateWriterProfile("b1", {})).rejects.toThrow("登录状态已失效");
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("not-json", { status: 500 }))));
    await expect(clearWriterProfile("b1")).rejects.toThrow("操作失败");
    await expect(pauseWriterProfile("b1", false)).rejects.toThrow("操作失败");
  });
});

describe("c-agent-kb-memory 3.5 记忆/画像管理 API", () => {
  it("GET memory + 逐条 disable/enable/delete + 按组 clear 的 URL/method/body", async () => {
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      calls.push([String(url), init]);
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    }));
    await loadBookMemoryManagement("p1");
    expect(calls[0]![0]).toBe("/api/novels/p1/assistant/memory");
    expect(calls[0]![1]?.method).toBeUndefined();

    await setBookMemoryDisabled("p1", "m 1", true);
    expect(calls[1]![0]).toBe("/api/novels/p1/assistant/memory/m%201/disable");
    expect(calls[1]![1]?.method).toBe("POST");
    expect(JSON.parse(String(calls[1]![1]?.body))).toEqual({ disabled: true });

    await setBookMemoryDisabled("p1", "m1", false);
    expect(calls[2]![0]).toBe("/api/novels/p1/assistant/memory/m1/enable");
    expect(JSON.parse(String(calls[2]![1]?.body))).toEqual({ disabled: false });

    await deleteBookMemory("p1", "m1");
    expect(calls[3]![0]).toBe("/api/novels/p1/assistant/memory/m1");
    expect(calls[3]![1]?.method).toBe("DELETE");

    await clearBookMemoryGroup("p1", "clear_notes");
    expect(calls[4]![0]).toBe("/api/novels/p1/assistant/memory/clear");
    expect(calls[4]![1]?.method).toBe("POST");
    expect(JSON.parse(String(calls[4]![1]?.body))).toEqual({ group: "clear_notes" });
  });

  it("GET profile/management 走同一 auth helper；失败给可读错误", async () => {
    const fetchMock = vi.fn((_url: string, _init?: RequestInit) =>
      Promise.resolve(new Response(JSON.stringify({ status: "active" }), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);
    const data = await loadProfileManagement("p2");
    expect(data.status).toBe("active");
    expect(String(fetchMock.mock.calls[0]![0])).toBe("/api/novels/p2/assistant/profile/management");

    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "读取失败" }), { status: 500 }))));
    await expect(loadProfileManagement("p2")).rejects.toThrow("读取失败");
  });
});
