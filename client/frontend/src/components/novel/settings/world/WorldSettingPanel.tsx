import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import { Ico, P } from "@/components/icons";
import { api } from "@/lib/api";
import {
  type WorldAiField,
  type WorldFaction,
} from "@/lib/ai";
import { toast } from "@/lib/toast";
import { useDirtyState } from "@/hooks/useDirtyState";
import { FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { SettingSaveHandle } from "../FormField";
import { useChangeReceipt, type ChangeReceiptState } from "../ChangeReceipt";
import KvListEditor, { type KvRow } from "./KvListEditor";
import { visibleTarget, type VisibleFieldRegistry } from "@/lib/visibleFieldRegistry";
import { useAssistantPageBridge } from "@/lib/assistantSync/assistantPageBridge";

/** 契约 v2 形状（与后端 settings/world_model.py 逐字对应）。 */
export interface WorldData {
  no_power: boolean;
  stage: string;
  power: string;
  cost: string;
  history: KvRow[];
  factions: Array<{ name: string; note: string }>;
  constraints: KvRow[];
  extra: KvRow[];
}

const EMPTY: WorldData = {
  no_power: false,
  stage: "",
  power: "",
  cost: "",
  history: [],
  factions: [],
  constraints: [],
  extra: [],
};

const WORLD_ROW_CAPS: Record<string, number> = {
  history: 100,
  factions: 6,
  constraints: 10,
  extra: 50,
};

/** 现实向开关：与后端 _coerce_world_bool 同口径（中文「是/开」也是真）。 */
export function coerceWorldBool(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  return ["true", "1", "yes", "是", "开"].includes(String(value ?? "").trim().toLowerCase());
}

/** 助手可见写回：条目按 name/factions、key/其余去重追加，保留既有上限。 */
export function mergeWorldRows(
  field: "history" | "factions" | "constraints" | "extra",
  current: Array<Record<string, unknown>>,
  incoming: unknown[],
): Array<Record<string, unknown>> {
  const cap = WORLD_ROW_CAPS[field] ?? 50;
  const keyOf = (row: unknown): string => {
    if (!row || typeof row !== "object") return String(row ?? "").trim();
    const o = row as Record<string, unknown>;
    return String(field === "factions" ? o.name ?? "" : o.key ?? o.name ?? "").trim();
  };
  const normalize = (row: unknown): Record<string, unknown> | null => {
    if (typeof row === "string") {
      const text = row.trim();
      if (!text) return null;
      return field === "factions" ? { name: text, note: "" } : { key: text, value: "" };
    }
    if (!row || typeof row !== "object") return null;
    const o = row as Record<string, unknown>;
    if (field === "factions") {
      const name = String(o.name ?? o.key ?? "").trim();
      if (!name) return null;
      return { name, note: String(o.note ?? o.value ?? "").trim() };
    }
    const key = String(o.key ?? o.name ?? "").trim();
    if (!key) return null;
    const out: Record<string, unknown> = { key, value: String(o.value ?? o.note ?? "") };
    if (o.origin) out.origin = String(o.origin);
    return out;
  };
  const out = current.slice(0, cap).map((r) => ({ ...r }));
  const seen = new Set(out.map(keyOf).filter(Boolean));
  for (const row of incoming) {
    const next = normalize(row);
    if (!next) continue;
    const k = keyOf(next);
    if (!k || seen.has(k)) continue;
    out.push(next);
    seen.add(k);
    if (out.length >= cap) break;
  }
  return out;
}

const LOCK_SUGGESTS = [
  "能力上限",
  "不可推翻的事",
  "世人不知道的事",
  "世界何时毁灭",
  "感情底线",
  "真相唯一",
];
const EXTRA_SUGGESTS = [
  "族群与物种",
  "物品与信物",
  "能力与功法",
  "资源与货币",
  "社会与信仰",
  "地理与风物",
  "当前时间与局势",
  "语言与文字",
  "律法与刑罚",
  "节庆与民俗",
];
const HIST_SUGGESTS = ["大战与灾变", "旧仇恨", "未还的契约", "上古诅咒", "兴起与覆灭"];

/** 世界页格子次序——编号唯一出处；现实向收起「力量的代价」后后续格顺延，不跳号。 */
const WORLD_MOD_ORDER = ["世界舞台", "力量体系", "力量的代价", "势力", "世界铁律", "更多世界细节"];

/**
 * 格名 → 两位编号。收起的格（现实向查「力量的代价」）返回 "00"——
 * 该组合后端体检不会下发（CHECK_ITEMS_REAL 白名单），真出现即是可见的错号信号。
 */
const worldModNo = (name: string, noPower: boolean): string => {
  const order = noPower ? WORLD_MOD_ORDER.filter((n) => n !== "力量的代价") : WORLD_MOD_ORDER;
  return String(order.indexOf(name) + 1).padStart(2, "0");
};

function normalizeWorld(data: unknown): WorldData {
  const d = (data ?? {}) as Record<string, unknown>;
  const entries = (v: unknown): KvRow[] =>
    Array.isArray(v)
      ? v.map((e) => {
          const row: KvRow = {
            key: String((e as KvRow)?.key ?? ""),
            value: String((e as KvRow)?.value ?? ""),
          };
          // origin 是 lore 幂等键（(key, origin)），载入必须保留，否则整包保存会抹掉
          const origin = (e as KvRow)?.origin;
          if (origin) row.origin = String(origin);
          return row;
        })
      : [];
  const factions = (v: unknown): Array<{ name: string; note: string }> =>
    Array.isArray(v)
      ? v.map((f) => ({
          name: String((f as WorldFaction)?.name ?? ""),
          note: String((f as WorldFaction)?.note ?? ""),
        }))
      : [];
  return {
    no_power: Boolean(d.no_power),
    stage: String(d.stage ?? ""),
    power: String(d.power ?? ""),
    cost: String(d.cost ?? ""),
    history: entries(d.history),
    factions: factions(d.factions),
    constraints: entries(d.constraints),
    extra: entries(d.extra),
  };
}

const AI_CELL: Record<"stage" | "power" | "cost", string> = {
  stage: "世界舞台",
  power: "力量体系",
  cost: "力量的代价",
};

const WORLD_FIELD_LABEL: Record<string, string> = {
  stage: "世界舞台",
  power: "力量体系",
  cost: "力量的代价",
  no_power: "现实向",
  history: "历史与旧账",
  factions: "势力",
  constraints: "世界铁律",
  extra: "更多世界细节",
};

type WorldSinkKey = "stage" | "power" | "cost" | "factions" | "constraints";

export interface WorldPanelProps {
  projectId: string;
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant?: (message: string) => void;
  onDirtyChange?: (dirty: boolean) => void;
  onReceiptChange?: (r: ChangeReceiptState | null) => void;
  /** 体检修复行跳转出口：简介/题材的缺口要去对应面板补 */
  onGotoPanel?: (panel: "intro" | "genre") => void;
  /** 现实向开关状态上报（右栏力量两行随之退场） */
  onNoPowerChange?: (noPower: boolean) => void;
  /** 服务端写成功后，按当前可见面板播放字段填入动画（不再写库）。 */
  visibleRegistry?: VisibleFieldRegistry;
}

export interface WorldPanelHandle extends SettingSaveHandle {
  runAi: (key: WorldAiField | "check") => Promise<void>;
  clearAi: () => void;
}

const WorldSettingPanel = forwardRef<WorldPanelHandle, WorldPanelProps>(function WorldSettingPanel(
  { projectId, onAskAssistant, onDirtyChange, onReceiptChange, onNoPowerChange, visibleRegistry: visibleRegistryProp },
  ref,
) {
  const visibleRegistry =
    useAssistantPageBridge()?.visibleRegistry ?? visibleRegistryProp;
  const [world, setWorld] = useState<WorldData>(EMPTY);
  const [loading, setLoading] = useState(true);
  const [theme, setTheme] = useState<{ theme: string; sub: string } | null>(null);
  const { snapshotLoaded, markSaved, markDirty, getSnapshot } = useDirtyState(world, onDirtyChange);
  const { record } = useChangeReceipt(onReceiptChange);

  const dataRef = useRef(world);
  dataRef.current = world;

  // 现实向状态上报：右栏力量两行随之退场
  useEffect(() => {
    onNoPowerChange?.(world.no_power);
  }, [world.no_power, onNoPowerChange]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .get(`/novels/${projectId}/settings/world`)
      .then((d) => {
        if (!cancelled) {
          const v = normalizeWorld(d);
          setWorld(v);
          snapshotLoaded(v);
        }
      })
      .catch(() => setLoading(false))
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    api
      .get(`/novels/${projectId}/settings/genre`)
      .then((g) => {
        if (!cancelled) setTheme({ theme: String(g?.theme ?? ""), sub: String(g?.sub_genre ?? "") });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const patch = (p: Partial<WorldData>) => {
    setWorld((prev) => ({ ...prev, ...p }));
    markDirty();
  };

  /** 可见写回：同步写 state + ref。 */
  const writeFields = useCallback((next: Record<string, unknown>) => {
    const cast = next as Partial<WorldData>;
    dataRef.current = { ...dataRef.current, ...cast };
    setWorld((prev) => ({ ...prev, ...cast }));
  }, []);

  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      stage: { kind: "text", maxLen: 800 },
      power: { kind: "text", maxLen: 800 },
      cost: { kind: "text", maxLen: 800 },
      no_power: { kind: "enum" },
      history: { kind: "rows" },
      factions: { kind: "rows" },
      constraints: { kind: "rows" },
      extra: { kind: "rows" },
    },
    read: () => ({ ...dataRef.current }),
    write: writeFields,
    resetKey: projectId,
    isFieldDirty: (field) => {
      const snap = getSnapshot() as WorldData | null;
      if (!snap) return false;
      const key = field as keyof WorldData;
      return JSON.stringify(snap[key]) !== JSON.stringify(dataRef.current[key]);
    },
    resolveElement: (field) => document.querySelector(`[data-ai-field="${field}"]`),
  });

  const applyAssistantField = useCallback(
    async (field: string, value: unknown, meta?: { label?: string }) => {
      let next: Partial<WorldData> | null = null;
      if (field === "stage" || field === "power" || field === "cost") {
        const text = String(value ?? "");
        if (!text.trim()) return null;
        next = { [field]: text };
      } else if (field === "no_power") {
        next = { no_power: coerceWorldBool(value) };
      } else if (field in WORLD_ROW_CAPS) {
        if (!Array.isArray(value) || value.length === 0) return null;
        const key = field as "history" | "factions" | "constraints" | "extra";
        const merged = mergeWorldRows(
          key,
          dataRef.current[key] as Array<Record<string, unknown>>,
          value,
        );
        next = { [key]: merged } as Partial<WorldData>;
      }
      if (!next) return null;
      const label = WORLD_FIELD_LABEL[field] ?? field;
      try {
        return await applyPatchVisible(next as Record<string, unknown>, {
          label: meta?.label,
          receipt: `已写进「${label}」并保存。`,
          announce: `已写进${label}。`,
        });
      } catch (e) {
        if (e instanceof FieldNotVisibleError) return null;
        throw e;
      }
    },
    [applyPatchVisible],
  );

  useEffect(() => {
    if (!visibleRegistry) return;
    const fields = [
      "stage",
      "power",
      "cost",
      "no_power",
      "history",
      "factions",
      "constraints",
      "extra",
    ];
    const offs = fields.map((field) =>
      visibleRegistry.register(
        visibleTarget(projectId, "settings", "world", field),
        (value, meta) => applyAssistantField(field, value, meta),
      ),
    );
    return () => offs.forEach((off) => off());
  }, [visibleRegistry, projectId, applyAssistantField]);

  // ── 保存（gap3：确认前先落库；存草稿同一入口） ──────────────────────────
  const save = useCallback(async (): Promise<boolean> => {
    try {
      await api.put(`/novels/${projectId}/settings/world`, {
        ...dataRef.current,
        history: dataRef.current.history.filter((e) => e.key.trim() || e.value.trim()),
        factions: dataRef.current.factions.filter((f) => f.name.trim() || f.note.trim()),
        constraints: dataRef.current.constraints.filter((e) => e.key.trim() || e.value.trim()),
        extra: dataRef.current.extra.filter((e) => e.key.trim() || e.value.trim()),
      });
      markSaved();
      return true;
    } catch (e) {
      toast.error((e as Error).message || "保存失败");
      return false;
    }
  }, [projectId, markSaved]);

  // ── AI：生成/体检（右栏与格头快捷钮共用入口） ─────────────────────────
  /** 落格形状：铁律走 kv 条目、势力走 faction 行，其余一段话 */
  const SINK_TOPIC: Record<WorldSinkKey, string> = {
    stage: "世界舞台", power: "力量体系", cost: "力量的代价",
    factions: "势力", constraints: "世界铁律",
  };
  /** 检查项名 ← 生成行（AI 补采纳后回报告标注「已处理」，D6） */
  const currentTextOf = (key: WorldSinkKey, w: WorldData): string => {
    if (key === "factions") {
      return w.factions
        .filter((f) => f.name.trim() || f.note.trim())
        .map((f) => (f.note ? `${f.name}：${f.note}` : f.name))
        .join("\n");
    }
    if (key === "constraints") {
      return w.constraints
        .filter((c) => c.key.trim() || c.value.trim())
        .map((c) => (c.value ? `${c.key}：${c.value}` : c.key))
        .join("\n");
    }
    return w[key];
  };

  // 旧出卡弹窗与直调 REST 已退役：六页 AI 动作统一让助手办，产物卡在对话里过目/采纳。
  const runAi = async (key: WorldAiField | "check"): Promise<void> => {
    if (key === "check") {
      onAskAssistant?.("给世界观做一次一致性体检——对照简介、题材和已有设定点名冲突。");
      return;
    }
    const label = SINK_TOPIC[key as WorldSinkKey] ?? "";
    if (!label) return;
    const current = currentTextOf(key as WorldSinkKey, dataRef.current);
    const ctxText = current ? `（当前格底稿：${current.slice(0, 80)}）` : "";
    onAskAssistant?.(`帮我起草世界观的「${label}」要素候选。${ctxText}`);
  };

  useImperativeHandle(
    ref,
    () => ({
      save,
      markDirty,
      clearAi: () => undefined,
      runAi: (key) => runAi(key),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [save, runAi],
  );

  const noPower = world.no_power;

  if (loading) return <p className="opt">加载中…</p>;

  const toggleNoPower = () => {
    const next = !noPower;
    const apply = () => patch({ no_power: next });
    record(
      next ? "已切到现实向：力量两格收起" : "已恢复超自然力量两格",
      apply,
      // 撤销用纯回写：值回到快照后由 useDirtyState 重算脏标记（patch 会强制脏）
      () => setWorld((w) => ({ ...w, no_power: !next })),
    );
  };

  return (
    <div>
      {/* 01 世界舞台 */}
      <div className="mod" data-od-id="mod-base">
        <div className="mod-head">
          <span className="m-no">{worldModNo("世界舞台", noPower)}</span>
          <span className="m-name">世界舞台</span>
          <span className="m-why">这是什么世界：定时代、选形态、圈出主要地点</span>
        </div>
        <div className="inherit-line" data-od-id="theme-inherit">
          {theme && (theme.theme || theme.sub) ? (
            <>
              <span className="badge ok">题材已确认</span>
              <span>
                舞台底色＝<b>{theme.theme}{theme.sub ? ` · ${theme.sub}` : ""}</b>
                （跟题材走，这里不再重复问；要换去左树「题材」）
              </span>
            </>
          ) : (
            <>
              <span className="badge warn">题材未确认</span>
              <span>先去题材页选底色，也可以先写世界</span>
            </>
          )}
        </div>
        <div className="field">
          <label>
            你的世界长什么样？
            <span className="hint">名称、时代、形态、主要地点，一段话立住</span>
          </label>
          <textarea
            className="textarea"
            rows={3}
            data-ai-field="stage"
            data-od-id="stage-input"
            value={world.stage}
            maxLength={800}
            placeholder="例：云梁界，古典王朝的修仙世界——故事集中在南境：青梧宗、柳安坊市、闭生死关的落霞谷；北境只闻其名，暂不出场"
            onChange={(e) => patch({ stage: e.target.value })}
          />
        </div>
        {/* AI 建议在弹窗出卡过目（c-settings-ai-confirm-modal） */}
      </div>

      {/* 02 力量体系 */}
      <div className="mod" data-od-id="mod-power">
        <div className="mod-head">
          <span className="m-no">{worldModNo("力量体系", noPower)}</span>
          <span className="m-name">力量体系</span>
          <span className="m-why">力量叫什么、分几级、怎么获得——上限要写死</span>
        </div>
        <div className="pwr-switch" data-od-id="no-power-switch" data-ai-field="no_power">
          <button
            className="switch-btn"
            type="button"
            role="switch"
            aria-checked={noPower}
            data-od-id="no-power-btn"
            onClick={toggleNoPower}
          >
            <span className="sw-track"><span className="sw-knob" /></span>
            <span className="sw-label">本书没有超自然力量（现实向）</span>
          </button>
          <span className="opt">开了之后力量两格收起，物理与法律规则在「更多世界细节」里补</span>
        </div>
        {!noPower && (
          <div className="field">
            <label>
              力量从哪来、分几级、上限在哪？
              <span className="hint">每级写边界，最强者尤其要写</span>
            </label>
            <textarea
              className="textarea"
              rows={3}
              data-ai-field="power"
              data-od-id="power-text"
              value={world.power}
              maxLength={800}
              placeholder="例：灵力——修为靠功法传承，天生灵根者入门快；练气到元婴共九境，金丹可毁山、不可灭城，元婴全书不出三人"
              onChange={(e) => patch({ power: e.target.value })}
            />
          </div>
        )}
        {noPower && (
          <p className="opt">现实向 · 无超自然力量——物理与法律规则在「更多世界细节」里补即可。</p>
        )}
      </div>

      {/* 03 力量的代价 */}
      {!noPower && (
        <div className="mod" data-od-id="mod-cost">
          <div className="mod-head">
            <span className="m-no">{worldModNo("力量的代价", noPower)}</span>
            <span className="m-name">力量的代价</span>
            <span className="m-why">用它要付什么：消耗、副作用、冷却、弱点</span>
          </div>
          <div className="field">
            <label>
              用它要付什么？有什么绝对不能碰的？
              <span className="hint">反例：一念毁城无消耗，冲突没得写；正例：改写他人记忆，代价是丢一段自己的</span>
            </label>
            <textarea
              className="textarea"
              rows={3}
              data-ai-field="cost"
              data-od-id="cost-input"
              value={world.cost}
              maxLength={800}
              placeholder="例：那双看穿修为漏洞的眼，每用一次自瞎一日，连用三次永久丢一段记忆；强行冲境会走火入魔，灵力枯竭仍施法，燃的是寿数"
              onChange={(e) => patch({ cost: e.target.value })}
            />
          </div>
        </div>
      )}

      {/* 04 势力 */}
      <div className="mod" data-od-id="mod-faction">
        <div className="mod-head">
          <span className="m-no">{worldModNo("势力", noPower)}</span>
          <span className="m-name">势力</span>
          <span className="m-why">谁和谁在争：先立两三个，各自想要什么、是敌是友</span>
        </div>
        <div className="fac-list" data-ai-field="factions">
          {world.factions.map((f, i) => (
            <div className="fac-row" key={i}>
              <input
                className="input fac-name"
                value={f.name}
                maxLength={20}
                placeholder="例：丹阁"
                onChange={(e) => {
                  const next = [...world.factions];
                  next[i] = { ...next[i], name: e.target.value };
                  patch({ factions: next });
                }}
              />
              <input
                className="input fac-goal"
                value={f.note}
                maxLength={200}
                placeholder="例：要为残卷讨一个说法，与青梧宗敌对"
                onChange={(e) => {
                  const next = [...world.factions];
                  next[i] = { ...next[i], note: e.target.value };
                  patch({ factions: next });
                }}
              />
              <button
                className="icon-btn"
                type="button"
                title="删除本行"
                aria-label="删除本行"
                onClick={() => patch({ factions: world.factions.filter((_, j) => j !== i) })}
              >
                <Ico d={P.trash} sw={1.7} />
              </button>
            </div>
          ))}
          {world.factions.length < 6 && (
            <button
              className="text-btn"
              type="button"
              data-od-id="fac-add"
              onClick={() => patch({ factions: [...world.factions, { name: "", note: "" }] })}
            >
              <Ico d={P.plus} sw={2} size={13} /> 加一个势力
            </button>
          )}
          {world.factions.length >= 4 && (
            <p className="opt">势力越多，冲突越难聚焦，建议 2-3 个。</p>
          )}
        </div>
      </div>

      {/* 05 世界铁律 */}
      <div className="mod" data-od-id="mod-lock" data-ai-field="constraints">
        <div className="mod-head">
          <span className="m-no">{worldModNo("世界铁律", noPower)}</span>
          <span className="m-name">世界铁律</span>
          <span className="m-why">不许破的硬边界——想到哪条写哪条，也可以自己加</span>
        </div>
        <KvListEditor
          rows={world.constraints}
          onChange={(rows) => patch({ constraints: rows })}
          suggests={LOCK_SUGGESTS}
          keyPlaceholder="铁律名（≤10字）"
          valuePlaceholder="例：元婴老祖能移山填海，不能起死回生"
          addLabel="加一条铁律"
          maxItems={10}
        />
        <p className="lock-note">确认后，写章 prompt 会逐条带上这些锁；体检也逐条对照。</p>
      </div>

      {/* 06 更多世界细节（可后补，折叠组） */}
      <details className="cfg" data-od-id="mod-extra">
        <summary>
          {worldModNo("更多世界细节", noPower)} 更多世界细节
          <span className="tag">可后补</span>
          <span className="chint">常用名目点一下就加一条，也能自己起名目——随归档持续生长</span>
          <svg className="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="13" height="13"><path d="m6 9 6 6 6-6" /></svg>
        </summary>
        <div className="inner">
          <div className="field" style={{ marginBottom: 12 }} data-ai-field="history">
            <label>
              历史与旧账
              <span className="hint">「世界至今」活账本——创建期可空；写作期归档后 AI 在「操作」页签给出世界要素建议，逐条采纳</span>
            </label>
            <KvListEditor
              rows={world.history}
              onChange={(rows) => patch({ history: rows })}
              suggests={HIST_SUGGESTS}
              keyPlaceholder="事件名（如：丹阁大火）"
              valuePlaceholder="时间 + 经过 + 留下的后果"
              addLabel="加一条大事"
              maxItems={100}
              rowOdId="hist-row"
            />
          </div>
          <div className="field" data-ai-field="extra">
            <label>
              更多名目<span className="hint">只挑剧情会用到的，其余不写</span>
            </label>
            <KvListEditor
              rows={world.extra}
              onChange={(rows) => patch({ extra: rows })}
              suggests={EXTRA_SUGGESTS}
              addLabel="加一条"
              maxItems={50}
              rowOdId="extra-row"
            />
          </div>
        </div>
      </details>

    </div>
  );
});

export default WorldSettingPanel;
