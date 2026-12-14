// 添加/编辑 API Key 弹窗（ApiConfigForm）契约（覆盖率专项·批 1）：
//   新建态（供应商格选择/格式锁定矩阵/供应商默认值预填〔2026-10-05 拍板反转「URL 不预填」〕/
//   校验四态/提交成功失败/测试连接四分支）
//   编辑态（供应商锁定显示/密钥留空保留/掩码提示/表单随编辑目标重置）。
import { describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { render } from "@testing-library/react";
import { ApiConfigForm, type ApiConfigFormData } from "@/components/api-config/ApiConfigForm";
import type { ApiConfig } from "@/types/api-config";

const editCfg = (over: Partial<ApiConfig> = {}): ApiConfig =>
  ({
    id: "c1",
    name: "主力",
    vendor: "openai",
    base_url: "https://api.openai.com",
    api_key_masked: "sk-****9999",
    api_format: "openai",
    models: [],
    ...over,
  }) as ApiConfig;

const setField = (id: string, value: string) => fireEvent.change(document.getElementById(id)!, { target: { value } });

describe("ApiConfigForm 新建态", () => {
  it("供应商格：点选高亮 + 单格式厂锁定接口格式（ollama → openai）", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("Anthropic"));
    expect(screen.getByText("Anthropic").closest("button")!.className).toContain("on");
    expect(screen.getByText("Anthropic 格式").className).toContain("on");
    expect((screen.getByText("OpenAI 格式") as HTMLButtonElement).disabled).toBe(true); // 锁定
    // 换 Ollama：锁定回 openai 格式
    fireEvent.click(screen.getByText("Ollama"));
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    // 双格式厂商：不锁定、也不重置已有格式（拍板口径：选厂商/切格式都不动输入与既有选择）
    fireEvent.click(screen.getByText("DeepSeek"));
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    expect((screen.getByText("Anthropic 格式") as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByText("Anthropic 格式"));
    expect(screen.getByText("Anthropic 格式").className).toContain("on");
    expect(screen.getByText("OpenAI 格式").className).not.toContain("on");
    // 点同一个格式不产生变化（早返回分支）
    fireEvent.click(screen.getByText("Anthropic 格式"));
    expect(screen.getByText("Anthropic 格式").className).toContain("on");
  });

  it("预填：选 DeepSeek 自动填 Base URL＋模型名称，只填 Key 即可提交", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} />);
    const base = () => document.getElementById("cfBase") as HTMLInputElement;
    const model = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(base().value).toBe("");
    expect(model().value).toBe("");
    fireEvent.click(screen.getByText("DeepSeek"));
    expect(base().value).toBe("https://api.deepseek.com");
    expect(model().value).toBe("deepseek-v4-pro");
    // 正文安全默认 32768（官方 393216 需按模型手填）
    expect((document.getElementById("cfMaxOutput") as HTMLInputElement).value).toBe("32768");
    setField("cfName", "写作");
    setField("cfKey", "sk-1");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith({
      name: "写作",
      vendor_id: "deepseek",
      base_url: "https://api.deepseek.com",
      model: "deepseek-v4-pro",
      api_key: "sk-1",
      api_format: "openai",
      thinking_enabled: false,
      thinking_effort: "low",
      // 自动预填的 32768 等于安全默认 → 不作为显式覆盖提交
      model_output_limits: {},
    });
  });

  it("手改不覆盖：手改的 Base URL 切供应商保持用户值；未手改的模型名照常随供应商更新", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    const base = () => document.getElementById("cfBase") as HTMLInputElement;
    const model = () => document.getElementById("cfModel") as HTMLInputElement;
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfBase", "https://mine.example/v1"); // 手改
    fireEvent.click(screen.getByText("GLM"));
    expect(base().value).toBe("https://mine.example/v1"); // 手改字段不被覆盖
    expect(model().value).toBe(""); // 未手改 → 随 GLM 登记值（模型 id 无据留空）
    fireEvent.click(screen.getByText("DeepSeek"));
    expect(base().value).toBe("https://mine.example/v1"); // 仍不被覆盖
    expect(model().value).toBe("deepseek-v4-pro"); // 模型名仍是预填态 → 随供应商更新
    setField("cfModel", "my-model"); // 手改模型名
    fireEvent.click(screen.getByText("GLM"));
    expect(model().value).toBe("my-model"); // 手改的模型名同样不被覆盖
  });

  it("无登记值不预填：OpenAI 兼容留空；切格式按「供应商×格式」登记值更新（GLM 双地址）", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    const base = () => document.getElementById("cfBase") as HTMLInputElement;
    const model = () => document.getElementById("cfModel") as HTMLInputElement;
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("OpenAI 兼容"));
    expect(base().value).toBe("");
    expect(model().value).toBe("");
    fireEvent.click(screen.getByText("官方厂商"));
    fireEvent.click(screen.getByText("GLM"));
    expect(base().value).toBe("https://open.bigmodel.cn/api/paas/v4");
    expect(model().value).toBe(""); // 模型 id 无据留空
    fireEvent.click(screen.getByText("Anthropic 格式"));
    expect(base().value).toBe("https://open.bigmodel.cn/api/anthropic");
    fireEvent.click(screen.getByText("OpenAI 格式"));
    expect(base().value).toBe("https://open.bigmodel.cn/api/paas/v4");
  });

  it("校验四态：名称/供应商/Base URL/API Key（Ollama 免 Key）", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} />);
    const submit = () => fireEvent.submit(document.getElementById("api-config-form")!);

    submit();
    expect(await screen.findByText("请输入配置名称")).toBeTruthy();
    setField("cfName", "我的配置");
    submit();
    expect(await screen.findByText("请选择供应商")).toBeTruthy();
    // 无登记值供应商（OpenAI 兼容）不预填 → Base URL 仍必填
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("OpenAI 兼容"));
    submit();
    expect(await screen.findByText("请输入 Base URL")).toBeTruthy();
    setField("cfBase", "https://api.deepseek.com");
    submit();
    expect(await screen.findByText("请输入 API Key")).toBeTruthy();
    // Ollama 免 Key（预填的 localhost 不覆盖手填 URL）：切回官方页
    fireEvent.click(screen.getByText("官方厂商"));
    fireEvent.click(screen.getByText("Ollama"));
    submit();
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith({
      name: "我的配置",
      vendor_id: "ollama",
      base_url: "https://api.deepseek.com",
      model: "",
      api_key: "",
      api_format: "openai",
      thinking_enabled: false,
      thinking_effort: "low",
      model_output_limits: {},
    });
  });

  it("Key 输入占位：Ollama 提示免 Key 且输入框禁用", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("Ollama"));
    const key = document.getElementById("cfKey") as HTMLInputElement;
    expect(key.placeholder).toBe("Ollama 不需要 API Key");
    expect(key.disabled).toBe(true);
  });

  it("提交失败：把错误信息透出到表单（Error 与非 Error 两形态）", async () => {
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(new Error("名称已被使用"))
      .mockRejectedValueOnce("plain-string");
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} />);
    setField("cfName", "x");
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfBase", "https://api.deepseek.com");
    setField("cfKey", "sk-1");
    fireEvent.submit(document.getElementById("api-config-form")!);
    expect(await screen.findByText("名称已被使用")).toBeTruthy();
    fireEvent.submit(document.getElementById("api-config-form")!);
    expect(await screen.findByText("保存失败")).toBeTruthy();
  });

  it("测试连接：无 onTest 直接返回；校验不过不测；ok+无模型带 note / ok 有模型 / 失败 / 抛错", async () => {
    // 无 onTest
    const { unmount } = render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("测试连接"));
    expect(screen.queryByText("连接正常")).toBeNull();
    unmount();

    const onTest = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: "ok", models: [], note: "端点不提供模型列表" })
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["gpt-4o"] })
      .mockResolvedValueOnce({ ok: false, status: "auth_error", error: "密钥无效" })
      .mockResolvedValueOnce({ ok: false, status: "unknown" })
      .mockRejectedValueOnce(new Error("boom"));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onTest={onTest} />);
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("请输入配置名称")).toBeTruthy(); // 校验拦住，未调用 onTest
    expect(onTest).not.toHaveBeenCalled();

    setField("cfName", "x");
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfBase", "https://api.deepseek.com");
    setField("cfKey", "sk-1");

    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("端点不提供模型列表")).toBeTruthy();
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("连接正常")).toBeTruthy();
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("密钥无效")).toBeTruthy();
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("测试失败")).toBeTruthy(); // 失败但后端没给原因 → 兜底文案
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("测试请求失败")).toBeTruthy();
  });
});

describe("ApiConfigForm 编辑态", () => {
  it("供应商锁定为只读展示，且点选逻辑不生效；标题与按钮文案切编辑态", () => {
    render(<ApiConfigForm open config={editCfg()} onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    expect(screen.getByText("编辑配置")).toBeTruthy();
    expect(screen.getByText("保存")).toBeTruthy();
    expect(document.querySelector(".vfix")).toBeTruthy();
    expect(document.querySelector(".vgrid")).toBeNull();
    expect(document.querySelector(".vfix")!.textContent).toContain("OpenAI");
    // 模型选择位编辑态同渲染（修复「编辑页没有模型可选、测试连接却要用模型」）：
    // 已存清单为空 → 空输入＋手填引导文案
    const model = document.getElementById("cfModel") as HTMLInputElement;
    expect(model).toBeTruthy();
    expect(model.value).toBe("");
    expect(model.placeholder).toBe("留空则保留当前模型；可从已存清单改选或手动输入");
  });

  it("编辑态留空：表单提交空串（**省略字段是页面层职责**，见 ApiKeyConfigPage 用例），占位与掩码提示齐备", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(<ApiConfigForm open config={editCfg()} onSubmit={onSubmit} onCancel={vi.fn()} />);
    const key = document.getElementById("cfKey") as HTMLInputElement;
    expect(key.placeholder).toBe("留空则保留当前密钥");
    expect(screen.getByText(/当前密钥：sk-\*\*\*\*9999/)).toBeTruthy();
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "主力", api_key: "" });
  });

  it("编辑态仍可切接口格式（格式按钮可点，双格式厂商），且不施加供应商预填", () => {
    render(
      <ApiConfigForm
        open
        config={editCfg({ vendor: "deepseek", api_format: "openai" })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
      />,
    );
    const base = document.getElementById("cfBase") as HTMLInputElement;
    const model = document.getElementById("cfModel") as HTMLInputElement;
    fireEvent.click(screen.getByText("Anthropic 格式"));
    expect(screen.getByText("Anthropic 格式").className).toContain("on");
    // 编辑态不施加预填（沿用已存值）：Base URL 与模型不随「供应商×格式」登记值变化
    expect(base.value).toBe("https://api.openai.com");
    expect(model.value).toBe("");
    fireEvent.click(screen.getByText("OpenAI 格式"));
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    expect(base.value).toBe("https://api.openai.com");
  });

  it("编辑态重填 Key 失焦自动拉清单，种子值视同手选不被清单首项覆盖", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["fresh-1", "fresh-2"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["stored-1"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onFetchModels={onFetchModels}
      />,
    );
    const input = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(input().value).toBe("stored-1"); // 种子＝已存首项
    fireEvent.change(document.getElementById("cfKey")!, { target: { value: "sk-typed" } });
    fireEvent.blur(document.getElementById("cfKey")!);
    await waitFor(() => expect(screen.getByText("已拉到 2 个模型")).toBeTruthy());
    expect(onFetchModels).toHaveBeenCalledWith({
      vendor_id: "openai",
      base_url: "https://api.openai.com",
      api_key: "sk-typed",
      api_format: "openai",
    });
    expect(input().value).toBe("stored-1"); // 已存已选模型不被「清单首项」默认选中覆盖
  });

  it("编辑态模型选择位：清单种子可选可改选，提交带选中值；已存 N 个模型文案区分拉取来源", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["aion-3.0", "aion-3.0-mini", "claude-opus-5.5"] })}
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    const input = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(input().value).toBe("aion-3.0"); // 初值＝已存首项（探针优先模型）
    expect(screen.getByText("已存 3 个模型")).toBeTruthy(); // 种子清单（非拉取）文案
    // 弹层列已存清单：当前值即过滤词，清空看全量后改选
    fireEvent.focus(input());
    expect(screen.getByRole("listbox", { name: "模型清单" })).toBeTruthy();
    fireEvent.change(input(), { target: { value: "" } });
    fireEvent.click(screen.getByText("claude-opus-5.5"));
    expect(input().value).toBe("claude-opus-5.5");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ model: "claude-opus-5.5" });
  });

  it("编辑态获取模型按钮：Key 未重填禁用（title 提示重填），重填后可点强拉", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["m-1"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["stored-1"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onFetchModels={onFetchModels}
      />,
    );
    const fetchBtn = () => screen.getByText("获取模型").closest("button") as HTMLButtonElement;
    expect(fetchBtn().disabled).toBe(true); // raw 轻探针需要明文 Key
    expect(fetchBtn().title).toBe("重填 API Key 后可重新拉取清单");
    setField("cfKey", "sk-typed");
    expect(fetchBtn().disabled).toBe(false);
    fireEvent.click(fetchBtn()); // 显式点击：force 重拉＋弹层展开正对模型框
    await waitFor(() => expect(onFetchModels).toHaveBeenCalled());
    expect(onFetchModels).toHaveBeenLastCalledWith({
      vendor_id: "openai",
      base_url: "https://api.openai.com",
      api_key: "sk-typed",
      api_format: "openai",
    });
  });

  it("编辑态 Key 未重填：获取模型走已存密钥轻探针，新模型可选且已存首项不被覆盖", async () => {
    const onRefreshStoredModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: ["glm-5.3-flash", "glm-5.4", "glm-5.3"],
    }));
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["raw-only"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({
          vendor: "glm",
          base_url: "https://open.bigmodel.cn/api/coding/paas/v4",
          models: ["glm-5.3-flash"],
        })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onFetchModels={onFetchModels}
        onRefreshStoredModels={onRefreshStoredModels}
      />,
    );
    const fetchBtn = () => screen.getByText("获取模型").closest("button") as HTMLButtonElement;
    const input = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(fetchBtn().disabled).toBe(false); // 已存密钥轻探针不再要求重敲 Key
    expect(fetchBtn().title).toBe("用已存 API Key 重新拉取清单");
    fireEvent.click(fetchBtn());
    await waitFor(() => expect(onRefreshStoredModels).toHaveBeenCalledTimes(1));
    expect(onFetchModels).not.toHaveBeenCalled();
    expect(screen.getByText("已拉到 3 个模型")).toBeTruthy();
    expect(input().value).toBe("glm-5.3-flash"); // 已存已选不被清单首项默认选中覆盖
    // 弹层里可选新模型（清空过滤词看全量）
    fireEvent.change(input(), { target: { value: "" } });
    fireEvent.click(screen.getByText("glm-5.4"));
    expect(input().value).toBe("glm-5.4");
  });

  it("已存密钥轻探针失败：错误可重试，重试仍走已存密钥路", async () => {
    const onRefreshStoredModels = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: "timeout", error: "连接超时" })
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["glm-5.4"] });
    const onFetchModels = vi.fn();
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["glm-5.3-flash"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onFetchModels={onFetchModels}
        onRefreshStoredModels={onRefreshStoredModels}
      />,
    );
    fireEvent.click(screen.getByText("获取模型").closest("button") as HTMLButtonElement);
    expect(await screen.findByText("连接超时")).toBeTruthy();
    fireEvent.click(screen.getByText("重新拉取"));
    await waitFor(() => expect(onRefreshStoredModels).toHaveBeenCalledTimes(2));
    expect(onFetchModels).not.toHaveBeenCalled();
    expect(await screen.findByText("已拉到 1 个模型")).toBeTruthy();
  });

  it("编辑态重填 Key 后：获取模型改走 raw 轻探针（已存密钥让位）", async () => {
    const onRefreshStoredModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: ["stored"],
    }));
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["raw-1"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["stored-1"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onFetchModels={onFetchModels}
        onRefreshStoredModels={onRefreshStoredModels}
      />,
    );
    const fetchBtn = () => screen.getByText("获取模型").closest("button") as HTMLButtonElement;
    setField("cfKey", "sk-typed");
    expect(fetchBtn().title).toBe("重新拉取模型清单");
    fireEvent.click(fetchBtn());
    await waitFor(() => expect(onFetchModels).toHaveBeenCalledTimes(1));
    expect(onRefreshStoredModels).not.toHaveBeenCalled();
  });

  it("编辑态改了 Base URL 未保存：已存密钥刷新禁用（清单会与填写值错位）", () => {
    const onRefreshStoredModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["m"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["stored-1"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onRefreshStoredModels={onRefreshStoredModels}
      />,
    );
    const fetchBtn = () => screen.getByText("获取模型").closest("button") as HTMLButtonElement;
    expect(fetchBtn().disabled).toBe(false); // 未改连接参数：已存密钥可刷
    setField("cfBase", "https://api.openai.com/v1"); // 未保存的连接参数变更
    expect(fetchBtn().disabled).toBe(true);
    expect(fetchBtn().title).toBe("重填 API Key 后可重新拉取清单");
    expect(onRefreshStoredModels).not.toHaveBeenCalled();
  });

  it("已存密钥轻探针失败后改了 Base URL：重试口收起（不留死按钮）", async () => {
    const onRefreshStoredModels = vi.fn(async () => ({
      ok: false,
      status: "timeout",
      error: "连接超时",
    }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: ["stored-1"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onRefreshStoredModels={onRefreshStoredModels}
      />,
    );
    fireEvent.click(screen.getByText("获取模型").closest("button") as HTMLButtonElement);
    expect(await screen.findByText("连接超时")).toBeTruthy();
    expect(screen.getByText("重新拉取")).toBeTruthy();
    // 未保存的参数变更 → 已存密钥路失效、Key 仍空：重试无路可走，收起按钮只留文案
    setField("cfBase", "https://api.openai.com/v1");
    expect(screen.queryByText("重新拉取")).toBeNull();
    expect(screen.getByText("连接超时")).toBeTruthy();
  });

  it("后台保鲜更新编辑目标清单：弹窗内清单就地刷新，已选模型不被覆盖", () => {
    const props = {
      onSubmit: vi.fn(async () => {}),
      onCancel: vi.fn(),
    };
    const { rerender } = render(
      <ApiConfigForm open config={editCfg({ models: ["glm-5.3-flash"] })} {...props} />,
    );
    const input = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(input().value).toBe("glm-5.3-flash");
    // 页面同步了新鲜清单（同 id、同 formKey）：只换选项，不动已选
    rerender(
      <ApiConfigForm
        open
        config={editCfg({ models: ["glm-5.3-flash", "glm-5.4"] })}
        {...props}
      />,
    );
    expect(input().value).toBe("glm-5.3-flash");
    fireEvent.focus(input());
    fireEvent.change(input(), { target: { value: "" } });
    expect(screen.getByText("glm-5.4")).toBeTruthy();
  });

  it("已选模型不在最新清单：面板标「已不在最新清单」", () => {
    const props = { onSubmit: vi.fn(async () => {}), onCancel: vi.fn() };
    const { rerender } = render(
      <ApiConfigForm open config={editCfg({ models: ["glm-5.4"] })} {...props} />,
    );
    rerender(<ApiConfigForm open config={editCfg({ models: ["glm-5.3"] })} {...props} />);
    fireEvent.focus(document.getElementById("cfModel")!);
    expect(screen.getByText("当前选择「glm-5.4」已不在最新清单")).toBeTruthy();
  });

  it("编辑态测试连接带改选模型；空清单种子给手填引导文案", async () => {
    const onTest = vi.fn(async () => ({ ok: true, status: "ok", models: ["gpt-4o"] }));
    render(
      <ApiConfigForm
        open
        config={editCfg({ models: [] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onTest={onTest}
      />,
    );
    const input = () => document.getElementById("cfModel") as HTMLInputElement;
    expect(input().value).toBe("");
    fireEvent.focus(input());
    expect(screen.getByText("暂无已存模型清单——可手动填模型 id")).toBeTruthy();
    setField("cfModel", "claude-opus-5.5");
    fireEvent.click(screen.getByText("测试连接"));
    await waitFor(() => expect(onTest).toHaveBeenCalledTimes(1));
    expect(onTest).toHaveBeenLastCalledWith(expect.objectContaining({ model: "claude-opus-5.5" }));
  });

  it("测试连接返回不带 models 字段：按空列表 + note 判定", async () => {
    const onTest = vi.fn(async () => ({ ok: true, status: "ok", note: "端点未返回模型列表" }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onTest={onTest} />);
    setField("cfName", "x");
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfBase", "https://api.deepseek.com");
    setField("cfKey", "sk-1");
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText("端点未返回模型列表")).toBeTruthy();
  });

  it("密钥输入不泄漏：密码框 + 关自动填充 + 明文不进 DOM 文本", () => {
    render(<ApiConfigForm open config={editCfg()} onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    const key = document.getElementById("cfKey") as HTMLInputElement;
    expect(key.type).toBe("password");
    expect(key.getAttribute("autocomplete")).toBe("off");
    fireEvent.change(key, { target: { value: "sk-typed-secret" } });
    expect(key.value).toBe("sk-typed-secret"); // 只存在于输入框
    expect(document.body.textContent).not.toContain("sk-typed-secret"); // 不进任何文本节点
    expect(document.body.textContent).toContain("sk-****9999"); // 展示的是掩码
  });

  it("表单随编辑目标重置：换 config → 字段刷新、错误与测试结果清空、Key 清空", async () => {
    const onTest = vi.fn(async () => ({ ok: false, status: "auth_error", error: "密钥无效" }));
    const { rerender } = render(
      <ApiConfigForm open config={editCfg()} onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onTest={onTest} />,
    );
    setField("cfKey", "sk-typed");
    fireEvent.click(screen.getByText("测试连接"));
    await screen.findByText("密钥无效");
    // 切到另一份配置（formKey 变化 → 渲染期重置）
    rerender(
      <ApiConfigForm
        open
        config={editCfg({ id: "c2", name: "备用", base_url: "https://api.anthropic.com", vendor: "anthropic", api_format: "anthropic", models: ["claude-opus-5.5"] })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
        onTest={onTest}
      />,
    );
    expect((document.getElementById("cfName") as HTMLInputElement).value).toBe("备用");
    expect((document.getElementById("cfBase") as HTMLInputElement).value).toBe("https://api.anthropic.com");
    expect((document.getElementById("cfKey") as HTMLInputElement).value).toBe("");
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("claude-opus-5.5"); // 模型随编辑目标重新种子
    expect(screen.queryByText("密钥无效")).toBeNull();
    rerender(<ApiConfigForm open config={null} onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    expect((document.getElementById("cfName") as HTMLInputElement).value).toBe(""); // 新建态重置
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe(""); // 模型清空（新建无种子）
    expect(document.querySelector(".vgrid")).toBeTruthy();
  });
});

describe("ApiConfigForm 模型清单自动拉取（c-api-config-auto-models）", () => {
  const blurKey = () => fireEvent.blur(document.getElementById("cfKey")!);

  it("Key 失焦自动拉清单：无登记默认的供应商默认选首项；同参数重复失焦不重拉", async () => {
    const onFetchModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: ["kimi-k3", "kimi-k2.7-code"],
    }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    // 字段顺序拍板（2026-10-07）：Base URL → API Key → 模型（模型垫底，紧接 Key 失焦拉清单的动线）
    const [b, k, m] = ["cfBase", "cfKey", "cfModel"].map((id) => document.getElementById(id)!);
    expect(b.compareDocumentPosition(k) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(k.compareDocumentPosition(m) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("kimi-k3"),
    );
    expect(await screen.findByText("已拉到 2 个模型")).toBeTruthy();
    expect(onFetchModels).toHaveBeenCalledTimes(1);
    expect(onFetchModels).toHaveBeenCalledWith({
      vendor_id: "kimi",
      base_url: "https://api.moonshot.cn/v1",
      api_key: "sk-1",
      api_format: "openai",
    });
    // 同参数再次失焦：指纹去重，不重复拉
    blurKey();
    await Promise.resolve();
    expect(onFetchModels).toHaveBeenCalledTimes(1);
  });

  it("默认选中清单首项（2026-10-07 二次拍板「默认选第一个，不评估价值」——登记默认不优先）", async () => {
    const onFetchModels = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["deepseek-flash", "deepseek-v4-pro"] })
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["deepseek-v4-pro"] });
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("DeepSeek"));
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("deepseek-v4-pro"); // 预填初值
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("deepseek-flash"),
    ); // 登记默认 ∈ 清单也不优先——严格选清单首项
    // 清 Key 后切走再切回（中间不拉取）；回切即重拉，首项为 v4-pro → 选中它
    setField("cfKey", "");
    fireEvent.click(screen.getByText("GLM"));
    setField("cfKey", "sk-1");
    fireEvent.click(screen.getByText("DeepSeek"));
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("deepseek-v4-pro"),
    );
  });

  it("无清单端点：空清单＋候选 chips＋说明，点 chip 选中；手填兜底仍可提交", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    const onFetchModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: [],
      candidates: ["glm-5.3", "glm-5.3-flash"],
      note: "该端点不提供模型列表（Anthropic 兼容端点常见）——可手动填模型 id",
    }));
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("GLM"));
    fireEvent.click(screen.getByText("Anthropic 格式"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    expect(await screen.findByText("无模型清单")).toBeTruthy(); // 不点开弹层也可见「无清单」态
    // 聚焦模型框弹层：说明＋候选 chips 可见，点 chip 选中
    fireEvent.focus(document.getElementById("cfModel")!);
    expect(screen.getByRole("listbox", { name: "模型清单" })).toBeTruthy();
    expect(screen.getByText(/不提供模型列表/)).toBeTruthy();
    fireEvent.click(screen.getByText("glm-5.3"));
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("glm-5.3");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ model: "glm-5.3" });
  });

  it("拉取失败不阻塞：失败提示＋「重新拉取」出口，手填模型仍可保存；重拉刷新清单但不覆盖手填", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    const onFetchModels = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: "auth_error", error: "认证失败 (HTTP 401)" })
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["m-1"] });
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-bad");
    blurKey();
    expect(await screen.findByText("认证失败 (HTTP 401)")).toBeTruthy();
    expect(screen.getByText("重新拉取")).toBeTruthy();
    // 手填不受失败影响，可保存
    setField("cfModel", "my-model");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ model: "my-model" });
    // 「重新拉取」强制重拉：清单刷新（元信息更新），手填值保持不被覆盖
    fireEvent.click(screen.getByText("重新拉取"));
    expect(await screen.findByText("已拉到 1 个模型")).toBeTruthy();
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("my-model");
  });

  it("测试连接拉回清单同步刷新选择器（双保险）；手选值不被覆盖", async () => {
    const onTest = vi.fn(async () => ({ ok: true, status: "ok", models: ["gpt-4o", "gpt-4o-mini"] }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onTest={onTest} />);
    setField("cfName", "x");
    fireEvent.click(screen.getByText("OpenAI"));
    setField("cfKey", "sk-1");
    fireEvent.click(screen.getByText("测试连接"));
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("gpt-4o"),
    ); // 无登记默认 → 清单首项
    expect(await screen.findByText("已拉到 2 个模型")).toBeTruthy();
    // 手选后再次测试：清单刷新但手选值保持
    setField("cfModel", "gpt-4o-mini");
    fireEvent.click(screen.getByText("测试连接"));
    await waitFor(() => expect(onTest).toHaveBeenCalledTimes(2));
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("gpt-4o-mini");
  });

  it("弹层键盘交互：聚焦展开、输入过滤、ArrowDown＋Enter 选中、Esc 收起", async () => {
    const onFetchModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: ["qwen3.6-plus", "qwen3.6-max", "qwen3.6-flash"],
    }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Qwen"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("qwen3.6-plus"),
    );
    const input = document.getElementById("cfModel") as HTMLInputElement;
    fireEvent.focus(input);
    // 输入过滤（组合框语义：输入即搜索）
    fireEvent.change(input, { target: { value: "max" } });
    expect(screen.queryByText("qwen3.6-plus")).toBeNull();
    expect(screen.getByText("qwen3.6-max")).toBeTruthy();
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input.value).toBe("qwen3.6-max");
    expect(document.querySelector(".mp-panel")).toBeNull(); // 选中后收起
    // 重新展开后 Esc 收起
    fireEvent.focus(input);
    expect(document.querySelector(".mp-panel")).toBeTruthy();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(document.querySelector(".mp-panel")).toBeNull();
  });

  it("OpenAI 兼容：显示收窄后兼容引导（手填模型 id/反代说明，无 Gemini 地址——由专属方块承接），他商不显示", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    // 默认 OpenAI：无引导
    expect(screen.queryByText(/generativelanguage\.googleapis\.com/)).toBeNull();
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("OpenAI 兼容"));
    const hint = screen.getByText(/该类地址可能拉不到模型清单/);
    expect(hint.textContent).not.toContain("generativelanguage.googleapis.com");
    expect(hint.textContent).toContain("手填模型 id");
    expect(hint.textContent).toContain("反代/转发");
  });

  it("Base URL 案例引导：按格式示「填到哪一截」（openai 到版本段/anthropic 到域名），ollama 不显示", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    // 默认 openai 格式：填到「域名＋版本段」＋中转站案例＋不带 /chat/completions
    const openaiHint = screen.getByText(/填到「域名＋版本段」为止/);
    expect(openaiHint.textContent).toContain("https://api.deepseek.com/v1");
    expect(openaiHint.textContent).toContain("https://你的中转域名/v1");
    expect(openaiHint.textContent).toContain("/chat/completions");
    // 切 anthropic 格式（DeepSeek 双格式可切）：到域名＋自动补 /v1 案例
    fireEvent.click(screen.getByText("DeepSeek"));
    fireEvent.click(screen.getByText("Anthropic 格式"));
    const anthropicHint = screen.getByText(/填到域名即可/);
    expect(anthropicHint.textContent).toContain("https://api.anthropic.com");
    expect(anthropicHint.textContent).toContain("自动剥掉");
    // Ollama：免示（本地服务有自己的占位与说明）
    fireEvent.click(screen.getByText("Ollama"));
    expect(screen.queryByText(/填到「域名＋版本段」为止/)).toBeNull();
    expect(screen.queryByText(/填到域名即可/)).toBeNull();
  });

  it("Ollama 免 Key：选供应商即拉本地清单并默认选首项", async () => {
    const onFetchModels = vi.fn(async () => ({
      ok: true,
      status: "ok",
      models: ["llama3:8b"],
    }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Ollama"));
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("llama3:8b"),
    );
    expect(onFetchModels).toHaveBeenCalledWith({
      vendor_id: "ollama",
      base_url: "http://localhost:11434/v1", // 登记值含版本段（2026-10-08 修正）；后端 tags 探针剥尾 /v1
      api_key: "",
      api_format: "openai",
    });
  });

  it("在途过期响应丢弃：换供应商后旧清单响应不落地", async () => {
    let resolveFirst: (v: { ok: boolean; status: string; models: string[] }) => void = () => {};
    const first = new Promise<{ ok: boolean; status: string; models: string[] }>((res) => {
      resolveFirst = res;
    });
    const onFetchModels = vi.fn().mockImplementationOnce(() => first).mockResolvedValueOnce({
      ok: true,
      status: "ok",
      models: ["glm-5.3"],
    });
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey(); // Kimi 在途
    fireEvent.click(screen.getByText("GLM")); // 参数已变 → 序号作废 Kimi 响应，立即拉 GLM
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("glm-5.3"),
    );
    resolveFirst({ ok: true, status: "ok", models: ["kimi-k3"] }); // 过期响应迟到
    await Promise.resolve();
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("glm-5.3"); // 不被覆盖
  });

  it("在途拉取期间手填不被迟到响应覆盖（评审 P0：守卫读闭包过期 state 曾把它清掉）", async () => {
    let resolveFetch: (v: { ok: boolean; status: string; models: string[] }) => void = () => {};
    const pending = new Promise<{ ok: boolean; status: string; models: string[] }>((res) => {
      resolveFetch = res;
    });
    const onFetchModels = vi.fn(async () => pending);
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey(); // 慢端点在途（最长 10s 超时窗口）
    setField("cfModel", "my-model"); // 用户立刻手填（onChange 置手选标记）
    resolveFetch({ ok: true, status: "ok", models: ["kimi-k3", "kimi-k2.7-code"] }); // 响应迟到
    await waitFor(() => expect(screen.getByText("已拉到 2 个模型")).toBeTruthy()); // 清单照常落地
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("my-model"); // 手填值不被覆盖
  });

  it("Esc 只收弹层不关表单弹窗（评审 P1：Modal 在 window 上听 Esc）", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["m-1", "m-2"] }));
    const onCancel = vi.fn();
    render(
      <ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={onCancel} onFetchModels={onFetchModels} />,
    );
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() =>
      expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("m-1"),
    );
    const input = document.getElementById("cfModel") as HTMLInputElement;
    fireEvent.focus(input);
    expect(document.querySelector(".mp-panel")).toBeTruthy();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(document.querySelector(".mp-panel")).toBeNull(); // 弹层收起
    expect(onCancel).not.toHaveBeenCalled(); // 表单弹窗不跟着关
  });

  it("供应商切换作废在途请求：清 Key 后切走，旧响应不落地且拉取态复位", async () => {
    let rejectFirst: () => void = () => {};
    const pending = new Promise<{ ok: boolean; status: string; models: string[] }>((_, rej) => {
      // 用 reject 形态钉 catch 内的作废判（seq 已变 → 不落地任何状态）
      rejectFirst = () => rej(new Error("stale"));
    });
    const onFetchModels = vi.fn(async () => pending);
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey(); // Kimi 在途
    await screen.findByText("正在获取模型清单…");
    setField("cfKey", ""); // 清 Key → 切供应商不再发新请求顶替
    fireEvent.click(screen.getByText("GLM"));
    rejectFirst(); // 旧响应（失败形态）迟到
    await Promise.resolve();
    // 旧供应商清单/默认选中不落地；拉取态已复位（不卡「正在获取…」、无失败提示）
    expect(screen.queryByText("正在获取模型清单…")).toBeNull();
    expect(screen.queryByText("重新拉取")).toBeNull();
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe("");
  });
});

describe("ApiConfigForm 获取模型按钮（2026-10-08 拍板：显式触发口＋下拉正对模型名称框）", () => {
  const blurKey = () => fireEvent.blur(document.getElementById("cfKey")!);
  const fetchBtn = () => screen.getByText("获取模型").closest("button") as HTMLButtonElement;

  it("未就绪禁用：无供应商／无 Key／无 Base 各态；禁用态点击不发请求；title 随态提示", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["m-1"] }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    // 无供应商：禁用
    expect(fetchBtn().disabled).toBe(true);
    expect(fetchBtn().title).toBe("先选供应商并填 Base URL 与 API Key");
    fireEvent.click(fetchBtn()); // 守卫早退：不发请求
    expect(onFetchModels).not.toHaveBeenCalled();
    // 选 Kimi（预填 Base）但 Key 空：仍禁用
    fireEvent.click(screen.getByText("Kimi"));
    expect(fetchBtn().disabled).toBe(true);
    fireEvent.click(fetchBtn());
    expect(onFetchModels).not.toHaveBeenCalled();
    // OpenAI 兼容（无登记 Base）：Key 已填也禁用（缺 Base）
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("OpenAI 兼容"));
    setField("cfKey", "sk-1");
    expect(fetchBtn().disabled).toBe(true);
    // Base 补上即就绪
    setField("cfBase", "https://api.moonshot.cn/v1");
    expect(fetchBtn().disabled).toBe(false);
    expect(fetchBtn().title).toBe("重新拉取模型清单");
    // Ollama 免 Key：仅 Base 即就绪（选供应商即拉本地清单，拉取完成后按钮恢复可点）
    setField("cfKey", "");
    fireEvent.click(screen.getByText("官方厂商"));
    fireEvent.click(screen.getByText("Ollama"));
    await waitFor(() => expect(fetchBtn().disabled).toBe(false));
  });

  it("就绪点击：展开弹层并强制重拉（同参数指纹不挡显式点击）；在途禁用且点击不发新请求", async () => {
    let resolveFirst: (v: { ok: boolean; status: string; models: string[] }) => void = () => {};
    const first = new Promise<{ ok: boolean; status: string; models: string[] }>((res) => {
      resolveFirst = res;
    });
    const onFetchModels = vi
      .fn()
      .mockImplementationOnce(() => first)
      .mockResolvedValueOnce({ ok: true, status: "ok", models: ["m-1"] });
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey(); // Key 失焦自动拉取（在途）
    await waitFor(() => expect(fetchBtn().disabled).toBe(true)); // 在途禁用＋转圈
    expect(screen.getByText("正在获取模型清单…")).toBeTruthy();
    fireEvent.click(fetchBtn()); // 在途点击：守卫早退，不顶掉在途请求
    expect(onFetchModels).toHaveBeenCalledTimes(1);
    resolveFirst({ ok: true, status: "ok", models: ["m-1", "m-2"] });
    await waitFor(() => expect(fetchBtn().disabled).toBe(false));
    expect(await screen.findByText("已拉到 2 个模型")).toBeTruthy();
    // 显式点击：同参数也 force 重拉，且弹层展开正对模型名称框
    fireEvent.click(fetchBtn());
    await waitFor(() => expect(onFetchModels).toHaveBeenCalledTimes(2));
    expect(onFetchModels).toHaveBeenLastCalledWith({
      vendor_id: "kimi",
      base_url: "https://api.moonshot.cn/v1",
      api_key: "sk-1",
      api_format: "openai",
    });
    expect(document.querySelector(".mp-panel")).toBeTruthy();
  });
});

describe("ApiConfigForm 模型选择器覆盖补齐（CI 全局 100% 覆盖率门禁）", () => {
  const blurKey = () => fireEvent.blur(document.getElementById("cfKey")!);
  const blurBase = () => fireEvent.blur(document.getElementById("cfBase")!);
  const input = () => document.getElementById("cfModel") as HTMLInputElement;
  const panel = () => document.querySelector(".mp-panel") as HTMLElement | null;

  async function setupFetched(onFetchModels: (data: any) => Promise<any>, models = ["m-1", "m-2", "m-3"]) {
    render(
      <ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />,
    );
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() => expect(input().value).toBe(models[0]));
    return models;
  }

  it("拉取信封兜底三态：ok 不带 models→空清单；ok:false 不带 error→兜底文案；reject→catch 兜底", async () => {
    const onFetchModels = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: "ok" }) // models 缺失 → ?? [] 空清单
      .mockResolvedValueOnce({ ok: false, status: "unknown" }) // error 缺失 → 兜底文案
      .mockRejectedValueOnce(new Error("net"));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    blurKey();
    await waitFor(() => expect(onFetchModels).toHaveBeenCalledTimes(1));
    expect(input().value).toBe(""); // 空清单不默认选中
    setField("cfKey", "sk-2"); // 指纹含 Key → 换 Key 重拉
    blurKey();
    expect(await screen.findByText("模型清单获取失败")).toBeTruthy();
    setField("cfKey", "sk-3");
    blurKey();
    expect(await screen.findByText("重新拉取")).toBeTruthy(); // reject 同走兜底
  });

  it("切格式重拉：GLM＋Key 已填，切 Anthropic 格式即按新格式参数拉", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["glm-5.3"] }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />);
    fireEvent.click(screen.getByText("GLM"));
    setField("cfName", "x");
    setField("cfKey", "sk-1");
    fireEvent.click(screen.getByText("Anthropic 格式"));
    await waitFor(() => expect(input().value).toBe("glm-5.3"));
    expect(onFetchModels).toHaveBeenLastCalledWith({
      vendor_id: "glm",
      base_url: "https://open.bigmodel.cn/api/anthropic",
      api_key: "sk-1",
      api_format: "anthropic",
    });
  });

  it("Base URL 失焦触发：Key 空非 ollama 不拉；Key 已填则拉；Ollama 免 Key 亦触发", async () => {
    const onFetchModels = vi.fn(async () => ({ ok: true, status: "ok", models: ["m-1"] }));
    const { unmount } = render(
      <ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchModels} />,
    );
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfName", "x");
    blurBase(); // Key 空 → 不拉
    await Promise.resolve();
    expect(onFetchModels).not.toHaveBeenCalled();
    blurKey(); // Key 空失焦：同样不拉（编辑态放开后仍以「Key 非空」为闸）
    await Promise.resolve();
    expect(onFetchModels).not.toHaveBeenCalled();
    setField("cfKey", "sk-1");
    blurBase(); // Key 已填 → 拉
    await waitFor(() => expect(onFetchModels).toHaveBeenCalledTimes(1));
    unmount();

    const onFetchOllama = vi.fn(async () => ({ ok: true, status: "ok", models: ["llama3:8b"] }));
    render(
      <ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onFetchModels={onFetchOllama} />,
    );
    fireEvent.click(screen.getByText("Ollama")); // 免 Key 即拉（同参数）
    await waitFor(() => expect(onFetchOllama).toHaveBeenCalledTimes(1));
    blurBase(); // 同参数指纹去重，不重复拉（但触发路径已执行）
    await Promise.resolve();
    expect(onFetchOllama).toHaveBeenCalledTimes(1);
  });

  it("键盘补齐：IME 组合期放行；关态 Enter 早退；关态方向键开层；ArrowUp 上移；开态他键不动作", async () => {
    await setupFetched(async () => ({ ok: true, status: "ok", models: ["m-1", "m-2", "m-3"] }));
    fireEvent.focus(input());
    expect(panel()).toBeTruthy();
    // IME 组合期 Enter：早退——不开不选不关（面板保持、值不变）
    fireEvent.keyDown(input(), { key: "Enter", isComposing: true });
    expect(panel()).toBeTruthy();
    expect(input().value).toBe("m-1");
    // 开态他键（非方向/Enter/Esc）：落空不动作
    fireEvent.keyDown(input(), { key: "z" });
    expect(panel()).toBeTruthy();
    // 开态 Enter 无匹配：不选不吞（手填值原样保留，真实浏览器放行隐式提交）
    fireEvent.change(input(), { target: { value: "no-such-model" } });
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(panel()).toBeTruthy();
    expect(input().value).toBe("no-such-model");
    // 清空过滤词 → 全量三项（组合框按当前值过滤，不清空则方向键被钳位）
    fireEvent.change(input(), { target: { value: "" } });
    expect(document.querySelectorAll(".mp-item").length).toBe(3);
    // Esc 收起（stopPropagation 只关弹层）
    fireEvent.keyDown(input(), { key: "Escape" });
    expect(panel()).toBeNull();
    // 关态 Enter：早退（不选中；真实浏览器里由此放行原生隐式提交，jsdom 不模拟）
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(panel()).toBeNull();
    expect(input().value).toBe("");
    // 关态 ArrowDown → 开层
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(panel()).toBeTruthy();
    // ArrowDown×2 后 ArrowUp：光标钳位往返
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    fireEvent.keyDown(input(), { key: "ArrowDown" });
    expect(input().getAttribute("aria-activedescendant")).toBe("cf-model-opt-2");
    fireEvent.keyDown(input(), { key: "ArrowUp" });
    expect(input().getAttribute("aria-activedescendant")).toBe("cf-model-opt-1");
  });

  it("列表直点与选中态高亮：当前值即过滤词时 on 臂；全量列表 mouseEnter 移光标＋click 直选", async () => {
    await setupFetched(async () => ({ ok: true, status: "ok", models: ["q-a", "q-b", "q-c"] }), ["q-a", "q-b", "q-c"]);
    fireEvent.focus(input()); // 过滤词＝当前值 q-a → 列表＝[q-a]，命中 on 臂
    const cur = document.querySelectorAll(".mp-item")[0];
    expect(cur.className).toContain("on");
    fireEvent.mouseEnter(cur);
    fireEvent.click(cur); // 列表项直选
    expect(panel()).toBeNull();
    expect(input().value).toBe("q-a");
    fireEvent.focus(input());
    fireEvent.change(input(), { target: { value: "" } }); // 清空过滤 → 全量
    const items = document.querySelectorAll(".mp-item");
    expect(items.length).toBe(3);
    fireEvent.mouseEnter(items[2]);
    expect(input().getAttribute("aria-activedescendant")).toBe("cf-model-opt-2");
    fireEvent.click(items[1]);
    expect(input().value).toBe("q-b");
    expect(panel()).toBeNull();
  });

  it("选中后再点输入框重开弹层；外点收起；弹层内 pointerdown/mousedown 不误关", async () => {
    await setupFetched(async () => ({ ok: true, status: "ok", models: ["m-1", "m-2"] }));
    fireEvent.focus(input());
    fireEvent.keyDown(input(), { key: "Enter" }); // 选中首项后收起（焦点仍在输入框）
    expect(panel()).toBeNull();
    fireEvent.click(input()); // 再点重开（onClick 臂）
    expect(panel()).toBeTruthy();
    // 弹层内 pointerdown/mousedown（滚动条拖点）：不关
    fireEvent.pointerDown(panel()!);
    fireEvent.mouseDown(panel()!);
    expect(panel()).toBeTruthy();
    // 输入框内 pointerdown：不关
    fireEvent.pointerDown(input());
    expect(panel()).toBeTruthy();
    // 外点（body）：收起
    fireEvent.pointerDown(document.body);
    expect(panel()).toBeNull();
  });

  it("弹层定位：近视口底缘向上翻转（flip 臂：改挂 bottom，自下向上长）", async () => {
    await setupFetched(async () => ({ ok: true, status: "ok", models: ["m-1"] }));
    const original = window.innerHeight;
    // jsdom 没有布局：显式给输入框一个贴视口底缘的矩形（视口 900、输入框 700..740）
    const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
      top: 700,
      bottom: 740,
      left: 20,
      right: 320,
      width: 300,
      height: 40,
      x: 20,
      y: 700,
      toJSON: () => ({}),
    } as DOMRect);
    Object.defineProperty(window, "innerHeight", { value: 900, configurable: true });
    try {
      fireEvent.focus(input());
      await waitFor(() => expect(panel()).toBeTruthy());
      // 下方仅 160px < 上限、上方 700px 更宽敞 → 翻转：下缘锚在输入框上缘上方 6px
      expect(panel()!.style.bottom).toBe("206px");
      expect(panel()!.style.top).toBe("");
      expect(panel()!.style.maxHeight).toBe("360px"); // min(上限 360, 上方可用 700-6)
    } finally {
      rectSpy.mockRestore();
      Object.defineProperty(window, "innerHeight", { value: original, configurable: true });
    }
  });

  it("弹层定位：空间充足时下方展开＋视口感知上限（评审整改：多配置不再落出视口）", async () => {
    await setupFetched(async () => ({ ok: true, status: "ok", models: ["m-1"] }));
    const original = window.innerHeight;
    const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
      top: 100,
      bottom: 140,
      left: 20,
      right: 320,
      width: 300,
      height: 40,
      x: 20,
      y: 100,
      toJSON: () => ({}),
    } as DOMRect);
    Object.defineProperty(window, "innerHeight", { value: 900, configurable: true });
    try {
      fireEvent.focus(input());
      await waitFor(() => expect(panel()).toBeTruthy());
      expect(panel()!.style.top).toBe("146px");
      expect(panel()!.style.bottom).toBe("");
      expect(panel()!.style.maxHeight).toBe("360px");
    } finally {
      rectSpy.mockRestore();
      Object.defineProperty(window, "innerHeight", { value: original, configurable: true });
    }
  });

  it("测试连接失败信封带清单：选项刷新但不自动改选（失败也可改选正确模型）", async () => {
    const onTest = vi.fn(async () => ({
      ok: false,
      status: "unknown",
      error: "探针被拒（所试模型 m-bad）",
      models: ["m-1", "m-2"],
    }));
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} onTest={onTest} />);
    setField("cfName", "x");
    fireEvent.click(screen.getByText("Kimi"));
    setField("cfKey", "sk-1");
    setField("cfModel", "m-bad"); // 手填错 id
    fireEvent.click(screen.getByText("测试连接"));
    expect(await screen.findByText(/探针被拒/)).toBeTruthy();
    expect(await screen.findByText("已拉到 2 个模型")).toBeTruthy(); // 失败信封清单照常刷新
    expect(input().value).toBe("m-bad"); // 不自动改选（手填值保留），用户可从列表改选
  });
});

describe("ApiConfigForm 思考参数（c-thinking-config）", () => {
  it("默认关/low；开→选强度→提交负载携带；关闭时强度灰置（值保留）", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} />);
    // 默认：关＋low（「低 low」高亮且强度 seg 未锁）
    expect(screen.getByText("低 low").className).toContain("on");
    expect(screen.getByText("关闭").className).toContain("on");
    // 开启 → 强度可选，选「深 max」
    fireEvent.click(screen.getByText("开启"));
    expect(screen.getByText("开启").className).toContain("on");
    const maxBtn = () => screen.getByText("深 max") as HTMLButtonElement;
    expect(maxBtn().disabled).toBe(false);
    fireEvent.click(maxBtn());
    expect(maxBtn().className).toContain("on");
    // 提示行只在开启时出现
    expect(screen.getByText(/强制思考模型/)).toBeTruthy();
    // 关闭 → 强度灰置（disabled）但保留已选值
    fireEvent.click(screen.getByText("关闭"));
    expect(maxBtn().disabled).toBe(true);
    fireEvent.click(screen.getByText("开启"));
    expect(maxBtn().className).toContain("on"); // 值保留，重开即还原

    setField("cfName", "思考");
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfKey", "sk-1");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ thinking_enabled: true, thinking_effort: "max" }),
    );
  });

  it("编辑态回读已存思考值；强度 seg 锁定时不可点", () => {
    render(
      <ApiConfigForm
        open
        config={editCfg({ thinking_enabled: true, thinking_effort: "high" })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByText("开启").className).toContain("on");
    expect(screen.getByText("高 high").className).toContain("on");
  });

  it("模型输出上限：按当前模型回读/提交；切模型切值；清空回默认", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(
      <ApiConfigForm
        open
        config={editCfg({
          models: ["deepseek-v4-pro", "glm-5.4"],
          model_output_limits: {
            "deepseek-v4-pro": 393216,
            "glm-5.4": 131072,
          },
        })}
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    const input = () => document.getElementById("cfMaxOutput") as HTMLInputElement;
    expect(input().value).toBe("393216");

    setField("cfMaxOutput", "65536");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        model_output_limits: {
          "deepseek-v4-pro": 65536,
          "glm-5.4": 131072,
        },
      }),
    );

    // 切到另一个模型：输入框切到它自己的属性值
    onSubmit.mockClear();
    setField("cfModel", "glm-5.4");
    fireEvent.blur(document.getElementById("cfModel")!);
    expect(input().value).toBe("131072");

    // 清空＝该模型回族默认；其它模型的已改值保留
    setField("cfMaxOutput", "");
    fireEvent.submit(document.getElementById("api-config-form")!);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        model_output_limits: { "deepseek-v4-pro": 65536 },
      }),
    );
  });

  it("单次输出上限越界：内联报错且不提交", async () => {
    const onSubmit = vi.fn(async (_data: ApiConfigFormData) => {});
    render(<ApiConfigForm open onSubmit={onSubmit} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("DeepSeek"));
    setField("cfName", "上限校验");
    setField("cfKey", "sk-1");
    setField("cfMaxOutput", "2048");
    fireEvent.submit(document.getElementById("api-config-form")!);
    expect(
      await screen.findByText("单次输出上限需为 4096–1000000 的整数"),
    ).toBeTruthy();
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe("ApiConfigForm 供应商分组页签（c-modelconfig-gemini-go）", () => {
  it("默认官方厂商页：现有 8 家＋Gemini 可见，中转方块不可见；切中转页见 Go 两方块＋OpenAI 兼容", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    expect(screen.getByText("Gemini")).toBeTruthy();
    expect(screen.queryByText("通用")).toBeNull();
    expect(screen.queryByText("OpenAI 兼容")).toBeNull();
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    expect(screen.getByText("OpenAI 兼容")).toBeTruthy();
    expect(screen.getByText("通用")).toBeTruthy();
    expect(screen.getByText("Claude 系")).toBeTruthy();
    expect(screen.queryByText("DeepSeek")).toBeNull();
  });

  it("切页不清已选：官方页选 Gemini 后切中转再切回，选中与预填保持", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("Gemini"));
    const base = () => document.getElementById("cfBase") as HTMLInputElement;
    expect(base().value).toBe("https://generativelanguage.googleapis.com/v1beta/openai/");
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("官方厂商"));
    expect((screen.getByText("Gemini").closest("button") as HTMLElement).className).toContain("on");
    expect(base().value).toBe("https://generativelanguage.googleapis.com/v1beta/openai/");
  });

  it("新厂商锁定矩阵：Gemini/Go·通用 锁 OpenAI 格式，Go·Claude 系锁 Anthropic 格式", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("Gemini"));
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    expect((screen.getByText("Anthropic 格式") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("通用"));
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    expect((screen.getByText("Anthropic 格式") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("Claude 系"));
    expect(screen.getByText("Anthropic 格式").className).toContain("on");
    expect((screen.getByText("OpenAI 格式") as HTMLButtonElement).disabled).toBe(true);
  });

  it("新厂商预填：Gemini 填兼容层地址、Go·Claude 系填 zen/go（不带 /v1）", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("Gemini"));
    const base = () => document.getElementById("cfBase") as HTMLInputElement;
    expect(base().value).toBe("https://generativelanguage.googleapis.com/v1beta/openai/");
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("Claude 系"));
    expect(base().value).toBe("https://opencode.ai/zen/go");
  });

  it("Gemini 选中时出现厂商级思考提示（不受思考开关影响）", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    expect(screen.queryByText(/Pro 系/)).toBeNull();
    fireEvent.click(screen.getByText("Gemini"));
    expect(screen.getByText(/Pro 系/)).toBeTruthy();
  });

  it("OpenAI 兼容引导收窄：不再含 Gemini 兼容层地址，保留手填 id 与反代指引", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    fireEvent.click(screen.getByText("OpenAI 兼容"));
    expect(screen.queryByText(/generativelanguage\.googleapis\.com/)).toBeNull();
    expect(screen.getByText(/反代\/转发服务地址/)).toBeTruthy();
    expect(screen.getByText(/手填模型 id/)).toBeTruthy();
  });
});

describe("ApiConfigForm 豆包方块（c-modelconfig-volc-doubao）", () => {
  it("官方页默认可见豆包（副标火山方舟）；中转页不可见", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    expect(screen.getByText("豆包")).toBeTruthy();
    expect(screen.getByText("火山方舟")).toBeTruthy();
    fireEvent.click(screen.getByText("中转 · 订阅制"));
    expect(screen.queryByText("豆包")).toBeNull();
  });

  it("选中豆包：Base URL/模型预填登记值（方舟地址＋lite 版本 id），接口格式锁 OpenAI", () => {
    render(<ApiConfigForm open onSubmit={vi.fn(async () => {})} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByText("豆包"));
    expect((document.getElementById("cfBase") as HTMLInputElement).value).toBe(
      "https://ark.cn-beijing.volces.com/api/v3",
    );
    expect((document.getElementById("cfModel") as HTMLInputElement).value).toBe(
      "doubao-seed-2-1-lite-260915",
    );
    expect(screen.getByText("OpenAI 格式").className).toContain("on");
    expect((screen.getByText("Anthropic 格式") as HTMLButtonElement).disabled).toBe(true);
  });

  it("编辑态回显「豆包 · 火山方舟」且不施加预填", () => {
    render(
      <ApiConfigForm
        open
        config={editCfg({ vendor: "doubao", base_url: "https://ark.cn-beijing.volces.com/api/v3" })}
        onSubmit={vi.fn(async () => {})}
        onCancel={vi.fn()}
      />,
    );
    expect(document.querySelector(".vfix")!.textContent).toContain("豆包 · 火山方舟");
    expect((document.getElementById("cfBase") as HTMLInputElement).value).toBe(
      "https://ark.cn-beijing.volces.com/api/v3",
    );
  });
});
