import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import WorldSettingPanel, {
  type WorldPanelHandle,
} from "@/components/novel/settings/world/WorldSettingPanel";
import {
  createVisibleFieldRegistry,
  visibleTarget,
} from "@/lib/visibleFieldRegistry";

const apiGet = vi.fn();
const apiPut = vi.fn();
const worldDraftTopic = vi.fn();
const worldConsistencyCheck = vi.fn();
const toastState = vi.hoisted(() => ({
  success: vi.fn(),
  info: vi.fn(),
  error: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  api: {
    get: (...a: unknown[]) => apiGet(...a),
    put: (...a: unknown[]) => apiPut(...a),
  },
}));

vi.mock("@/lib/ai", () => ({
  worldDraftTopic: (...a: unknown[]) => worldDraftTopic(...a),
  worldConsistencyCheck: (...a: unknown[]) => worldConsistencyCheck(...a),
  aiBlockReason: () => null,
}));

vi.mock("@/lib/toast", () => ({ toast: toastState }));

const EMPTY = {
  no_power: false, stage: "", power: "", cost: "",
  history: [], factions: [], constraints: [], extra: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  apiGet.mockImplementation((url: string) => {
    if (String(url).includes("settings/genre"))
      return Promise.resolve({ theme: "仙侠/修真", sub_genre: "凡人流" });
    return Promise.resolve(EMPTY);
  });
  apiPut.mockResolvedValue({ ok: true });
});

describe("WorldSettingPanel", () => {
  it("渲染五格与题材继承条", async () => {
    render(<WorldSettingPanel projectId="p1" />);
    for (const name of ["世界舞台", "力量体系", "力量的代价", "势力", "世界铁律"]) {
      expect(await screen.findByText(name)).toBeTruthy();
    }
    await waitFor(() => expect(screen.getByText(/舞台底色＝/)).toBeTruthy());
  });

  it("现实向开关收起力量格并记 dirty", async () => {
    const onDirty = vi.fn();
    render(<WorldSettingPanel projectId="p1" onDirtyChange={onDirty} />);
    const btn = await screen.findByRole("switch");
    fireEvent.click(btn);
    expect(btn.getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByPlaceholderText(/灵力——修为靠功法传承/)).toBeNull();
    expect(onDirty).toHaveBeenCalledWith(true);
  });

  it("现实向收起代价格后编号顺延重排（不跳号：01 02 04 → 01 02 03）", async () => {
    render(<WorldSettingPanel projectId="p1" />);
    await screen.findByText("世界舞台");
    const nos = () =>
      Array.from(document.querySelectorAll(".m-no")).map((el) => el.textContent);
    expect(nos()).toEqual(["01", "02", "03", "04", "05"]);
    expect(screen.getByText("06 更多世界细节")).toBeTruthy();
    fireEvent.click(screen.getByRole("switch"));
    expect(screen.queryByText("力量的代价")).toBeNull();
    expect(nos()).toEqual(["01", "02", "03", "04"]);
    expect(screen.getByText("05 更多世界细节")).toBeTruthy();
  });

  it("铁律名目建议点选即加一条", async () => {
    render(<WorldSettingPanel projectId="p1" />);
    await screen.findByText("世界铁律");
    fireEvent.click(screen.getByText("能力上限"));
    expect(screen.getByDisplayValue("能力上限")).toBeTruthy();
  });

  it("save：lore 写入的 origin 不被整包保存抹掉", async () => {
    apiGet.mockImplementation((url: string) => {
      if (String(url).includes("settings/genre"))
        return Promise.resolve({ theme: "仙侠/修真", sub_genre: "凡人流" });
      return Promise.resolve({
        ...EMPTY,
        history: [{ key: "丹阁大火", value: "三十年前", origin: "vol-1-ch-3" }],
      });
    });
    const ref = createRef<WorldPanelHandle>();
    render(<WorldSettingPanel projectId="p1" ref={ref} />);
    await screen.findByText("世界铁律");
    await ref.current!.save();
    const [, body] = apiPut.mock.calls[0];
    expect(body.history[0]).toMatchObject({ key: "丹阁大火", origin: "vol-1-ch-3" });
  });

  it("历史与旧账：建议名目加一条", async () => {
    render(<WorldSettingPanel projectId="p1" />);
    await screen.findByText("历史与旧账");
    fireEvent.click(screen.getByText("大战与灾变"));
    expect(screen.getAllByDisplayValue("大战与灾变").length).toBeGreaterThan(0);
  });

  it("save：PUT 契约 v2 并过滤空条目", async () => {
    const ref = createRef<WorldPanelHandle>();
    render(<WorldSettingPanel projectId="p1" ref={ref} />);
    await screen.findByText("世界铁律");
    await ref.current!.save();
    expect(apiPut).toHaveBeenCalledTimes(1);
    const [url, body] = apiPut.mock.calls[0];
    expect(String(url)).toContain("/settings/world");
    expect(body.no_power).toBe(false);
    expect(body.history).toEqual([]);
    expect(body.constraints).toEqual([]);
  });


  it("AI 起草与体检统一让助手办：不直调旧 API、不出旧弹窗", async () => {
    const asks: string[] = [];
    const ref = createRef<WorldPanelHandle>();
    render(<WorldSettingPanel projectId="p1" ref={ref} onAskAssistant={(m) => asks.push(m)} />);
    await screen.findByText("世界舞台");
    await act(async () => { await ref.current!.runAi("stage"); });
    expect(asks[0]).toContain("世界舞台");
    await act(async () => { await ref.current!.runAi("check"); });
    expect(asks[1]).toContain("一致性体检");
    expect(worldDraftTopic).not.toHaveBeenCalled();
    expect(worldConsistencyCheck).not.toHaveBeenCalled();
    expect(screen.queryByTestId("world-ai-card")).toBeNull();
    expect(screen.queryByTestId("world-check-card")).toBeNull();
  });

  it("人工直接改文本并保存仍走正常 PUT 链", async () => {
    const ref = createRef<WorldPanelHandle>();
    render(<WorldSettingPanel projectId="p1" ref={ref} />);
    await screen.findByText("世界舞台");
    const ta = document.querySelector('[data-ai-field="stage"]') as HTMLTextAreaElement;
    fireEvent.change(ta, { target: { value: "作者手写世界舞台" } });
    let ok = false;
    await act(async () => { ok = await ref.current!.save(); });
    expect(ok).toBe(true);
    expect(apiPut).toHaveBeenCalledWith(
      "/novels/p1/settings/world",
      expect.objectContaining({ stage: "作者手写世界舞台" }),
    );
  });

  it("服务端采纳后可见写回：world.stage 填入并更新页面权威值", async () => {
    const registry = createVisibleFieldRegistry();
    render(<WorldSettingPanel projectId="p1" visibleRegistry={registry} />);
    await screen.findByText("世界舞台");
    let receipt: string | null = null;
    await act(async () => {
      receipt = await registry.apply(
        visibleTarget("p1", "settings", "world", "stage"),
        "被采纳的新世界舞台",
        { label: "世界舞台" },
      );
    });
    expect(receipt).toBeTruthy();
    expect(
      (document.querySelector('[data-ai-field="stage"]') as HTMLTextAreaElement).value,
    ).toBe("被采纳的新世界舞台");
    expect(registry.has(visibleTarget("p1", "settings", "world", "stage"))).toBe(true);
  });

});
