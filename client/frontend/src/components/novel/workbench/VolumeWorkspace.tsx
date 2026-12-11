/** 卷视图（storyline 卷视图整页，c-volume-view-storyline）：头部＋四页签。
 *  卷纲＝查看/编辑两态（六分组＋本卷进度线）；本卷章节＝主线台账＋拆章入口（ghost 只汇总）；
 *  角色关系/伏笔＝卷域投影（截至本卷末，只读）。右栏卷语境经 onRailData 上抛
 *  （与章模式 onRailData 同构；卸载即清空防残留）。 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errMessage } from "@/lib/api";
import { toast } from "@/lib/toast";
import { nodeLabel } from "@/lib/nodeTitle";
import { DataEnter } from "./DataEnter";
import type { UseWorkbenchReturn } from "@/hooks/useWorkbench";
import type { VolumeExpandDraft } from "@/lib/volumePlanApi";
import { beatOf } from "@/lib/volumePacing";
import { volumePacingApi } from "@/lib/volumePacingApi";
import {
  toVolumeFormData,
  volumeFieldsToPayload,
  volumeFormToPayload,
  type VolumeFormData,
} from "../volume/form";
import {
  PLOT_STAGES,
  type VolumeDetail,
} from "../volume/types";
import { AutoWriteSkippedError, FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import { visibleTarget, type VisibleFieldRegistry } from "@/lib/visibleFieldRegistry";
import { revealAndFlashField } from "@/lib/fieldFocus";
import { ResplitConfirmModal } from "./modals";
import { RelationsGraphPane } from "./RelationsGraphPane";
import { HooksPane } from "./HooksPane";
import VolumePacingPane from "./VolumePacingPane";

export type VolumeTab = "outline" | "pacing" | "chapters" | "rels" | "hooks";

/** 上抛右栏的卷语境（Rail mode="volume" 消费；与 RailChapterData 平级） */
export interface VolumeRailData {
  volume: number;
  volumeRef: string;
  title: string;
  tab: VolumeTab;
  detail: VolumeDetail;
  /** 节奏页签是否在编辑态（c-volume-pacing：右栏三行让位，防采纳覆盖草稿） */
  pacingEditing?: boolean;
}

interface VolumeWorkspaceProps {
  projectId: string;
  volumeRef: string;
  wb: UseWorkbenchReturn;
  onGoChapter: (ref: string) => void;
  onVolumeMutated: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onRailData: (data: VolumeRailData | null) => void;
  /** 规划台回填（c-volume-antagonist）：seq 递增触发一次逐段落下 */
  backfill?: {
    seq: number;
    draft: VolumeExpandDraft;
  } | null;
  /** 保存成功后回调（采纳路径：落写作默认页） */
  onSaved?: () => void;
  /** 「拆下一章」手写四段（c-chapter-plan-ai；全档；入口在本卷章节页签） */
  onSplitManual: () => void;
  /** 可见写回注册表（c-agent-visible-page-fill）：当前卷注册 volume:<ref>:fields */
  visibleRegistry?: VisibleFieldRegistry;
  /** 右栏「去补卷纲」出口信号（seq 递增＝切回卷纲页签；autoCheckSeq 同款信号模式） */
  outlineSeq?: number;
  /** 拆章弹窗「去节奏页签」信号（seq 递增＝切到节奏页签；c-pacing-effectiveness） */
  pacingJumpSeq?: number;
  /** 右栏节奏动作采纳（seq 递增＝重取卷节奏配置；c-volume-pacing） */
  pacingRefreshSeq?: number;
  /** 回改这一章（5.6）：派生视图行／左树共用同一张本章卡 */
  onEditChapter: (ref: string) => void;
}

const TABS: Array<[VolumeTab, string]> = [
  ["outline", "卷纲"],
  ["pacing", "节奏"],
  ["chapters", "章节"],
  ["rels", "角色关系"],
  ["hooks", "伏笔"],
];

export default function VolumeWorkspace({
  projectId,
  volumeRef,
  wb,
  onGoChapter,
  onVolumeMutated,
  onDirtyChange,
  onRailData,
  onEditChapter,
  backfill,
  onSaved,
  onSplitManual,
  visibleRegistry,
  outlineSeq,
  pacingJumpSeq,
  pacingRefreshSeq,
}: VolumeWorkspaceProps) {
  const [detail, setDetail] = useState<VolumeDetail | null>(null);
  const [form, setForm] = useState<VolumeFormData | null>(null);
  const formLiveRef = useRef<VolumeFormData | null>(form);
  formLiveRef.current = form;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [tab, setTab] = useState<VolumeTab>("outline");
  // 卷节奏配置（c-volume-pacing）：卷纲查看态步位徽章 / 节奏页签数据源
  const [pacingCfg, setPacingCfg] = useState<{
    planned: boolean;
    steps_len: number;
    steps: Array<{ n: string; t: string }>;
  } | null>(null);
  const [pacingDirty, setPacingDirty] = useState(false);
  const [pacingEditing, setPacingEditing] = useState(false);
  const [pacingSeq, setPacingSeq] = useState(0);
  const loadPacing = useCallback(async () => {
    try {
      const r = await volumePacingApi.getVolume(projectId, volumeRef);
      setPacingCfg(r.config);
    } catch {
      setPacingCfg(null);
    }
  }, [projectId, volumeRef]);
  useEffect(() => {
    void loadPacing();
  }, [loadPacing, pacingSeq, pacingRefreshSeq]);
  // 主线写作位（首个未归档章，含草稿；与排队门禁同源）
  const [frontier, setFrontier] = useState<{
    vol: number;
    ch: number;
    /** 全书号（未建章时也由 /frontier 给出；卷页待写位用它） */
    gno?: number;
  } | null>(null);

  // ── 规划台回填（volume-plan-ai）：逐段落下、跳过作者已改字段、期间保存禁用 ──
  const [filling, setFilling] = useState(false);
  const filledSeqRef = useRef(0);
  const touchedRef = useRef<Set<string>>(new Set());
  const fillTimerRef = useRef<number | null>(null);

  const patch = useCallback((p: Partial<VolumeFormData>) => {
    // 回填期间作者动过的字段记入 touched（后续步骤跳过，不吞输入）
    if (filling) Object.keys(p).forEach((k) => touchedRef.current.add(k));
    setForm((f) => (f ? { ...f, ...p } : f));
  }, [filling]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = (await api.get(
        `/novels/${projectId}/volumes/${volumeRef}`,
      )) as VolumeDetail;
      setDetail(data);
      setForm(null);
    } catch (e: any) {
      setError(e?.message || "加载卷详情失败");
    } finally {
      setLoading(false);
    }
  }, [projectId, volumeRef]);

  // 换卷：页签回落「卷纲」并重取详情
  useEffect(() => {
    setTab("outline");
    void load();
  }, [load]);

  // 右栏「去补卷纲」出口：seq 递增即切回卷纲页签（c-split-to-chapters-tab）
  useEffect(() => {
    if (outlineSeq && outlineSeq > 0) setTab("outline");
  }, [outlineSeq]);

  // 拆章弹窗「去节奏页签」：只在 seq 变化时切（挂载时的旧 seq 不抢默认页签）；
  // 声明在换卷回落 effect 之后，换卷＋切页签同批时节奏页签胜出。
  const lastPacingSeq = useRef(pacingJumpSeq ?? 0);
  useEffect(() => {
    const seq = pacingJumpSeq ?? 0;
    if (seq !== lastPacingSeq.current) {
      lastPacingSeq.current = seq;
      setTab("pacing");
    }
  }, [pacingJumpSeq]);

  // 主线写作位（详情变化后随刷：建章/归档会改变 frontier）
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = (await api.get(`/novels/${projectId}/frontier`)) as {
          frontier: {
            volume_no: number;
            chapter_no: number;
            global_no?: number;
          } | null;
        };
        if (alive) {
          setFrontier(
            d.frontier
              ? {
                  vol: d.frontier.volume_no,
                  ch: d.frontier.chapter_no,
                  gno: d.frontier.global_no,
                }
              : null,
          );
        }
      } catch {
        if (alive) setFrontier(null);
      }
    })();
    return () => {
      alive = false;
    };
  }, [projectId, detail]);

  const dirty = useMemo(
    () =>
      (form !== null &&
        detail !== null &&
        JSON.stringify(form) !== JSON.stringify(toVolumeFormData(detail))) ||
      pacingDirty,
    [form, detail, pacingDirty],
  );
  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  // 重拆整卷（c-chapter-plan-ai D14）：盘点确认 → 清拟定章（降序）→ 刷新树与详情
  const [resplitOpen, setResplitOpen] = useState(false);
  const doResplit = useCallback(async () => {
    try {
      const r = (await api.post(
        `/novels/${projectId}/volumes/${volumeRef}/chapters/resplit`,
        {},
      )) as { removed?: string[] };
      const n = r?.removed?.length ?? 0;
      toast.success(n ? `已清掉 ${n} 章拟定章——可以重新拆了` : "没有可清掉的拟定章");
      await load();
      onVolumeMutated();
    } catch (e: any) {
      toast.error(e?.message || "重拆失败，请重试");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, volumeRef, load, onVolumeMutated]);

  // 右栏卷语境上抛：卸载/换卷/换页签先清空（防未选中卷时残留统计）
  useEffect(() => {
    if (detail) {
      onRailData({
        volume: detail.volume,
        volumeRef,
        title: nodeLabel("卷", detail.volume, detail.title),
        tab,
        detail,
        pacingEditing,
      });
    } else {
      onRailData(null);
    }
    return () => onRailData(null);
  }, [detail, tab, pacingEditing, onRailData]);

  // 回填执行：进场/展开依据只读（不占表单步骤），其余按段序 160ms/段
  useEffect(() => {
    if (!backfill || !detail || backfill.seq === filledSeqRef.current) return;
    filledSeqRef.current = backfill.seq;
    const base = toVolumeFormData(detail);
    const d = backfill.draft;
    touchedRef.current = new Set();
    setForm({
      ...base,
      title: d.name?.trim() ? d.name.slice(0, 6) : base.title,
    });
    const steps: Array<[keyof VolumeFormData, string]> = [
      ["summary", d.summary],
      ["core_conflict", d.conflict],
      ["antagonist_type", d.antagonist_type || ""],
      ["antagonist_line", d.antagonist_line || ""],
      ["ending", d.ending],
      ["chapter_target", d.chapter_target > 0 ? String(d.chapter_target) : ""],
    ];
    setFilling(true);
    let i = 0;
    let alive = true;
    const tick = () => {
      if (!alive) return;
      if (i >= steps.length) {
        setFilling(false);
        toast.success("卷纲已填好 · 改完点保存");
        return;
      }
      const [k, v] = steps[i++];
      if (!touchedRef.current.has(k)) setForm((f) => (f ? { ...f, [k]: v } : f));
      fillTimerRef.current = window.setTimeout(tick, 160);
    };
    fillTimerRef.current = window.setTimeout(tick, 120);
    return () => {
      alive = false;
      if (fillTimerRef.current != null) window.clearTimeout(fillTimerRef.current);
      setFilling(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backfill?.seq, detail?.ref]);

  const startEdit = () => {
    if (detail) setForm(toVolumeFormData(detail));
  };
  const cancelEdit = () => setForm(null);

  const save = async () => {
    if (!form || !detail || saving || filling) return;
    if (!form.summary.trim() || !form.core_conflict.trim()) {
      toast.error("本卷主旨与核心矛盾为必填，补上再保存");
      return;
    }
    const target = form.chapter_target.trim();
    if (target !== "" && (!/^\d+$/.test(target) || Number(target) < 1 || Number(target) > 9999)) {
      toast.error("章数目标须为 1-9999，留空为不设");
      return;
    }
    setSaving(true);
    try {
      await api.put(
        `/novels/${projectId}/volumes/${volumeRef}`,
        volumeFormToPayload(form),
      );
      setForm(null);
      await load();
      onVolumeMutated();
      toast.success(`《${detail.title}》卷纲已保存`);
      onSaved?.();
    } catch (e: any) {
      toast.error(
        e?.status === 422
          ? "部分字段超长或格式有误，请检查后重试"
          : e?.message || "保存失败",
      );
    } finally {
      setSaving(false);
    }
  };

  /** 助手可见写回（c-agent-visible-page-fill）：只 PUT 本次字段，更新本地详情，
   *  不关闭编辑器、不整卷重载。 */
  const saveVolumePatch = useCallback(
    async (fields: Record<string, unknown>) => {
      const payload = volumeFieldsToPayload(fields);
      if (Object.keys(payload).length === 0) throw new Error("没有可写入的卷字段");
      await api.put(`/novels/${projectId}/volumes/${volumeRef}`, payload);
      setDetail((prev) => (prev ? ({ ...prev, ...payload } as VolumeDetail) : prev));
      setForm((prev) => {
        if (!prev) return prev;
        const next = { ...prev };
        if ("title" in payload) next.title = String(payload.title ?? "");
        if ("summary" in payload) next.summary = String(payload.summary ?? "");
        if ("core_conflict" in payload) next.core_conflict = String(payload.core_conflict ?? "");
        if ("ending" in payload) next.ending = String(payload.ending ?? "");
        if ("antagonist_type" in payload) {
          next.antagonist_type = String(payload.antagonist_type ?? "");
        }
        if ("antagonist_line" in payload) {
          next.antagonist_line = String(payload.antagonist_line ?? "");
        }
        if ("chapter_target" in payload) {
          next.chapter_target = payload.chapter_target == null ? "" : String(payload.chapter_target);
        }
        return next;
      });
      onVolumeMutated();
    },
    [projectId, volumeRef, onVolumeMutated],
  );

  // ── 助手可见写回（c-agent-visible-page-fill）────────────────────────────
  const VOLUME_FIELD_IDS: Record<string, string> = {
    title: "vol-name",
    summary: "vol-summary",
    core_conflict: "vol-conflict",
    antagonist_type: "vol-ant-type",
    antagonist_line: "vol-ant-line",
    ending: "vol-ending",
    chapter_target: "vol-target",
  };
  const readVolumeFlat = useCallback(() => {
    const f = formLiveRef.current ?? (detail ? toVolumeFormData(detail) : null);
    if (!f) return {};
    return {
      title: f.title,
      summary: f.summary,
      core_conflict: f.core_conflict,
      antagonist_type: f.antagonist_type,
      antagonist_line: f.antagonist_line,
      ending: f.ending,
      chapter_target: Number(f.chapter_target) || 0,
    };
  }, [detail]);
  const writeVolumeFlat = useCallback(
    (patch: Record<string, unknown>) => {
      const base = formLiveRef.current ?? (detail ? toVolumeFormData(detail) : null);
      if (!base) return;
      const next: VolumeFormData = { ...base };
      for (const key of Object.keys(patch)) {
        if (key === "chapter_target") {
          next.chapter_target = String(patch[key] ?? "");
        } else if (key in next) {
          (next as unknown as Record<string, string>)[key] = String(patch[key] ?? "");
        }
      }
      formLiveRef.current = next;
      setForm(next);
    },
    [detail],
  );
  const saveVolumeFields = useCallback(
    async (patch: Record<string, unknown>) => {
      await saveVolumePatch(patch);
    },
    [saveVolumePatch],
  );
  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      title: { kind: "text" },
      summary: { kind: "text" },
      core_conflict: { kind: "text" },
      antagonist_type: { kind: "enum" },
      antagonist_line: { kind: "text" },
      ending: { kind: "text" },
      chapter_target: { kind: "number" },
    },
    read: readVolumeFlat,
    write: writeVolumeFlat,
    saveFields: saveVolumeFields,
    resetKey: `${projectId}:${volumeRef}`,
    resolveElement: (field) => document.getElementById(VOLUME_FIELD_IDS[field] ?? ""),
    isFieldDirty: (field) => {
      const base = detail ? toVolumeFormData(detail) : null;
      const cur = formLiveRef.current;
      if (!base || !cur) return false;
      const key = field as keyof VolumeFormData;
      return JSON.stringify(cur[key]) !== JSON.stringify(base[key]);
    },
  });
  const applyAssistantVolumeFields = useCallback(
    async (
      fields: Record<string, unknown>,
      meta?: { label?: string; auto?: boolean },
    ): Promise<string | null> => {
      if (!detail) return null;
      const alias: Record<string, string> = { name: "title", conflict: "core_conflict" };
      const flat: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(fields)) {
        const key = alias[k] ?? k;
        if (key in VOLUME_FIELD_IDS) flat[key] = v;
      }
      if (Object.keys(flat).length === 0) return null;
      if (!formLiveRef.current) {
        const initial = toVolumeFormData(detail);
        formLiveRef.current = initial;
        setForm(initial);
        await new Promise((r) => window.setTimeout(r, 0));
      }
      try {
        return await applyPatchVisible(flat, {
          label: meta?.label,
          receipt: "已写进卷纲并保存。",
          recordText: "已写进卷纲并保存。",
          announce: "已写进卷纲。",
          source: meta?.auto ? "auto" : "adopt",
        });
      } catch (e) {
        if (e instanceof FieldNotVisibleError) return null;
        if (e instanceof AutoWriteSkippedError) {
          toast.info("AI 已写进书里；你正在改的地方没有覆盖，按你的版本保留。");
          return null;
        }
        throw e;
      }
    },
    [applyPatchVisible, detail],
  );
  useEffect(() => {
    if (!visibleRegistry || !detail) return;
    return visibleRegistry.register(
      visibleTarget(projectId, "volume", volumeRef, "fields"),
      async (value, meta) =>
        await applyAssistantVolumeFields((value as Record<string, unknown>) ?? {}, meta),
    );
  }, [visibleRegistry, projectId, volumeRef, detail, applyAssistantVolumeFields]);

  // 圈字段（c-agent-field-point）：滚动到该格红框闪动；卷面板没开（未注册）不闪，
  // agent 话术兜底位置。
  useEffect(() => {
    if (!visibleRegistry || !detail) return;
    return visibleRegistry.register(
      visibleTarget(projectId, "volume", volumeRef, "focus"),
      async (value) => {
        const field = String(value ?? "");
        const el = document.getElementById(VOLUME_FIELD_IDS[field] ?? "");
        return revealAndFlashField(el) ? "ok" : null;
      },
    );
  }, [visibleRegistry, projectId, volumeRef, detail]);

  const label = detail ? nodeLabel("卷", detail.volume, detail.title) : "";
  const mainlineCount = detail?.chapters.length ?? 0;
  const archivedCount =
    detail?.chapters.filter((c) => c.archived).length ?? 0;

  return (
    // DataEnter（workbench/DataEnter.tsx）：卷视图随选中卷挂载；进书 boot 窗口内
    // 挂载＝并进 page-enter 单波不淡入，窗口后挂载＝轻淡入；卷间切换不重挂不重放
    <DataEnter className="col-panel vol-shell">
        {loading ? (
          <p className="desc">卷视图加载中…</p>
        ) : error || !detail ? (
          <div className="field">
            <p className="desc">{error || "卷不存在"}</p>
            <button className="btn btn-secondary btn-sm" onClick={() => void load()}>
              重试
            </button>
          </div>
        ) : (
          <>
            <header className="e-head">
              <p className="e-kicker">卷 · 分卷计划</p>
              <h2 className="e-title">{label}</h2>
              <div className="e-meta">
                <span className="tag">{mainlineCount} 章</span>
                <span className="tag">已归档 {archivedCount} 章</span>
                {/* 章数目标（spec：头部卷名＋章数，不设则不显） */}
                {detail.chapter_target ? (
                  <span className="tag" data-testid="vol-target-tag">
                    目标 {detail.chapter_target} 章
                  </span>
                ) : null}
              </div>
            </header>

            <div className="ch-tabs" role="tablist" aria-label="分卷计划">
              {TABS.map(([key, text]) => (
                <button
                  key={key}
                  className={`chtab${tab === key ? " on" : ""}`}
                  role="tab"
                  aria-selected={tab === key}
                  onClick={() => setTab(key)}
                >
                  {text}
                </button>
              ))}
            </div>

            <div className="e-pad">
            {tab === "outline" && (
              <VolumeOutlinePane
                detail={detail}
                form={form}
                saving={saving}
                filling={filling}
                frontier={frontier}
                beatBadge={
                  pacingCfg?.planned
                    ? (chapterNo: number) => {
                        const b = beatOf(chapterNo, pacingCfg, detail.chapter_target ?? null);
                        return b ? `段${b.seg} · ${b.step_name}` : null;
                      }
                    : null
                }
                onPatch={patch}
                onEdit={startEdit}
                onCancel={cancelEdit}
                onSave={() => void save()}
                onGoChapters={() => setTab("chapters")}
                onResplit={() => setResplitOpen(true)}
                onEditChapter={onEditChapter}
              />
            )}
            {tab === "pacing" && (
              <VolumePacingPane
                projectId={projectId}
                volumeRef={volumeRef}
                volumeNo={detail.volume}
                chapterTarget={detail.chapter_target ?? null}
                refreshSeq={pacingSeq + (pacingRefreshSeq ?? 0)}
                onChanged={() => {
                  setPacingSeq((n) => n + 1);
                }}
                onDirtyChange={setPacingDirty}
                onEditingChange={setPacingEditing}
              />
            )}
            {tab === "chapters" && (
              <ChapterLedgerPane
                projectId={projectId}
                volumeRef={volumeRef}
                detail={detail}
                wb={wb}
                onGoChapter={onGoChapter}
                onSplitManual={onSplitManual}
                onMutated={() => void load()}
              />
            )}
            {tab === "rels" && (
              <RelationsGraphPane projectId={projectId} volumeScope={detail.volume} />
            )}
            {tab === "hooks" && (
              <HooksPane projectId={projectId} volumeScope={detail.volume} />
            )}
            </div>
          </>
        )}
      <ResplitConfirmModal
        open={resplitOpen}
        onClose={() => setResplitOpen(false)}
        onConfirm={() => void doResplit()}
        planned={(detail?.chapters ?? [])
          .filter((c) => !c.has_prose && !c.archived && c.origin !== "import")
          .map((c) => ({ no: c.global_no ?? c.chapter, title: c.title }))}
        kept={
          (detail?.chapters ?? []).filter(
            (c) => c.has_prose || c.archived || c.origin === "import"
          ).length
        }
      />
    </DataEnter>
  );
}

// ── 卷纲页签：查看/编辑两态 ────────────────────────────────────────────────

function VolumeOutlinePane({
  detail,
  form,
  saving,
  filling,
  frontier,
  onPatch,
  onEdit,
  onCancel,
  onSave,
  onGoChapters,
  onResplit,
  beatBadge,
  onEditChapter,
}: {
  detail: VolumeDetail;
  form: VolumeFormData | null;
  saving: boolean;
  /** 规划台回填进行中（保存禁用，防半截写库） */
  filling: boolean;
  frontier: { vol: number; ch: number; gno?: number } | null;
  onPatch: (p: Partial<VolumeFormData>) => void;
  onEdit: () => void;
  onCancel: () => void;
  onSave: () => void;
  /** 零章空态「本卷章节」出口（c-split-to-chapters-tab；纯视图切换） */
  onGoChapters: () => void;
  /** 「重拆本卷」盘点确认（c-chapter-plan-ai D14）：清掉拟定章重排 */
  onResplit: () => void;
  /** 已排节奏的步位徽章（段N · 步名）；null＝不显示（未排/未配，c-volume-pacing） */
  beatBadge?: ((chapterNo: number) => string | null) | null;
  /** 回改这一章（5.6）：派生视图行可点开同一张本章卡 */
  onEditChapter: (ref: string) => void;
}) {
  const hereCh =
    frontier && frontier.vol === detail.volume
      ? detail.chapters.find((c) => c.chapter === frontier.ch)
      : null;
  const here = hereCh
    ? `第 ${hereCh.global_no ?? hereCh.chapter} 章`
    : frontier && frontier.vol === detail.volume
      ? `第 ${frontier.gno ?? frontier.ch} 章`
      : "不在本卷";
  const archived = detail.chapters.filter((c) => c.archived).length;
  const imported = detail.chapters.filter(
    (c) => c.origin === "import" && !c.archived
  ).length;
  const draft = detail.chapters.filter(
    (c) => c.has_prose && !c.archived && c.origin !== "import"
  ).length;
  const planned = detail.chapters.filter(
    (c) => !c.has_prose && !c.archived && c.origin !== "import"
  ).length;

  if (form) {
    return (
      <>
        <div className="ol-top">
          <span className="note">正在编辑卷纲 · {detail.title}</span>
          <span className="push">
            <button
              className="btn btn-secondary btn-sm"
              disabled={saving || filling}
              onClick={onSave}
            >
              {filling ? "回填中…" : "保存"}
            </button>
            <button
              className="btn btn-ghost btn-sm"
              disabled={saving || filling}
              onClick={onCancel}
            >
              取消
            </button>
          </span>
        </div>
        {/* 编辑态（c-volume-antagonist 终版）：四问编号序＋卷名/章数＋节点（与查看态、抽卡卡同骨架） */}
        <div className="fro">
          <em>进场</em>
          <p className="pv-ro" data-testid="vol-prev-ending">
            {detail.prev_ending?.text || "（还没有上一卷的记录）"}
          </p>
          <span className="none">
            {detail.prev_ending?.source || "写到那里之后，这里会换成实际的样子"}
          </span>
        </div>
        <div className="fro">
          <em>
            <span className="qno">1</span>这一卷讲什么？ <span className="req">必填</span>
          </em>
          <textarea
            id="vol-summary"
            aria-label="本卷主旨"
            className="textarea"
            rows={2}
            maxLength={300}
            placeholder="一句话概括这一卷的核心意义"
            value={form.summary}
            onChange={(e) => onPatch({ summary: e.target.value })}
          />
        </div>
        <div className="fro">
          <em>
            <span className="qno">2</span>主要冲突是什么？ <span className="req">必填</span>
          </em>
          <textarea
            id="vol-conflict"
            aria-label="核心矛盾"
            className="textarea"
            rows={2}
            maxLength={150}
            placeholder="想做什么，被什么拦住"
            value={form.core_conflict}
            onChange={(e) => onPatch({ core_conflict: e.target.value })}
          />
        </div>
        <div className="fro">
          <em>
            <span className="qno">3</span>这一卷的坎是谁／是什么？
          </em>
          <div className="hurdle-row">
            <select
              id="vol-ant-type"
              aria-label="坎的类型"
              className="input"
              value={form.antagonist_type}
              onChange={(e) => onPatch({ antagonist_type: e.target.value })}
            >
              <option value="">先不选</option>
              {["人物", "难题", "环境", "自我", "势力"].map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
            <input
              id="vol-ant-line"
              aria-label="坎的一句话"
              className="input"
              maxLength={150}
              placeholder="例：执法官雷——点名要他停手"
              value={form.antagonist_line}
              onChange={(e) => onPatch({ antagonist_line: e.target.value })}
            />
          </div>
        </div>
        <div className="fro">
          <em>
            <span className="qno">4</span>卷末收在哪里？
          </em>
          <textarea
            id="vol-ending"
            aria-label="卷末结局"
            className="textarea"
            rows={3}
            maxLength={300}
            placeholder="这一卷结束时，局面变成什么样"
            value={form.ending}
            onChange={(e) => onPatch({ ending: e.target.value })}
          />
        </div>
        <div className="fgrid">
          <div className="fro">
            <em>卷名</em>
            <input
              id="vol-name"
              aria-label="卷名"
              className="input"
              maxLength={200}
              value={form.title}
              onChange={(e) => onPatch({ title: e.target.value })}
            />
          </div>
          <div className="fro">
            <em>章数目标</em>
            <input
              id="vol-target"
              aria-label="章数目标"
              className="input num"
              type="number"
              min={1}
              max={9999}
              placeholder="1-9999，留空为不设"
              value={form.chapter_target}
              onChange={(e) => onPatch({ chapter_target: e.target.value })}
            />
          </div>
        </div>
        <div className="fro">
          <em>本卷角色 <span className="tag">自动聚合</span></em>
          <p className="pv-ro">
            {detail.cast_members.length
              ? detail.cast_members.map((c) => c.name + (c.role ? `（${c.role}）` : "")).join("　")
              : "还没有章——写到谁（章纲登记出场），这里自动有谁"}
          </p>
        </div>
        <div className="fro">
          <em>这一卷的伏笔</em>
          <p className="pv-ro">住在台账里——切「伏笔」页签看与办；登记与收束都在台账。</p>
        </div>

        <p className="hint">卷纲只做剧情规划，人物的具体言行交给角色设定去推导。</p>
      </>
    );
  }

  // ── 查看态：四问一页纸（无折叠块；与抽卡卡同骨架）──
  return (
    <>
      <div className="ol-top">
        <span className="note">卷纲 · 规划本卷剧情</span>
        <span className="push">
          {planned > 0 && (
            <button
              className="btn btn-ghost btn-sm"
              data-testid="volume-resplit"
              title="清掉本卷拟定章（有正文/已归档的保留），之后重新拆"
              onClick={onResplit}
            >
              重拆本卷
            </button>
          )}
          <button className="btn btn-secondary btn-sm" onClick={onEdit}>
            编辑卷纲
          </button>
        </span>
      </div>

      <div className="fro" data-od-id="enter-row">
        <em>
          {detail.volume > 1 ? "上一卷的结尾" : "起点"} <span className="tag">只读</span>
        </em>
        <p>{detail.prev_ending?.text || "（还没有记录）"}</p>
        <span className="none">
          {detail.prev_ending?.source || "写到那里之后，这里会换成实际的样子"}
        </span>
      </div>
      <div className="fro">
        <em><span className="qno">1</span>这一卷讲什么</em>
        <p className="lead">{detail.summary || "（未填）"}</p>
      </div>
      <div className="fro">
        <em><span className="qno">2</span>主要冲突</em>
        <p>{detail.core_conflict || "（未填）"}</p>
      </div>
      <div className="fro">
        <em><span className="qno">3</span>这一卷的坎</em>
        <p>
          {detail.antagonist_line
            ? [detail.antagonist_type, detail.antagonist_line].filter(Boolean).join(" · ")
            : "（未填）"}
        </p>
      </div>
      <div className="fro">
        <em><span className="qno">4</span>卷末收在哪里</em>
        <p>{detail.ending || "（未填）"}</p>
      </div>
      <div className="fro" style={{ marginTop: 2 }}>
        <em>本卷角色 <span className="tag">自动聚合</span></em>
        <p className="none">
          {detail.cast_members.length
            ? detail.cast_members.map((c) => c.name + (c.role ? `（${c.role}）` : "")).join("　")
            : "还没有章——写到谁（章纲登记出场），这里自动有谁"}
        </p>
      </div>
      <div className="fro">
        <em>这一卷的伏笔</em>
        <p className="none">住在台账里——切「伏笔」页签看与办；登记与收束都在台账。</p>
      </div>
      {/* 剧情推进（派生）——c-chapter-plan-ai：从已排章派生，只读；替代已退役的关键剧情节点段 */}
      <details className="cfg" open data-testid="vol-plot-progress">
        <summary>
          剧情推进（派生）{" "}
          <span className="tag">{detail.chapters.length} 章</span>
          <Chev />
        </summary>
        <div className="inner">
          {detail.chapters.length === 0 ? (
            <p className="sub-empty">
              还没有排章——去{" "}
              <button
                className="btn btn-ghost btn-sm"
                data-testid="vol-empty-go-chapters"
                onClick={onGoChapters}
              >
                章节
              </button>{" "}
              拆下一章，这里会按章列出推进。
            </p>
          ) : (
            <div className="sub-list">
              {detail.chapters.map((c, i) => (
                  <div
                    className="rowx"
                    key={c.ref}
                    role="button"
                    tabIndex={0}
                    data-testid={`vol-plot-row-${c.chapter}`}
                    title="改这一章（关键剧情五段）"
                    style={{ cursor: "pointer" }}
                    onClick={() => onEditChapter(c.ref)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") onEditChapter(c.ref);
                    }}
                  >
                    <span className="num">{c.global_no ?? i + 1}</span>
                    <div className="cols cn">
                      <span className="qno">{c.plot_stage || "（未定阶段）"}</span>
                      <p className="node-tx">
                        {c.title}
                        {beatBadge
                          ? (() => {
                              const b = beatBadge(c.chapter);
                              return b ? <span className="vol-plot-badge">{b}</span> : null;
                            })()
                          : null}
                      </p>
                    </div>
                    <span className="tag">
                      {c.archived ? "已归档" : c.origin === "import" ? "原文" : c.has_prose ? "草稿" : "已排"}
                    </span>
                  </div>
                ))}
            </div>
          )}
        </div>
      </details>

      <p className="seg-h">
        本卷进度 <span className="note">由各章实际归属推导</span>
      </p>
      <div className="pos-line" data-testid="vol-progress">
        <span className="pos">
          <em>已归档</em>
          <b>{archived} 章</b>
        </span>
        <span className="pos">
          <em>原文</em>
          <b>{imported} 章</b>
        </span>
        <span className="pos">
          <em>草稿</em>
          <b>{draft} 章</b>
        </span>
        <span className="pos">
          <em>拟定</em>
          <b>{planned} 章</b>
        </span>
        <span className="pos">
          <em>待写</em>
          <b>{here}</b>
        </span>
      </div>
    </>
  );
}

// ── 本卷章节页签 ──────────────────────────────────────────────────────────

function ChapterLedgerPane({
  projectId,
  volumeRef,
  detail,
  wb,
  onGoChapter,
  onSplitManual,
  onMutated,
}: {
  projectId: string;
  volumeRef: string;
  detail: VolumeDetail;
  wb: UseWorkbenchReturn;
  onGoChapter: (ref: string) => void;
  /** 「拆下一章」手写四段（c-chapter-plan-ai；全档；入口自卷纲页签迁入） */
  onSplitManual: () => void;
  onMutated: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);

  const create = async () => {
    const t = title.trim();
    if (!t) {
      toast.error("章节标题必填");
      return;
    }
    setBusy(true);
    try {
      await api.post(`/novels/${projectId}/volumes/${volumeRef}/chapters`, {
        title: t,
      });
      toast.success("已新增一章，先写它的章纲");
      setTitle("");
      setAdding(false);
      onMutated();
      wb.refresh();
    } catch (e) {
      // 后端 4xx 的 detail 是可行动中文，透出原文（c-chapter-volume-gate-retire：
      // 不再以笼统「创建章失败」吞掉原因）；网络层失败回落兜底
      toast.error(errMessage(e, "创建章失败"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <p className="seg-h push-row">
        章节 <span className="note">主线章按章序排列 · 点行进入该章</span>
        <span className="push">
          <button
            className="btn btn-secondary btn-sm"
            data-testid="volume-split-manual"
            title="手写这一章的关键剧情（四段），排上后再补章纲"
            onClick={onSplitManual}
          >
            拆下一章
          </button>
        </span>
      </p>
      {detail.chapters.length === 0 ? (
        <p className="vempty">这一卷还没有章节。</p>
      ) : (
        <div className="ledger">
          {detail.chapters.map((c) => {
            const isImport = c.origin === "import";
            const state = c.archived
              ? "已归档"
              : isImport
                ? "原文"
                : c.has_prose
                  ? "草稿"
                  : "拟定";
            return (
              <button
                className="lrow chrow vol-chrow"
                key={c.ref}
                onClick={() => onGoChapter(c.ref)}
              >
                <span className="lname">
                  第 {c.global_no ?? c.chapter} 章 · {c.title || "（未命名）"}
                  <em>
                    {c.outline_summary ||
                      (isImport
                        ? "（原文）"
                        : c.has_prose
                          ? "（没有章纲）"
                          : "（待补章纲）")}
                  </em>
                </span>
                <span
                  className={`lstate${!c.archived && c.has_prose && !isImport ? " open" : ""}`}
                >
                  {state}
                </span>
              </button>
            );
          })}
        </div>
      )}
      {detail.ghost_count > 0 && (
        <p className="graph-iso">
          旧稿支线 {detail.ghost_count} 章 · 已脱离主线，不计入本书设定
        </p>
      )}
      {adding ? (
        <div className="vol-addrow">
          <input
            className="input"
            autoFocus
            placeholder="章节标题（必填）"
            value={title}
            disabled={busy}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void create();
              if (e.key === "Escape") setAdding(false);
            }}
          />
          <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void create()}>
            确定
          </button>
          <button
            className="btn btn-ghost btn-sm"
            disabled={busy}
            onClick={() => setAdding(false)}
          >
            取消
          </button>
        </div>
      ) : (
        <div className="edit-bar">
          <button className="btn btn-secondary btn-sm" onClick={() => setAdding(true)}>
            <PlusIcon /> 在本卷新增一章
          </button>
          <span className="note">
            只起标题，剧情后补——按四段关键剧情拆章用上方「拆下一章」
          </span>
        </div>
      )}
    </>
  );
}

function Chev() {
  return (
    <svg
      className="chev"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      width="13"
      height="13"
    >
      <path d="M6 9l6 6 6-6" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" width="14" height="14">
      <path d="M12 5v14M5 12h14" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" />
    </svg>
  );
}
