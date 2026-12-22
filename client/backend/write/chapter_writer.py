"""ChapterContext builder — 素材包组装层（ai-prompt-crafting）。

提示词生产链的组装段：从 DB 确定性组装素材包（c-retire-prompt-polish 后这是提示词的
唯一生产式——大模型润色段已退役，存量历史润色行仍按 ``_POLISH_ANCHORS`` 判型）。
- ``build_chapter_context``：读全量数据源（设定/章纲全字段含提示词格子/前情）。
- ``ChapterContext.material_markdown()``：全量素材渲染面（原润色链的输入；润色退役后
  生产消费方暂缺，只由两路同源 golden 看住——是否随链退役见 c-retire-prompt-polish 登记）。
- ``ChapterContext.build_system_prompt()``：system 恒定层（本书设定，逐章一致）。
- ``ChapterContext.to_user_material()``：章级动态素材（c-write-prompt-layering 拆层，
  原 to_prompt 整包退役——恒定块上收 system 恒定层）。

裁剪预算（awesome-novel 量化口径）：世界观 ≤600 字、活跃伏笔 ≤8 条、角色 ≤5 人；
未填字段跳过，不产生 ``{...}`` 占位符。
"""

import json
import logging
import re

from sqlalchemy import select

from db import async_session
from filesystem.paths import BOOK_PREFS_PATH
from filesystem.storage import get_storage
from genres.service import build_genre_section, resolve_genre_context
from prompt.context import inject_world_setting
from settings.book_prefs_model import (
    CHAPTER_WORD_TARGET_DEFAULT as WORD_TARGET_DEFAULT,
)

# 别名保留：shared_constants_parity 钉「writer 与共享常量单一来源对齐」，缺失即红（#844 债）
from settings.book_prefs_model import (
    CHAPTER_WORD_TARGET_MAX as WORD_TARGET_MAX,  # noqa: F401 — parity 别名
)
from settings.book_prefs_model import (
    CHAPTER_WORD_TARGET_MIN as WORD_TARGET_MIN,  # noqa: F401 — parity 别名
)
from settings.book_prefs_model import (
    clamp_word_target,  # re-export：既有调用方口径不变
    effective_chapter_word_target,
)
from settings.character_model import (
    WRITE_STATE_KEYS as _WRITE_STATE_KEYS,
)
from settings.render import (
    style_section,
)
from settings.world_model import render_red_lines

logger = logging.getLogger(__name__)

# 目标字数夹取区间与缺省＝settings/book_prefs_model 单源（作品偏好「章节默认字数」
# 与逐章 word_target 同组数值；前端镜像 src/lib/chapterTarget.ts，parity 对拍）：
# 本模块沿用 WORD_TARGET_* 历史名。

# 主线注入预算（storyline-settings-v2 D4）：存储不截断，写章组装是唯一裁剪点
STORY_ARC_INJECT_MAX = 600


def word_target_floor(target: int) -> int:
    """字数下限（目标 -10%）：提示词文案与完成时校验（write/router）共用的同一口径。"""
    return int(target * 0.9)


# 「字数与场景分量」节锚（c-scene-density）：to_user_material 判发（有剧情条目即发
# 定性行）、should_refresh_stored_prompt 判存量行缺锚，两处共用此名单源。
# 用户拍板 2026-10-13：字数对结构的正确用法是「评估场景条数」；SHALL NOT 向模型投出
# 「每条写 N 字」的配额结论——逐场数字配额会诱导每场注水凑数，是另一种 AI 指纹。
# 场景体量由场面本身决定，全章体量由「下限要求＋写足句」管。
SCENE_SHARE_ANCHOR = "字数与场景分量"


def clip_story_arc(text: str, limit: int = STORY_ARC_INJECT_MAX) -> str:
    """主线全文注入裁剪：超预算截断到句读处，避免提示词超载。"""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    # 截到最后一个句读（句号/问叹号/分号），找不到就从尾部分词处截
    for i in range(len(cut) - 1, max(len(cut) - 80, 0), -1):
        if cut[i] in "。！？；…":
            return cut[: i + 1]
    return cut


# 上章结尾原文注入（c-chapter-seam-hardcut）：写作端尾段取文单源。
# 拆章进场取文（chapters/ai_plan.resolve_prev_chapter_ending）共用句边界回退。
PREV_TAIL_MAX_CHARS = 800
# 句边界闭合字符：回退起头落在这类字符之后，保证不以残句开头
# （含弯引号 ”——台词以「……！”」收尾时闭合符也是边界，防尾块以孤立右引号开头）
_SENTENCE_BOUNDARY_CHARS = "。！？…」』”"


def clip_tail_to_sentence_boundary(text: str, max_chars: int) -> str:
    """取 text 末尾 ≤max_chars 字，起头回退到句边界之后（不以残句开头）。

    窗口内无可用边界（唯一句边界紧贴末尾等）时向更早处扩窗找边界——
    起头完整优先于预算；仍找不到（极端病态无标点文本）原样返回尾部。"""
    t = (text or "").strip()
    if not t or len(t) <= max_chars:
        return t
    start = len(t) - max_chars
    cut = t[start:]

    def _clean_tail(raw: str) -> str:
        # 边界后若紧跟闭合引号（台词以「……！”」收尾），一并吃掉，防孤立右引号开头
        return raw.lstrip().lstrip("」』”").lstrip()

    for i, ch in enumerate(cut):
        if ch in _SENTENCE_BOUNDARY_CHARS and i < len(cut) - 1:
            tail = _clean_tail(cut[i + 1 :])
            if tail:
                return tail
    for j in range(start - 1, max(start - max_chars, -1), -1):
        if t[j] in _SENTENCE_BOUNDARY_CHARS:
            return _clean_tail(t[j + 1 :])
    return cut


def clip_tail_paragraphs(text: str, max_chars: int = PREV_TAIL_MAX_CHARS) -> str:
    """按段落边界从末向前累加至 ≤max_chars 字；单独一段超限时段内回退句边界。"""
    paras = [p.strip() for p in (text or "").split("\n") if p.strip()]
    if not paras:
        return ""
    kept: list[str] = []
    total = 0
    for para in reversed(paras):
        if total + len(para) > max_chars:
            if not kept:
                kept.append(clip_tail_to_sentence_boundary(para, max_chars))
            break
        kept.append(para)
        total += len(para)
    return "\n".join(reversed(kept))


# 上章结尾块标题（c-chapter-seam-hardcut）：素材包与组装提示词两路同款定位句、
# 各自标题风格（【】标签 vs ## 节）。
_PREV_TAIL_TITLE_MD = "【上章结尾（原文）】"
_PREV_TAIL_TITLE_USER = "## 上章结尾（原文）"


def render_previous_tail(
    tail: str,
    has_semantic_prev: bool = True,
    title: str = _PREV_TAIL_TITLE_MD,
) -> str:
    """上章结尾（原文）块：material_markdown 与 to_user_material 两路同源注入。

    定位句三合一——直接接下去写＋原文已有画面信息不重述＋（有语义前情时）
    衔接画面与「章末落点」摘要出入以原文为准（仲裁句仅在语义前情在场时携带）。
    """
    tail = (tail or "").strip()
    if not tail:
        return ""
    arbitration = (
        "；衔接画面与「章末落点」摘要有出入时，以这段原文为准"
        if has_semantic_prev
        else ""
    )
    head = (
        "定位：以下是上一章正文的结尾原文，本章第一段从这里直接接下去写；"
        "原文里已有的画面与信息不重述" + arbitration + "。"
    )
    return f"{title}\n{head}\n{tail}"

# 读者获得类型（micro_payoffs.kind）中文标签单源（c-og-slim-v2）。
# 进提示词一律用中文标签，禁英文枚举键（`clue`/`reveal`…）——中文提示词里夹 slug
# 会让模型把它当英文关键词复读。前端镜像见 chapterForm.ts 的 PAYOFF_KINDS
# （parity 测试逐字对拍，见 tests/test_shared_constants_parity.py）。
MICRO_PAYOFF_LABELS = {
    "clue": "线索",
    "reveal": "真相揭示",
    "twist": "反转",
    "emotion": "情绪共鸣",
    "power": "实力成长",
    "relation": "关系进展",
    "relief": "压力释放",
}

_CH1_PREVIOUS = "无前置章节，开篇直接切入角色当下行动，禁止大段世界观背景介绍。"

# 写作铁律（c-write-prompt-layering）：文本迁入 prompts/write_chapter.prompt 的
# system 恒定层（「## 输出契约」段，含「本章必须完成视为已写情节」仲裁句），
# WRITING_IRON_RULES 常量随之退役——改铁律改模板，不再动代码。

# 收尾重申行（同词不同句，防被当回声）：_stream_chapter 在 user 内容最末字节
# 强制追加，不落库、不进弹窗预览，对存量稿路径与重组路径同样生效。
# c-scene-density（2026-10-13）：补「每个场景写足」——原行只重申停笔，是全文
# 最硬的位置信号，模型读到的最后指令是「到落点一个字不多写」，与字数下限对冲。
# 「场景写足」句与 to_user_material 分量行同义不同句（逐字复读会被当回声折价）。
# 停笔两句（评审修）：原「停在素材「章末落点」的画面/瞬间上」「末句落在动作、
# 台词或声响上」与 system 契约第 5 条逐字重叠 10-11 字，改同义句式；术语
# （「章末落点」「动作、台词或声响」「一句未展开的新动向」）按跨层同词原则保留。
WRITE_CLOSING_LINE = (
    "输出：仅正文，无标题、无总结、无引导语、无 Markdown；段落之间直接换行，不留空行；"
    "每个场景都写足——这一场戏从起手写到见分晓，一个动作要激起一个反应，"
    "这条没到分量不换下一场；不足目标字数就回到当前场景继续展开，"
    "落点是收笔的位置，不是提前收卷的理由；"
    "结尾收在「章末落点」那一瞬，末句停在动作、台词或声响；"
    "落点是局面陈述或未给动向时以一句未展开的新动向（已登场势力的新压力）硬切，"
    "收束章停在落点本身；落点之后不写一个字。"
)


def normalize_generated_prose(text: str) -> str:
    """AI 生成产物分段归一（c-write-prompt-layering 后续修复）：段间空行收敛为
    单个换行，并去首尾换行。

    背景：prose 契约＝单换行分段，编辑器把每个空行保留为空段落（作者手写稿契约）；
    模型按 LLM 默认习惯发的段间空行会在正文里渲染成成片空段落。生成/续写出口在此
    收敛——只管 AI 产物，不碰作者手写稿（save/save_prose 不归一）。"""
    return re.sub(r"\n{2,}", "\n", text or "").strip("\n")


# 续写接缝窗口（c-shortfall-refill）：比章际接缝（800）略宽——补写要接住的是
# 本章节奏，不只是最后画面；全文进 prompt 的 token 成本不取。
REFILL_TAIL_MAX_CHARS = 1200


def refill_instruction(actual: int, target: int, floor: int) -> str:
    """续写指令行（c-shortfall-refill）：章级下限要求的合法续写表述——
    只报「已写多少、距下限差多少、补写到哪里停」，SHALL NOT 投逐场字数配额
    （用户拍板 2026-10-13：字数只评估结构不投结论）。措辞与分量行/收尾行
    同词不同句（治理钉子 test_refill_line_not_verbatim_of_closing 守 <8）。"""
    gap = max(0, floor - actual)
    return (
        f"续写任务：本章现有正文 {actual} 字，距本章下限 {floor} 字（本章目标 {target}）"
        f"尚缺 {gap}。请从「已写正文」的末拍接着往下写："
        "不重述、不改写已写内容，同一时空同场景顺下去，一场接一场继续，"
        "补够下限或写到素材「章末落点」，先到者收笔；只发新写的正文。"
    )


def build_refill_material(ctx: "ChapterContext", existing_prose: str) -> str:
    """续写 user 层（c-shortfall-refill）：章级素材包原样复用（同素材＝同判定口径）
    ＋已写正文尾窗＋续写指令行；system 恒定层与收尾行由调用端点按生成同款追加。"""
    tail = clip_tail_paragraphs(existing_prose, REFILL_TAIL_MAX_CHARS)
    return ctx.to_user_material() + (
        "\n\n## 已写正文（末段窗口，只用于接笔，逐字输出禁止）\n"
        + tail
        + "\n\n"
        + refill_instruction(
            len(normalize_generated_prose(existing_prose)),
            ctx.word_target,
            word_target_floor(ctx.word_target),
        )
    )


# 旧版整包行判定标记：粗组存稿行按恒定块标题；润色稿行按 _POLISH_ANCHORS 三锚
# 同现（凡成功落库的润色行必然满足，新 user 层不含「任务指示」「质感」两词）。
_LEGACY_HEADING_MARKERS = (
    "## 角色定位",
    "## 故事背景",
    "## 题材设定",
    "## 文风",
    "## 原则与禁忌",
)


def resolve_persona(style_setting: dict) -> str:
    """身份句单源（c-write-prompt-layering）：手填优先，空串/缺失兜底。

    get(key, default) 对「键存在但值为空串」不生效——历史「你是。」缺陷根因。
    system 恒定层与素材包（【叙事身份】）同源消费，SHALL NOT 出现两个身份表述。
    尾部句读剥离（c-cast-split-user-layer 配套）：role 由作者/AI 手写，句尾带不带
    句号不可预期——模板「叙事身份：{persona}。」自带句号，此处归一化；省略号
    （……）不算句尾，剥了会剩半句。纯句读 role（如「。」）剥后为空，与空串同路
    兜底默认——否则「你是。」残句缺陷借纯标点输入复活。
    """
    raw = str((style_setting or {}).get("role") or "").strip()
    stripped = re.sub(f"[{re.escape('。，,；;．.！!？?')}]+$", "", raw)
    return stripped or "一位小说家"


def legacy_prompt_kind(text: str) -> str:
    """持久化 write-prompt 行的旧版整包分型（c-write-prompt-layering 分级引导）。

    - "polished"：润色三锚同现（润色产出行，可能含作者手改）→ 只做信息性提示，
      SHALL NOT 引导以未润色重组稿覆盖。先于 raw 判定——润色输入素材含【故事背景】
      【文风】块，产物可能回显「## 故事背景/## 文风」节头，若节头优先会把刚润色的
      行误判成 raw、复活「建议刷新覆盖润色稿」循环（评审 P2）；
    - "raw"：命中恒定块标题且无三锚（旧粗组整包手存稿——旧 to_prompt 不含「任务指示」
      锚，不会被误升为 polished）→ 弹窗建议「刷新提示词」；
    - ""：新分层口径的行或无法判定。
    """
    if all(a in text for a in _POLISH_ANCHORS):
        return "polished"
    if any(m in text for m in _LEGACY_HEADING_MARKERS):
        return "raw"
    return ""


def is_legacy_write_prompt(text: str) -> bool:
    """是否旧版整包行（含恒定设定内容）——legacy_prompt_kind 的布尔便捷面。"""
    return legacy_prompt_kind(text) != ""


def should_refresh_stored_prompt(stored: str, ctx: "ChapterContext") -> bool:
    """存量 write-prompt 是否应被本轮重组稿取代（c-chapter-seam-hardcut；
    c-scene-density 扩场景分量锚）。

    润色稿是作者资产（三锚判定同 legacy_prompt_kind），任何缺锚都不许覆盖它；
    其余存量行任一分支命中即重组——
    ① 缺「上章结尾」块（旧版组装的行）而本轮素材含该块（previous_tail 非空）；
    ② 缺「字数与场景分量」节——新组装恒含此节（字数线无条件出），缺锚必是
      本批之前的行，不回落则老章重写拿到旧行、字数链对其打五折（产品评审 2026-10-13）。
    GET 预览与生成端点共用本判定，保证弹窗展示与实际生成的来源一致。"""
    if not stored or legacy_prompt_kind(stored) == "polished":
        return False
    if ctx.previous_tail and "上章结尾" not in stored:
        return True
    # c-agent-kb-memory 3.1：写作规矩是正文生效面；新确认/修改/停用/清除后
    # 存量 write-prompt 必须按当前快照重组，否则旧规矩会粘在存稿里继续生效。
    from assistant.memory import WRITING_RULES_HEADER

    current_rules = str(getattr(ctx, "writing_rules_section", "") or "")
    if current_rules:
        if current_rules not in stored:
            return True
    elif WRITING_RULES_HEADER in stored:
        return True
    return SCENE_SHARE_ANCHOR not in stored


async def assemble_write_prompt(
    root_path: str,
    chapter_ref: str,
    project_name: str,
    *,
    novel_id: str = "",
    fresh: bool = False,
) -> dict:
    """本章用户提示词组装单源（c-agent-dialog-prose）：助手 `read_write_prompt`
    工具与生成路径同调一层（c-retire-prose-aimodal 后 GET /write/prompt 端点退役）。

    fresh=True 忽略存量 write-prompt 行按当前素材重组（助手对话流恒 fresh：
    提示词以当前素材为准，作家过目的就是这份）；False 时存量行有效则优先
    （legacy 分级提示照旧，AI 弹窗语义）。返回
    {prompt, has_outline, polished, legacy, legacy_kind, warnings}。
    """
    ctx = await build_chapter_context(root_path, chapter_ref, project_name, novel_id=novel_id)
    outline = ctx.chapter_outline or {}
    # c-og-slim-v2：关键事件/段落规划退役 → 有章纲的判定＝概要或剧情条目
    has_outline = bool(outline.get("summary") or ctx.plot_items)
    if not fresh:
        from prompt.store import load_prompt

        existing = await load_prompt(root_path, chapter_ref, "write-prompt")
        if existing.strip() and not should_refresh_stored_prompt(existing, ctx):
            return {
                "prompt": existing,
                "has_outline": has_outline,
                "polished": True,
                "legacy": bool(legacy_prompt_kind(existing)),
                "legacy_kind": legacy_prompt_kind(existing),
                "warnings": ctx.lint_warnings,
            }
    return {
        "prompt": ctx.to_user_material(),
        "has_outline": has_outline,
        "polished": False,
        "legacy": False,
        "warnings": ctx.lint_warnings,
    }


def lint_assembled_prompt(
    required_changes: list[str], plot_items: list[str], hooks: list[dict]
) -> list[str]:
    """组装期素材病告警（c-write-prompt-layering）：不阻断生成，显式返回问题清单。

    两件：「本章必须完成」未被剧情条目覆盖（bigram 覆盖代理）、活跃伏笔混入
    已兑现（揭）记录。「爱用词∩世界观词表」无数据源，不在内（见 change Non-Goals）。
    """
    warns: list[str] = []
    if required_changes and not plot_items:
        warns.append(
            f"「本章必须完成」有 {len(required_changes)} 条但剧情条目为空，完成项缺拍点支撑"
        )
    elif required_changes and plot_items:
        plot_text = "\n".join(plot_items)
        for change in required_changes:
            grams = {
                change[i : i + 2] for i in range(len(change) - 1) if len(change) > 1
            }
            if grams and not any(g in plot_text for g in grams):
                warns.append(f"「本章必须完成」未获剧情条目覆盖：{change[:40]}")
    for h in hooks:
        desc = str(h.get("description", ""))
        if desc.startswith(("揭：", "揭:")):
            warns.append(f"活跃伏笔混入已兑现记录：{desc[:40]}")
    return warns


# 旧版润色行的三锚标记——c-retire-prompt-polish 后不再有新润色产物，本常量只服务
# 存量行判型（legacy_prompt_kind / should_refresh_stored_prompt）。
_POLISH_ANCHORS = ("任务指示", "红线", "质感")

# 剧情条目块（c-plot-split）：块名＋定位句钉死（两路同源 parity 回归校对到字）。
_PLOT_BLOCK_TITLE = "【本章剧情走向（分条）】"
_PLOT_BLOCK_ANCHOR = (
    "定位：首尾以章卡（章末落点/要撞的墙）为锚，中间推进以剧情条目为主干。"
)


def _plot_block(items) -> str:
    """剧情条目块单源渲染：一条一行（单条内换行折叠为空格），空清单回空串。

    material_markdown 与 to_prompt 两路唯一渲染入口（禁再两处手写拼接）；
    空剧情时两路产物逐字不变（golden 回归钉死）。
    """
    rows = [str(it) for it in (items or []) if str(it).strip()]
    if not rows:
        return ""
    lines = [_PLOT_BLOCK_TITLE, _PLOT_BLOCK_ANCHOR]
    lines += ["- " + " ".join(str(it).splitlines()).strip() for it in rows]
    return "\n".join(lines)


def _onstage_supporting_cast(ctx: "ChapterContext") -> str:
    """本章出场角色档案（c-cast-user-only）：反派/配角/未设角色卡按出场进 user 层。

    出场判定＝卡名或别名逐字出现在本章素材文本（章纲概要/要撞的墙/章末落点/
    剧情条目/前情/上章结尾原文/故事状态/必须完成）。主角不在此列——由
    to_user_material 的「本章视点角色」块无条件承载。无命中回空串（不出空节）。
    """
    from prompt.context import cast_profile_block

    story = ctx.story_state if isinstance(ctx.story_state, dict) else {}
    corpus_parts = [
        str(ctx.chapter_outline.get("summary") or ""),
        str(getattr(ctx, "challenge", "") or ""),
        ctx.ladder_exit or "",
        ctx.previous_context or ctx.previous_chapter_recap or "",
        ctx.previous_tail or "",
        json.dumps(story, ensure_ascii=False),
        *ctx.plot_items,
        *ctx.required_changes,
    ]
    corpus = "\n".join(p for p in corpus_parts if p)
    if not corpus:
        return ""
    items = []
    for it in ctx.cast_items:
        if it.get("role") == "主角":
            continue
        names = [str(it.get("name") or "").strip()]
        names += [str(a).strip() for a in (it.get("aliases") or []) if str(a).strip()]
        if any(n and n in corpus for n in names):
            items.append(it)
    return cast_profile_block(items) if items else ""


# ── 故事状态块（c-chapter-dossier）──────────────────────────────────────────

_STORY_STATE_TITLE = "【故事状态（截至上章）】"
_STORY_STATE_ANCHOR = (
    "定位：以下是截至上一章结束时的既成事实，用于保持连续性，不是本章任务；"
    "与本章剧情安排冲突时以本章为准，需要打破某条状态时必须显式写出转变契机。"
)
_STORY_STATE_RULE = (
    "规则：标「（不知）」的信息，该角色在对话与行动中不得表现出知情，"
    "不得提前摊牌或泄底。"
)
_STORY_STATE_PER_DOMAIN = 6  # 每域条数配额（章近优先＝折叠序取尾）
_STORY_STATE_ITEM_MAX = 40  # 单条渲染截断
_STORY_STATE_BLOCK_MAX = 1500  # 整块硬闸（超限从头丢最旧条并 warning，不静默）


def _clip_item(text: str, n: int = _STORY_STATE_ITEM_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s[:n]


def _story_state_lines(state: dict) -> dict[str, list[str]]:
    """折叠态四域 → 行字典（每域尾部取 _STORY_STATE_PER_DOMAIN 条，章近优先）。"""

    def _tail(rows):
        return list(rows or [])[-_STORY_STATE_PER_DOMAIN:]

    settings = [
        f"- {_clip_item(s.get('area')) or '设定'}：{_clip_item(s.get('content'))}"
        for s in _tail(state.get("settings"))
    ]
    relations = []
    for r in _tail(state.get("relations")):
        note = f"（{_clip_item(r.get('change_note'))}）" if r.get("change_note") else ""
        relations.append(
            f"- {r.get('owner', '?')}→{r.get('other', '?')}：{_clip_item(r.get('rel_type'))}{note}"
        )
    items = []
    for it in _tail(state.get("items")):
        if it.get("holder"):
            seg = f"- {it.get('name', '?')}：在{_clip_item(it.get('holder'), 20)}手中"
        else:
            seg = f"- {it.get('name', '?')}：{_clip_item(it.get('detail') or it.get('change_type'))}"
        items.append(seg)
    knowledge = []
    for k in _tail(state.get("knowledge")):
        fact = _clip_item(k.get("fact"))
        if k.get("learned"):
            knowledge.append(f"- {k.get('character', '?')}已得知「{fact}」")
        else:
            knowledge.append(f"- {k.get('character', '?')}仍不知道「{fact}」（{k.get('character', '?')}不知）")
    return {"设定": settings, "关系": relations, "物品": items, "角色认知": knowledge}


def _story_state_block(state: dict) -> str:
    """故事状态块单源渲染（c-chapter-dossier D5）：素材包与组装提示词两路唯一入口。

    - 输入＝story_state_upto 折叠态（只含已采纳∧已归档∧非 stale 章）；
    - 四域全空 → 空串（两路产物逐字不变）；stale 章跳过时块头注记；
    - 证据句不进消费段；每域 ≤6 条、单条 ≤40 字、整块 ≤1500 字硬闸。
    """
    groups = _story_state_lines(state or {})
    if not any(groups.values()):
        return ""
    # 整块硬闸：从最长域的头部丢最旧条直到达标（不静默）
    import logging as _logging

    def _total() -> int:
        return sum(len(x) for g in groups.values() for x in g)

    while _total() > _STORY_STATE_BLOCK_MAX:
        longest = max((k for k in groups if groups[k]), key=lambda k: len("".join(groups[k])), default=None)
        if longest is None or len(groups[longest]) <= 1:
            break
        groups[longest].pop(0)
        _logging.getLogger("uvicorn.error").warning(
            "story_state_block 超 %d 字硬闸，已丢弃最旧条目", _STORY_STATE_BLOCK_MAX
        )

    lines = [_STORY_STATE_TITLE, _STORY_STATE_ANCHOR]
    stale_refs = (state or {}).get("skipped_stale_refs") or []
    if stale_refs:
        lines.append(f"注：第 {'、'.join(str(r) for r in stale_refs[:5])} 章的章档基于旧设定，仅供参考。")
    for label, rows in groups.items():
        if rows:
            lines.append(f"◆ {label}：")
            lines.extend(rows)
    lines.append(_STORY_STATE_RULE)
    return "\n".join(lines)


def strip_code_fences(text: str) -> str:
    """剥掉模型偶尔包裹的 ```markdown 围栏（保留内部文本）。"""
    s = str(text).strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else ""
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    return s.strip()


class ChapterContext:
    """Holds all context data needed for writing a chapter."""

    def __init__(self):
        self.premise = ""
        # 主线（story_arc.fullstory＝从头到尾的全景，legacy premise 在归一里升位）：整本书
        # 怎么走的唯一归属；注入前经 clip_story_arc 裁剪（≤600 字）。
        # 2026-09-10 起题材面板不再有「剧情轨道」（与主线重复），注入改由这里承接。
        self.story_arc = ""
        self.world_setting = {}
        self.style_setting = {}
        self.hooks = []
        # 全书角色档案（c-write-prompt-layering 装、c-cast-split-user-layer 拆、
        # c-cast-user-only 收尾）：system 层零人物档案，主角卡进「本章视点角色」、
        # 反派/配角/未设角色按本章出场进 user 层
        self.cast_items: list[dict] = []
        # 组装期素材病告警（lint_assembled_prompt）：显式透出，不阻断
        self.lint_warnings: list[str] = []
        self.volume_outline = ""
        self.chapter_outline = {}
        self.characters = []
        self.previous_chapter_recap = ""
        self.novel_title = ""
        self.genre_section = ""
        # 题材标签（c-cast-split-user-layer 配套）：身份句「深耕{theme}题材」用；
        # 空时 values 兜底「网文」
        self.theme = ""
        # ── ai-prompt-crafting 素材扩展 ──────────────────────────────
        self.volume_no: int | None = None
        self.chapter_no: int | None = None
        self.word_target: int = WORD_TARGET_DEFAULT
        # 前情上下文（语义化文本，build 时生成）；空则回退 previous_chapter_recap
        self.previous_context: str = ""
        self.previous_context_semantic: bool = False
        # 上章结尾原文（c-chapter-seam-hardcut）：≤800 字段边界＋句边界裁剪；
        # 回退块化——章纲全空时语义前情缺席，由本块承载正文尾段
        self.previous_tail: str = ""
        # c-agent-kb-memory 3.1：已确认且有效的 writing_rule 块（正文专用；
        # note/decision/book_decisions 永不进入；空串＝无规则，提示词逐字不变）。
        self.writing_rules_section: str = ""
        # 3.4 来源/版本/预算投影（正文上下文来源快照，见 writing_context_snapshots）
        self.writing_rules_revision: str = ""
        self.writing_rules_content_ref: dict = {}
        self.writing_rules_included_count: int = 0
        self.writing_rules_omitted_count: int = 0
        self.writing_rules_snapshot_id: str = ""
        self.micro_payoffs: list[dict] = []
        self.ladder_exit: str = ""
        # c-chapter-plan-ai：拆章两格（挑战/阶段）——写正文素材消费
        # （c-og-slim-v2：「本章行动」退役）
        self.challenge: str = ""
        self.plot_stage: str = ""
        # c-plot-split：本章剧情条目（场景描述清单，非正文）——素材包【本章剧情走向（分条）】原料
        self.plot_items: list[str] = []
        # 开篇期位置标注（首章/开篇期，其余空）——与剧情抽卡【本章位置】同词同单源，
        # 驱动 system 恒定层「## 开篇期节奏」的分档
        self.chapter_position: str = ""
        self.required_changes: list[str] = []
        self.payoff_plan: dict = {}
        self.prohibitions: list[str] = []
        # c-og-slim-v2：mood_progression / emotional_hook 退役（页面无控件、语义并入
        # 主情绪与章末落点）——不再取数、不再注入。
        self.primary_mood: str = ""
        # c-chapter-dossier：故事状态（截至上章）——章档已采纳行的折叠态
        # （story_state_upto 产出）；空 dict 时素材包/提示词两路均不出块。
        self.story_state: dict = {}
        # 卷节奏拍位（c-volume-pacing）：已排卷的拍位上下文；None＝未配置/未排
        # （素材与行为同升级前）。形状见 volumes/pacing.py::beat_context。
        self.pacing: dict | None = None

    # ── 素材包（提示词原料）─────────────────────────────────────────

    def material_markdown(self) -> str:
        """结构化素材包：全部数据源按标签罗列（提示词/生成两路消费的渲染面）。"""
        blocks: list[str] = []
        title = f"《{self.novel_title}》素材包" if self.novel_title else "小说素材包"
        vol_ch = "、".join(
            f"{label} {no}"
            for label, no in (("卷", self.volume_no), ("章", self.chapter_no))
            if no is not None
        )
        blocks.append(f"# {title}" + (f"（{vol_ch}）" if vol_ch else ""))
        if self.writing_rules_section:
            blocks.append(self.writing_rules_section)

        role = resolve_persona(self.style_setting)
        blocks.append(f"【叙事身份】{role}")
        if self.genre_section:
            blocks.append(f"【题材】\n{self.genre_section}")
        style_sec = style_section(self.style_setting)
        if style_sec:
            blocks.append(f"【文风】\n{style_sec}")
        samples = self._style_samples()
        if samples:
            blocks.append(
                "【文风示范段（本书原文摘录）】\n"
                + "\n".join(f"〔{i + 1}〕{s}" for i, s in enumerate(samples))
            )

        task_lines = [
            (
                f"字数要求：写故事至少 {self.word_target} 字，可以多，不可以少——"
                f"低于 {word_target_floor(self.word_target)} 字即为不合格"
            ),
            (
                "扩写策略：情节拍点写完仍不足下限时，用对话交锋、感官细节、心理活动"
                "扩写既有场景补足，不得新增冲突事件，不得删改红线内容"
            ),
        ]
        goals = self._narrative_goals_lines()
        if goals:
            task_lines.append("叙事目标：\n" + "\n".join(f"- {g}" for g in goals))
        blocks.append("【任务指示】\n" + "\n".join(task_lines))

        prev = self.previous_context or self.previous_chapter_recap
        if prev:
            blocks.append(f"【前情上下文】\n{prev}")

        # c-chapter-seam-hardcut：上章结尾原文块（前情上下文之后；回退态时
        # 语义前情缺席，本块单独承载正文尾段）
        prev_tail = render_previous_tail(
            self.previous_tail,
            has_semantic_prev=bool(self.previous_context),
        )
        if prev_tail:
            blocks.append(prev_tail)

        if self.premise or self.world_setting or self.volume_outline:
            bg = ["故事前提：" + self.premise] if self.premise else []
            if self.story_arc:
                bg.append("全书主线：" + self.story_arc)
            world_block = self._world_block()
            if world_block:
                bg.append(world_block)
            if self.volume_outline:
                bg.append("本卷卷纲：\n" + self.volume_outline)
            blocks.append("【故事背景】\n" + "\n".join(bg))

        # 章纲概要块（c-og-slim-v2）：删格批次之前此处缺失，润色产物（直接用于生成正文）
        # 因此丢掉章纲主干。挑战/阶段两块在下方既有（非空时才出），此处只补概要。
        if self.chapter_outline.get("summary"):
            blocks.append(f"【章纲概要】{self.chapter_outline['summary']}")

        # c-plot-split：剧情条目块（单源渲染）
        plot = _plot_block(self.plot_items)
        if plot:
            blocks.append(plot)

        # c-chapter-dossier：故事状态块（单源渲染；剧情块后、角色块前）
        story = _story_state_block(self.story_state)
        if story:
            blocks.append(story)

        if self.characters:
            lines = []
            for ch in self.characters:
                seg = f"- {ch.get('name', '?')}：{ch.get('state', '')}"
                speech = ch.get("speech", "")
                if speech:
                    seg += f"｜语言特征：{speech}"
                lines.append(seg)
            blocks.append("【角色初始状态】\n" + "\n".join(lines))

        if self.hooks:
            # 展示编号 + 优先级（高/中/低）随注入（foreshadow-settings-v2）；
            # 无编号的 dict 桩（测试/旧形）降级为纯描述行
            lines = []
            for h in self.hooks[:8]:
                desc = h.get("description", "?")
                code = h.get("code") or ""
                prefix = f"[{code}] " if code else ""
                label = h.get("priority_label") or ""
                lines.append(
                    f"- {prefix}{desc}" + (f"（优先级：{label}）" if label else "")
                )
            blocks.append("【活跃伏笔】\n" + "\n".join(lines))

        red_lines = self._red_lines()
        if red_lines:
            blocks.append(
                "【约束红线（最高优先级，任何压缩不得删改）】\n"
                + "\n".join(f"- {r}" for r in red_lines)
            )
        if self.ladder_exit:
            blocks.append(f"【本章章末落点】{self.ladder_exit}")
        # c-chapter-plan-ai：拆章五段另三块进素材（填了就要被读到，否则拆章白拆）
        if self.challenge:
            blocks.append(f"【本章要撞的墙】{self.challenge}")
        if self.plot_stage:
            blocks.append(f"【本章在卷剧情里的位置】{self.plot_stage}")

        return "\n\n".join(blocks)

    def _style_samples(self) -> list[str]:
        # 成段示范段（c-deconstruct-style-transfer）：拆书原文摘录，正文笔法最高依据；
        # 取前 3 条保 system 恒定层逐章一致（缓存生命线），不轮换。
        raw = self.style_setting.get("style_samples")
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        return [str(s).strip() for s in raw if str(s).strip()][:3]

    def _world_block(self) -> str:
        # 预算由领域渲染器内部按「整条为单元 + 显式从略」控制（world-setting-v2 D5），
        # 不再从中间硬切——被切半截的红线比没有更糟；铁律走 _red_lines 红线区。
        return inject_world_setting(self.world_setting)

    def _narrative_goals_lines(self) -> list[str]:
        goals = []
        if self.primary_mood:
            goals.append(f"读者情绪（离场感受）：{self.primary_mood}")
        if self.micro_payoffs:
            parts = []
            for m in self.micro_payoffs:
                desc = str(m.get("description", "")).strip()
                if not desc:
                    continue
                label = MICRO_PAYOFF_LABELS.get(str(m.get("kind", "")).strip(), "")
                parts.append(f"{label}·{desc}" if label else desc)
            if parts:
                goals.append("爽点设计（读者获得）：" + "；".join(parts))
        return goals

    def _red_lines(self, include_world: bool = True) -> list[str]:
        """章级红线＋（可选）世界铁律。c-write-prompt-layering：世界铁律上收
        system 恒定层后，to_user_material 传 include_world=False 只取章级；
        material_markdown（润色素材包）维持原全量口径不变。"""
        reds: list[str] = []
        if self.required_changes:
            reds.extend(f"本章必须完成：{c}" for c in self.required_changes)
        for kind, label in (
            ("must_resolve", "本章必须兑现"),
            ("must_hold", "本章必须维持（不揭底）"),
        ):
            items = self.payoff_plan.get(kind) or []
            reds.extend(f"{label}：{h}" for h in items)
        reds.extend(f"禁止：{p}" for p in self.prohibitions)
        if include_world:
            # 世界铁律（world-setting-v2）：逐条完整进红线区，任何压缩不得删改
            reds.extend(render_red_lines(self.world_setting))
        return reds

    # ── 分层组装（c-write-prompt-layering）────────────────────────

    def build_system_prompt(self) -> str:
        """写正文 system 恒定层：由本书设定组装，逐章字节一致（缓存生命线）。

        恒定承诺的失效源只有设定变更/换卷（c-cast-user-only 后任意角色增改
        都不改本层字节）；章级差异（出场状态、角色档案、前情）一律经
        to_user_material 传递。空段整节跳过——恒定层不出空节；
        世界观走全量通道（势力/历史/细节不裁剪、无「另有 N 条从略」）；
        """
        from prompt.context import render_template
        from prompts import load_layers
        from settings.world_model import render_world_block

        system_tpl, _ = load_layers("write_chapter")

        style_rows: list[str] = []
        style_sec = style_section(self.style_setting)
        if style_sec:
            style_rows.append(style_sec)
        samples = self._style_samples()
        if samples:
            # F-1 分源（c-kb-book-scope）：kb-genre 来源＝题材示例（只学笔法、专名禁入）；
            # manual/缺省＝本书原文旧文案。style_meta.source 由导入链落 KV。
            if str((self.style_setting.get("style_meta") or {}).get("source") or "") == "kb-genre":
                style_rows.append(
                    "文风示范段（题材文风示例，提炼自参考作品——只学句式、节奏、对话密度与段落质感；"
                    "示例中出现的专有人名、地名、组织、功法名一律不得出现在正文；"
                    "模仿以上示范的笔法写本书的故事）：\n"
                    + "\n".join(f"〔{i + 1}〕{s}" for i, s in enumerate(samples))
                )
            else:
                style_rows.append(
                    "文风示范段（本书原文摘录——句式、节奏、对话密度的最高依据，照着写）：\n"
                    + "\n".join(f"〔{i + 1}〕{s}" for i, s in enumerate(samples))
                )
        banned = [str(w) for w in (self.style_setting.get("banned_words") or [])]
        tic_patterns = [
            r.get("pattern", "")
            for r in (self.style_setting.get("tic_patterns") or [])
            if isinstance(r, dict)
        ]
        if banned:
            style_rows.append(f"禁止使用以下词汇：{', '.join(banned)}")
        if tic_patterns:
            style_rows.append(f"禁止以下句式：{', '.join(tic_patterns[:5])}")

        premise_rows = [f"本段是《{self.novel_title}》的一章。"]
        if self.premise:
            premise_rows.append(f"故事前提：{self.premise}")
        if self.story_arc:
            premise_rows.append(f"全书主线：{self.story_arc}")

        iron_rules = "\n".join(f"- {r}" for r in render_red_lines(self.world_setting))

        values = {
            "persona": resolve_persona(self.style_setting),
            # c-cast-split-user-layer：题材标签进身份句（「深耕{theme}题材」），
            # 空题材兜底「网文」——身份句先立「某题材作家」，再谈叙事机位。
            "theme": self.theme or "网文",
            # c-write-prompt-anti-ai：craft_rules 占位注入退役——反AI结构红线清单
            # 上收为 write_chapter.prompt「## 写法要求」模板静态文本（书章无关，恒定层）。
            "premise_story": "\n".join(premise_rows),
            "genre_section": self.genre_section,
            "style_block": "\n".join(style_rows),
            "world_block": render_world_block(self.world_setting, None),
            "iron_rules": iron_rules,
            "volume_outline": self.volume_outline,
            # c-cast-user-only：system 层零人物档案——恒传空串兜底旧提示词包
            # （旧模板仍有「## 人物档案\n{cast_anchors}」，空节被既有跳过逻辑吞掉，
            # 不出字面占位符）；新包模板已删节删占位，此键成为无害冗余。
            "cast_anchors": "",
        }

        # 逐节渲染：节体为空 → 连节头整节跳过（恒定层不出空节）；
        # 占位符填充用顺序 replace（render_template），SHALL NOT str.format——
        # 素材/设定文本含 `{}` 时 format 会崩。
        # 首块无 ## 节头（身份句先行——load_layers 会把开头连续 ## 行当注释剥掉），
        # 整块渲染保留。
        out: list[str] = []
        for chunk in re.split(r"(?m)^(?=## )", system_tpl):
            if not chunk.strip():
                continue
            if not chunk.startswith("## "):
                rendered = render_template(chunk, **values).strip("\n")
                if rendered.strip():
                    out.append(rendered.rstrip())
                continue
            header, _, body = chunk.partition("\n")
            body = render_template(body, **values).strip("\n")
            if body.strip():
                out.append(f"{header}\n{body}".rstrip())
        return "\n\n".join(out)

    def to_user_material(self) -> str:
        """章级动态素材（c-write-prompt-layering）：恒定内容已上 system 恒定层，
        这里只组装随章变化的部分。节标题维持 ## 风格（润色锚词与 legacy 判定
        吃文本形状）。顺序按「稳定在前、易变在后」。"""
        lines: list[str] = []

        # c-agent-kb-memory 3.1：已确认 writing_rule 块（与助手对话同一渲染）。
        # 只在有规则时出现；note/decision/未确认提案不在此注入。
        if self.writing_rules_section:
            lines.append(self.writing_rules_section)
            lines.append("")

        outline = self.chapter_outline
        lines.append("## 当前章节")
        lines.append(f"章纲：{outline.get('summary', '')}")
        # 拆章两格（c-og-slim-v2 补齐）：此前只有素材包含这两块，未润色直写会丢拆章成果
        if self.challenge:
            lines.append(f"本章要撞的墙：{self.challenge}")
        if self.plot_stage:
            lines.append(f"本章在卷剧情里的位置：{self.plot_stage}")
        # 开篇期位置标注（首章/开篇期）：驱动 system「## 开篇期节奏」的分档
        if self.chapter_position:
            lines.append(f"本章位置：{self.chapter_position}")
        if self.pacing:
            lines.append(f"本循环第 {self.pacing['step_idx']} 步（{self.pacing['step_name']}）")
            if self.pacing.get("ch1_extra"):
                lines.append(f"第 1 章额外交代：{self.pacing['ch1_extra']}")
        # c-plot-split：剧情条目块（与 material_markdown 同源同字）
        plot = _plot_block(self.plot_items)
        if plot:
            lines.append("")
            lines.append(plot)
        if self.ladder_exit:
            lines.append(f"章末落点：{self.ladder_exit}")
        goals = self._narrative_goals_lines()
        if goals:
            lines.append("")
            lines.append("叙事目标：")
            lines.extend(f"- {g}" for g in goals)
        lines.append("")

        # c-cast-user-only：主角完整卡（人设＋档案八格＋认知六层）无条件进 user
        # 视点块——system 层零人物档案后主角档案的唯一落点；不看出场命中
        # （防视点角色信息逐章闪烁），位置靠前稳定 POV。
        from prompt.context import cast_profile_block

        protagonists = [it for it in self.cast_items if it.get("role") == "主角"]
        pov = cast_profile_block(protagonists) if protagonists else ""
        if pov:
            lines.append("## 本章视点角色")
            lines.append(pov)
            lines.append("")

        # Previous chapter recap / 语义前情
        prev = self.previous_context or self.previous_chapter_recap
        if prev:
            lines.append("## 前文回顾")
            lines.append(prev)
            lines.append("")

        # c-chapter-seam-hardcut：上章结尾原文块（前文回顾之后、故事状态块前；
        # 回退态时语义前情缺席，本块单独承载正文尾段）
        prev_tail = render_previous_tail(
            self.previous_tail,
            has_semantic_prev=bool(self.previous_context),
            title=_PREV_TAIL_TITLE_USER,
        )
        if prev_tail:
            lines.append(prev_tail)
            lines.append("")

        # c-chapter-dossier：故事状态块（与素材包同源同字；角色状态前）
        story = _story_state_block(self.story_state)
        if story:
            lines.append(story)
            lines.append("")

        # Character snapshots
        if self.characters:
            lines.append("## 角色状态")
            for ch in self.characters:
                seg = f"- {ch.get('name', '?')}：{ch.get('state', '')}"
                speech = ch.get("speech", "")
                if speech:
                    seg += f"（语言特征：{speech}）"
                lines.append(seg)
            lines.append("")

        # c-cast-user-only：反派/配角/未设角色档案按本章出场进 user 层——
        # system 层零人物档案；出场判定＝卡名（含别名）出现在本章素材文本
        # （章纲/要撞的墙/章末落点/剧情条目/前情/上章结尾/故事状态/必须完成）
        # 中；主角由视点块承载，不在此重复。
        supporting = _onstage_supporting_cast(self)
        if supporting:
            lines.append("## 本章出场角色")
            lines.append(supporting)
            lines.append("")

        # Active hooks（[编号]＋优先级前缀，与素材包渲染器同口径）
        if self.hooks:
            lines.append("## 活跃伏笔")
            for h in self.hooks[:8]:
                code = h.get("code") or ""
                prefix = f"[{code}] " if code else ""
                label = h.get("priority_label") or ""
                lines.append(
                    f"- {prefix}{h.get('description', '?')}"
                    + (f"（优先级：{label}）" if label else "")
                )
            lines.append("")

        # 章级红线（世界铁律已上收 system 恒定层；本段只留随章变化的承诺）。
        # 节名不写「优先于字数」（c-scene-density 同批改口）：字数线已拆到下一节，
        # 节名再宣布字数居其下，等于紧跟「字数照达」又把它压回去；保留的语义是
        # 「不许为凑字破线」，写成否定式而不是排位式。
        lines.append("## 章级红线（不以字数、写法为由破线；世界铁律见指令恒定层）")
        red_lines = self._red_lines(include_world=False)
        if red_lines:
            lines.extend(f"- {r}" for r in red_lines)

        # 字数与场景分量（c-scene-density）：字数从红线节内拆出单独立节——原字数线
        # 挂在「优先于字数」节内，字面上被降到最低优先级。分量＝定性要求（每场戏把
        # 交锋写足再走），对冲「到落点即交卷」的赶路式短章；用户拍板 2026-10-13：
        # 字数只评估场景条数（住素材【本章字数】），本节 SHALL NOT 出现「每条约 N 字」
        # 的逐场配额结论——数字配额诱导每场注水。分量句与 WRITE_CLOSING_LINE 同词不同句。
        lines.append("")
        lines.append("## 字数与场景分量（章级红线照守，字数照达）")
        lines.append(
            f"- 字数：写故事至少 {self.word_target} 字，可以多，不可以少；"
            f"低于 {word_target_floor(self.word_target)} 字不合格。"
        )
        plot_n = len(self.plot_items)
        if plot_n:
            lines.append(
                f"- 场景分量：本章剧情共 {plot_n} 场戏，每场写到自己收得住——"
                "动作有回应、局面有推进，这场没写完不进下一场，"
                "不得一场两三句带过。"
            )
        if self.pacing:
            lines.append(
                f"- 这一章必须写到：{self.pacing['task']}（走既有最高优先级口径）。"
            )
            lines.append(
                "- 不足就先把这一章必须写到的内容写实——补的对话、细节、心理都要服务它；"
                "不得新增冲突事件。"
            )
        else:
            lines.append(
                "- 不足就用对话、感官细节、心理活动扩写既有场景补足，不得新增冲突事件。"
            )

        return "\n".join(lines)


# ── 前情上下文（语义化）──────────────────────────────────────────────


async def _prev_chapter_ref(root_path: str, vol_no: int, ch_no: int) -> str | None:
    """按 (卷号, 章号) 找上一章：本卷更小章号，否则上一卷末章。"""
    from sqlalchemy import or_, select

    from db import async_session
    from models.chapter import Chapter
    from models.project import Novel
    from models.volume import Volume

    cond = or_(
        Volume.volume_no < vol_no,
        (Volume.volume_no == vol_no) & (Chapter.chapter_no < ch_no),
    )
    stmt = (
        select(Chapter.ref)
        .join(Volume, Volume.id == Chapter.volume_id)
        .join(Novel, Novel.id == Chapter.project_id)
        .where(Novel.root_path == root_path, cond)
        .order_by(Volume.volume_no.desc(), Chapter.chapter_no.desc())
        .limit(1)
    )
    async with async_session() as session:
        return await session.scalar(stmt)


def build_previous_context(prev_chapter: dict) -> tuple[str, bool]:
    """上章章纲留存字段 → 语义前情文本；全空 → ("", False) 由调用方回退。

    c-og-slim-v2 换源：原来源「情绪设计（mood_progression 末段 / emotional_hook）＋
    读者期待缺口」随字段退役，改为**上章概要 ＋ required_changes ＋ ladder_exit**——
    这三项是作者可编辑、且拆章会写入的字段；被删的两项在页面上本就没有控件。
    """
    outline = prev_chapter.get("outline") or {}
    memo = prev_chapter.get("memo") or {}

    summary = str(outline.get("summary", "")).strip()
    changes = [
        str(c).strip()
        for c in (memo.get("required_changes") or [])
        if str(c).strip()
    ]
    ladder_exit = str(prev_chapter.get("ladder_exit", "")).strip()

    if not any((summary, changes, ladder_exit)):
        return "", False

    parts = []
    if summary:
        parts.append(f"上章写的是：{summary}")
    if changes:
        parts.append("上章必须完成的改变：" + "；".join(changes))
    if ladder_exit:
        parts.append(f"上章章末落点（本章的更高起点）：{ladder_exit}")
    return "\n".join(parts), True




async def _novel_id_by_root(root_path: str) -> str | None:
    from models.project import Novel

    async with async_session() as session:
        row = (
            await session.scalars(
                select(Novel).where(Novel.root_path == root_path)
            )
        ).first()
        return row.id if row else None


async def _resolve_character_row(session, novel_id: str, name: str):
    from models.character import Character

    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id)
        )
    ).all()
    for c in cards:
        if c.name == name:
            return c
    for c in cards:
        try:
            if name in json.loads(c.aliases or "[]"):
                return c
        except (TypeError, ValueError):
            continue
    return None


async def build_chapter_context(
    root_path: str,
    chapter_ref: str,
    novel_title: str = "",
    novel_id: str | None = None,
) -> ChapterContext:
    """Read all data sources and build a ChapterContext."""
    ctx = ChapterContext()
    ctx.novel_title = novel_title

    # Premise
    story = await get_storage().read_yaml(root_path, "story.yaml") or {}
    ctx.premise = story.get("synopsis", "")
    arc = story.get("story_arc") if isinstance(story.get("story_arc"), dict) else {}
    # storyline-settings-v2：fullstory 全景（legacy premise 归一），组装层唯一裁剪点
    from novels.router import _arc_normalize

    ctx.story_arc = clip_story_arc(_arc_normalize(arc)["fullstory"])

    # Settings（banned-words-into-style：统一迁移感知读路径，禁用词/句式随 style_setting 单源）
    from settings.style_model import read_style_migrated

    ctx.style_setting = await read_style_migrated(root_path)
    ctx.world_setting = (
        await get_storage().read_yaml(root_path, "settings/world-setting.yaml") or {}
    )

    # Hooks（真表 novel_hooks：status==active + 本章引入按章 id 排除 + ≤8）
    from prompt.context import active_hooks_for_chapter

    ctx.hooks = await active_hooks_for_chapter(root_path, chapter_ref, novel_id)

    # Genre（题材定义注入，定义缺失时优雅降级为空）
    # novel_id 有值时读 novel_genre 关系表（D19 新契约）；无值时回退旧 KV genre_id。
    gctx = await resolve_genre_context(root_path, novel_id)
    if gctx:
        ctx.genre_section = build_genre_section(gctx)
        # c-cast-split-user-layer 配套：题材标签供身份句「深耕{theme}题材」
        theme = str(gctx.get("theme") or "").strip()
        sub = str(gctx.get("sub_genre") or "").strip()
        ctx.theme = f"{theme}（{sub}）" if theme and sub else (theme or sub)

    # Chapter
    from workflow.engine import load_chapter

    chapter = await load_chapter(root_path, chapter_ref) or {}
    ctx.chapter_outline = chapter.get("outline", {})
    if not isinstance(ctx.chapter_outline, dict):
        ctx.chapter_outline = {}

    # 提示词格子素材
    ctx.micro_payoffs = [
        mp for mp in chapter.get("micro_payoffs") or [] if isinstance(mp, dict)
    ]
    ctx.ladder_exit = str(chapter.get("ladder_exit", "") or "").strip()
    ctx.challenge = str(chapter.get("challenge", "") or "").strip()
    ctx.plot_stage = str(chapter.get("plot_stage", "") or "").strip()
    # c-plot-split：剧情条目（assemble_chapter 恒带键；空/损坏按 [] 不阻塞）
    ctx.plot_items = [
        str(x) for x in (chapter.get("plot_items") or []) if str(x).strip()
    ]
    memo = chapter.get("memo") or {}
    ctx.required_changes = [
        str(c) for c in (memo.get("required_changes") or []) if str(c).strip()
    ]
    ctx.payoff_plan = memo.get("payoff_plan") or {}
    ctx.prohibitions = [
        str(p) for p in (memo.get("prohibitions") or []) if str(p).strip()
    ]
    emotional = chapter.get("emotional_design") or {}
    ctx.primary_mood = str(emotional.get("primary_mood", "") or "").strip()

    # 字数目标（夹取守卫；章纲未填走本书偏好「章节默认字数」，缺省 2500）
    book_prefs = await get_storage().read_yaml(root_path, BOOK_PREFS_PATH)
    ctx.word_target = clamp_word_target(
        chapter.get("word_target"), default=effective_chapter_word_target(book_prefs)
    )

    vol_match = re.match(r"vol-(\d+)", chapter_ref)
    ch_num = chapter.get("chapter", 0)
    ctx.chapter_no = ch_num if isinstance(ch_num, int) else None

    if vol_match:
        from db import async_session
        from repositories import volume_repo

        vol_no = int(vol_match.group(1))
        ctx.volume_no = vol_no
        async with async_session() as session:
            ctx.volume_outline = await volume_repo.get_outline_by_root(
                session, root_path, vol_no
            )
            # 开篇期位置标注：与剧情抽卡同一单源（chapter_position_tags），
            # 拿不到 project（novel_id 空）降级为无标注
            if novel_id and isinstance(ch_num, int) and ch_num >= 1:
                from chapters.ai_plan import global_chapter_position, position_label

                global_ch, tags = await global_chapter_position(
                    session, novel_id, vol_no, ch_num
                )
                ctx.chapter_position = position_label(global_ch, tags)
                # 卷节奏拍位（c-volume-pacing）：已排卷才注入；未配置/未排＝None
                if novel_id:
                    from volumes.pacing import beat_context

                    ctx.pacing = await beat_context(
                        session, novel_id, vol_no, ch_num
                    )

        # 前情上下文升级：上章章纲留存字段优先（语义化前情，管事实连续）；
        # 上章结尾原文另路注入（previous_tail，管文本级衔接，见下方素材组装）。
        prev_ref = await _prev_chapter_ref(
            root_path, vol_no, ch_num if isinstance(ch_num, int) else 1
        )
        if prev_ref:
            prev = await load_chapter(root_path, prev_ref) or {}
            prev_prose = str(prev.get("prose") or "").strip()
            semantic_text, is_semantic = build_previous_context(prev)
            if is_semantic:
                ctx.previous_context = semantic_text
                ctx.previous_context_semantic = True
            # else: 章纲全空——回退块化：不再落 prose[-500:] 硬截摘要进
            # previous_chapter_recap，正文尾段由 previous_tail 承载（含句边界
            # 裁剪），语义化前情段缺席，旧书同样吃到「章首接点」铁律。
            if prev_prose:
                ctx.previous_tail = clip_tail_paragraphs(prev_prose)
        else:
            # 无上一章（开篇）：固定句，禁大段背景介绍
            ctx.previous_context = _CH1_PREVIOUS
            ctx.previous_context_semantic = True

    # Characters in this chapter（character-settings-v2：按 id 读真表；
    # 状态 = 认知层主格摘要 + 语言特征——旧 state_history 链路已随台账移除退役）
    if not novel_id:
        novel_id = await _novel_id_by_root(root_path)

    # c-agent-kb-memory 3.1：正文只装载有效、已确认的 writing_rule（运行开始
    # 取快照；note/decision/book_decisions/未确认提案一律不进正文）。
    if novel_id:
        try:
            from assistant.memory import load_writing_rules_context

            async with async_session() as session:
                info = await load_writing_rules_context(session, str(novel_id))
            ctx.writing_rules_section = str(info.get("text") or "")
            ctx.writing_rules_revision = str(info.get("revision") or "")
            ctx.writing_rules_content_ref = dict(info.get("content_ref") or {})
            ctx.writing_rules_included_count = int(info.get("included_count") or 0)
            ctx.writing_rules_omitted_count = int(info.get("omitted_count") or 0)
        except Exception:  # noqa: BLE001 — 记忆缺席不阻塞正文组装
            logger.warning(
                "writing rules fetch failed: novel=%s", novel_id, exc_info=True
            )
            ctx.writing_rules_section = ""
        if ctx.writing_rules_section:
            try:
                from assistant.writing_context_snapshot_service import (
                    record_writing_context_snapshot,
                )

                async with async_session() as session:
                    snap = await record_writing_context_snapshot(
                        session, novel_id=str(novel_id),
                        chapter_ref=str(chapter_ref),
                        rendered_text=ctx.writing_rules_section,
                        content_ref=ctx.writing_rules_content_ref,
                        omitted_count=ctx.writing_rules_omitted_count,
                        budget=int(ctx.writing_rules_content_ref.get("budget", 0) or 0),
                    )
                    await session.commit()
                    ctx.writing_rules_snapshot_id = snap.id
            except Exception:  # noqa: BLE001 — 快照失败不阻断正文生成
                logger.warning(
                    "writing rules context snapshot failed: novel=%s",
                    novel_id, exc_info=True,
                )

    # 故事状态（c-chapter-dossier）：截至本章（不含）的章档已采纳折叠态——
    # 只取 主线∧archived∧非 stale 章；四域全空时 ctx.story_state 留空不出块。
    try:
        from write.story_state import story_state_upto

        ctx.story_state = await story_state_upto(novel_id, chapter_ref, exclusive=True)
    except Exception as e:  # noqa: BLE001 — 状态块缺席不阻塞写章主流程
        logger.warning("story_state_upto failed: novel=%s ref=%s err=%s", novel_id, chapter_ref, e)
        ctx.story_state = {}

    char_names = ctx.chapter_outline.get("characters", [])
    if isinstance(char_names, list) and char_names:
        async with async_session() as session:
            for name in char_names:
                if not isinstance(name, str):
                    continue
                ch_row = await _resolve_character_row(session, novel_id, name)
                if ch_row is None:
                    # 显式告警：不注入空条目（旧行为渲染 "- 名字："），不静默跳过
                    ctx.characters.append(
                        {"name": name, "state": "", "speech": "", "missing": True}
                    )
                    logger.warning(
                        "chapter character not found: novel=%s name=%s", novel_id, name
                    )
                    continue
                cog = json.loads(ch_row.cog or "{}")
                dossier = json.loads(ch_row.dossier or "{}")
                # c-field-truncation-alignment 终版：逐格完整直通（原逐格 40 字封顶退役——
                # 内容进提示词不截断；六层各有标题分隔，长格不再挤掉后层）
                parts = [str(cog.get(k, "") or "").strip() for k in _WRITE_STATE_KEYS]
                parts = [p for p in parts if p]
                state = "；".join(parts) if parts else ""
                ctx.characters.append(
                    {
                        "name": ch_row.name or name,
                        "state": state,
                        "speech": dossier.get("speech", ""),
                        "missing": False,
                    }
                )

    # 全书角色档案（c-write-prompt-layering 装、c-cast-split-user-layer 拆、
    # c-cast-user-only 收尾）：system 层零人物档案（任意角色增改不改 system 缓存
    # 前缀）；主角完整卡走 to_user_material 的「本章视点角色」块无条件承载，
    # 反派/配角/未设角色按本章出场走「本章出场角色」块。
    if novel_id:
        try:
            from settings.character_service import list_characters

            async with async_session() as session:
                roster = await list_characters(session, novel_id)
            items = list(roster.get("items", []))
            items.sort(key=lambda it: 0 if it.get("role") == "主角" else 1)
            ctx.cast_items = items
        except Exception:  # noqa: BLE001 — 档案锚缺取不阻塞正文组装
            logger.warning(
                "cast anchor fetch failed: novel=%s", novel_id, exc_info=True
            )
            ctx.cast_items = []

    # 组装期素材病告警（c-write-prompt-layering）：显式透出不阻断
    ctx.lint_warnings = lint_assembled_prompt(
        ctx.required_changes, ctx.plot_items, ctx.hooks
    )
    for warn in ctx.lint_warnings:
        logger.warning("assembled prompt lint: %s", warn)

    return ctx
