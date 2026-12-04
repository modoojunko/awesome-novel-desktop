"""设定域能力核（c-tool-flow 批4：对话与面板同调一层）。

包装 settings/ai_router 的端点核（generate_field/run_hooks_ai/intro_ai——
Depends 占位按位传），失败归一 CapabilityError（人话消息，工具层直接回作家）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class CapabilityError(Exception):
    """能力核失败（message 为人话，可直接给作家）。"""

    message: str


def _cap_error_from_http(e: Exception) -> CapabilityError:
    detail = getattr(e, "detail", None)
    return CapabilityError(str(detail) if detail else str(e))


async def generate_settings_field(
    novel_id: str,
    stype: str,
    field: str,
    user_id: str,
    context: dict | None = None,
    title: str = "",
) -> dict:
    """单字段生成核（题材四问等同源）。失败抛 CapabilityError。

    title＝书名（面板端点同款入参）：题材提示词的 {title} 靠它，agent 侧此前
    没传，书名行一直是空的。
    """
    from db import async_session
    from settings.ai_router import generate_field

    try:
        async with async_session() as db:
            return await generate_field(
                novel_id, stype, field, {"title": title, "context": context or {}},
                {"id": user_id}, True, True, db,
            )
    except Exception as e:  # noqa: BLE001——HTTPException 归一
        raise _cap_error_from_http(e) from e


async def hooks_ai_action(
    novel_id: str, action: str, user_id: str, body: dict | None = None
) -> dict:
    """伏笔 AI 四能力核（draft/payoff/audit/check）。失败抛 CapabilityError。"""
    from db import async_session
    from settings.ai_router import run_hooks_ai

    try:
        async with async_session() as db:
            return await run_hooks_ai(
                novel_id, action, body or {},
                {"id": user_id}, True, True, db,
            )
    except Exception as e:  # noqa: BLE001
        raise _cap_error_from_http(e) from e


async def intro_ai_action(
    novel_id: str, action: str, user_id: str, body: dict | None = None
) -> dict:
    """简介 AI 核（draft/check）。失败抛 CapabilityError。"""
    from db import async_session
    from settings.ai_router import intro_ai

    try:
        async with async_session() as db:
            return await intro_ai(
                novel_id, action, body or {},
                {"id": user_id}, True, True, db,
            )
    except Exception as e:  # noqa: BLE001
        raise _cap_error_from_http(e) from e


async def arc_ai_action(
    novel_id: str,
    action: str,
    user_id: str,
    input_text: str = "",
    constraints: str = "",
) -> dict:
    """主线四能力核（draft/calibrate/check/tone）。失败抛 CapabilityError。

    input_text＝故事素材；constraints＝写法约束（只影响怎么写，不是故事内容），
    由 ai_router 在格式化 {input} 前拼成带标题的分隔块。"""
    from db import async_session
    from settings.ai_router import run_arc_ai

    try:
        async with async_session() as db:
            return await run_arc_ai(
                project_id=novel_id,
                action=action,
                body={
                    "input": str(input_text or ""),
                    "constraints": str(constraints or ""),
                },
                user={"id": user_id},
                _=True,
                __=True,
                db=db,
            )
    except Exception as e:  # noqa: BLE001
        raise _cap_error_from_http(e) from e


# ── 字段级写（c-agent-page-ops）：agent 字段写＝读现值→合并→走既有服务链 ──
# 粒度：单字段。白名单外的 stype/field 一律 CapabilityError（不静默扩权）。

# 字段 → 作家看得懂的标签（授权卡/回执共用；键名是内部契约，绝不上卡面）
# genre 不含 theme/sub_genre（c-agent-page-field-truth）：题材目录写走
# settings_genre_pick 采纳卡单一通道（前端成对写整包 PUT），不在此开第二写路。
def _clean_battlefield(value: Any) -> Any:
    """battlefield 契约是 list[str]；生成核给 [{tagId}|{text}]，写回前归一。"""
    if not isinstance(value, list):
        return value
    out: list[str] = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("tagId") or item.get("text") or item.get("value") or ""
        text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _coerce_world_bool(value: Any) -> bool:
    """现实向开关：JSON 布尔或模型常见的 true/false 文本，其余拒写。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("true", "1", "yes", "是", "开"):
        return True
    if text in ("false", "0", "no", "否", "关"):
        return False
    raise CapabilityError("现实向开关必须是 true/false")


def _merge_world_entries(field: str, current: list, incoming: list) -> list:
    """世界条目按 name/factions、key/其余去重追加，保留既有上限。

    与前端 writeBackWorld 同语义：只追加新行，不整格替换、不覆盖同键旧行；
    空数组拒写（避免误清空作家已有条目）。
    """
    from settings.world_model import (
        CONSTRAINTS_MAX,
        EXTRA_MAX,
        FACTIONS_MAX,
        HISTORY_MAX,
    )

    if not incoming:
        raise CapabilityError("条目写入不能为空——要清空请回世界面板手动删")
    caps = {
        "factions": FACTIONS_MAX,
        "constraints": CONSTRAINTS_MAX,
        "history": HISTORY_MAX,
        "extra": EXTRA_MAX,
    }
    cap = caps[field]

    def _key(item: Any) -> str:
        if isinstance(item, dict):
            raw = item.get("name") if field == "factions" else (item.get("key") or item.get("name"))
            return str(raw or "").strip()
        return str(item or "").strip()

    out = list(current or [])[:cap]
    seen = {_key(x) for x in out if _key(x)}
    for item in incoming:
        key = _key(item)
        if not key or key in seen:
            continue
        out.append(item)
        seen.add(key)
        if len(out) >= cap:
            break
    return out


def _core_promise_fields(value: Any) -> dict[str, str]:
    """core_promise 的 AI 值拆写：dict→标签+note，list→只拼 note（面板多选同口径）。"""
    if isinstance(value, list):
        notes = []
        for item in value:
            if not isinstance(item, dict):
                continue
            text = str(item.get("note") or item.get("value") or "").strip()
            if text:
                notes.append(text)
        return {"core_promise": "", "promise_note": "\n".join(notes)}
    if isinstance(value, dict):
        out = {"core_promise": str(value.get("value") or value.get("core_promise") or "").strip()}
        note = str(value.get("note") or value.get("promise_note") or "").strip()
        if note:
            out["promise_note"] = note
        return out
    return {"core_promise": str(value or "").strip()}


def _ensure_genre_value(field: str, value: Any) -> None:
    """空候选不写：生成核空数组/空值会清空作者已有禁区/战场/看点。"""
    if field in ("forbidden_list", "battlefield"):
        if not isinstance(value, list) or not value:
            raise CapabilityError("卡上没有候选，不能清空已有设定——回题材面板重出。")
    elif field == "core_promise":
        if isinstance(value, list):
            usable = any(
                isinstance(item, dict)
                and (str(item.get("value") or "").strip() or str(item.get("note") or "").strip())
                for item in value
            )
        elif isinstance(value, dict):
            usable = bool(
                str(value.get("value") or "").strip() or str(value.get("note") or "").strip()
            )
        else:
            usable = bool(str(value or "").strip())
        if not usable:
            raise CapabilityError("卡上没有可用看点，不能清空已有设定——回题材面板重出。")


SETTINGS_FIELD_WRITE: dict[str, dict[str, str]] = {
    "genre": {
        # 设定页字段目录（单一源）：标签逐字等于页面 02-05 的可见小标题，顺序即
        # 页面顺序（02 主句 → 02 标签 → 03-05）。read_page_fields 也读这份目录
        # ——agent 先看页面有哪些字段，再按对应键请求作家授权（2026-11-24 实锤：
        # 旧名 核心承诺/禁忌/代价设定/战场 在设定页上根本找不到）。
        "promise_note": "主要看什么",
        "core_promise": "主要看什么 · 标签",
        "forbidden_list": "绝对禁止",
        "cost_ratio": "吃苦指数",
        "battlefield": "本小说斗什么",
    },
    "story": {"synopsis": "简介"},
    "world": {
        "no_power": "现实向开关",
        "stage": "世界舞台",
        "power": "力量体系",
        "cost": "力量的代价",
        "history": "历史与旧账",
        "factions": "势力",
        "constraints": "世界铁律",
        "extra": "更多世界细节",
    },
}

# 面板名（同设定页左栏：题材 / 简介 / 世界）
SETTINGS_PANEL_ZH: dict[str, str] = {
    "genre": "题材",
    "story": "简介",
    "world": "世界",
}


def settings_field_maxlen(stype: str, field: str) -> int | None:
    """文本字段的落库上限（与 NovelGenreIn 单一源）。

    超长值在授权卡之前就说不清楚＝作家批了也写不进去（2026-11-24 实锤：
    core_promise 60 字上限，模型却把 200 字主句塞进来，连弹两张卡）。
    只认**文本字段**：列表字段的 MaxLen 是「条数」不是「字数」，误用会把
    「战场传成字符串」拒成「最多 10 字」（review 2026-11-24）。
    """
    if stype != "genre":
        return None
    from typing import get_args, get_origin

    from annotated_types import MaxLen

    from genres.novel_genre_service import NovelGenreIn

    info = NovelGenreIn.model_fields.get(field)
    if info is None:
        return None
    # list[...] 的 get_args 也含 str——先排除容器类型，再看联合/裸 str。
    if get_origin(info.annotation) in (list, tuple, set, dict):
        return None
    if info.annotation is not str and str not in get_args(info.annotation):
        return None
    return next(
        (meta.max_length for meta in info.metadata if isinstance(meta, MaxLen)), None
    )


def settings_field_overlong(
    stype: str, field: str, value: object
) -> tuple[int, int] | None:
    """值超落库上限时返回 (上限, 原始长度)；否则 None。

    与 NovelGenreIn.max_length 同口径按**原始字符串**计数——Pydantic 不忽略
    首尾空白，strip 后再比会漏放行「批了也写不进」的值（review P2，2026-11-24）。
    授权卡 preview 与写核共用本函数，避免两处判断再漂移。
    """
    if not isinstance(value, str):
        return None
    limit = settings_field_maxlen(stype, field)
    if limit is not None and len(value) > limit:
        return limit, len(value)
    return None


async def read_settings_field(
    novel_id: str, stype: str, field: str, user_id: str
) -> str:
    """读字段现值（GET 语义；preview 构造用）。不存在/不支持抛 CapabilityError。"""
    from sqlalchemy import select

    from db import async_session
    from filesystem.paths import KEY_TO_PATH
    from filesystem.storage import get_storage
    from genres.novel_genre_service import get_novel_genre
    from models.project import Novel

    if stype not in SETTINGS_FIELD_WRITE or field not in SETTINGS_FIELD_WRITE[stype]:
        raise CapabilityError(f"不支持的字段：{stype}.{field}")
    async with async_session() as db:
        project = (
            await db.scalars(select(Novel).where(Novel.id == novel_id))
        ).first()
        if project is None:
            raise CapabilityError("书不存在或不属于当前作家。")
        if stype == "genre":
            card = await get_novel_genre(db, novel_id)
            return str(card.get(field, "") or "")
        story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
        if stype == "story":
            return str(story.get("synopsis", "") or "")
        world = await get_storage().read_yaml(project.root_path, KEY_TO_PATH["world"]) or {}
        return str(world.get(field, "") or "")


async def write_settings_field_cap(
    novel_id: str, stype: str, field: str, value, user_id: str
) -> dict:
    """设定字段写核：读现值→合并→走既有服务链；返回前后对比供 preview/write_log。

    - genre：现卡整体合并后整卡校验落库（NovelGenreIn），不覆盖未提及字段；
    - story.synopsis：story.yaml 单键写（同面板端点语义）；
    - world：v2 键合并写（put_world_merged）。
    失败抛 CapabilityError（人话）。
    """
    from sqlalchemy import select

    from db import async_session
    from filesystem.paths import KEY_TO_PATH
    from filesystem.storage import get_storage
    from models.project import Novel

    if stype not in SETTINGS_FIELD_WRITE or field not in SETTINGS_FIELD_WRITE[stype]:
        raise CapabilityError(f"不支持的字段：{stype}.{field}")
    async with async_session() as db:
        project = (
            await db.scalars(select(Novel).where(Novel.id == novel_id))
        ).first()
        if project is None:
            raise CapabilityError("书不存在或不属于当前作家。")

        if stype == "genre":
            over = settings_field_overlong(stype, field, value)
            if over is not None:
                limit, length = over
                label = SETTINGS_FIELD_WRITE[stype][field]
                raise CapabilityError(
                    f"「{label}」最多 {limit} 字，这次给了 {length} 字，写不进去。"
                )
            from genres.novel_genre_service import (
                NovelGenreIn,
                get_novel_genre,
                put_novel_genre,
            )

            card = await get_novel_genre(db, novel_id)
            before = str(card.get(field, "") or "")
            if field == "battlefield":
                value = _clean_battlefield(value)
            _ensure_genre_value(field, value)
            if field == "core_promise":
                merged = {**card, **_core_promise_fields(value)}
            else:
                merged = {**card, field: value}
            try:
                payload = NovelGenreIn.model_validate(merged).model_dump()
            except Exception as e:  # noqa: BLE001——校验失败归一人话
                raise CapabilityError(f"写入后校验不过（字段值不合法）：{e}") from e
            await put_novel_genre(db, novel_id, payload)
            await db.commit()
            after = merged.get(field)
            if field == "core_promise":
                after = merged.get("core_promise") or merged.get("promise_note") or ""
                if merged.get("core_promise") and merged.get("promise_note"):
                    after = f"{merged['core_promise']}（{merged['promise_note']}）"
            return {"entity": f"settings:{stype}:{field}", "before": before, "after": str(after or "")}

        if stype == "story":
            story = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
            before = str(story.get("synopsis", "") or "")
            story["synopsis"] = str(value).strip()
            await get_storage().write_yaml(project.root_path, "story.yaml", story)
            return {"entity": "settings:story:synopsis", "before": before, "after": story["synopsis"]}

        # world：先归一现值为 v2，再只覆盖/合并目标键；put_world_merged 是整包
        # 替换语义——必须带齐 v2 现键（否则清空其他键），旧原文由其落 _legacy。
        from settings.world_model import V2_KEYS, normalize_world, put_world_merged

        raw = await get_storage().read_yaml(project.root_path, KEY_TO_PATH["world"]) or {}
        base = normalize_world(raw)
        before = base.get(field)
        payload = {k: base.get(k) for k in V2_KEYS}
        if field == "no_power":
            payload[field] = _coerce_world_bool(value)
        elif field in ("stage", "power", "cost"):
            if not isinstance(value, str):
                raise CapabilityError(f"{field} 必须是文本")
            payload[field] = value
        elif field in ("history", "factions", "constraints", "extra"):
            if not isinstance(value, list):
                raise CapabilityError(f"{field} 必须是条目数组")
            payload[field] = _merge_world_entries(field, base.get(field) or [], value)
        else:  # pragma: no cover - 白名单已挡
            raise CapabilityError(f"不支持的字段：{stype}.{field}")
        payload = normalize_world(payload)
        merged = put_world_merged(raw, payload)
        await get_storage().write_yaml(project.root_path, KEY_TO_PATH["world"], merged)
        return {
            "entity": f"settings:world:{field}",
            "before": before,
            "after": payload.get(field),
        }
