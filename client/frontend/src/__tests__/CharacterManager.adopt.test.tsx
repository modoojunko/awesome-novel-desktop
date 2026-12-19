// 角色面板统一协议：AI 能力只转发共享助手；人工添加/编辑/删除仍走正常 REST。
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createRef } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import CharacterManager, {
  type CharacterSaveHandle,
} from "@/components/novel/settings/CharacterManager";
import {
  createVisibleFieldRegistry,
  visibleTarget,
} from "@/lib/visibleFieldRegistry";

const apiGet = vi.fn();
const apiPost = vi.fn();
const apiPatch = vi.fn();

vi.mock("@/lib/api", () => ({
  api: {
    get: (...a: unknown[]) => apiGet(...a),
    post: (...a: unknown[]) => apiPost(...a),
    patch: (...a: unknown[]) => apiPatch(...a),
    delete: vi.fn(),
  },
}));

function cardData(overrides: Record<string, unknown> = {}) {
  return {
    id: "c1",
    novel_id: "p1",
    seq: 1,
    code: "02",
    name: "邵青梧",
    aliases: [],
    role: "配角",
    persona: "把林野从新人带出来的上司",
    dossier: {},
    cog: {},
    rev: 1,
    created_at: null,
    updated_at: null,
    relations: [],
    ...overrides,
  };
}

function listWith(items: Record<string, unknown>[]) {
  return {
    count: items.length,
    protagonist_id: null,
    gate: { ok: false, no_protagonist: true },
    confirmed: false,
    items,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  apiGet.mockImplementation((url: string) => {
    if (String(url) === "/novels/p1/characters") {
      return Promise.resolve({ data: listWith([cardData()]) });
    }
    return Promise.resolve({ data: cardData() });
  });
  apiPost.mockResolvedValue({ data: cardData({ id: "c-new", name: "", role: "配角" }) });
  apiPatch.mockResolvedValue({ data: { rev: 2 } });
});

describe("角色面板统一协议", () => {
  it("runAi 的 bootstrap/draftAll/check 只转发 onAskAssistant，不直调旧 AI 接口或弹旧窗", async () => {
    const ref = createRef<CharacterSaveHandle>();
    const asks: string[] = [];
    render(
      <CharacterManager
        ref={ref}
        projectId="p1"
        introReady
        onAskAssistant={(m) => asks.push(m)}
      />,
    );
    await screen.findByText(/一句话人设/);
    for (const key of ["bootstrap", "draftAll", "check"]) {
      await act(async () => { await ref.current!.runAi?.(key); });
    }
    expect(asks).toHaveLength(3);
    expect(asks[0]).toContain("从简介立主角");
    expect(asks[1]).toContain("新角色草案");
    expect(asks[2]).toContain("一致性体检");
    expect(apiPost).not.toHaveBeenCalled();
    expect(screen.queryByTestId("char-ai-card")).toBeNull();
  });

  it("空态点『从简介立主角』按钮走 assistant 分派，不直调旧 bootstrap", async () => {
    apiGet.mockImplementation((url: string) => {
      if (String(url) === "/novels/p1/characters") {
        return Promise.resolve({ data: listWith([]) });
      }
      return Promise.resolve({ data: cardData() });
    });
    const asks: string[] = [];
    render(
      <CharacterManager projectId="p1" introReady onAskAssistant={(m) => asks.push(m)} />,
    );
    const btn = await screen.findByRole("button", { name: "从简介立主角" });
    fireEvent.click(btn);
    await waitFor(() => expect(asks).toHaveLength(1));
    expect(asks[0]).toContain("从简介立主角");
    expect(apiPost).not.toHaveBeenCalled();
  });

  it("人工添加角色仍走正常 POST 建卡链", async () => {
    render(<CharacterManager projectId="p1" introReady />);
    await screen.findByText(/一句话人设/);
    fireEvent.click(screen.getByRole("button", { name: /添加角色/ }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith(
        "/novels/p1/characters",
        expect.objectContaining({ role: "配角" }),
      ),
    );
  });

  it("chars.draft 可见写回：选中角色卡并把服务端人设填入页面", async () => {
    const registry = createVisibleFieldRegistry();
    render(<CharacterManager projectId="p1" visibleRegistry={registry} />);
    await screen.findByText(/一句话人设/);
    const target = visibleTarget("p1", "settings", "chars", "draft");
    await waitFor(() => expect(registry.has(target)).toBe(true));
    let receipt: string | null = null;
    await act(async () => {
      receipt = await registry.apply(target, {
        name: "邵青梧",
        personality: "被采纳的新人设",
      });
    });
    expect(receipt).toContain("已建卡「邵青梧」");
    const ta = document.querySelector('[data-ai-field="persona"]') as HTMLTextAreaElement | null;
    await waitFor(() => expect(ta?.value).toBe("被采纳的新人设"));
  });
});
