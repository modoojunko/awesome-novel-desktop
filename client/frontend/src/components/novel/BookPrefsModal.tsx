// 本书偏好弹窗（book.html #modalPrefs 复刻，PR 5）：
// 字号/行距/归档 AI 摘要 per-book（pref.book.{pid}.*，全局偏好兜底）+ 账号行。
// 工作台 appbar「设置」入口专用（list.html 全局偏好弹窗仍走 PrefsModal）。
// 产品化（ADJUSTMENTS）：升级 PRO 按钮链升级弹窗（S端 门户），账号行 tier 用真实 /auth/verify。
import { useEffect, useRef, useState } from "react";
import Modal from "@/components/design/Modal";
import UpgradeModal from "@/components/novel/UpgradeModal";
import { api } from "@/lib/api";
import { isLoggedIn } from "@/lib/auth";
import {
  CHAPTER_WORD_TARGET_DEFAULT,
  CHAPTER_WORD_TARGET_MAX,
  CHAPTER_WORD_TARGET_MIN,
  chapterWordTargetIssue,
  getCachedChapterWordTarget,
  loadChapterWordTarget,
  saveChapterWordTarget,
} from "@/lib/chapterTarget";
import { toast } from "@/lib/toast";
import { tierLabel as sharedTierLabel } from "@/lib/tier";
import { formatVersion, useClientVersion } from "@/lib/version";
import {
  getBookArchiveAiSummary,
  getBookFontSize,
  getBookLineHeight,
  setBookArchiveAiSummary,
  setBookFontSize,
  setBookLineHeight,
  type FontSizePref,
  type LineHeightPref,
} from "@/lib/prefs";

const FONT_SIZES: { v: FontSizePref; label: string }[] = [
  { v: "fs-s", label: "小" },
  { v: "fs-m", label: "中" },
  { v: "fs-l", label: "大" },
];
const LINE_HEIGHTS: { v: LineHeightPref; label: string }[] = [
  { v: "lh-tight", label: "紧凑" },
  { v: "lh-comfy", label: "舒适" },
  { v: "lh-loose", label: "宽松" },
];

function tierLabel(r: any): string {
  if (!isLoggedIn()) return "未登录 · 单机使用";
  // 文案单源 lib/tier.ts（c-account-control-center）：会员档统一「PRO 会员」
  return sharedTierLabel(r ?? {});
}

export default function BookPrefsModal({
  open,
  onClose,
  projectId,
}: {
  open: boolean;
  onClose: () => void;
  projectId: string;
}) {
  const [fs, setFs] = useState<FontSizePref>("fs-m");
  const [lh, setLh] = useState<LineHeightPref>("lh-comfy");
  const [aiSummary, setAiSummary] = useState(true);
  // 章节默认字数（c-chapter-default-words）：字符串态容纳输入中途（空/超界由保存时归一）
  const [wordTarget, setWordTarget] = useState(String(CHAPTER_WORD_TARGET_DEFAULT));
  // 后端回灌不打架守卫：作家已动过输入框就不再覆盖——回灌 GET 慢于手速时，
  // 晚到的 setWordTarget 会把已输入的值冲回旧值（保存出去的就是被冲掉的值）
  const wordTouchedRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [tier, setTier] = useState<string>("");
  const [isMember, setIsMember] = useState(false);
  const [showUpgrade, setShowUpgrade] = useState(false);
  const version = useClientVersion();

  useEffect(() => {
    if (!open) return;
    setFs(getBookFontSize(projectId));
    setLh(getBookLineHeight(projectId));
    setAiSummary(getBookArchiveAiSummary(projectId));
    // 字数是唯一走后端的偏好（生成链要用）：弹窗开启时从后端回灌缓存与输入框；
    // 失败回落缓存值（不打扰——保存时另有明确报错）
    setWordTarget(String(getCachedChapterWordTarget(projectId)));
    wordTouchedRef.current = false;
    let alive = true;
    loadChapterWordTarget(projectId)
      .then((v) => {
        if (alive && !wordTouchedRef.current) setWordTarget(String(v));
      })
      .catch(() => {
        // 后端不可达：保持缓存值
      });
    api
      .post("/auth/verify")
      .then((r: any) => {
        setTier(tierLabel(r));
        setIsMember(!!r?.is_member && !r?.expired);
      })
      .catch(() => {
        setTier(tierLabel(null));
        setIsMember(false);
      });
    return () => {
      alive = false;
    };
  }, [open, projectId]);

  const save = async () => {
    if (saving) return;
    // 越界/非整数输入拦在保存前（对齐逐章 word_target 拦截口径）：
    // 静默改写成缺省会让「输入的数」与「落库的数」不一致且无提示（评审 2026-10-10）
    const issue = chapterWordTargetIssue(wordTarget);
    if (issue) {
      toast.error(issue);
      return;
    }
    setSaving(true);
    try {
      // 先写后端（生成侧权威）再收尾：失败保持弹窗可重试，本地缓存不被写坏
      await saveChapterWordTarget(projectId, wordTarget);
    } catch {
      setSaving(false);
      toast.error("章节默认字数保存失败，请重试");
      return;
    }
    setSaving(false);
    setBookFontSize(projectId, fs);
    setBookLineHeight(projectId, lh);
    setBookArchiveAiSummary(projectId, aiSummary);
    onClose();
  };

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        title="设置 · 写作偏好"
        wbStyle
        footer={
          <>
            {/* 版本行（.note 走 wb-style 弹窗既有左置 muted 样式）：吃应用级缓存 */}
            <span className="note" data-od-id="pref-version">
              {formatVersion(version)}
            </span>
            <button className="btn btn-primary" onClick={save} disabled={saving}>
              保存
            </button>
          </>
        }
      >
        <div className="pref-row">
          <div>
            <div className="pl">默认字号</div>
            <div className="pm">新建章节的正文排版</div>
          </div>
          <span className="seg" data-od-id="seg-fontsize">
            {FONT_SIZES.map((o) => (
              <button
                key={o.v}
                className={fs === o.v ? "on" : undefined}
                onClick={() => setFs(o.v)}
              >
                {o.label}
              </button>
            ))}
          </span>
        </div>
        <div className="pref-row">
          <div>
            <div className="pl">默认行距</div>
            <div className="pm">长时写作建议「舒适」</div>
          </div>
          <span className="seg" data-od-id="seg-lineheight">
            {LINE_HEIGHTS.map((o) => (
              <button
                key={o.v}
                className={lh === o.v ? "on" : undefined}
                onClick={() => setLh(o.v)}
              >
                {o.label}
              </button>
            ))}
          </span>
        </div>
        <div className="pref-row">
          <div>
            <div className="pl">章节默认字数</div>
            <div className="pm">
              新建章节留空「本章目标字数」时按此值（
              {CHAPTER_WORD_TARGET_MIN}-{CHAPTER_WORD_TARGET_MAX}）；逐章可单独设定
            </div>
          </div>
          <input
            className="input num"
            id="pref-word-target"
            data-od-id="pref-word-target"
            type="number"
            min={CHAPTER_WORD_TARGET_MIN}
            max={CHAPTER_WORD_TARGET_MAX}
            step={100}
            aria-label="章节默认字数"
            style={{ width: 130 }}
            value={wordTarget}
            onChange={(e) => {
              wordTouchedRef.current = true;
              setWordTarget(e.target.value);
            }}
          />
        </div>
        <div className="pref-row">
          <div>
            <div className="pl">归档时 AI 摘要</div>
            <div className="pm">归档时用 AI 生成章节摘要；关闭后截取正文开头作摘要</div>
          </div>
          <span className="seg" data-od-id="seg-archsum">
            <button className={aiSummary ? "on" : undefined} onClick={() => setAiSummary(true)}>
              开
            </button>
            <button className={!aiSummary ? "on" : undefined} onClick={() => setAiSummary(false)}>
              关
            </button>
          </span>
        </div>
        <div className="pref-row">
          <div>
            <div className="pl">账号</div>
            <div className="pm">{tier || "…"}</div>
          </div>
          {!isMember && (
            <button
              className="btn btn-secondary btn-sm"
              id="pref-upgrade"
              onClick={() => {
                // 原型链：关偏好弹窗 → 开升级弹窗
                onClose();
                setShowUpgrade(true);
              }}
            >
              升级套餐
            </button>
          )}
        </div>
      </Modal>
      <UpgradeModal open={showUpgrade} onClose={() => setShowUpgrade(false)} />
    </>
  );
}
