// c-style-kb-fill：右栏「按题材填文风」→ 知识库草稿勾选卡 → 服务端唯一写入口采纳
// → 只用返回的权威值做可见呈现/回填（不再 PUT 二次保存）。后端映射在 tests/test_style_kb_draft.py。
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
configure({ testIdAttribute: "data-od-id" });
import { createRef } from "react";
import StyleSettingForm, { type StylePanelHandle } from "@/components/novel/settings/StyleSettingForm";
import type { StyleKbDraft, StyleKbStyle } from "@/lib/styleApi";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}));
const toastState = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiState }));
vi.mock("@/lib/toast", () => ({ toast: toastState }));

const DRAFT: StyleKbDraft = {
  theme: "悬疑",
  sub_genre: "",
  role: "贴着主角写的第三人称，语气克制。",
  rules: ["规则一", "规则二", "规则三", "规则四", "规则五", "规则六"],
  craft: ["手法一", "手法二", "手法三", "手法四"],
  banned_words: ["与此同时", "他感到"],
  tic_patterns: [
    { pattern: "不是.{1,10}而是", name: "不是而是", threshold: 3, severity: "high", description: "" },
  ],
  style_samples: ["示范段一", "示范段二"],
  counts: { role: 1, rules: 6, craft: 4, banned_words: 2, tic_patterns: 1, style_samples: 2, total: 16 },
};

function mockGet(style: Record<string, unknown>, kb: StyleKbDraft | Error = DRAFT) {
  apiState.get.mockImplementation((url: string) => {
    if (url.endsWith("/settings/style/kb-draft")) {
      return kb instanceof Error ? Promise.reject(kb) : Promise.resolve(kb);
    }
    if (url.endsWith("/settings/style")) return Promise.resolve(style);
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}

function styleFromPatch(body: Record<string, unknown>): StyleKbStyle {
  const list = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);
  return {
    role: String(body.role ?? ""),
    rules: list(body.rules),
    craft: list(body.craft),
    banned: list(body.banned),
    tics: Array.isArray(body.tics) ? (body.tics as StyleKbStyle["tics"]) : [],
    styleSamples: list(body.styleSamples),
  };
}

/** 模拟服务端 kb-adopt：以提交 patch 为底回显权威字段（测试可覆写归一后的值）。 */
function mockAdopt(
  overrides: Partial<StyleKbStyle> = {},
  meta: { changed?: boolean } = {},
) {
  apiState.post.mockImplementation((url: string, body: Record<string, unknown>) => {
    if (!url.endsWith("/settings/style/kb-adopt")) {
      return Promise.reject(new Error(`unexpected POST ${url}`));
    }
    return Promise.resolve({
      ok: true,
      changed: meta.changed ?? true,
      version: 2,
      style: { ...styleFromPatch(body ?? {}), ...overrides },
    });
  });
}

function renderForm(onDirtyChange?: (dirty: boolean) => void) {
  const ref = createRef<StylePanelHandle>();
  render(
    <StyleSettingForm
      ref={ref}
      projectId="p1"
      settingKey="style"
      onDirtyChange={onDirtyChange}
    />,
  );
  return ref;
}

async function openKb(ref: React.RefObject<StylePanelHandle | null>) {
  await act(async () => {
    await ref.current!.runAi!("kb");
  });
}

function checkboxes(): HTMLInputElement[] {
  const card = screen.getByTestId("kb-pick-card");
  return within(card).getAllByRole("checkbox") as HTMLInputElement[];
}

function roleValue(): string {
  return (screen.getByTestId("input-style-role") as HTMLTextAreaElement).value;
}

async function waitRole(value: string) {
  await waitFor(() => expect(roleValue()).toBe(value), { timeout: 5000 });
}

beforeEach(() => {
  vi.clearAllMocks();
  apiState.put.mockResolvedValue({});
  apiState.post.mockResolvedValue({});
});

describe("按题材填文风（c-style-kb-fill）", () => {
  it("开卡默认只勾推荐量：身份 1＋硬约束前 5＋手法前 3＋禁用词/句式全勾，示范段不勾", async () => {
    mockGet({ role: "", rules: [], banned_words: ["与此同时"] });
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    expect(screen.getByText("按题材填文风 · 悬疑")).toBeTruthy();
    // 1 身份 + 5 硬约束 + 3 手法 + 2 禁用词 + 1 句式 = 12
    expect(checkboxes().filter((b) => b.checked)).toHaveLength(12);
    expect(screen.getByText(/这些是从知识库找出来的「悬疑」写法/)).toBeTruthy();
  });

  it("采纳只 POST 一次服务端 adopt（不 PUT），用返回的权威值填表并推进已保存基线", async () => {
    const dirty = vi.fn();
    mockGet({ role: "", rules: [], banned_words: ["与此同时"] }, DRAFT);
    mockAdopt({ role: "服务端归一后的身份" });
    const ref = renderForm(dirty);
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(screen.queryByTestId("kb-pick-card")).toBeNull());
    await waitFor(() => expect(apiState.post).toHaveBeenCalledTimes(1));

    const [url, body] = apiState.post.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe("/novels/p1/settings/style/kb-adopt");
    expect(body.role).toBe(DRAFT.role);
    expect(body.rules).toEqual(["规则一", "规则二", "规则三", "规则四", "规则五"]);
    expect(body.craft).toEqual(["手法一", "手法二", "手法三"]);
    // 护栏组与本地现值合并去重后提交，由服务端 put_style 最终归一
    expect(body.banned).toEqual(["与此同时", "他感到"]);
    expect((body.tics as Array<{ pattern: string }>)[0].pattern).toBe("不是.{1,10}而是");
    expect(body.styleSamples).toBeUndefined(); // 示范段默认不勾
    expect(apiState.put).not.toHaveBeenCalled();

    // 表单显示服务端权威值（而不是前端本地拼出的 DRAFT.role）
    await waitRole("服务端归一后的身份");
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false), { timeout: 5000 });
    expect(apiState.put).not.toHaveBeenCalled();
    expect(apiState.get.mock.calls.some(([u]) => String(u).endsWith("/settings/style")))
      .toBe(true); // 仅加载时 GET 过一次
    expect(toastState.success).toHaveBeenCalledWith("已写进文风并保存，可继续改");
  });

  it("身份可以在弹窗里直接改；采纳用改过的文字提交并呈现服务端回值", async () => {
    mockGet({ role: "" }, DRAFT);
    mockAdopt();
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    const card = screen.getByTestId("kb-pick-card");
    fireEvent.change(within(card).getByLabelText("叙事身份"), {
      target: { value: "我改过的身份" },
    });
    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(apiState.post).toHaveBeenCalledTimes(1));
    expect((apiState.post.mock.calls[0][1] as Record<string, unknown>).role).toBe(
      "我改过的身份",
    );
    await waitRole("我改过的身份");
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("服务端 changed=false（同值重放）：仍呈现权威值，提示没有重复写入", async () => {
    mockGet({ role: "" }, DRAFT);
    mockAdopt({}, { changed: false });
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(screen.queryByTestId("kb-pick-card")).toBeNull());
    await waitRole(DRAFT.role);
    await waitFor(() =>
      expect(toastState.success).toHaveBeenCalledWith("文风已是这份内容，没有重复写入"),
    );
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("采纳失败：不发 PUT、不改表单、保留勾选卡并给出错误；可重试成功", async () => {
    mockGet({ role: "作者自己的旧身份" }, DRAFT);
    apiState.post.mockRejectedValueOnce(new Error("服务端繁忙"));
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    const err = await screen.findByTestId("ai-card-error");
    expect(err.textContent).toContain("服务端繁忙");
    expect(screen.getByTestId("kb-pick-card")).toBeTruthy(); // 勾选卡保留
    expect(roleValue()).toBe("作者自己的旧身份"); // 失败不改表单
    expect(apiState.put).not.toHaveBeenCalled();
    expect(toastState.error).toHaveBeenCalledWith("服务端繁忙");
    expect(toastState.success).not.toHaveBeenCalled();

    // 重试同一张卡：成功后关卡并呈现服务端权威值
    mockAdopt();
    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(apiState.post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByTestId("kb-pick-card")).toBeNull());
    await waitRole(DRAFT.role);
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("没定题材：只提示，不开空卡", async () => {
    mockGet({ role: "" }, { ...DRAFT, theme: "", counts: { ...DRAFT.counts, total: 0 }, role: "", rules: [], craft: [], banned_words: [], tic_patterns: [], style_samples: [] });
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    expect(toastState.info).toHaveBeenCalledWith("先去定题材，再来按题材填文风。");
    expect(screen.queryByTestId("kb-pick-card")).toBeNull();
  });

  it("库里没有同题材写法：提示去哪补，不开空卡", async () => {
    mockGet({ role: "" }, {
      ...DRAFT,
      counts: { role: 0, rules: 0, craft: 0, banned_words: 0, tic_patterns: 0, style_samples: 0, total: 0 },
      role: "",
      rules: [],
      craft: [],
      banned_words: [],
      tic_patterns: [],
      style_samples: [],
    });
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    expect(toastState.info).toHaveBeenCalledWith(
      "知识库里还没有悬疑的写法——先拆一本同题材的书，或者去知识库记几条。",
    );
    expect(screen.queryByTestId("kb-pick-card")).toBeNull();
  });

  it("知识库读取失败：toast 报错，不弹卡", async () => {
    mockGet({ role: "" }, new Error("boom"));
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    expect(toastState.error).toHaveBeenCalled();
    expect(screen.queryByTestId("kb-pick-card")).toBeNull();
  });

  it("至少勾一条才能采纳", async () => {
    mockGet({ role: "" }, DRAFT);
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    // 全部取消：逐个点掉默认勾选
    for (const b of checkboxes()) {
      if (b.checked) fireEvent.click(b);
    }
    expect((screen.getByRole("button", { name: /采纳，填进文风/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("只勾身份但文字清空：不发请求，卡保留并提示", async () => {
    mockGet({ role: "" }, DRAFT);
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);
    for (const b of checkboxes()) {
      if (b.checked) fireEvent.click(b);
    }
    const card = screen.getByTestId("kb-pick-card");
    fireEvent.click(checkboxes()[0]); // 只勾叙事身份
    fireEvent.change(within(card).getByLabelText("叙事身份"), {
      target: { value: "   " },
    });
    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    expect(await screen.findByTestId("ai-card-error")).toBeTruthy();
    expect(screen.getByTestId("kb-pick-card")).toBeTruthy();
    expect(apiState.post).not.toHaveBeenCalled();
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("描写手法最多勾 8 条：全选只勾前 8，提交 patch 也只带 8", async () => {
    const manyCraft = { ...DRAFT, craft: Array.from({ length: 12 }, (_, i) => `手法${i + 1}`) };
    mockGet({ role: "" }, manyCraft);
    mockAdopt();
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    const card = screen.getByTestId("kb-pick-card");
    const craftSection = within(card).getByText("描写手法").closest("section")!;
    fireEvent.click(within(craftSection).getByText("全选"));
    expect(
      (within(craftSection).getAllByRole("checkbox") as HTMLInputElement[]).filter((b) => b.checked),
    ).toHaveLength(8);
    // 到顶后未勾项禁用
    expect(
      (within(craftSection).getAllByRole("checkbox") as HTMLInputElement[]).filter(
        (b) => !b.checked && b.disabled,
      ),
    ).toHaveLength(4);

    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(apiState.post).toHaveBeenCalledTimes(1));
    const body = apiState.post.mock.calls[0][1] as Record<string, unknown>;
    expect((body.craft as string[]).length).toBe(8);
    expect(apiState.put).not.toHaveBeenCalled();
    await waitRole(DRAFT.role);
  });

  it("只勾示范段：服务端采纳后控件未渲染时直接回填表单，仍不 PUT", async () => {
    const samplesOnly: StyleKbDraft = {
      ...DRAFT,
      role: "",
      rules: [],
      craft: [],
      banned_words: [],
      tic_patterns: [],
      style_samples: ["示范段一"],
      counts: {
        role: 0,
        rules: 0,
        craft: 0,
        banned_words: 0,
        tic_patterns: 0,
        style_samples: 1,
        total: 1,
      },
    };
    mockGet({ role: "", rules: [], craft: [], banned_words: [], tic_patterns: [], style_samples: [] }, samplesOnly);
    mockAdopt();
    const ref = renderForm();
    await waitFor(() => expect(screen.getByTestId("input-style-role")).toBeTruthy());
    await openKb(ref);

    const card = screen.getByTestId("kb-pick-card");
    const sampleSection = within(card).getByText("示范段").closest("section")!;
    fireEvent.click(within(sampleSection).getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /采纳，填进文风/ }));
    await waitFor(() => expect(apiState.post).toHaveBeenCalledTimes(1));
    const body = apiState.post.mock.calls[0][1] as Record<string, unknown>;
    expect(body.styleSamples).toEqual(["示范段一"]);
    expect(apiState.put).not.toHaveBeenCalled();
    // 示范段折叠组原为空态不渲染，服务端成功值直接回填后应出现该文本
    expect(await screen.findByText("示范段一")).toBeTruthy();
    await waitFor(() =>
      expect(toastState.success).toHaveBeenCalledWith("已写进文风并保存，可继续改"),
    );
    expect(apiState.put).not.toHaveBeenCalled();
  });
});
