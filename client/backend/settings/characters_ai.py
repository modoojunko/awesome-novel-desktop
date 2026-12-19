"""角色 AI 能力端点（character-settings-v2 tasks 4.x；bootstrap 属 character-bootstrap-from-intro）。

三条能力（design.md D6/D7；bootstrap=书级立主角）：
- POST /ai/characters/{cid}/draft?target=persona|dossier|cog
  「只补空格」以服务端此刻空值为唯一基准；targets 服务端算；脏返回域归一；
  人设是唯一覆盖型（act=replace，豁免非空检查，但空稿不落）。
- POST /ai/characters/{cid}/check
  四态 ok/warn/conflict/miss；项名与顺序服务端出（力量向/现实向两套）；
  输入缺失降级不 400；全空免调用；无副作用。
- POST /ai/characters/bootstrap
  从简介立主角：只出稿不建卡（采纳=前端 create 主角卡＋既有单格 PATCH）；
  带 character_id（主角待立）时同样以服务端空值为基准只补空格；
  简介未填 400。

路径 /ai/characters/… 为三段（首段字面量），不会被 /ai/{stype}/{field} 两段兜底吃掉。
温度分档（spec 冻结）：人设 0.6 / 档案与认知 0.4 / 体检 0.3 / 立主角 0.5。
"""

from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_client import AITimeoutError, get_ai_client_for_novel
from ai_state import effective_model
from api_configs.usage import record_usage
from auth_local.deps import (
    ai_feature,
    get_current_user,
    require_ai_access,
    require_novel_model,
)
from db import get_db
from filesystem.storage import get_storage
from models.character import Character
from models.project import Novel
from prompt.context import cast_profile_block
from prompts import load_layers
from settings.character_model import (
    CHAR_CHECK_STATUS,
    COG_FILL_KEYS,
    COG_LAYERS,
    DOSSIER_FIELDS,
    DOSSIER_FILL_KEYS,
    check_items,
    compute_targets,
)
from settings.character_service import (
    Unprocessable,
    _load_card,
    card_to_dict,
    list_characters,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/novels/{project_id}/settings", tags=["characters-ai"])

# c-ai-material-audit：卡文本曾 `json.dumps(...)[:2000]` 尾部硬切（切掉的恰是认知六层
# 后段，而体检判据靠上下三层对照）、名册曾 12 人封顶——两处上限均已退役，改全量给。
# 单卡上限仍受 DB 列宽约束（persona 300＋档案八格＋认知 11 格），无需拼装层再切。

def _clamp(v, n: int) -> str:
    return str(v or "")[:n]


def _filled(bucket: dict, key: str) -> bool:
    """服务端此刻该格是否已有字（只补空格的唯一基准）。"""
    return bool(str(bucket.get(key) or "").strip())


def _parse_json(text: str, what: str) -> dict:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise HTTPException(502, f"AI 返回的 {what} 无法解析，可重试")
    if not isinstance(data, dict):
        raise HTTPException(502, f"AI 返回的 {what} 结构异常，可重试")
    return data


async def _get_project(db: AsyncSession, project_id: str, user_id: str) -> Novel:
    project = await db.get(Novel, project_id)
    if project is None or project.status == "deleted" or project.user_id != user_id:
        raise HTTPException(404, "Project not found")
    return project


def _theme_of(story: dict) -> tuple[str, str]:
    return str(story.get("genre") or ""), str(story.get("genre_desc") or "")


async def _world_summary(root_path: str) -> str:
    """世界素材（c-ai-material-audit）：与拆卷/主线同零件（world_summary_text(raw, None)）。

    旧实现只读 stage/power/cost ＋ `factions[*].value`——v2 势力是 `{name, note}`，
    `value` 恒不存在 → 势力清单恒空；且不读铁律/history/extra 并按 limit 截断。
    """
    from settings.world_model import world_summary_text

    raw = await get_storage().read_yaml(root_path, "settings/world-setting.yaml") or {}
    if not raw:
        return ""
    return world_summary_text(raw, None).strip()


async def _story_arc_text(root_path: str, limit: int | None = None) -> str:
    """主线全文（c-ai-material-audit：不再切 600——写入上限 2000，A 类全量给）。"""
    story = await get_storage().read_yaml(root_path, "story.yaml") or {}
    arc = story.get("story_arc")
    if not isinstance(arc, dict):
        return ""
    parts = [str(arc.get(k) or "") for k in ("fullstory", "premise") if str(arc.get(k) or "").strip()]
    if not parts:
        ending = arc.get("ending")
        if isinstance(ending, dict):
            parts = [str(v or "") for v in ending.values() if str(v or "").strip()]
    text = "\n".join(parts)
    return text[:limit] if limit else text


async def _roster_text(db: AsyncSession, novel_id: str, exclude_id: str) -> str:
    """同事名册（c-ai-material-audit：12 人封顶退役——真书几十号人只给前 12 会误报"没这个人"）。"""
    cards = (
        await db.scalars(
            select(Character).where(Character.novel_id == novel_id).order_by(Character.seq)
        )
    ).all()
    lines = [
        f"{c.name}（{c.role}）：{c.persona}"
        for c in cards if c.id != exclude_id and (c.name or c.persona)
    ]
    return "\n".join(lines)

@router.post("/ai/characters/{character_id}/draft")
@ai_feature("settings-ai-fields")
async def draft_character(
    project_id: str,
    character_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """角色补全。只返回建议不落库；采纳走单格 PATCH（act 由 target 决定）。"""

    project = await _get_project(db, project_id, user["id"])
    target = str(body.get("target") or "")
    if target not in ("persona", "dossier", "cog"):
        raise HTTPException(400, f"未知的补全目标：{target}")

    ch = await _load_card(db, project_id, character_id)
    persona = ch.persona
    dossier = json.loads(ch.dossier or "{}")
    cog = json.loads(ch.cog or "{}")

    targets = compute_targets(dossier, cog, persona, target)
    if not targets:
        return {"ok": True, "data": {"targets": [], "cells": [], "act": "replace" if target == "persona" else "insert"}}

    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    theme_label, _theme_desc = _theme_of(story)
    world = await _world_summary(project.root_path)
    story_arc = await _story_arc_text(project.root_path) if target in ("cog", "check") else ""
    cog = cog or {}

    def _lines(bucket: dict, keys) -> str:
        rows = [f"{k}：{bucket[k]}" for k in keys if str(bucket.get(k) or "").strip()]
        return "\n".join(rows) if rows else "（无）"

    if target == "persona":
        _s, prompt = load_layers("settings_characters_persona")
        prompt = prompt.format(
            title=project.name,
            theme=theme_label or "（未确认）",
            synopsis=_clamp(story.get("synopsis"), 600) or "（未填写）",
            name=ch.name or "未命名",
            role=ch.role,
            aliases="、".join(json.loads(ch.aliases or "[]")) or "无",
            dossier_lines=_lines(dossier, [k for k in dossier]),
            cog_lines="\n".join(
                f"{cog.get(k, '')}" for k in ("w1", "s1", "v1", "p2", "b1", "e3") if str(cog.get(k) or "").strip()
            ) or "（无）",
        )
        temperature = 0.6
    elif target == "dossier":
        _s, prompt = load_layers("settings_characters_dossier")
        prompt = prompt.format(
            title=project.name,
            theme=theme_label or "（未确认）",
            synopsis=_clamp(story.get("synopsis"), 600) or "（未填写）",
            world=world or "（未填写）",
            name=ch.name or "未命名",
            role=ch.role,
            filled_lines=_lines(dossier, [k for k in dossier]),
            targets="、".join(targets),
        )
        temperature = 0.4
    else:
        _s, prompt = load_layers("settings_characters_cog")
        prompt = prompt.format(
            title=project.name,
            theme=theme_label or "（未确认）",
            world_power=world or "（未填写）",
            story_arc=story_arc or "（未填写）",
            name=ch.name or "未命名",
            role=ch.role,
            dossier_lines=_lines(dossier, [k for k in dossier]),
            filled_lines=_lines(cog, [k for k in cog]),
            targets="、".join(targets),
        )
        temperature = 0.4

    client = await get_ai_client_for_novel(project_id)
    usage: dict = {}
    try:
        text = await client.chat(
            model="haiku",
            system=_s or "你是小说设定专家。只输出 JSON，不要任何其他文字。",
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            json_mode=True,
            usage=usage,
            operation=f"settings_char_draft_{target}",
        )
    except AITimeoutError:
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation=f"settings_char_draft_{target}_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 服务响应超时，请稍后重试")
    except Exception as e:  # noqa: BLE001
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation=f"settings_char_draft_{target}_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, f"AI 生成失败，可重试：{e!s}") from e

    data = _parse_json(text, "角色补全")
    fills = data.get("fills") if isinstance(data.get("fills"), dict) else {}
    if target == "persona":
        value = _clamp(data.get("persona"), 300)
        cells = [{"path": "persona", "value": value}] if value else []
        skipped = []
    else:
        allowed = set(DOSSIER_FILL_KEYS if target == "dossier" else COG_FILL_KEYS)
        cells, skipped = [], []
        for key, value in fills.items():
            if key not in allowed or key not in set(targets):
                continue  # 未知键 / 越界键静默丢（模型噪音）
            text_v = _clamp(value, 300)
            if not text_v.strip():
                continue
            cells.append({"path": f"{target}.{key}", "value": text_v})
        skipped = [
            {"key": s_.get("key"), "why": _clamp(s_.get("why"), 60)}
            for s_ in (data.get("skipped") or [])[:6] if isinstance(s_, dict)
        ]
    if not cells:
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation=f"settings_char_draft_{target}_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 没给出可用的内容，可重试")

    await record_usage(
        db, user_id=user["id"], project_id=project.id,
        api_config_id=project.ai_config_id,
        operation=f"settings_char_draft_{target}"[:50],
        model=effective_model(project),
        tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
    )
    return {"ok": True, "data": {"targets": targets, "cells": cells, "skipped": skipped, "act": "replace" if target == "persona" else "insert"}}


@router.post("/ai/characters/{character_id}/check")
@ai_feature("settings-ai-fields")
async def check_character(
    project_id: str,
    character_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """角色 × 整体设定体检。四态；服务端项名；降级不 400；无副作用。"""

    project = await _get_project(db, project_id, user["id"])
    ch = await _load_card(db, project_id, character_id)
    if ch.role == "路人":
        return {"ok": True, "data": {
            "items": [], "degraded": True,
            "degraded_reasons": ["路人卡只有基础档案，没有可对照的认知层"],
            "verdict": "路人卡不参与体检",
        }}

    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    theme_label, theme_desc = _theme_of(story)
    world_raw = await get_storage().read_yaml(project.root_path, "settings/world-setting.yaml") or {}
    world = await _world_summary(project.root_path)
    story_arc = await _story_arc_text(project.root_path)
    roster = await _roster_text(db, project_id, ch.id)

    synopsis = str(story.get("synopsis") or "")
    world_raw_filled = bool(world.strip())
    # c-ai-material-audit：旧判据 `"power：" not in world` 依赖渲染文本里的小写键名——
    # 世界块改中文标签（「- 力量体系：…」）后该串不存在，会误判成现实向。改读结构真值。
    from settings.world_model import normalize_world

    _w2 = normalize_world(world_raw)
    no_power = not (str(_w2.get("power") or "").strip() and not _w2.get("no_power"))
    items_spec = check_items(has_power=not no_power and world_raw_filled)
    item_names = [name for name, _goto in items_spec]
    goto_map = dict(items_spec)

    degraded_reasons: list[str] = []
    if not synopsis.strip():
        degraded_reasons.append("简介未填")
    if not theme_label:
        degraded_reasons.append("题材未确认")
    if not world.strip():
        degraded_reasons.append("世界未填")
    if not story_arc.strip():
        degraded_reasons.append("主线未填")

    card_view = card_to_dict(ch)
    card_text = json.dumps(
        {k: card_view[k] for k in ("name", "role", "persona", "dossier", "cog")},
        ensure_ascii=False,
    )

    def _miss_row(name: str, note: str) -> dict:
        return {"name": name, "status": "miss", "note": note, "goto": goto_map.get(name, "")}

    if len(degraded_reasons) >= 4:
        return {"ok": True, "data": {
            "items": [_miss_row(n, f"输入缺失：{r}——先去补，再体检更准") for n, r in
                      zip(item_names, degraded_reasons + ["设定缺失"] * len(item_names))],
            "degraded": True, "degraded_reasons": degraded_reasons,
            "verdict": "简介 / 题材 / 世界 / 主线都还没写，体检无从对照",
        }}
    if not str(ch.persona or "").strip() and not str(ch.name or "").strip():
        return {"ok": True, "data": {
            "items": [_miss_row(n, "这张卡还没写——先写两句再体检") for n in item_names],
            "degraded": True, "degraded_reasons": ["角色卡全空"],
            "verdict": "先把这张卡写几句，再体检",
        }}

    _s_ck, prompt = load_layers("settings_characters_check")
    prompt = prompt.format(
        card=card_text,
        synopsis=_clamp(synopsis, 600) or "（未填写）",
        theme=theme_label or "（未确认）",
        theme_desc=theme_desc or "（无）",
        world=world or "（未填写）",
        story_arc=story_arc or "（未填写）",
        roster=roster or "（暂无其他角色）",
        mode_line="本书为现实向：没有超自然力量，用物理与法律规则判断" if no_power else "",
        items=" / ".join(item_names),
    )

    client = await get_ai_client_for_novel(project_id)
    usage: dict = {}
    try:
        text = await client.chat(
            model="haiku",
            system=_s_ck or "你是小说设定一致性审校。只输出 JSON，不要任何其他文字。",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            json_mode=True,
            usage=usage,
            operation="settings_char_check",
        )
    except AITimeoutError:
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_check_fail",
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 服务响应超时，请稍后重试")
    except Exception as e:  # noqa: BLE001
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_check_fail",
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, f"体检失败，可重试：{e!s}") from e

    data = _parse_json(text, "角色体检")

    def _name_key(n: str) -> str:
        return re.sub(r"[\s×xX*·・]", "", n)

    ai_items: dict = {}
    for item in (data.get("items") if isinstance(data, dict) else []) or []:
        if not isinstance(item, dict):
            continue
        name = _clamp(item.get("name"), 40)
        status = str(item.get("status", "")).strip()
        nk = _name_key(name)
        official = next((n for n in item_names if _name_key(n) == nk), None)
        if official and nk not in ai_items and status in CHAR_CHECK_STATUS:
            ai_items[nk] = {
                "name": official, "status": status,
                "note": _clamp(item.get("note"), 120),
                "goto": goto_map.get(official, ""),
            }

    items_out = [
        ai_items.get(_name_key(n)) or _miss_row(n, "AI 未给出该项，可重跑体检")
        for n in item_names
    ]
    if not synopsis.strip():
        for row in items_out:
            if "简介" in row["name"]:
                row.update(status="miss", note="输入缺失：简介未填——先去补简介，再重新体检")
    if not theme_label:
        for row in items_out:
            if "题材" in row["name"]:
                row.update(status="miss", note="输入缺失：题材未确认——先去题材页确认，再重新体检")
    if not world.strip():
        for row in items_out:
            if "世界" in row["name"] or "势力" in row["name"]:
                row.update(status="miss", note="输入缺失：世界未填——先去世界页补力量与势力，再重新体检")
    if not story_arc.strip():
        for row in items_out:
            if "主线" in row["name"]:
                row.update(status="miss", note="输入缺失：主线未填——先去主线页，再重新体检")

    await record_usage(
        db, user_id=user["id"], project_id=project.id,
        api_config_id=project.ai_config_id,
        operation="settings_char_check",
        model=effective_model(project),
        tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
    )
    verdict = _clamp(data.get("verdict"), 120) if isinstance(data, dict) else ""
    if degraded_reasons and not verdict:
        verdict = "体检输入不完整（" + "、".join(degraded_reasons) + "），结果仅供参考"
    return {"ok": True, "data": {
        "items": items_out, "degraded": bool(degraded_reasons),
        "degraded_reasons": degraded_reasons, "verdict": verdict,
    }}


# 立主角允许的格位键＝档案空格 ∪ 认知补全键（author_only 已退役，八格全候选）
_BOOTSTRAP_FILL_KEYS = frozenset(DOSSIER_FILL_KEYS) | frozenset(COG_FILL_KEYS)


def _card_unnamed(ch: Character) -> bool:
    n = str(ch.name or "")
    return not n.strip() or n.startswith("\u0000")


async def bootstrap_protagonist_core(
    project_id: str,
    body: dict,
    user: dict,
    db: AsyncSession,
) -> dict:
    """从简介立主角：只出稿不建卡，采纳由前端走 create 主角卡＋既有单格 PATCH。

    带 character_id（主角待立）时，名称/别名/人设/格位均以服务端此刻内容为
    唯一空值基准——已有的一律不返回、改记入 skipped。
    c-char-ai-card-generic：character_id 为配角/反派卡时按角色分派通用立卡
    模板（剧情定位口径改写为其与主角这条线的关系）；主角待立路径字节不动。
    c-char-prompt-view 编辑流：body.preview＝只渲染提示词即返回（不调 AI）；
    body.prompt＝作者编辑后的提示词逐字下发（用户段整体替换，系统段不动）。
    """

    project = await _get_project(db, project_id, user["id"])

    ch = None
    cid = str(body.get("character_id") or "")
    if cid:
        try:
            ch = await _load_card(db, project_id, cid)
        except Unprocessable:
            raise HTTPException(404, "角色不存在或已删除") from None

    generic_card = ch is not None and ch.role in ("配角", "反派")
    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    synopsis = str(story.get("synopsis") or "").strip()
    if not synopsis:
        if generic_card:
            raise HTTPException(400, "简介还没写——先去 02 简介写几句，再来立卡")
        raise HTTPException(400, "简介还没写——先去 02 简介写几句，再来立主角")

    theme_label, _theme_desc = _theme_of(story)
    world = await _world_summary(project.root_path)

    dossier = json.loads(ch.dossier or "{}") if ch is not None else {}
    cog_bucket = json.loads(ch.cog or "{}") if ch is not None else {}

    def _filled(bucket: dict, key: str) -> bool:
        return bool(str(bucket.get(key) or "").strip())

    filled_lines = "\n".join(
        [f"{k}：{dossier[k]}" for k in DOSSIER_FILL_KEYS if _filled(dossier, k)]
        + [f"{k}：{cog_bucket[k]}" for k in COG_FILL_KEYS if _filled(cog_bucket, k)]
    ) or "（无）"

    # 格位口径单源渲染（评审修复：此前 s1/v1/b1/e3 等 7 格无定义，
    # 模型自由发挥 → 真书写成「地点列表进自我观」「力量等级进价值观」）。
    from settings.character_model import COG_LAYERS

    layer_of = {
        f["k"]: (layer["name"], f["label"])
        for layer in COG_LAYERS
        for f in layer["fields"]
    }
    from settings.character_model import DOSSIER_FIELDS

    dossier_briefs = " / ".join(
        f"{k}（{next(f['label'] for f in DOSSIER_FIELDS if f['k'] == k)}）"
        for k in DOSSIER_FILL_KEYS
    )
    cog_briefs = " / ".join(
        f"{k}（{layer_of[k][0]}·{layer_of[k][1]}）" for k in COG_FILL_KEYS
    )

    if generic_card:
        _s_bs, prompt = load_layers("settings_characters_card")
        prompt = prompt.format(
            title=project.name,
            theme=theme_label or "（未确认）",
            synopsis=_clamp(synopsis, 600),
            world=world or "（未填写）",
            role=ch.role,
            filled_lines=filled_lines,
            dossier_briefs=dossier_briefs,
            cog_briefs=cog_briefs,
        )
    else:
        _s_bs, prompt = load_layers("settings_characters_bootstrap")
        prompt = prompt.format(
            title=project.name,
            theme=theme_label or "（未确认）",
            synopsis=_clamp(synopsis, 600),
            world=world or "（未填写）",
            filled_lines=filled_lines,
            dossier_briefs=dossier_briefs,
            cog_briefs=cog_briefs,
        )

    # 编辑流第一步（c-char-prompt-view）：preview＝只渲染提示词就返回，不调 AI 不计费；
    # 弹窗给作者过目＋改写，点「生成」才带 prompt 覆写真跑。
    if bool(body.get("preview")):
        return {"ok": True, "data": {"prompt": prompt}}
    # 作者编辑后的提示词逐字下发（空/缺省＝照常走服务端渲染稿）；系统段不受影响。
    override = str(body.get("prompt") or "")
    if override.strip():
        prompt = _clamp(override, 8000)

    client = await get_ai_client_for_novel(project_id)
    usage: dict = {}
    sys_text = _s_bs or "你是小说设定专家。只输出 JSON，不要任何其他文字。"
    try:
        text = await client.chat(
            model="haiku",
            system=sys_text,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.5,
            json_mode=True,
            usage=usage,
            operation="settings_char_bootstrap",
        )
    except AITimeoutError:
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_bootstrap_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 服务响应超时，请稍后重试") from None
    except Exception as e:  # noqa: BLE001
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_bootstrap_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, f"AI 生成失败，可重试：{e!s}") from e

    data = _parse_json(text, "立卡" if generic_card else "立主角")
    skipped: list[dict] = []

    name = _clamp(data.get("name"), 30).strip()
    if ch is not None and not _card_unnamed(ch):
        if name:
            skipped.append({"key": "name", "why": "已有名字，没动"})
        name = ""

    aliases_raw = data.get("aliases")
    aliases = [
        _clamp(a, 20).strip()
        for a in (aliases_raw if isinstance(aliases_raw, list) else [])
        if isinstance(a, str) and _clamp(a, 20).strip()
    ][:2]
    if ch is not None and aliases:
        try:
            have = [str(a) for a in json.loads(ch.aliases or "[]")]
        except (TypeError, ValueError):
            have = []
        if have:
            skipped.append({"key": "aliases", "why": "已有别名，没动"})
            aliases = []

    persona = _clamp(data.get("persona"), 300).strip()
    if ch is not None and str(ch.persona or "").strip():
        if persona:
            skipped.append({"key": "persona", "why": "已有人设，没动"})
        persona = ""

    fills = data.get("fills") if isinstance(data.get("fills"), dict) else {}
    cells: list[dict] = []
    for key, value in fills.items():
        if key not in _BOOTSTRAP_FILL_KEYS:
            continue  # 未知键 / 越界键静默丢
        bucket = dossier if key in DOSSIER_FILL_KEYS else cog_bucket
        if _filled(bucket, key):
            continue  # 只补空格：服务端此刻空值为唯一基准
        text_v = _clamp(value, 300).strip()
        if not text_v:
            continue
        prefix = "dossier" if key in DOSSIER_FILL_KEYS else "cog"
        cells.append({"path": f"{prefix}.{key}", "value": text_v})

    skipped.extend(
        {"key": s.get("key"), "why": _clamp(s.get("why"), 60)}
        for s in (data.get("skipped") or [])[:6]
        if isinstance(s, dict)
    )

    if not (name or persona or cells):
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_bootstrap_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 没给出可用的内容，可重试")

    await record_usage(
        db, user_id=user["id"], project_id=project.id,
        api_config_id=project.ai_config_id,
        operation="settings_char_bootstrap",
        model=effective_model(project),
        tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
    )
    # 只带回用户段（c-char-prompt-view）：弹窗「查看提示词」供用户报错有据；
    # 系统段＝提示词资产，不下发不展示。
    return {"ok": True, "data": {
        "name": name, "aliases": aliases, "persona": persona,
        "cells": cells, "skipped": skipped,
        "prompt": prompt,
    }}



@router.post("/ai/characters/bootstrap")
@ai_feature("settings-ai-fields")
async def bootstrap_protagonist(
    project_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """兼容面板端点：与 Agent 工具共用同一 bootstrap 能力核。"""
    return await bootstrap_protagonist_core(project_id, body, user, db)

# ═══════════ 起草角色（c-chars-draft-all）：已确认设定＋名册＋本卡 ═══════════
# 已确认设定只取题材/简介/世界/主线（settings-status.yaml 严格 True）；文风/伏笔不参与卡片起草。


def _render_tpl(tpl: str, **vals: str) -> str:
    """<<key>> 顺序替换（不用 str.format——素材里的花括号/JSON 示例会炸）。"""
    out = tpl
    for key, value in vals.items():
        out = out.replace("<<" + key + ">>", str(value))
    return out


async def _confirmed_material(project, story: dict) -> tuple[str, list[str]]:
    """只取已确认项（settings-status.yaml 的严格 True）：题材/简介/世界/主线。
    返回（素材块，来源中文名列表）；一项都没确认时素材为空串。"""
    status = (
        await get_storage().read_yaml(project.root_path, "settings/settings-status.yaml")
        or {}
    )
    blocks: list[str] = []
    sources: list[str] = []
    if status.get("genre") is True:
        from genres.service import build_genre_section, resolve_genre_context

        gctx = await resolve_genre_context(project.root_path, project.id)
        section = build_genre_section(gctx).strip()
        if section:
            blocks.append("【题材】\n" + section)
            sources.append("题材")
    if status.get("synopsis") is True:
        synopsis = str(story.get("synopsis") or "").strip()
        if synopsis:
            blocks.append("【简介】\n" + synopsis)
            sources.append("简介")
    if status.get("world") is True:
        world = await _world_summary(project.root_path)
        if world:
            blocks.append("【世界】\n" + world)
            sources.append("世界")
    if status.get("story-arc") is True:
        arc = await _story_arc_text(project.root_path)
        if arc:
            blocks.append("【主线】\n" + arc)
            sources.append("主线")
    return "\n\n".join(blocks), sources


@router.post("/ai/characters/draft-all")
@ai_feature("settings-ai-fields")
async def draft_all_character(
    project_id: str,
    body: dict,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """起草角色（c-chars-draft-all）：有卡只补空格；无卡新建（采纳由前端 create+PATCH）。

    输入只读已确认设定（题材/简介/世界/主线）＋其他角色名册＋本卡已写；
    未确认项不入参（settings-status.yaml 严格 True）。preview 只渲染提示词、不调 AI。
    """
    project = await _get_project(db, project_id, user["id"])
    ch = None
    cid = str(body.get("character_id") or "")
    if cid:
        try:
            ch = await _load_card(db, project_id, cid)
        except Unprocessable:
            raise HTTPException(404, "角色不存在或已删除") from None

    if ch is not None:
        role = str(ch.role or "")
        mode = "补齐这张卡剩下的空格"
    else:
        role = str(body.get("role") or "")
        if role not in ("配角", "反派"):
            raise HTTPException(400, "新建角色请先选择配角或反派")
        mode = "新建一张卡"

    story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
    confirmed, sources = await _confirmed_material(project, story)
    if not confirmed:
        raise HTTPException(
            400,
            "还没有已确认的设定——先确认 01 题材 / 02 简介 / 03 世界 / 05 主线中的至少一项，再来起草角色",
        )

    # 其他角色名册（带卡模式排除本卡；本卡已写走 filled_lines）
    items = list((await list_characters(db, project_id)).get("items", []))
    items.sort(key=lambda it: 0 if it.get("role") == "主角" else 1)
    roster_items = [
        it for it in items if not (ch is not None and str(it.get("id")) == str(ch.id))
    ]
    roster = cast_profile_block(roster_items) or "（还没有其他角色卡）"

    if ch is not None:
        dossier = json.loads(ch.dossier or "{}")
        cog_bucket = json.loads(ch.cog or "{}")
        try:
            alias_have = [str(a) for a in json.loads(ch.aliases or "[]") if str(a).strip()]
        except (TypeError, ValueError):
            alias_have = []
        lines = [
            f"名字：{ch.name}" if not _card_unnamed(ch) else "",
            f"别名：{'、'.join(alias_have)}" if alias_have else "",
            f"一句话人设：{ch.persona}" if str(ch.persona or "").strip() else "",
        ]
        lines += [f"{k}：{dossier[k]}" for k in DOSSIER_FILL_KEYS if _filled(dossier, k)]
        lines += [f"{k}：{cog_bucket[k]}" for k in COG_FILL_KEYS if _filled(cog_bucket, k)]
        filled_lines = "\n".join(x for x in lines if x) or "（无）"
    else:
        dossier, cog_bucket = {}, {}
        filled_lines = "（无）"

    # 格位口径单源（与 bootstrap 同口径；路人只给档案格）
    layer_of = {
        f["k"]: (layer["name"], f["label"])
        for layer in COG_LAYERS
        for f in layer["fields"]
    }
    dossier_briefs = " / ".join(
        f"{k}（{next(f['label'] for f in DOSSIER_FIELDS if f['k'] == k)}）"
        for k in DOSSIER_FILL_KEYS
    )
    cog_briefs = (
        "（路人卡不写认知六层）"
        if role == "路人"
        else " / ".join(
            f"{k}（{layer_of[k][0]}·{layer_of[k][1]}）" for k in COG_FILL_KEYS
        )
    )

    system_tpl, user_tpl = load_layers("settings_characters_from_settings")
    prompt = _render_tpl(
        user_tpl,
        title=project.name,
        mode=mode,
        role=role,
        confirmed=confirmed,
        roster=roster,
        filled_lines=filled_lines,
        dossier_briefs=dossier_briefs,
        cog_briefs=cog_briefs,
    )
    # 编辑流第一步：preview＝只渲染提示词，不调 AI 不计费。
    if bool(body.get("preview")):
        return {"ok": True, "data": {"prompt": prompt, "sources": sources, "role": role}}
    override = str(body.get("prompt") or "")
    if override.strip():
        prompt = _clamp(override, 8000)

    client = await get_ai_client_for_novel(project_id)
    usage: dict = {}
    sys_text = system_tpl or "你是小说角色立卡师。只输出 JSON，不要任何其他文字。"
    try:
        text = await client.chat(
            model="haiku",
            system=sys_text,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.5,
            json_mode=True,
            usage=usage,
            operation="settings_char_new",
        )
    except AITimeoutError:
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_new_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 服务响应超时，请稍后重试") from None
    except Exception as e:  # noqa: BLE001
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_new_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, f"AI 生成失败，可重试：{e!s}") from e

    data = _parse_json(text, "立卡")
    skipped: list[dict] = []

    name = _clamp(data.get("name"), 30).strip()
    if ch is not None and not _card_unnamed(ch):
        if name:
            skipped.append({"key": "name", "why": "已有名字，没动"})
        name = ""

    aliases_raw = data.get("aliases")
    aliases = [
        _clamp(a, 20).strip()
        for a in (aliases_raw if isinstance(aliases_raw, list) else [])
        if isinstance(a, str) and _clamp(a, 20).strip()
    ][:2]
    if ch is not None and aliases:
        try:
            have = [str(a) for a in json.loads(ch.aliases or "[]")]
        except (TypeError, ValueError):
            have = []
        if have:
            skipped.append({"key": "aliases", "why": "已有别名，没动"})
            aliases = []

    persona = _clamp(data.get("persona"), 300).strip()
    if ch is not None and str(ch.persona or "").strip():
        if persona:
            skipped.append({"key": "persona", "why": "已有人设，没动"})
        persona = ""
    if role == "路人":
        persona = ""  # 路人只填基础档案（与卡面/体检同口径）

    fills = data.get("fills") if isinstance(data.get("fills"), dict) else {}
    cells: list[dict] = []
    for key, value in fills.items():
        if key not in _BOOTSTRAP_FILL_KEYS:
            continue  # 未知键 / 越界键静默丢
        if role == "路人" and key not in DOSSIER_FILL_KEYS:
            continue  # 路人只收档案格
        if ch is not None:
            bucket = dossier if key in DOSSIER_FILL_KEYS else cog_bucket
            if _filled(bucket, key):
                continue  # 只补空格：服务端此刻空值为唯一基准
        text_v = _clamp(value, 300).strip()
        if not text_v:
            continue
        prefix = "dossier" if key in DOSSIER_FILL_KEYS else "cog"
        cells.append({"path": f"{prefix}.{key}", "value": text_v})

    skipped.extend(
        {"key": s.get("key"), "why": _clamp(s.get("why"), 60)}
        for s in (data.get("skipped") or [])[:6]
        if isinstance(s, dict)
    )

    if not (name or aliases or persona or cells):
        await record_usage(
            db, user_id=user["id"], project_id=project.id,
            api_config_id=project.ai_config_id,
            operation="settings_char_new_fail"[:50],
            model=effective_model(project),
            tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
            force=True,
        )
        raise HTTPException(502, "AI 没给出可用的内容，可重试")

    await record_usage(
        db, user_id=user["id"], project_id=project.id,
        api_config_id=project.ai_config_id,
        operation="settings_char_new",
        model=effective_model(project),
        tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
    )
    return {"ok": True, "data": {
        "role": role,
        "name": name, "aliases": aliases, "persona": persona,
        "cells": cells, "skipped": skipped,
        "prompt": prompt,
        "sources": sources,
    }}
