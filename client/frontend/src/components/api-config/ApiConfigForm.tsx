import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ApiConfig, ApiFormat, ThinkingEffort } from "../../types/api-config";
import Modal from "../design/Modal";
import { Ico, P } from "../icons";
import { FORMAT_PLACEHOLDER, VENDOR_FORMAT_LOCK, VENDOR_TABS, VENDORS, VENDOR_LABELS, VendorGlyph, type VendorTab } from "./ProviderIcon";
import {
  applyPreset,
  defaultModelOutputTokens,
  defaultsFor,
  MODEL_OUTPUT_MAX,
  MODEL_OUTPUT_MIN,
  type PrefillFields,
} from "./vendorDefaults";
import { placePanel, type PanelPlacement } from "../../lib/panelAnchor";
import { useEnsureModelsFresh } from "../../lib/modelCatalog";

interface ApiConfigFormProps {
  open: boolean;
  config?: ApiConfig | null; // 有值 = 编辑态
  onSubmit: (data: ApiConfigFormData) => Promise<void>;
  onCancel: () => void;
  onTest?: (data: ApiConfigFormData) => Promise<{
    ok: boolean;
    status: string;
    error?: string;
    note?: string;
    models?: string[];
  }>;
  /** 只拉清单轻探针（c-api-config-auto-models）：Key 失焦/参数变更时自动拉模型清单。 */
  onFetchModels?: (data: {
    vendor_id: string;
    base_url: string;
    api_key: string;
    api_format: ApiFormat;
  }) => Promise<{
    ok: boolean;
    status?: string;
    models?: string[] | null;
    candidates?: string[];
    note?: string;
    error?: string;
  }>;
  /** 已存密钥轻探针（c-model-list-auto-refresh）：编辑态 Key 未重填时
   *  「获取模型」/清单失败重试走这里——后端用落库密钥拉清单（零生成调用）。 */
  onRefreshStoredModels?: () => Promise<{
    ok: boolean;
    status?: string;
    models?: string[] | null;
    candidates?: string[];
    note?: string;
    error?: string;
  }>;
  /** 打开配置指南（c-modelconfig-help-guide）：vgrid 下引导行点击时回调；
   *  未传不渲染引导行（编辑态由页面侧不传即隐）。 */
  onOpenGuide?: () => void;
  /** 供应商选中上报（c-modelconfig-help-guide）：页面侧据此定位指南页签。 */
  onVendorChange?: (vendorId: string) => void;
}

export interface ApiConfigFormData {
  name: string;
  vendor_id: string;
  base_url: string;
  model: string;
  api_key: string;
  api_format: ApiFormat;
  thinking_enabled: boolean;
  thinking_effort: ThinkingEffort;
  /** 模型级输出上限（c-modelconfig-max-output）：model id → tokens */
  model_output_limits: Record<string, number>;
}

/** 思考强度档位（c-thinking-config 拍板）：文案照 GLM 文档（low 轻度/high 增强/max 深度）。 */
const THINKING_EFFORTS: Array<{ value: ThinkingEffort; label: string }> = [
  { value: "low", label: "低 low" },
  { value: "high", label: "高 high" },
  { value: "max", label: "深 max" },
];

/** 添加/编辑配置弹窗（model-config.html modalConfig 原样：520px（ADJUSTMENTS 登记加宽）、vgrid 供应商格、编辑态 vfix） */
export function ApiConfigForm({ open, config, onSubmit, onCancel, onTest, onFetchModels, onRefreshStoredModels, onOpenGuide, onVendorChange }: ApiConfigFormProps) {
  const isEdit = !!config;
  // 打开编辑弹窗即后台保鲜（服务端 TTL 内不出网）：清单在用户点开选择前已更新
  useEnsureModelsFresh(open && isEdit);
  const [name, setName] = useState(config?.name || "");
  const [vendorId, setVendorId] = useState(config?.vendor || "");
  const [apiFormat, setApiFormat] = useState<ApiFormat>(config?.api_format || "openai");
  // 供应商分组页签（c-modelconfig-gemini-go）：切页仅改可见方块集，不清已选/已填（spec「切页不清已选」）
  const [vendorTab, setVendorTab] = useState<VendorTab>("official");
  // 思考参数（c-thinking-config）：默认关/low＝现状语义；编辑态回读已存值
  const [thinkingEnabled, setThinkingEnabled] = useState(config?.thinking_enabled ?? false);
  const [thinkingEffort, setThinkingEffort] = useState<ThinkingEffort>(config?.thinking_effort ?? "low");
  // 模型级输出上限（c-modelconfig-max-output）：属性属于模型；当前输入框展示
  // 「当前选中模型」的值，切换模型切换到该模型自己的值。
  const initialModel = config?.models?.[0] ?? "";
  const initialModelLimits = config?.model_output_limits ?? {};
  const initialModelDefaults = config?.model_output_defaults ?? {};
  // 只存显式覆盖；默认值面单独放 ref，供展示/回落/判断「是否等于默认」。
  const modelOutputLimitsRef = useRef<Record<string, number>>(initialModelLimits);
  const modelOutputDefaultsRef = useRef<Record<string, number>>(initialModelDefaults);
  const [maxOutputTokens, setMaxOutputTokens] = useState(
    initialModel
      ? String(
          initialModelLimits[initialModel] ??
            initialModelDefaults[initialModel] ??
            defaultModelOutputTokens(config?.vendor ?? "", initialModel),
        )
      : "",
  );
  const [baseUrl, setBaseUrl] = useState(config?.base_url || "");
  // 编辑态模型选择位（修复「编辑页没有模型可选、测试连接却要用模型」）：
  // 初值＝已存 models 首项（＝该配置已选模型/探针优先模型），清单种子＝已存 models
  const [modelName, setModelName] = useState(config?.models?.[0] ?? "");
  // 已选模型（打开时的种子/弹层里的选择）：清单刷新后据此判断「已不在最新清单」。
  // 输入框同时是搜索框，不能拿实时输入值判——打字打到一半会误报。
  const [seedModel, setSeedModel] = useState(config?.models?.[0] ?? "");
  const [apiKey, setApiKey] = useState("");
  // 模型清单自动拉取（c-api-config-auto-models）
  const [modelList, setModelList] = useState<string[]>(config?.models ?? []);
  const [modelCandidates, setModelCandidates] = useState<string[]>([]);
  const [modelNote, setModelNote] = useState<string | null>(null);
  // 清单来源：true＝轻探针/测试拉回（「已拉到 N 个模型」）；false＝编辑态已存清单种子（「已存 N 个模型」）
  const [listFresh, setListFresh] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [fetchErr, setFetchErr] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  // 当前已应用的预填值（手改判定基准）
  const lastPresetRef = useRef<PrefillFields | null>(null);
  // 用户手选/手填标记：自动默认选中（清单首项）不覆盖手选值。
  // 编辑态种子值＝已存已选模型，视同手选（不被拉取/测试的默认选中覆盖）
  const modelPickedRef = useRef(!!config?.models?.[0]);
  // 模型值镜像（评审 P0：applyAutoSelect 的守卫在 await 恢复后读到的是过期闭包 state，
  // 在途响应会覆盖用户刚手填的值——守卫一律读 ref）
  const modelNameRef = useRef(config?.models?.[0] ?? "");
  // 在途请求去重：序号丢弃过期响应（参数已变的旧响应不落地）
  const fetchSeqRef = useRef(0);
  // 最近一次成功拉取的参数指纹：同参数重复触发（如再次失焦）不重拉
  const lastFetchRef = useRef("");
  // 弹层 portal 节点（评审 P1：Modal 的 .mcard overflow 会裁剪卡内浮层，照 Modal 自身
  // 先例 portal 到 body；滚动/resize 重锚，外点用 pointerdown 关）
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [panelPos, setPanelPos] = useState<PanelPlacement | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  /** 模型值单一写口：state 与 ref 镜像同步（异步回调里守卫/判定读 ref 不踩闭包过期值）。 */
  const setModel = (v: string) => {
    modelNameRef.current = v;
    setModelName(v);
  };

  /** 当前模型的默认值：后端下发的默认面 > 前端静态登记表。 */
  const defaultLimitFor = (model: string, provider = vendorId) =>
    modelOutputDefaultsRef.current[model] ??
    defaultModelOutputTokens(provider, model);

  /** 切换模型时把输入框切到该模型自己的输出上限（显式值 > 默认值）。 */
  const loadModelLimit = (model: string, provider = vendorId) => {
    const key = model.trim();
    if (!key) {
      setMaxOutputTokens("");
      return;
    }
    const value = modelOutputLimitsRef.current[key] ?? defaultLimitFor(key, provider);
    setMaxOutputTokens(value ? String(value) : "");
  };

  /** 提交/试连取覆盖 map：只保留与默认不同的显式值。 */
  const collectModelOutputLimits = () => {
    const limits = { ...modelOutputLimitsRef.current };
    const key = modelNameRef.current.trim();
    if (!key) return limits;
    const raw = maxOutputTokens.trim();
    if (!raw) {
      delete limits[key];
      return limits;
    }
    const n = Number(raw);
    if (Number.isInteger(n) && n >= MODEL_OUTPUT_MIN && n <= MODEL_OUTPUT_MAX) {
      // 等于默认＝不覆盖（否则一次保存会把默认值固化，后续默认调整不再生效）
      if (n === defaultLimitFor(key)) {
        delete limits[key];
      } else {
        limits[key] = n;
      }
    }
    return limits;
  };

  // 弹窗常挂载（Modal 退场动画需要），切换编辑目标/重开新建时在渲染期重置表单
  const formKey = config?.id ?? "new";
  const [trackedKey, setTrackedKey] = useState(formKey);
  if (formKey !== trackedKey) {
    setTrackedKey(formKey);
    setName(config?.name || "");
    setVendorId(config?.vendor || "");
    setApiFormat(config?.api_format || "openai");
    setVendorTab("official");
    setThinkingEnabled(config?.thinking_enabled ?? false);
    setThinkingEffort(config?.thinking_effort ?? "low");
    modelOutputLimitsRef.current = config?.model_output_limits ?? {};
    modelOutputDefaultsRef.current = config?.model_output_defaults ?? {};
    setBaseUrl(config?.base_url || "");
    setModel(config?.models?.[0] ?? "");
    loadModelLimit(config?.models?.[0] ?? "", config?.vendor || "");
    setSeedModel(config?.models?.[0] ?? "");
    setApiKey("");
    setError(null);
    setTestResult(null);
    lastPresetRef.current = null;
    setModelList(config?.models ?? []);
    setModelCandidates([]);
    setModelNote(null);
    setListFresh(false);
    setFetchErr(null);
    setFetching(false);
    setPickerOpen(false);
    setPanelPos(null);
    modelPickedRef.current = !!config?.models?.[0]; // 种子值视同手选，不被默认选中覆盖
    fetchSeqRef.current += 1; // 在途响应作废
    lastFetchRef.current = ""; // 拉取指纹随表单重置
  }

  // 后台保鲜把新清单写进 store → 页面同步编辑目标 → 这里就地刷新可选清单；
  // 已选模型名不动（只换选项，用户的选择不被覆盖）
  const configModelsKey = (config?.models ?? []).join("|");
  useEffect(() => {
    if (!isEdit) return;
    setModelList(config?.models ?? []);
  }, [configModelsKey, isEdit]);

  // 接口格式锁定矩阵：单格式厂商锁定（openai/anthropic/ollama），双格式可切换
  const formatLock = VENDOR_FORMAT_LOCK[vendorId as keyof typeof VENDOR_FORMAT_LOCK];

  // 2026-10-05 拍板：选已知供应商预填 Base URL＋模型名称（空或仍为预填值才覆盖、
  // 手改不劫持）；登记值见 vendorDefaults（取代 09-06「URL 不预填」）
  // 2026-10-07：模型值参与覆盖判定的只有手选/手填值——自动拉取默认选中的值（清单首项）
  // 不算手改，切供应商时随之更新（modelPickedRef 区分）
  const prefillTo = (vendor: string, fmt: ApiFormat) => {
    const next = defaultsFor(vendor, fmt);
    const out = applyPreset(
      { base_url: baseUrl.trim(), model: modelPickedRef.current ? modelNameRef.current.trim() : "" },
      lastPresetRef.current,
      next,
    );
    setBaseUrl(out.base_url);
    setModel(out.model);
    loadModelLimit(out.model, vendor);
    lastPresetRef.current = next;
    return out;
  };

  /** 默认选中（2026-10-07 二次拍板「默认选第一个就好，不评估价值」）：清单首项，
   *  登记默认模型不优先（预填值只作清单到位前的初值）。手选/手填（非空）不覆盖——
   *  守卫读 modelNameRef（评审 P0：读闭包 state 会在途覆盖用户刚手填的值）。 */
  const applyAutoSelect = (models: string[]) => {
    if (models.length === 0) return;
    if (modelPickedRef.current && modelNameRef.current.trim()) return;
    setModel(models[0]);
    loadModelLimit(models[0]);
  };

  /** 清单响应落地（raw 轻探针与已存密钥轻探针共用）：成功刷新清单/候选/说明，
   *  失败只记错误（重试口见 mp-retry）；默认选中仍受「手选值不覆盖」守卫。 */
  const applyModelsOutcome = (r: {
    ok: boolean;
    models?: string[] | null;
    candidates?: string[];
    note?: string;
    error?: string;
  }) => {
    if (r.ok) {
      const models = r.models ?? [];
      setModelList(models);
      setModelCandidates(r.candidates ?? []);
      setModelNote(r.note ?? null);
      setListFresh(true);
      applyAutoSelect(models);
      return;
    }
    setFetchErr(r.error || "模型清单获取失败");
  };

  /** 只拉清单轻探针（raw 路）：precondition 不满足时静默跳过；同参数成功后不重复拉
   *  （force 重拉）。编辑态只在重填了 Key（或 Ollama 免 Key）时走这里——未重填 Key 的
   *  编辑态由已存密钥轻探针承接（见 runStoredRefresh）。 */
  const runFetchModels = async (
    params: { vendor_id: string; base_url: string; api_key: string; api_format: ApiFormat },
    opts?: { force?: boolean },
  ) => {
    if (!onFetchModels) return;
    if (!params.vendor_id || !params.base_url.trim()) return;
    /* v8 ignore start -- 防御分支：调用点（失焦/切换）均已前置校验，非 ollama 且空 Key 到不了这里 */
    if (params.vendor_id !== "ollama" && !params.api_key.trim()) return;
    /* v8 ignore stop */
    const fp = `${params.vendor_id}|${params.base_url.trim()}|${params.api_key}|${params.api_format}`;
    if (!opts?.force && fp === lastFetchRef.current) return;
    lastFetchRef.current = fp;
    const seq = ++fetchSeqRef.current;
    setFetching(true);
    setFetchErr(null);
    try {
      const r = await onFetchModels(params);
      if (seq !== fetchSeqRef.current) return; // 过期响应：参数已变，丢弃
      if (!r.ok) lastFetchRef.current = ""; // 失败允许原参数重试
      applyModelsOutcome(r);
    } catch {
      if (seq !== fetchSeqRef.current) return;
      lastFetchRef.current = "";
      setFetchErr("模型清单获取失败");
    } finally {
      if (seq === fetchSeqRef.current) setFetching(false);
    }
  };

  /** 已存密钥轻探针（c-model-list-auto-refresh）：编辑态 Key 未重填时的
   *  「获取模型」出口——后端用落库密钥拉清单（零生成调用）。
   *  与 raw 路共用序号作废与结果落地；不写拉取指纹（供应商/地址/格式未变，
   *  后续重填 Key 时按新 Key 走 raw 路另计）。 */
  const runStoredRefresh = async () => {
    if (!onRefreshStoredModels) return;
    const seq = ++fetchSeqRef.current;
    setFetching(true);
    setFetchErr(null);
    try {
      const r = await onRefreshStoredModels();
      if (seq !== fetchSeqRef.current) return; // 过期响应：参数已变，丢弃
      if (!r.ok) lastFetchRef.current = ""; // 失败后允许同 Key 的 raw 路重拉
      applyModelsOutcome(r);
    } catch {
      if (seq !== fetchSeqRef.current) return;
      lastFetchRef.current = "";
      setFetchErr("模型清单获取失败");
    } finally {
      if (seq === fetchSeqRef.current) setFetching(false);
    }
  };

  /** 供应商/格式切换：旧端点的清单/候选/说明全部作废（含在途响应——评审 P1：
   *  只清 state 不作废在途请求，旧供应商的响应会在无新请求顶替时照常落地）；
   *  拉取指纹一并作废——切回同参数供应商时清单已被清空，须重拉而不是被指纹挡掉。 */
  const invalidateModelList = () => {
    setModelList([]);
    setModelCandidates([]);
    setModelNote(null);
    setFetchErr(null);
    setFetching(false); // 在途请求被作废后无人清 fetching（评审整改补），就地复位
    lastFetchRef.current = "";
    fetchSeqRef.current += 1; // 在途旧响应作废
  };

  const curFetchParams = () => ({
    vendor_id: vendorId,
    base_url: baseUrl.trim(),
    api_key: apiKey,
    api_format: apiFormat,
  });

  /** 「获取模型」按钮可用性＝轻探针前置条件（未就绪禁用，不点了才静默跳过）。
   *  编辑态 Key 未重填时走「已存密钥轻探针」（页面提供 onRefreshStoredModels 即可用——
   *  c-model-list-auto-refresh：新模型上线后不必重敲 Key 才能刷新清单）。
   *  该端点只用落库的连接参数：表单改了 Base URL / 接口格式（未保存）时清单会与
   *  当前填写值错位，故只在「连接参数字面未改」时放开，与「未重敲 Key 试连走已存
   *  配置」同口径；改了参数要拿新端点清单仍须重填 Key（raw 路）。 */
  const storedRefreshAvailable =
    isEdit &&
    !apiKey.trim() &&
    !!onRefreshStoredModels &&
    baseUrl.trim() === (config?.base_url ?? "").trim() &&
    apiFormat === (config?.api_format ?? "openai");
  const canFetchModels =
    !!vendorId &&
    !!baseUrl.trim() &&
    (vendorId === "ollama" || !!apiKey.trim() || storedRefreshAvailable);

  /** 清单重拉分流：编辑态未重填 Key → 已存密钥轻探针；其余 → raw 轻探针。
   *  「获取模型」显式点击与失败重试共用（force 语义只对 raw 路有意义）。 */
  const refetchModels = () => {
    if (fetching) return;
    if (storedRefreshAvailable) {
      void runStoredRefresh();
      return;
    }
    void runFetchModels(curFetchParams(), { force: true });
  };

  /** 显式触发口（2026-10-08 拍板）：点击强拉清单（同参数也重拉）＋展开选择器弹层——
   *  下拉正对「模型名称」框，不依赖失焦自动拉取也能拿到清单。 */
  const handleFetchModelsClick = () => {
    /* v8 ignore start -- 防御分支：按钮在未就绪/在途时已 disabled，真实点击到不了这里 */
    if (!canFetchModels || fetching) return;
    /* v8 ignore stop */
    setPickerOpen(true);
    refetchModels();
  };

  const handleVendorSelect = (id: string) => {
    /* v8 ignore start -- 防御分支：编辑态不渲染 .vgrid（改渲染 .vfix），无触发路径 */
    if (isEdit) return;
    /* v8 ignore stop */
    setVendorId(id);
    setError(null); // 改连接相关输入即清过期保存错误（c-api-config-save-gate）
    onVendorChange?.(id); // 指南页签定位（c-modelconfig-help-guide）
    const lock = VENDOR_FORMAT_LOCK[id as keyof typeof VENDOR_FORMAT_LOCK];
    const fmt = lock ?? apiFormat;
    if (lock) setApiFormat(lock);
    setTestResult(null);
    invalidateModelList();
    const out = prefillTo(id, fmt);
    // Key 已填（或 ollama 免 Key）即按新供应商重拉清单（预填的 base 同步生效）
    if (apiKey.trim() || id === "ollama") {
      void runFetchModels({ vendor_id: id, base_url: out.base_url, api_key: apiKey, api_format: fmt });
    }
  };

  const handleFormatSelect = (fmt: ApiFormat) => {
    if (formatLock || fmt === apiFormat) return;
    setError(null); // 改连接相关输入即清过期保存错误
    setApiFormat(fmt);
    setTestResult(null);
    invalidateModelList();
    // 编辑态不施加供应商预填（沿用已存值）；新建按「供应商×格式」登记值预填
    const out = isEdit
      ? { base_url: baseUrl.trim(), model: modelNameRef.current.trim() }
      : prefillTo(vendorId, fmt);
    if (apiKey.trim() || vendorId === "ollama") {
      void runFetchModels({ vendor_id: vendorId, base_url: out.base_url, api_key: apiKey, api_format: fmt });
    }
  };

  const validate = (): string | null => {
    if (!name.trim()) return "请输入配置名称";
    if (!vendorId) return "请选择供应商";
    if (!baseUrl.trim()) return "请输入 Base URL";
    // 编辑态留空 = 保留当前密钥；Ollama 本地模型免 Key
    if (vendorId !== "ollama" && !isEdit && !apiKey.trim()) return "请输入 API Key";
    const maxOut = maxOutputTokens.trim();
    if (modelName.trim() && maxOut) {
      const n = Number(maxOut);
      if (!Number.isInteger(n) || n < MODEL_OUTPUT_MIN || n > MODEL_OUTPUT_MAX) {
        return `单次输出上限需为 ${MODEL_OUTPUT_MIN}–${MODEL_OUTPUT_MAX} 的整数`;
      }
    }
    return null;
  };

  const handleTest = async () => {
    const err = validate();
    setError(err);
    if (err || !onTest) return;
    setTesting(true);
    setTestResult(null);
    try {
      const r = await onTest({
        name: name.trim(),
        vendor_id: vendorId,
        base_url: baseUrl.trim(),
        model: modelName.trim(),
        api_key: apiKey,
        api_format: apiFormat,
        thinking_enabled: thinkingEnabled,
        thinking_effort: thinkingEffort,
        model_output_limits: collectModelOutputLimits(),
      });
      const noModels = r.ok && (r.models ?? []).length === 0 && !!r.note;
      setTestResult({
        ok: r.ok,
        message: r.ok ? (noModels ? r.note! : "连接正常") : r.error || "测试失败",
      });
      // 双保险：测试连接拉回的清单同步刷新选择器——失败信封也带清单（后端自恢复口径），
      // 连接失败但清单真实时仍更新选项让用户能改选；同时清旧失败态并写同参指纹（评审 P2）
      if ((r.models ?? []).length > 0) {
        setModelList(r.models!);
        setModelCandidates([]);
        setModelNote(null);
        setListFresh(true); // 测试拉回的清单＝新鲜来源
        setFetchErr(null);
        lastFetchRef.current = `${vendorId}|${baseUrl.trim()}|${apiKey}|${apiFormat}`;
        if (r.ok) applyAutoSelect(r.models!);
      }
    } catch {
      setTestResult({ ok: false, message: "测试请求失败" });
    } finally {
      setTesting(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const err = validate();
    setError(err);
    if (err) return;
    setSaving(true);
    try {
      await onSubmit({
        name: name.trim(),
        vendor_id: vendorId,
        base_url: baseUrl.trim(),
        model: modelName.trim(),
        api_key: apiKey,
        api_format: apiFormat,
        thinking_enabled: thinkingEnabled,
        thinking_effort: thinkingEffort,
        model_output_limits: collectModelOutputLimits(),
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const keyPlaceholder =
    vendorId === "ollama"
      ? "Ollama 不需要 API Key"
      : isEdit
        ? "留空则保留当前密钥"
        : "sk-...";

  // ── 模型选择器（组合框：输入框即搜索框；清单来自轻探针自动拉取） ──────────────
  const modelFilter = modelName.trim().toLowerCase();
  const filteredModels = modelList.filter((m) => m.toLowerCase().includes(modelFilter));

  const pickModel = (m: string) => {
    setModel(m);
    loadModelLimit(m);
    setSeedModel(m);
    modelPickedRef.current = true;
    setPickerOpen(false);
  };

  const onModelKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing) return; // IME 组合期方向键/Enter 归输入法选词（评审 P2）
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && !pickerOpen) {
      setPickerOpen(true);
      return;
    }
    if (!pickerOpen) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setCursor((c) => Math.min(c + 1, filteredModels.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setCursor((c) => Math.max(c - 1, 0));
    } else if (e.key === "Enter") {
      // 弹层开着且有可选项：Enter＝选中（吞掉，防止触发表单提交）；无匹配则放行为手填值。
      // cursor 钳位到过滤后区间（onChange 已重置，防越界兜底）
      const pick = filteredModels[Math.min(cursor, filteredModels.length - 1)];
      if (pick) {
        e.preventDefault();
        pickModel(pick);
      }
    } else if (e.key === "Escape") {
      // 只收弹层，不把整个表单弹窗一起关掉（Modal 在 window 上听 Esc——评审 P1）
      e.stopPropagation();
      setPickerOpen(false);
    }
  };

  const metaTone = fetching ? "" : fetchErr || (!modelList.length && modelNote) ? "warn" : modelList.length ? "ok" : "";
  const metaText = fetching
    ? "正在获取模型清单…"
    : fetchErr
      ? "清单获取失败"
      : modelList.length
        ? listFresh
          ? `已拉到 ${modelList.length} 个模型`
          : `已存 ${modelList.length} 个模型`
        : modelNote
          ? "无模型清单"
          : "";

  // 弹层定位（评审 P1：portal 出 .mcard 滚动容器后用 fixed 锚输入框矩形；随滚动/resize
  // 重锚。换算（大屏 zoom 折算＋放不下翻转/限高）走共享 placePanel——见 lib/panelAnchor.ts）
  useEffect(() => {
    if (!pickerOpen) return;
    const anchor = () => {
      const el = document.getElementById("cfModel");
      /* v8 ignore start -- 防御分支：卸载竞态下滚动回调时输入框已不在文档 */
      if (!el) return;
      /* v8 ignore stop */
      const r = el.getBoundingClientRect();
      setPanelPos(
        placePanel(
          { top: r.top, bottom: r.bottom, left: r.left, width: r.width },
          window.innerHeight,
        ),
      );
    };
    anchor();
    window.addEventListener("scroll", anchor, true);
    window.addEventListener("resize", anchor);
    return () => {
      window.removeEventListener("scroll", anchor, true);
      window.removeEventListener("resize", anchor);
    };
  }, [pickerOpen]);

  // 外点关闭：pointerdown 落在输入框与弹层之外即收起（点非聚焦区域不触发 blur，旧
  // relatedTarget 方案关不掉——评审 P1）；弹层内部 mousedown 已整体 preventDefault 不抢焦点
  useEffect(() => {
    if (!pickerOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (document.getElementById("cfModel")?.contains(t)) return;
      if (panelRef.current?.contains(t)) return;
      setPickerOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [pickerOpen]);

  return (
    <Modal
      open={open}
      onClose={onCancel}
      locked={saving}
      width={520}
      title={isEdit ? "编辑配置" : "添加 API Key"}
      footer={
        <>
          <button
            className="btn btn-secondary"
            type="button"
            onClick={handleTest}
            disabled={testing || saving}
          >
            {testing ? (
              <>
                <Ico d={P.spinner} sw={2.4} className="spin" />
                测试中…
              </>
            ) : (
              "测试连接"
            )}
          </button>
          <button className="btn btn-secondary" type="button" onClick={onCancel} disabled={saving}>
            取消
          </button>
          <button className="btn btn-primary" type="submit" form="api-config-form" disabled={saving}>
            {isEdit ? "保存" : "保存并测试连接"}
          </button>
        </>
      }
    >
      <form id="api-config-form" onSubmit={handleSubmit}>
        {error && <div className="ferr">{error}</div>}
        <div className="field">
          <label htmlFor="cfName">
            配置名称 <span className="req">*</span>
          </label>
          <input
            className="input"
            id="cfName"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如：主线 · OpenAI"
            maxLength={30}
            disabled={saving}
          />
        </div>
        <div className="field">
          <label>供应商</label>
          {!isEdit ? (
            <>
              <div className="seg vt-seg" role="group" aria-label="供应商分组">
                {VENDOR_TABS.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    className={vendorTab === t.id ? "on" : ""}
                    aria-pressed={vendorTab === t.id}
                    onClick={() => setVendorTab(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
              <div className="vgrid">
                {VENDORS.filter((v) => v.tab === vendorTab).map((v) => (
                  <button
                    key={v.id}
                    type="button"
                    className={"vbtn" + (vendorId === v.id ? " on" : "")}
                    aria-pressed={vendorId === v.id}
                    onClick={() => handleVendorSelect(v.id)}
                  >
                    <VendorGlyph vendor={v.id} />
                    <span>{v.label}</span>
                    {v.sub && <span className="vsub">{v.sub}</span>}
                    {v.badge && <i className="vbadge">{v.badge}</i>}
                  </button>
                ))}
              </div>
              {onOpenGuide && (
                <p className="cf-hint">
                  不知道怎么填？<button type="button" className="guide-link" onClick={onOpenGuide}>看三步配置指南</button>
                  ——领 Key → 贴 Key → 测试连接。
                </p>
              )}
            </>
          ) : (
            <div className="vfix">
              <VendorGlyph vendor={config!.vendor} />
              <span>{VENDOR_LABELS[config!.vendor]}</span>
            </div>
          )}
        </div>
        <div className="field">
          <div className="label-row">
            <label htmlFor="cfBase">
              Base URL <span className="req">*</span>
            </label>
            <div className={"seg" + (formatLock ? " lock" : "")} role="group" aria-label="接口格式">
              <button
                type="button"
                className={apiFormat === "openai" ? "on" : ""}
                disabled={!!formatLock && formatLock !== "openai"}
                aria-pressed={apiFormat === "openai"}
                onClick={() => handleFormatSelect("openai")}
              >
                OpenAI 格式
              </button>
              <button
                type="button"
                className={apiFormat === "anthropic" ? "on" : ""}
                disabled={!!formatLock && formatLock !== "anthropic"}
                aria-pressed={apiFormat === "anthropic"}
                onClick={() => handleFormatSelect("anthropic")}
              >
                Anthropic 格式
              </button>
            </div>
          </div>
          <input
            className="input mono"
            id="cfBase"
            value={baseUrl}
            onChange={(e) => { setError(null); setBaseUrl(e.target.value); }}
            onBlur={() => {
              // Base URL 敲定即拉清单（ollama 免 Key 的主触发点；其他供应商 Key 已填时同样生效）
              if (baseUrl.trim() && (vendorId === "ollama" || apiKey.trim())) {
                void runFetchModels(curFetchParams());
              }
            }}
            placeholder={FORMAT_PLACEHOLDER[apiFormat]}
            disabled={saving}
          />
          {/* Base URL 案例引导（2026-10-09 用户反馈：非标准接口要给「填到哪一截」的案例；
              文案与后端拼接规则同源——openai 拼 /chat/completions，anthropic 补 /v1 且误带剥除） */}
          {vendorId !== "ollama" && (
            <p className="cf-hint">
              {apiFormat === "openai" ? (
                <>
                  填到「域名＋版本段」为止：标准接口如{" "}
                  <code>https://api.deepseek.com/v1</code>，中转站/自建网关如{" "}
                  <code>https://你的中转域名/v1</code>；不要带{" "}
                  <code>/chat/completions</code>，系统自动拼接。
                </>
              ) : (
                <>
                  填到域名即可（系统自动补 <code>/v1</code>，误带{" "}
                  <code>/v1</code> 也会自动剥掉）：标准接口如{" "}
                  <code>https://api.anthropic.com</code>，中转站/自建网关如{" "}
                  <code>https://你的中转域名</code>。
                </>
              )}
            </p>
          )}
          {vendorId === "openai-compat" && (
            <p className="cf-hint">
              该类地址可能拉不到模型清单，手填模型 id 即可；国外厂商也可把 Base URL
              填成反代/转发服务地址（OpenAI、Anthropic 等按钮同样支持改地址指向反代）。
            </p>
          )}
        </div>
        <div className="field">
          <label htmlFor="cfKey">API Key</label>
          <input
            className="input mono"
            id="cfKey"
            type="password"
            autoComplete="off"
            value={apiKey}
            onChange={(e) => { setError(null); setApiKey(e.target.value); }}
            onBlur={() => {
              // Key 失焦且非空＝自动拉清单的主触发点（2026-10-07 拍板：配完 Key 自动弹清单；编辑态重填 Key 同样生效）
              if (vendorId !== "ollama" && apiKey.trim()) {
                void runFetchModels(curFetchParams());
              }
            }}
            placeholder={keyPlaceholder}
            disabled={saving || vendorId === "ollama"}
          />
          {isEdit && config?.api_key_masked && (
            <span className="alt">当前密钥：{config.api_key_masked}</span>
          )}
        </div>
        <div className="field">
          {/* 思考参数（c-thinking-config）：开＝thinking:enabled＋reasoning_effort；关＝disabled。
              强度档位在关闭时灰置（值保留，重开即还原）。 */}
          <div className="label-row">
            <label>思考模式</label>
            <div className="seg" role="group" aria-label="思考模式">
              <button
                type="button"
                className={thinkingEnabled ? "on" : ""}
                aria-pressed={thinkingEnabled}
                disabled={saving}
                onClick={() => { setError(null); setThinkingEnabled(true); }}
              >
                开启
              </button>
              <button
                type="button"
                className={!thinkingEnabled ? "on" : ""}
                aria-pressed={!thinkingEnabled}
                disabled={saving}
                onClick={() => { setError(null); setThinkingEnabled(false); }}
              >
                关闭
              </button>
            </div>
          </div>
          <div className="label-row">
            <label>思考强度</label>
            <div className={"seg" + (!thinkingEnabled ? " lock" : "")} role="group" aria-label="思考强度">
              {THINKING_EFFORTS.map((e) => (
                <button
                  key={e.value}
                  type="button"
                  className={thinkingEffort === e.value ? "on" : ""}
                  aria-pressed={thinkingEffort === e.value}
                  disabled={saving || !thinkingEnabled}
                  onClick={() => { setError(null); setThinkingEffort(e.value); }}
                >
                  {e.label}
                </button>
              ))}
            </div>
          </div>
          {vendorId === "gemini" && (
            <p className="cf-hint">部分型号（Pro 系）始终会思考，「关闭」只对 Flash 系生效。</p>
          )}
          {thinkingEnabled && (
            <p className="cf-hint">
              开启后模型先思考再作答，更慢、更耗 token；GLM-5.3 系列为强制思考模型，关闭会被端点拒绝。
            </p>
          )}
        </div>
        <div className="field">
          <div className="label-row">
            <label htmlFor="cfModel">模型名称</label>
            <div className="mp-fetchrow">
              {metaText && (
                <span className={"mp-meta" + (metaTone ? ` ${metaTone}` : "")}>{metaText}</span>
              )}
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleFetchModelsClick}
                disabled={!canFetchModels || fetching || saving}
                title={
                  canFetchModels
                    ? storedRefreshAvailable
                      ? "用已存 API Key 重新拉取清单"
                      : "重新拉取模型清单"
                    : isEdit
                      ? "重填 API Key 后可重新拉取清单"
                      : "先选供应商并填 Base URL 与 API Key"
                }
              >
                {fetching && <Ico d={P.spinner} sw={2.4} className="spin" />}
                获取模型
              </button>
            </div>
          </div>
          <div className="mp-wrap">
            <input
              className="input mono"
              id="cfModel"
              role="combobox"
              aria-expanded={pickerOpen}
              aria-controls="cf-model-list"
              aria-autocomplete="list"
              aria-activedescendant={pickerOpen && filteredModels.length ? `cf-model-opt-${cursor}` : undefined}
              autoComplete="off"
              spellCheck={false}
              value={modelName}
              onChange={(e) => {
                setModel(e.target.value);
                modelPickedRef.current = true; // 手填＝手选：默认选中不再覆盖
                setPickerOpen(true);
                setCursor(0);
              }}
              onFocus={() => setPickerOpen(true)}
              onBlur={() => loadModelLimit(modelNameRef.current)}
              onClick={() => setPickerOpen(true)} // 选中后焦点仍在输入框，再点可重开弹层（评审 P2）
              onKeyDown={onModelKeyDown}
              placeholder={
                vendorId === "ollama"
                  ? "选定后自动列出本地模型；也可手动输入"
                  : isEdit
                    ? "留空则保留当前模型；可从已存清单改选或手动输入"
                    : "填 Key 后自动获取清单；也可直接输入模型 id"
              }
              disabled={saving}
            />
            {fetchErr && !fetching && (
              <div className="mp-err" role="alert">
                <span>{fetchErr}</span>
                {/* 重试口只在「获取模型」本身可用时给：改了连接参数又清空 Key 后重试
                    无路可走，留着就是死按钮（错误文案照常显示，引导看按钮 title） */}
                {canFetchModels && (
                  <button
                    type="button"
                    className="mp-retry"
                    onClick={refetchModels}
                  >
                    重新拉取
                  </button>
                )}
              </div>
            )}
            {pickerOpen &&
              panelPos &&
              createPortal(
                <div
                  className="mp-panel"
                  id="cf-model-list"
                  role="listbox"
                  aria-label="模型清单"
                  ref={panelRef}
                  style={{ position: "fixed", top: panelPos.top, bottom: panelPos.bottom, left: panelPos.left, width: panelPos.width, maxHeight: panelPos.maxHeight, zIndex: 70 }}
                  onMouseDown={(e) => e.preventDefault()} // 滚动条/说明区拖点不抢焦点不误关（评审 P1）
                >
                  {modelNote && <div className="mp-note">{modelNote}</div>}
                  {isEdit && seedModel && modelList.length > 0 && !modelList.includes(seedModel) && (
                    <div className="mp-note" data-testid="cf-model-stale">
                      当前选择「{seedModel}」已不在最新清单
                    </div>
                  )}
                  {modelCandidates.length > 0 && (
                    <div className="mp-chips">
                      {modelCandidates.map((c) => (
                        <button
                          key={c}
                          type="button"
                          className="mp-cap"
                          tabIndex={-1}
                          onClick={() => pickModel(c)}
                        >
                          {c}
                        </button>
                      ))}
                    </div>
                  )}
                  {fetching && <div className="mp-empty">正在获取模型清单…</div>}
                  {!fetching && filteredModels.length === 0 && (
                    <div className="mp-empty">
                      {modelList.length > 0
                        ? "没有匹配的模型 id，换个词试试"
                        : fetchErr
                          ? "清单拉取失败——可手填模型 id，或点「重新拉取」"
                          : modelNote
                            ? "暂无模型清单——可手动填模型 id（说明见上）"
                            : isEdit
                              ? "暂无已存模型清单——可手动填模型 id"
                              : "暂无模型清单——填好 Key 后自动获取"}
                    </div>
                  )}
                  {!fetching && filteredModels.length > 0 && (
                    <ul className="mp-list">
                      {filteredModels.map((m, i) => (
                        <li key={m}>
                          <button
                            type="button"
                            role="option"
                            id={`cf-model-opt-${i}`}
                            aria-selected={m === modelName}
                            tabIndex={-1}
                            className={"mp-item" + (i === cursor ? " cur" : "") + (m === modelName ? " on" : "")}
                            onMouseEnter={() => setCursor(i)}
                            onClick={() => pickModel(m)}
                          >
                            {m}
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>,
                document.body,
              )}
          </div>
        </div>
        <div className="field">
          <label htmlFor="cfMaxOutput">当前模型的输出上限（max_tokens）</label>
          <input
            className="input mono"
            id="cfMaxOutput"
            type="number"
            min={MODEL_OUTPUT_MIN}
            max={MODEL_OUTPUT_MAX}
            step={1024}
            inputMode="numeric"
            value={maxOutputTokens}
            onChange={(e) => {
              setError(null);
              const raw = e.target.value;
              setMaxOutputTokens(raw);
              const key = modelNameRef.current.trim();
              if (!key) return;
              const next = { ...modelOutputLimitsRef.current };
              if (!raw.trim()) {
                delete next[key];
              } else {
                const n = Number(raw);
                if (
                  !Number.isInteger(n) ||
                  n < MODEL_OUTPUT_MIN ||
                  n > MODEL_OUTPUT_MAX
                ) {
                  return; // 非法值不落 map，交给提交校验
                }
                // 等于默认＝不覆盖（避免把默认值固化成显式值）
                if (n === defaultLimitFor(key)) {
                  delete next[key];
                } else {
                  next[key] = n;
                }
              }
              modelOutputLimitsRef.current = next;
            }}
            placeholder="留空＝该模型默认"
            disabled={saving || !modelName.trim()}
          />
          <p className="cf-hint">
            这是当前模型「{modelName.trim() || "未选"}」的属性；切换模型会切到它自己的上限。正文
            max_tokens＝思考＋正文合计，留空＝正文安全默认 32768；官方最大值（如
            DeepSeek 393216 / GLM 131072）可按模型手填。
          </p>
        </div>
        {testResult && (
          <div className={"tresult " + (testResult.ok ? "ok" : "bad")}>{testResult.message}</div>
        )}
      </form>
    </Modal>
  );
}
