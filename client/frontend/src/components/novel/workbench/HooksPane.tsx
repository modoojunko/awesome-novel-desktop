/** 「伏笔」页签（第 8 个，storyline.html hooksHTML 复刻）：
 *  章内台账投影——全书统一维护的伏笔按埋点章展示，本章埋下/回收的条目高亮。
 *  volumeScope（卷选中态）：截至该卷末的台账投影，逐条标注本卷埋下/本卷回收/
 *  跨卷悬置（c-volume-view-storyline）。
 *  manage（c-hooks-out-of-settings）：章内页签＝维护区（HooksLedgerPanel，原设定页
 *  伏笔卡迁入）本体，零额外 chrome——同一条伏笔全页只出现一次，状态三档（活跃/
 *  已收束/废弃）让作家自决策（真机反馈 2026-12-11 拍板：标题/徽标/本章标注全退役，
 *  「N 条待收束」由维护区活跃分组计数自明）。归档提案也并入维护区（提案分组＋提案
 *  卡，同日拍板「提案与账合并」）。只在章内挂载，卷视图保持只读投影。
 *  数据源：useHooksLedger（真表 novel_hooks 投影＋卷章树 id→章号解析；
 *  c-og-hooks-projection 抽出共享，章纲页两格投影同源）。 */
import { useMemo } from "react";
import { chapterNoOf, parseChapterRef } from "@/lib/chapterRef";
import { useHooksLedger, type HookRow } from "@/hooks/useHooksLedger";
import HooksLedgerPanel from "@/components/novel/workbench/HooksLedgerPanel";
import type { HooksSelection } from "@/lib/chatRegistry";

export function HooksPane({
  projectId,
  chapterRef,
  volumeScope,
  manage = false,
  archived = false,
  onAskAssistant,
  onSelectionChange,
}: {
  projectId: string;
  chapterRef?: string;
  /** 卷选中态：截至该卷末的台账投影（埋点卷号 > 该卷的条目不显示） */
  volumeScope?: number;
  /** 章内页签挂维护区（c-hooks-out-of-settings）；卷视图不挂 */
  manage?: boolean;
  /** 本章已归档：归档提案并入维护区（HooksLedgerPanel 内拉取＋轮询） */
  archived?: boolean;
  /** 伏笔 AI → 统一助手（由 NovelWorkspace 沿章工作区传下） */
  onAskAssistant?: (message: string) => void;
  /** 当前选中伏笔上报（dock chips 的选中伏笔工具参数来源） */
  onSelectionChange?: (hook: HooksSelection | null) => void;
}) {
  const { hooks, chapters, error } = useHooksLedger(projectId);

  const chapterNo = useMemo(() => {
    return chapterRef ? chapterNoOf(chapterRef) : undefined;
  }, [chapterRef]);

  const currentId = useMemo(() => {
    if (!chapterRef) return null;
    const hit = chapters.find((c) => c.chapter === chapterNo && c.ref === chapterRef);
    return hit?.id ?? chapters.find((c) => c.chapter === chapterNo)?.id ?? null;
  }, [chapters, chapterNo, chapterRef]);

  // 章 id → 卷号（卷域投影：埋点/回收的卷归属解析；开书设定无埋点 → 视作第 0 卷）
  const volOfChapter = useMemo(() => {
    const m = new Map<string, number>();
    for (const c of chapters) {
      const p = parseChapterRef(c.ref);
      if (p) m.set(c.id, p.vol);
    }
    return m;
  }, [chapters]);

  const labelOf = (id: string | null): string | null => {
    if (!id) return null;
    const hit = chapters.find((c) => c.id === id);
    return hit ? `第 ${hit.chapter} 章` : null;
  };
  const titleOf = (id: string | null): string => {
    if (!id) return "";
    return chapters.find((c) => c.id === id)?.title ?? "";
  };

  // 废弃条目不进投影（用户拍板 09-29）：汇总/计数/台账行同口径；恢复入口在设定页
  const visible = useMemo(
    () => hooks.filter((h) => h.status !== "abandoned"),
    [hooks],
  );

  // 卷域口径：可见性（埋点卷 ≤ 该卷）＋ 归类标注（本卷埋下/本卷回收/跨卷悬置）
  const scoped = useMemo(() => {
    if (volumeScope == null) return null;
    const visibleScoped = visible.filter((h) => {
      const pv = h.introduced_chapter_id
        ? (volOfChapter.get(h.introduced_chapter_id) ?? 0)
        : 0;
      return pv <= volumeScope;
    });
    const tagOf = (h: HookRow): string => {
      const rv = h.resolved_chapter_id
        ? (volOfChapter.get(h.resolved_chapter_id) ?? null)
        : null;
      const pv = h.introduced_chapter_id
        ? (volOfChapter.get(h.introduced_chapter_id) ?? 0)
        : 0;
      if (rv != null && rv === volumeScope) return "本卷回收";
      if (pv === volumeScope) return "本卷埋下";
      if (h.status === "active") return "跨卷悬置";
      return "跨卷已收";
    };
    return visibleScoped.map((h) => ({ h, tag: tagOf(h) }));
  }, [visible, volOfChapter, volumeScope]);

  const openCount = visible.filter((h) => h.status === "active").length;
  const plantHere = visible.filter((h) => h.introduced_chapter_id === currentId).length;
  const resolveHere = visible.filter((h) => h.resolved_chapter_id === currentId).length;

  // 该收了基准章号（c-hooks-advance-ledger）：章态＝当前章；卷域＝该卷末章
  const dueBaseChNo = useMemo(() => {
    if (volumeScope != null) {
      let m: number | null = null;
      for (const c of chapters) {
        const p = parseChapterRef(c.ref);
        if (p?.vol === volumeScope && (m == null || c.chapter > m)) m = c.chapter;
      }
      return m;
    }
    return chapterNo ?? null;
  }, [chapters, volumeScope, chapterNo]);
  const chNoOfId = (id: string | null): number | null => {
    if (!id) return null;
    const hit = chapters.find((c) => c.id === id);
    return hit?.chapter ?? null;
  };

  if (error) return <p className="vempty">{error}</p>;

  // 台账行（只读投影渲染；hit＝本章埋下或回收的条目）
  const renderRow = ({ h, tag }: { h: HookRow; tag: string | null }) => {
    const hit =
      (currentId && h.introduced_chapter_id === currentId) ||
      (currentId && h.resolved_chapter_id === currentId);
    const state =
      h.status === "resolved"
        ? `已收 · ${labelOf(h.resolved_chapter_id) ?? "—"}`
        : "悬置";
    // 推进与该收了（c-hooks-advance-ledger）：mentioned 晚于埋点才显；
    // planned ≤ 基准章号（章态=当前章/卷域=卷末章）标「该收了」
    const advancedNo =
      h.status === "active" &&
      h.mentioned_chapter_id &&
      h.mentioned_chapter_id !== h.introduced_chapter_id
        ? chNoOfId(h.mentioned_chapter_id)
        : null;
    const plannedNo = h.status === "active" ? chNoOfId(h.planned_chapter_id) : null;
    const due = plannedNo != null && dueBaseChNo != null && plannedNo <= dueBaseChNo;
    return (
      <div className={`hp-row${hit ? " hit" : ""}`} key={h.id}>
        <span className="hp-name">
          <em className="hp-code">{h.code}</em>
          {h.description}
          <em className="hp-origin">
            埋于 {labelOf(h.introduced_chapter_id) ?? "开书"}
            {titleOf(h.introduced_chapter_id) ? ` · ${titleOf(h.introduced_chapter_id)}` : ""}
            {advancedNo != null ? ` · 最近推进 第 ${advancedNo} 章` : ""}
            {plannedNo != null ? ` · 计划收 第 ${plannedNo} 章` : ""}
          </em>
        </span>
        <span className={`hp-state${h.status === "active" ? " open" : ""}`}>
          {volumeScope != null && tag ? `${tag} · ` : ""}
          {state}
          {due && <em className="hp-due">该收了</em>}
        </span>
      </div>
    );
  };

  // manage 态（真机反馈 2026-12-11 拍板「直接复用维护区，状态让作家决策」）：页签零
  // 额外 chrome——投影/上下文块/页签标题/徽标/本章标注全部退役，同一条伏笔全页只
  // 出现一次（列表行＋选中卡）；状态三档（活跃/已收束/废弃）＋该收了标＝作家的
  // 决策面，「N 条待收束」由维护区活跃分组计数自明。卷视图保持只读投影。
  if (manage) {
    return (
      <div className="hooks-pane" data-od-id="hooks-pane">
        <div className="hooks-manage" data-od-id="hooks-manage">
          <HooksLedgerPanel
            projectId={projectId}
            chapterRef={chapterRef}
            archived={archived}
            onAskAssistant={onAskAssistant}
            onSelectionChange={onSelectionChange}
          />
        </div>
      </div>
    );
  }

  return (
    <div className="hooks-pane" data-od-id="hooks-pane">
      <p className="seg-title">
        伏笔台账{" "}
        <span className="note">
          {volumeScope != null
            ? `截至第 ${volumeScope} 卷末 · 只读投影 · 本卷埋下/回收逐条标注`
            : "全书统一维护 · 记下埋点与回收章 · 本章条目高亮"}
        </span>
      </p>
      {volumeScope != null && scoped ? (
        <p className="hp-sum">
          <b>{scoped.filter((x) => x.tag === "本卷埋下").length}</b> 条本卷埋下 ·{" "}
          <b>{scoped.filter((x) => x.tag === "跨卷悬置").length}</b> 条跨卷悬置 ·{" "}
          <b>{scoped.filter((x) => x.tag === "本卷回收").length}</b> 条本卷回收
        </p>
      ) : (
        <p className="hp-sum">
          <b>{visible.length}</b> 条 · <b>{openCount}</b> 条悬置
          {plantHere > 0 && (
            <>
              {" "}
              · 本章埋下 <b>{plantHere}</b>
            </>
          )}
          {resolveHere > 0 && (
            <>
              {" "}
              · 本章回收 <b>{resolveHere}</b>
            </>
          )}
        </p>
      )}
      {volumeScope != null && scoped && scoped.length === 0 && (
        <p className="vempty">截至这一卷末，还没有关联的伏笔。在章内「伏笔」页签的台账里登记。</p>
      )}
      {volumeScope == null && visible.length === 0 && (
        <p className="vempty">还没有伏笔条目。在章内「伏笔」页签的台账里登记。</p>
      )}
      {(volumeScope != null && scoped && scoped.length > 0
        ? true
        : volumeScope == null && visible.length > 0) && (
        <div className="hp-ledger">
          {(scoped ?? visible.map((h) => ({ h, tag: null as string | null }))).map(renderRow)}
        </div>
      )}
      {visible.length > 0 && (
        <p className="foot-note">
          台账在章内「伏笔」页签维护；归档时 AI 的登记提案也在该页签确认。
        </p>
      )}
    </div>
  );
}
