// c-style-quant-retire-draft-style：文风面板 chips 终态（起草文风＋按题材填文风）与
// style_draft 卡采纳链。蒸馏/量化已退役——本测钉住「不再出现主线回落 chips」与
// 「draft_style 产物卡 → 可见写回（有值不覆盖）/后台写回（GET 合并 PUT）」。
import { beforeEach, describe, expect, it, vi } from "vitest";
import { configure, render, screen, waitFor } from "@testing-library/react";
configure({ testIdAttribute: "data-od-id" });
import SettingsView from "@/components/novel/workbench/SettingsView";
import { matchRegistration } from "@/lib/chatRegistry";
import { collectStyleDraftFields, writeBackStyleFields } from "@/lib/dockWriteBack";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}));
const toastState = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiState, request: vi.fn() }));
vi.mock("@/lib/toast", () => ({ toast: toastState }));
vi.mock("@/hooks/useTier", () => ({
  useFeature: () => true,
  useTier: () => ({ isPro: true, isFree: false, tier: "pro" }),
  usePlanBadge: () => ({ text: "PRO 会员", tone: "accent" }),
}));
vi.mock("@/hooks/useModelStatus", () => ({
  useModelStatus: () => ({ aiState: "ready", status: "configured", hasKeys: true, loading: false }),
}));

const DRAFT = {
  theme: "悬疑",
  sub_genre: "",
  role: "贴着主角写的第三人称，语气克制。",
  rules: ["规则一", "规则二"],
  craft: ["手法一"],
  banned_words: ["与此同时"],
  tic_patterns: [],
  style_samples: [],
  counts: { role: 1, rules: 2, craft: 1, banned_words: 1, tic_patterns: 0, style_samples: 0, total: 5 },
};

function mockApi() {
  apiState.get.mockImplementation((url: string) => {
    if (url.endsWith("/settings/style/kb-draft")) return Promise.resolve(DRAFT);
    if (url.endsWith("/settings/style")) {
      return Promise.resolve({ role: "", rules: [], craft: [], banned_words: [], tic_patterns: [], style_samples: [] });
    }
    // 其余（KbSourceStrip 等）宽松兜底——本测只钉接线，不钉产物 UI
    return Promise.resolve({});
  });
}

function view(styleAi: { seq: number; key: string }) {
  return (
    <SettingsView
      projectId="p1"
      initialPanel="style"
      settingsStatus={{}}
      confirmedStatus={{}}
      confirmSetting={vi.fn().mockResolvedValue(true)}
      novelName="测试小说"
      onAskAssistant={vi.fn()}
      styleAi={styleAi}
    />
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  apiState.put.mockResolvedValue({});
  apiState.post.mockResolvedValue({});
  mockApi();
});

describe("文风面板 chips 终态（c-style-quant-retire-draft-style）", () => {
  it("style 组恰两颗：起草文风（command 型，settings-ai-fields）＋按题材填文风（open 型）", () => {
    const scope = { view: "advanced-settings" as const, chapterRef: null, volumeSelId: null, emptyBook: false, settingPanel: "style" };
    const reg = matchRegistration(scope)!;
    const chips = reg.chips(scope);
    expect(chips.map((c) => c.key)).toEqual(["draft_style", "style_kb_fill"]);
    expect(chips[0].command).toContain("起草");
    expect(chips[0].feature).toBe("settings-ai-fields");
    expect(chips[1].open).toBe("style_kb_fill");
    // 蒸馏/主线回落不再出现
    expect(chips.some((c) => c.key === "style_distill" || c.key === "draft_arc")).toBe(false);
  });

  it("styleAi seq 变更 key=kb：打开按题材填文风勾选卡", async () => {
    const { rerender } = render(view({ seq: 0, key: "" }));
    await waitFor(() =>
      expect(apiState.get).toHaveBeenCalledWith(expect.stringContaining("/settings/style")),
    );
    rerender(view({ seq: 1, key: "kb" }));
    expect(await screen.findByText("按题材填文风 · 悬疑")).toBeTruthy();
  });

  it("seq 不变的重复渲染不重放派发（首帧 0 不算的信号协议）", async () => {
    const { rerender } = render(view({ seq: 0, key: "kb" }));
    await waitFor(() =>
      expect(apiState.get).toHaveBeenCalledWith(expect.stringContaining("/settings/style")),
    );
    rerender(view({ seq: 0, key: "kb" }));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("按题材填文风 · 悬疑")).toBeNull();
  });
});

describe("style_draft 卡采纳链（有值不覆盖＋后台写回合并）", () => {
  it("collectStyleDraftFields：keep 组滤掉、护栏组恒为增量", () => {
    const fields = collectStyleDraftFields({
      role: "新的身份",
      rules: ["规则一"],
      craft: ["手法一"],
      banned: ["与此同时"],
      tics: [{ pattern: "不是[^，。]{1,10}而是", threshold: 3 }],
      samples: ["示范段一"],
      keep: { role: true, rules: false, craft: true },
    });
    expect(fields.role).toBeUndefined();
    expect(fields.rules).toEqual(["规则一"]);
    expect(fields.craft).toBeUndefined();
    expect(fields.banned).toEqual(["与此同时"]);
    expect(Array.isArray(fields.tics)).toBe(true);
    expect(fields.styleSamples).toEqual(["示范段一"]);
  });

  it("writeBackStyleFields：GET 现值合并（禁用词去重、示范段截 6）后 PUT", async () => {
    apiState.get.mockResolvedValue({
      role: "已有身份",
      rules: [],
      craft: [],
      banned_words: ["与此同时"],
      tic_patterns: [],
      style_samples: [],
    });
    apiState.put.mockResolvedValue({});
    const receipt = await writeBackStyleFields("p1", {
      banned: ["与此同时", "本章讲述了"],
      styleSamples: ["段一", "段二", "段三", "段四", "段五", "段六", "段七"],
    });
    expect(receipt).toContain("已写进文风");
    const put = apiState.put.mock.calls[0];
    expect(put[0]).toBe("/novels/p1/settings/style");
    expect(put[1].banned_words).toEqual(["与此同时", "本章讲述了"]);
    expect(put[1].style_samples).toHaveLength(6);
    expect(put[1].role).toBe("已有身份"); // 未写组保留现值
  });
});
