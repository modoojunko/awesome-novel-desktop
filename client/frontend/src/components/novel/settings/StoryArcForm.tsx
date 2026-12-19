// 主线面板（storyline-settings-v2）：只管主线——
// ① 这本书从头到尾说什么（fullstory 全景，建议 600 字内不硬截）
// ② 结局是什么三问（最后一幕画面 / 主角变成什么样的人 / 读者合上书的感受，
//    第三问旁行内「AI 帮我填」）
// 分卷规划已移交写作阶段；AI 四能力（draft/calibrate/check/tone）经 runAi 句柄
// 由 SettingsView 右栏分发，行内 tone 与 rail 三行共用在途互斥。
// c-settings-ai-confirm-modal：结果统一进弹窗出卡（内嵌结果区退役）；重开同一行
// 直接展示缓存不再发请求，「换一个」才重新生成（D9）；缓存＝面板 state 寿命。
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { type SettingSaveHandle } from "@/components/novel/settings/FormField";
import { useStoryArc, type ArcCtl, type ArcData } from "./useStoryArc";
import { FieldNotVisibleError, useAssistantFieldFill } from "@/hooks/useAssistantFieldFill";
import type { ChangeReceiptState } from "@/components/novel/settings/ChangeReceipt";
import { visibleTarget, type VisibleFieldRegistry } from "@/lib/visibleFieldRegistry";
import { useAssistantPageBridge } from "@/lib/assistantSync/assistantPageBridge";

export type { ArcData } from "./useStoryArc";

export type ArcAiAction = "draft" | "calibrate" | "check" | "tone";
/** 收编指令（c-agent-panel-consolidate）：面板按钮/dock chips 同一文案源 */
export const ARC_ASK_COMMANDS: Record<ArcAiAction, string> = {
  draft: "帮我起草主线。",
  calibrate: "对照主线，帮我校准「结局是什么」三问的建议。",
  check: "做一次主线自检。",
  tone: "给「合上书那一刻的感觉」一句建议——贴本书题材基调。",
};

export interface ArcFormHandle extends SettingSaveHandle {
  /** 运行 AI 能力（右栏三行 / 行内 tone 共用）；有缓存时只开弹窗不再发请求。 */
  runAi: (action: ArcAiAction) => Promise<void>;
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant?: (message: string) => void;
  /** 是否有 AI 结果在展示（供右栏行描述态） */
  hasAiSink: () => boolean;
}

interface Props {
  /** 面板「让助手办」分派（c-agent-panel-consolidate）：消息直发 dock */
  onAskAssistant?: (message: string) => void;
  projectId: string;
  onDirtyChange?: (dirty: boolean) => void;
  onReceiptChange?: (r: ChangeReceiptState | null) => void;
  /** 外部共享状态（SettingsView 持有）；缺省时自持（单测/独立使用） */
  ctl?: ArcCtl;
  /** 服务端写成功后，按当前可见面板播放字段填入动画（不再写库）。 */
  visibleRegistry?: VisibleFieldRegistry;
}

const StoryArcForm = forwardRef<ArcFormHandle, Props>(function StoryArcForm(
  { projectId, onDirtyChange, ctl: external, onAskAssistant, visibleRegistry: visibleRegistryProp },
  ref,
) {
  const visibleRegistry =
    useAssistantPageBridge()?.visibleRegistry ?? visibleRegistryProp;
  const own = useStoryArc(projectId, !external, onDirtyChange);
  const c = external ?? own;
  const { arc, saving } = c;

  /** 采纳时刻的真实改前值（卡创建晚于 patch，闭包里的 arc 会过期） */
  const arcRef = useRef(arc);
  arcRef.current = arc;

  const writeFlatFields = useCallback(
    (fields: Record<string, unknown>) => {
      const next: Partial<ArcData> = {};
      if ("fullstory" in fields) next.fullstory = String(fields.fullstory ?? "");
      const ending = { ...arcRef.current.ending };
      let endingChanged = false;
      for (const key of ["scene", "hero", "tone"] as const) {
        const flat = `ending.${key}`;
        if (flat in fields) {
          ending[key] = String(fields[flat] ?? "");
          endingChanged = true;
        }
      }
      if (endingChanged) next.ending = ending;
      c.patch(next);
    },
    [c],
  );

  const { applyPatchVisible } = useAssistantFieldFill({
    specs: {
      fullstory: { kind: "text" },
      "ending.scene": { kind: "text" },
      "ending.hero": { kind: "text" },
      "ending.tone": { kind: "text" },
    },
    read: () => ({
      fullstory: arcRef.current.fullstory,
      "ending.scene": arcRef.current.ending.scene,
      "ending.hero": arcRef.current.ending.hero,
      "ending.tone": arcRef.current.ending.tone,
    }),
    write: writeFlatFields,
    resetKey: projectId,
    isFieldDirty: (field) => c.isFieldDirty(field),
    resolveElement: (field) => document.querySelector(`[data-ai-field="${field}"]`),
  });

  useEffect(() => {
    if (!visibleRegistry) return;
    return visibleRegistry.register(
      visibleTarget(projectId, "settings", "story", "arc"),
      async (value, meta) => {
        if (c.loading || c.loadError) return null;
        const v = (value ?? {}) as Record<string, unknown>;
        const endingRaw =
          v.ending && typeof v.ending === "object"
            ? (v.ending as Record<string, unknown>)
            : v;
        const flat: Record<string, unknown> = {};
        if (typeof v.fullstory === "string") flat.fullstory = v.fullstory;
        for (const key of ["scene", "hero", "tone"] as const) {
          const text = String(endingRaw[key] ?? "").trim();
          if (text) flat[`ending.${key}`] = text;
        }
        if (Object.keys(flat).length === 0) return null;
        try {
          return await applyPatchVisible(flat, {
            label: meta?.label,
            receipt: "已写进主线并保存。",
            announce: "已写进主线。",
          });
        } catch (e) {
          if (e instanceof FieldNotVisibleError) return null;
          throw e;
        }
      },
    );
  }, [visibleRegistry, projectId, applyPatchVisible, c.loading, c.loadError]);

  // 旧弹窗与直调 REST 已退役：所有 AI 动作统一让助手办，生成/采纳在对话产物卡。
  const runAi = useCallback(
    async (action: ArcAiAction) => {
      const command = ARC_ASK_COMMANDS[action];
      onAskAssistant?.(command);
    },
    [onAskAssistant],
  );

  useImperativeHandle(
    ref,
    () => ({
      save: () => c.save(),
      markDirty: undefined,
      clearAi: () => undefined,
      runAi: (action) => runAi(action),
      hasAiSink: () => false,
    }),
    [c, runAi],
  );

  const patch = (p: Partial<ArcData>) => c.patch(p);


  if (c.loading) {
    return <p className="opt">加载主线卡…</p>;
  }

  // 加载失败＝没有可保存的基线：面板替换为失败态（重试成功后恢复表单），
  // 防止「表单显示为空 → 作者补两句 → 保存整卡覆盖库里已有内容」（c-silent-data-guards）
  if (c.loadError) {
    return (
      <div className="opt" data-testid="arc-load-error" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        <span>主线卡没加载出来——为避免覆盖已有内容，暂时不能编辑保存。</span>
        <button className="btn btn-ghost btn-sm" data-testid="arc-reload" onClick={c.reload}>
          重新加载
        </button>
      </div>
    );
  }

  return (
    <div className="story-arc-form">
      {/* ① 这本书从头到尾说什么 */}
      <div className="field">
        <label>
          这本书从头到尾说什么{" "}
          <span className="opt">比简介更全 · 可以剧透 · 建议 600 字以内——写章、定卷纲都照着这段来</span>
        </label>
        <textarea
          className="textarea"
          style={{ minHeight: 150 }}
          rows={6}
          placeholder={"顺着写：主角从哪起步 → 谁在拦他 → 最后换来什么。\n\n例：杂役弟子林拾在柳安坊市当值，捡到父亲留下的残页……"}
          value={arc.fullstory}
          disabled={saving}
          data-ai-field="fullstory"
          data-od-id="arc-fullstory"
          onChange={(e) => patch({ fullstory: e.target.value })}
        />
      </div>

      {/* ② 结局是什么：三个问题让作家回答，答完即锚 */}
      <div className="field">
        <label>
          结局是什么 <span className="opt">三个问题，想到哪答哪、可全空——答上来，往后写就不容易跑偏</span>
        </label>
        <div style={{ display: "grid", gap: 12 }}>
          <div>
            <label style={{ fontWeight: 600, color: "var(--fg)" }}>
              ① 故事的最后一幕，镜头里是什么画面？
            </label>
            <input
              className="input"
              style={{ marginTop: 5 }}
              placeholder="例：丹阁首座在戒律堂认罪，林拾把父亲的旧物摆回书架，坊市人声如常。"
              value={arc.ending.scene}
              disabled={saving}
              data-ai-field="ending.scene"
              data-od-id="arc-ending-scene"
              onChange={(e) => patch({ ending: { ...arc.ending, scene: e.target.value } })}
            />
          </div>
          <div>
            <label style={{ fontWeight: 600, color: "var(--fg)" }}>
              ② 走到终点时，主角变成了什么样的人？
            </label>
            <input
              className="input"
              style={{ marginTop: 5 }}
              placeholder="例：从怕事的杂役成为青梧宗执卷人——不再依赖听漏，也听得见人心。"
              value={arc.ending.hero}
              disabled={saving}
              data-ai-field="ending.hero"
              data-od-id="arc-ending-hero"
              onChange={(e) => patch({ ending: { ...arc.ending, hero: e.target.value } })}
            />
          </div>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <label style={{ fontWeight: 600, color: "var(--fg)" }}>
                ③ 合上书那一刻，你想让读者心里留下什么感觉？
              </label>
              <button
                type="button"
                className="text-btn"
                style={{ marginLeft: "auto", fontSize: 12 }}
                disabled={saving}
                data-od-id="arc-tone-ai-fill"
                onClick={() => void runAi("tone")}
                title="让 AI 按你的题材给个建议，采不采纳你说了算"
              >
                让助手办
              </button>
            </div>
            <input
              className="input"
              style={{ marginTop: 5 }}
              placeholder="例：先悲后喜 / 苦尽甘来 / 意难平——用自己的话"
              value={arc.ending.tone}
              disabled={saving}
              data-ai-field="ending.tone"
              data-od-id="arc-ending-tone"
              onChange={(e) => patch({ ending: { ...arc.ending, tone: e.target.value } })}
            />
          </div>
        </div>
      </div>

      {/* 「怎么写」搭建法（guide 家族） */}
      <ArcGuide />

      <p className="opt" style={{ fontSize: 12, margin: "-4px 0 16px" }}>
        主线是总方向盘，不拦写作：没填也不影响直接去建卷写章。
      </p>

    </div>
  );
});

/** 「怎么写」搭建法——编辑口吻，四条 + 公式 + 别踩（storyline-settings-v2 定稿文案） */
function ArcGuide() {
  const [open, setOpen] = useState(false);
  return (
    <div className="guide" data-od-id="arc-guide">
      <button className="guide-toggle" type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="gt-b">「怎么写」搭建法</span>
        <span className="gt-s">和简介有什么不同 → 顺着讲就行 → 心里装个问题 → 结局先想好 · 点开看每条怎么写</span>
        <span className="gt-c">{open ? "收起" : "展开"}</span>
      </button>
      {open && (
        <div className="guide-body">
          <div className="g-row"><span className="g-name">和简介不一样</span><span className="g-body">简介是写给读者的：藏悬念、留钩子、不剧透。这一栏写给你自己（和 AI）看：<b>把谜底摊开说</b>——故事怎么开始、怎么斗、怎么收场，都说透。<em>简介以后改十遍没关系，这一段定了就别轻易动——往后每一章都照着它来。</em></span></div>
          <div className="g-row"><span className="g-name">顺着讲就行</span><span className="g-body">像给朋友剧透一个故事那样写：主角<em>一开始什么处境、碰上什么事</em>，对手<em>怎么一步步紧逼</em>、他付了什么代价，<em>最后怎么收场</em>。不用管分几卷、每卷几章——那是动笔以后的事。</span></div>
          <div className="g-row"><span className="g-name">心里装个问题</span><span className="g-body">好故事都是读者读到最后才解开的那一个问题。<em>例：父亲到底出了什么事？那半卷残页里藏着谁的秘密？</em>写这一栏时心里带着它，每一段都会往它身上使劲。</span></div>
          <div className="g-row"><span className="g-name">结局先想好</span><span className="g-body">最后一幕是什么画面？主角最后成了什么样的人？读者合上书是什么滋味？<em>这三问答上来，往后写每一章都知道自己在往哪儿走。</em>没想好就先空着，想到哪答哪。</span></div>
          <span className="g-formula">搭骨架公式：<b>他从哪起步 + 谁在拦他 + 最后换来什么</b></span>
          <p className="g-dont">别踩：把简介原样抄一遍（这里要的是更全的底细，含糊的地方都说透）；写成一份卷纲（分几卷、每卷几章，动笔再安排）；把配角小传一股脑塞进来（角色的账去角色页记）；结局全空着（越往后写越容易散）。</p>
        </div>
      )}
    </div>
  );
}

export default StoryArcForm;
