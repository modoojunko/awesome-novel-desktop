// 章剧情全链集成（c-plot-split 5.3/5.4）：门槛拦截（缺要素不发请求）／采纳整表替换＋
// 回执（3 秒窗口内可撤销，c-toast-dismiss）／撤销只回滚 plots／编辑收掉回执／
// 存量稿章改剧情软提示／免费态锁定卡。
// 打桩层＝`@/lib/api`＋`@/lib/toast`（toast 断言回执与撤销语义）。
import { createRef } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@/lib/api", () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  request: vi.fn(),
}));
vi.mock("@/lib/toast", () => ({
  toast: {
    success: vi.fn(() => 101),
    error: vi.fn(() => 102),
    info: vi.fn(() => 103),
    dismiss: vi.fn(),
  },
  useToasts: () => [],
  Toaster: () => null,
}));

import { api, request } from "@/lib/api";
import { toast } from "@/lib/toast";
import ChapterWorkspace from "@/components/novel/workbench/ChapterWorkspace";
import { INITIAL_PROSE_AI_STATE } from "@/components/novel/workbench/ProsePane";
import {
  createVisibleFieldRegistry,
  visibleTarget,
  type VisibleFieldRegistry,
} from "@/lib/visibleFieldRegistry";

const mockApi = api as unknown as {
  get: ReturnType<typeof vi.fn>;
  post: ReturnType<typeof vi.fn>;
  put: ReturnType<typeof vi.fn>;
};
const mockReq = request as unknown as ReturnType<typeof vi.fn>;
const mockToast = toast as unknown as Record<string, ReturnType<typeof vi.fn>>;

const REF = "vol-1-ch-2";
const THREE = {
  ok: true,
  versions: [
    { items: ["起——接进场", "中段甲", "止——收章末"] },
    { items: ["起——接进场", "中段乙", "止——收章末"] },
    { items: ["起——接进场", "中段丙", "止——收章末"] },
  ],
  grades: ["S", "A", "B"],
  warnings: [],
};

type PriorChapter = {
  chapter: number;
  title: string;
  archived?: boolean;
  has_prose?: boolean;
  word_count?: number;
  historical?: boolean;
  origin?: string;
};

/** outline/wb 最小桩：saveChapter 写回 chaptersMap（门槛读服务端值的依据） */
function makeOutline(server: Record<string, unknown>, prior: PriorChapter[] = []) {
  const map = new Map<string, any>([[REF, server]]);
  return {
    volumes: [
      {
        ref: "vol-1",
        title: "第一卷",
        chapters: [
          ...prior,
          { chapter: 2, title: "锚点", archived: false, has_prose: true, word_count: 10 },
        ],
      },
    ],
    chaptersMap: map,
    loadChapterData: vi.fn(async (ref: string) => map.get(ref)),
    saveChapter: vi.fn(async (ref: string, data: Record<string, any>) => {
      const cur = map.get(ref) ?? { volume: 1, chapter: 2, title: "锚点", status: "draft" };
      map.set(ref, {
        ...cur,
        ...data,
        outline: { ...(cur.outline ?? {}), ...(data.outline ?? {}) },
      });
      return {};
    }),
    saveChapterPatch: vi.fn(async (ref: string, patch: Record<string, any>) => {
      const cur = map.get(ref) ?? { volume: 1, chapter: 2, title: "锚点", status: "draft" };
      map.set(ref, {
        ...cur,
        ...patch,
        outline: { ...(cur.outline ?? {}), ...(patch.outline ?? {}) },
      });
      return {};
    }),
    confirmChapter: vi.fn(async () => {}),
    unconfirmChapter: vi.fn(async () => {}),
    refetchTree: vi.fn(async () => {}),
  };
}

const wb = {
  volumes: [
    { name: "vol-1", chapters: [{ chapter: 2, title: "锚点", archived: false }] },
  ],
  refresh: vi.fn(async () => {}),
};

/** 挂载 ChapterWorkspace，捕获右栏数据（onPlotDraw 从这里触发） */
function mount(opts: {
  server: Record<string, unknown>;
  isPro?: boolean;
  /** 树行归档态（c-archived-readonly）：true＝本章已归档 */
  archived?: boolean;
  /** 前置章（排队门禁用例：已验证空导入历史章不锁本章） */
  prior?: PriorChapter[];
  /** 本章来源（历史章滚动不写 last_write 用例） */
  origin?: "authored" | "import";
  /** 助手可见写回注册表（可见填入用例） */
  visibleRegistry?: VisibleFieldRegistry;
}) {
  const prior = opts.prior ?? [];
  const outline = makeOutline(opts.server, prior);
  // 每次挂载新建 wb 桩：归档态按用例覆写，不污染模块级 wb
  const wbStub = {
    ...wb,
    volumes: [
      {
        name: "vol-1",
        chapters: [
          ...prior,
          {
            chapter: 2, title: "锚点", archived: opts.archived ?? false,
            origin: opts.origin ?? "authored",
          },
        ],
      },
    ],
  };
  let rail: any = null;
  render(
    <MemoryRouter>
      <ChapterWorkspace
        projectId="p1"
        chapterRef={REF}
        outline={outline as never}
        wb={wbStub as never}
        isPro={opts.isPro ?? true}
        proseRef={createRef()}
        aiState={INITIAL_PROSE_AI_STATE}
        onAIStateChange={() => {}}
        bookWords={10}
        onRailData={(d) => {
          rail = d;
        }}
        aiWriteSignal={0}
        onRevert={() => {}}
        onTreeRefresh={async () => {}}
        visibleRegistry={opts.visibleRegistry}
      />
    </MemoryRouter>,
  );
  return { outline, railData: () => rail };
}

/** 章纲查看/编辑两态（c-ch-og-readonly）：表单交互先点「编辑章纲」进编辑态 */
async function enterOgEdit() {
  fireEvent.click(await screen.findByTestId("og-edit"));
}

/** 服务端三要素齐备的章（门槛放行） */
const FULL = {
  volume: 1,
  chapter: 2,
  title: "锚点",
  status: "draft",
  outline: { summary: "陆沉查舱段结构" },
  challenge: "旧档堆不对活人开放",
  ladder_exit: "拿到半张地图，连夜出门",
  plot_items: ["旧的手写剧情甲", "旧的手写剧情乙", ""],
  prose: "",
};

beforeEach(() => {
  vi.clearAllMocks();
  mockToast.success.mockReturnValue(101);
  // 默认取数：章 payload + 角色列表 + 提示词探测
  mockApi.get.mockImplementation(async (url: string) => {
    if (url.includes("/characters")) return [];
    return { ...FULL };
  });
  mockReq.mockResolvedValue({ polished: false });
});

describe("门槛拦截（拍板⑦三样：概要/挑战/结尾）", () => {
  it("缺「碰到的挑战」：拦住不发请求，提示可点去补填", async () => {
    const { railData } = mount({
      server: { ...FULL, challenge: "" },
    });
    await waitFor(() => expect(railData()).not.toBeNull());
    await act(async () => {
      await railData().onPlotDraw();
    });
    expect(mockApi.post).not.toHaveBeenCalled();
    expect(mockToast.error).toHaveBeenCalledWith(
      expect.stringContaining("「碰到的挑战」还没填"),
      expect.objectContaining({
        action: expect.objectContaining({ label: "去补填" }),
      }),
    );
  });

  it("三要素齐备才开抽（发出 plot/ai-draw 请求）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        `/novels/p1/chapters/${REF}/plot/ai-draw`,
        {},
      ),
    );
  });

  it("补完最后一格立即点抽卡不误拦（flush 成功读表单值，评审 P2）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL, challenge: "" } });
    await waitFor(() => expect(railData()).not.toBeNull());
    // 进编辑态（默认查看态），等表单载入（剧情行回显）再补挑战，模拟「填完立刻点」的主流程
    await enterOgEdit();
    await waitFor(() =>
      expect(screen.getByLabelText("第 1 条剧情")).toHaveValue("旧的手写剧情甲"),
    );
    fireEvent.change(document.getElementById("wf-challenge")!, {
      target: { value: "刚补上的挑战" },
    });
    await act(async () => {
      await railData().onPlotDraw();
    });
    // 不误拦：直接开抽（无「还没填」拦截 toast）
    expect(mockToast.error).not.toHaveBeenCalledWith(
      expect.stringContaining("「碰到的挑战」还没填"),
      expect.anything(),
    );
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        `/novels/p1/chapters/${REF}/plot/ai-draw`,
        {},
      ),
    );
  });
});

describe("采纳与撤销（拍板②）", () => {
  it("就填这版＝整表替换＋回执（窗口内可撤销）；撤销只回滚 plots", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData, outline } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() => expect(screen.getByTestId("plot-grid")).toBeInTheDocument());
    // 采纳按钮明示「将替换已写的 2 条」（非空 2 条）
    const adopt = screen.getByTestId("plot-adopt");
    expect(adopt).toHaveTextContent("将替换已写的 2 条");
    fireEvent.click(screen.getByTestId("plot-card-1"));
    fireEvent.click(adopt);
    await waitFor(() =>
      expect(outline.saveChapter).toHaveBeenCalledWith(
        REF,
        expect.objectContaining({ plot_items: THREE.versions[1].items }),
      ),
    );
    // 回执（3 秒自动消失基线）＋带撤销动作（窗口内可点）
    expect(mockToast.success).toHaveBeenCalledWith(
      expect.stringContaining("剧情已由 AI 填好（3 条）"),
      expect.objectContaining({
        action: expect.objectContaining({ label: "撤销 · 恢复填写前的列表" }),
      }),
    );
    // 撤销：恢复填写前列表（含非空）
    const undo = mockToast.success.mock.calls.at(-1)![1].action;
    act(() => undo.onClick());
    expect(mockToast.info).toHaveBeenCalledWith(
      expect.stringContaining("已恢复到这批剧情写入前的列表"),
    );
    // 只回滚 plots：中栏剧情行回旧内容，其它格子不动（概要还在）
    await waitFor(() =>
      expect(screen.getByLabelText("第 1 条剧情")).toHaveValue("旧的手写剧情甲"),
    );
    expect(screen.getByLabelText("第 2 条剧情")).toHaveValue("旧的手写剧情乙");
    expect(outline.saveChapter).toHaveBeenLastCalledWith(
      REF,
      expect.not.objectContaining({ challenge: "" }),
    );
  });

  it("编辑任一条目即收掉回执（toast.dismiss）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() => expect(screen.getByTestId("plot-grid")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("plot-card-0"));
    fireEvent.click(screen.getByTestId("plot-adopt"));
    await waitFor(() => expect(mockToast.success).toHaveBeenCalled());
    expect(mockToast.dismiss).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("第 1 条剧情"), {
      target: { value: "改一条" },
    });
    expect(mockToast.dismiss).toHaveBeenCalledWith(101);
  });

  it("采纳保存失败：弹层留在原地、选中版还在，可直接重试（评审 P3）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData, outline } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() => expect(screen.getByTestId("plot-grid")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("plot-card-0"));
    outline.saveChapter.mockRejectedValueOnce(new Error("boom"));
    fireEvent.click(screen.getByTestId("plot-adopt"));
    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith("章纲保存失败，请重试"),
    );
    // 弹层未关：候选与选中都在，无需重抽
    expect(screen.getByTestId("plot-grid")).toBeInTheDocument();
    expect(screen.getByTestId("plot-card-0")).toHaveClass("on");
    // 重试（saveChapter 已恢复 resolve）：落库＋回执照常
    fireEvent.click(screen.getByTestId("plot-adopt"));
    await waitFor(() =>
      expect(outline.saveChapter).toHaveBeenLastCalledWith(
        REF,
        expect.objectContaining({ plot_items: THREE.versions[0].items }),
      ),
    );
    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith(
        expect.stringContaining("剧情已由 AI 填好（3 条）"),
        expect.anything(),
      ),
    );
  });
});

describe("头部 meta 行（2026-09-27 章纲统计自右栏 AI 助手上移）", () => {
  it("e-meta 展示归档门槛/剧情/出场角色（计划字数/完成度/总字数迁页签行，c-workbench-density）；seg 退役、版本历史在页签行、归档在操作页签", async () => {
    mount({
      server: {
        ...FULL,
        memo: { required_changes: ["旧契作废"] },
        emotional_design: { primary_mood: "压抑" },
      },
    });
    await waitFor(() =>
      expect(document.querySelector(".e-meta")?.textContent).toContain("归档门槛 2/2"),
    );
    const meta = document.querySelector(".e-meta")?.textContent ?? "";
    expect(meta).toContain("剧情 2 条");
    expect(meta).toContain("出场角色 0 人");
    // 三枚重复徽章退役：完成度/总字数唯一承载位＝页签行 ch-progress
    expect(meta).not.toContain("计划字数");
    expect(meta).not.toContain("完成度");
    expect(meta).not.toContain("本书总字数");
    expect(document.querySelector(".ch-tabs .ch-progress")?.textContent).toContain("完成度");
    // 字号/行距 seg 退役（改值入口在账号菜单「本书偏好」）
    expect(document.querySelector(".e-head .seg")).toBeNull();
    // 版本历史入口移页签行右端（不在头部右侧）
    expect(document.querySelector(".e-head .ch-history")).toBeNull();
    expect(document.querySelector(".ch-tabs .ch-history")?.textContent).toContain("版本历史");
    // 归档入口移操作页签：默认章纲页签下头部无归档按钮
    expect(screen.queryByRole("button", { name: "归档本章" })).toBeNull();
  });
});

describe("保存草稿不确认＋撤回确认（c-og-draft-no-autconfirm）", () => {
  it("保存草稿只落库：confirmChapter 零调用，toast 恒「草稿已保存」", async () => {
    const { outline } = mount({ server: { ...FULL } });
    await enterOgEdit();
    fireEvent.click(await screen.findByRole("button", { name: "保存草稿" }));
    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith("草稿已保存"),
    );
    expect(outline.saveChapter).toHaveBeenCalled();
    // 旧「无缺项自动确认」退役：保存草稿不得触发确认端点
    expect(outline.confirmChapter).not.toHaveBeenCalled();
  });

  it("已确认章查看态「撤回确认」→ 弹窗确认 → unconfirmChapter＋refetchTree＋toast", async () => {
    const server = { ...FULL, status: "confirmed" };
    const { outline } = mount({ server });
    // 已确认徽标在场（无缺口），撤回入口仅确认态出现
    const btn = await screen.findByTestId("og-unconfirm");
    fireEvent.click(btn);
    // 弹窗双出口：先「保留确认」不触发
    fireEvent.click(await screen.findByText("保留确认"));
    expect(outline.unconfirmChapter).not.toHaveBeenCalled();
    // 再开 →「撤回」触发全链；撤回后 reloadStatus 读同一对象（现回 draft）决定 toast
    server.status = "draft";
    fireEvent.click(await screen.findByTestId("og-unconfirm"));
    fireEvent.click(await screen.findByTestId("og-unconfirm-go"));
    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith("已撤回确认，章纲回到草稿态"),
    );
    expect(outline.unconfirmChapter).toHaveBeenCalledWith(REF);
    expect(outline.refetchTree).toHaveBeenCalled();
  });
});

describe("归档章章纲只读（c-archived-readonly）", () => {
  it("归档章停在章纲页签：横幅（小改「恢复编辑」＋重写指路）在场，动作区四入口不在场，一页纸本体保留", async () => {
    mount({ server: { ...FULL, status: "confirmed" }, archived: true });
    expect(await screen.findByTestId("og-view")).toBeInTheDocument();
    // 状态机终态徽：页签条章纲 chip＝「已归档」（不报草稿/缺项/已确认）
    expect(document.querySelector(".ch-tabs .cnt")?.textContent).toBe("已归档");
    // 面板头徽同口径（og-view 内唯一「已归档」）
    expect(within(screen.getByTestId("og-view")).getByText("已归档")).toBeInTheDocument();
    // 横幅（正文/章纲两页签同款）：小改路径＝「恢复编辑」出口，整体重写指路「重写本章」
    expect(screen.getByText(/本章已归档/)).toBeInTheDocument();
    expect(screen.getByText(/重写本章/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "恢复编辑" })).toBeInTheDocument();
    // 动作区整排不提供（确认/撤回对归档章后端本就 409），解锁后才恢复
    expect(screen.queryByRole("button", { name: "确认章纲" })).toBeNull();
    expect(screen.queryByRole("button", { name: "去写正文" })).toBeNull();
    expect(screen.queryByTestId("og-edit")).toBeNull();
    expect(screen.queryByTestId("og-unconfirm")).toBeNull();
    // 一页纸本体仍在（只读呈现，不白屏）
    expect(screen.getByTestId("og-view")).toBeInTheDocument();
  });

  it("归档章点缺口 chip 不进编辑态（编辑入口哑火，无保存草稿表单）", async () => {
    mount({ server: { ...FULL }, archived: true });
    expect(await screen.findByTestId("og-view")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "必须完成的变化" }));
    // 仍在查看态：编辑态的保存草稿按钮不在场
    expect(screen.queryByRole("button", { name: "保存草稿" })).toBeNull();
    expect(screen.getByTestId("og-view")).toBeInTheDocument();
  });
});

describe("抽卡携带表单字数（c-scene-density 联动）", () => {
  it("表单填了 4000：ai-draw 请求体带 word_target=4000（页面显示什么，模型收到什么）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    fireEvent.change(document.getElementById("wf-wt")!, {
      target: { value: "4000" },
    });
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        `/novels/p1/chapters/${REF}/plot/ai-draw`,
        { word_target: 4000 },
      ),
    );
  });

  it("留空不带 word_target 键（回退链交给服务端：存值→本书默认）", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        `/novels/p1/chapters/${REF}/plot/ai-draw`,
        {},
      ),
    );
  });
  it("越界值照发（9999）：由服务端 clamp 回落本书默认，与页面提示回落口径同源", async () => {
    mockApi.post.mockResolvedValue(THREE);
    const { railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await enterOgEdit();
    fireEvent.change(document.getElementById("wf-wt")!, { target: { value: "9999" } });
    await act(async () => {
      await railData().onPlotDraw();
    });
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith(
        `/novels/p1/chapters/${REF}/plot/ai-draw`,
        { word_target: 9999 },
      ),
    );
  });

  it("空的导入历史章不参与排队门禁：后续章仍可写", async () => {
    mount({
      server: { ...FULL },
      prior: [{
        chapter: 1, title: "原文一", archived: false,
        has_prose: false, word_count: 0, historical: true, origin: "import",
      }],
    });
    fireEvent.click(await screen.findByRole("tab", { name: /^正文/ }));
    await waitFor(() =>
      expect(screen.queryByText(/还不能写这一章/)).toBeNull(),
    );
  });

  it("作者空章仍按主队列锁定后续章", async () => {
    mount({
      server: { ...FULL },
      prior: [{
        chapter: 1, title: "待写", archived: false,
        has_prose: false, word_count: 0, historical: false, origin: "authored",
      }],
    });
    fireEvent.click(await screen.findByRole("tab", { name: /^正文/ }));
    expect(
      await screen.findByText(/还不能写这一章/),
    ).toBeTruthy();
  });

  it("历史章滚动不写 last_write（打开原文不抢续写落点）", async () => {
    localStorage.clear();
    mount({ server: { ...FULL }, origin: "import" });
    const wrap = document.querySelector(".editor-wrap") as HTMLElement;
    expect(wrap).toBeTruthy();
    fireEvent.scroll(wrap);
    expect(localStorage.getItem("pref.book.p1.last_write")).toBeNull();
  });

  it("作者章滚动仍记录 last_write（原有语义不变）", async () => {
    localStorage.clear();
    mount({ server: { ...FULL }, origin: "authored" });
    const wrap = document.querySelector(".editor-wrap") as HTMLElement;
    expect(wrap).toBeTruthy();
    fireEvent.scroll(wrap);
    const saved = localStorage.getItem("pref.book.p1.last_write");
    expect(saved).toBeTruthy();
    expect(JSON.parse(saved!)).toMatchObject({ ref: REF });
  });
});

// ---------------------------------------------------------------------------
// 助手可见写回（c-agent-visible-page-fill）：默认查看态没有 wf-* 控件，
// 写回必须先切编辑态并等一帧再解析，否则永远 FieldNotVisible。
// ---------------------------------------------------------------------------

describe("章纲补缺失：服务端唯一写入口（slice 2）", () => {
  const FILLS_URL = `/novels/p1/chapters/${REF}/outline/fill-gaps`;
  const ADOPT_URL = `${FILLS_URL}/adopt`;
  const FILLS = { changes: ["拿到钥匙"], mood: "紧张" };
  const PAGE_FIELDS = { required_changes: ["拿到钥匙"], primary_mood: "紧张" };

  function mockGenerateThenAdopt(adopt?: () => Promise<unknown>) {
    mockApi.post.mockImplementation(async (url: string) => {
      if (url === FILLS_URL) return { ok: true, fills: FILLS };
      if (url === ADOPT_URL) {
        if (adopt) return adopt();
        return { ok: true, fields: PAGE_FIELDS, changed: true, version: 2 };
      }
      throw new Error(`unexpected POST ${url}`);
    });
  }

  async function openOutlineEditing() {
    await enterOgEdit();
    await waitFor(() =>
      expect(document.getElementById("wf-summary")).toHaveValue("陆沉查舱段结构"),
    );
  }

  function currentMood(): string {
    const box = document.getElementById("wf-mood");
    const select = box?.querySelector("select") as HTMLSelectElement | null;
    if (select && select.value !== "__custom") return select.value;
    return (box?.querySelector("input") as HTMLInputElement | null)?.value ?? "";
  }

  it("生成 fills → 调 adopt → 用服务端权威值呈现，不再 saveFields/PUT", async () => {
    mockGenerateThenAdopt();
    const { outline, railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await openOutlineEditing();

    await act(async () => {
      await railData().onFillGaps();
    });

    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith("已补 2 项并保存"),
    );
    expect(mockApi.post).toHaveBeenNthCalledWith(1, FILLS_URL, {
      missing: ["changes", "mood"],
    });
    expect(mockApi.post).toHaveBeenNthCalledWith(2, ADOPT_URL, { fills: FILLS });
    await waitFor(() =>
      expect((document.getElementById("wf-changes") as HTMLTextAreaElement).value).toBe(
        "拿到钥匙",
      ),
    );
    expect(currentMood()).toBe("紧张");
    // 服务端已写：hook 不再 saveFields → 既不 saveChapterPatch 也不整表 saveChapter/PUT。
    expect(outline.saveChapterPatch).not.toHaveBeenCalled();
    expect(outline.saveChapter).not.toHaveBeenCalled();
    expect(mockApi.put).not.toHaveBeenCalled();
    expect(mockToast.error).not.toHaveBeenCalled();
    expect(mockToast.info).not.toHaveBeenCalledWith("AI 已写进书里；你正在改的地方没有覆盖，按你的版本保留。");
  });

  it("章纲页不可见：仍服务端采纳，只把权威值回填表单，不发任何保存请求", async () => {
    mockGenerateThenAdopt();
    const { outline, railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    fireEvent.click(await screen.findByRole("tab", { name: /^正文/ }));
    await waitFor(() => expect(railData().tab).toBe("prose"));

    await act(async () => {
      await railData().onFillGaps();
    });

    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith("已补 2 项并保存"),
    );
    expect(mockApi.post).toHaveBeenNthCalledWith(2, ADOPT_URL, { fills: FILLS });
    expect(outline.saveChapterPatch).not.toHaveBeenCalled();
    expect(outline.saveChapter).not.toHaveBeenCalled();
    expect(mockApi.put).not.toHaveBeenCalled();

    // 回填的是服务端返回的权威页面字段（不是本地拼的 fills）；切回章纲页签可见。
    fireEvent.click(screen.getByRole("tab", { name: /^章纲/ }));
    await waitFor(() =>
      expect((document.getElementById("wf-changes") as HTMLTextAreaElement).value).toBe(
        "拿到钥匙",
      ),
    );
    expect(currentMood()).toBe("紧张");
  });

  it("adopt 失败：不覆盖原表单、不保存、报错不假成功", async () => {
    mockGenerateThenAdopt(async () => {
      throw new Error("服务端拒绝：章纲写入校验失败");
    });
    const { outline, railData } = mount({ server: { ...FULL } });
    await waitFor(() => expect(railData()).not.toBeNull());
    await openOutlineEditing();

    await act(async () => {
      await railData().onFillGaps();
    });

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith("服务端拒绝：章纲写入校验失败"),
    );
    expect(mockToast.success).not.toHaveBeenCalled();
    expect((document.getElementById("wf-changes") as HTMLTextAreaElement).value).toBe("");
    expect(currentMood()).toBe("");
    expect(outline.saveChapterPatch).not.toHaveBeenCalled();
    expect(outline.saveChapter).not.toHaveBeenCalled();
    expect(mockApi.put).not.toHaveBeenCalled();
  });
});
