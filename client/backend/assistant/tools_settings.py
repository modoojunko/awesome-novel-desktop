"""设定字段 AI 工具（c-writing-agent 收编：设定卡 16 行 AI 能力进 agent）。

boss 拍板 2026-11-15：调用架构改走 agent——agent 识别任务→分派给大模型→调
后端接口→产物卡回对话过目。本组工具包装 settings/ai_router 的生成核：
  - settings_genre_m1~m4：题材四问（主要看什么/绝对禁止/吃苦指数/本小说斗什么）
  - settings_intro / settings_world / settings_style：简介/世界/文风生成核
  - settings_hooks：伏笔起草/埋坑体检/查一致性
产物一律只产卡（kind="text"），作家过目后自行写回对应设置项——工具不直接
写设定（写回走前端采纳或作家手填，零新写回路径）。

字段错位判例（2026-11-15）：包装工具返回摘要必须对照数据源真实键名逐字段核。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from assistant.card_digest import (
    digest_candidates,
    digest_report,
    digest_text,
    flatten_fields,
    one_line,
)
from assistant.draft_flow import (
    DraftAdapter,
    DraftOption,
    DraftSlot,
    DraftSpec,
    get_draft_adapter,
    register_draft,
    run_draft,
)
from assistant.tools import (
    PreviewRejected,
    Tool,
    ToolContext,
    ToolResult,
    report_tool_progress,
)
from db import async_session
from novels.service import get_novel


def _clip(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    return text[: budget - 1] + "…"


async def _load_project(ctx: ToolContext):
    async with async_session() as db:
        return await get_novel(db, ctx.novel_id, ctx.user_id)


async def _project_ok(ctx: ToolContext) -> bool:
    return await _load_project(ctx) is not None


def _vocab_labels(kind: str) -> dict[str, str]:
    """候选池 id → 中文标签（题材四问的 forbidden/battlefield 出参只带 tagId）。"""
    from genres.vocab_presets import VOCAB_PRESETS

    return {str(e["id"]): str(e["label"]) for e in VOCAB_PRESETS if e["kind"] == kind}


def _field_digest(summary_head: str, field: str, value: Any) -> str:
    """题材四问的人话摘要（c-card-digest）：四种出参形状各自逐条渲染，绝不 str(dict)。"""
    if field == "cost_ratio":
        return (
            f"{summary_head}建议：{value}（1 最轻、10 最重）。"
            "还没写进书里，过目后在题材面板填回。"
        )
    if field == "core_promise":
        raw_items = value if isinstance(value, list) else [value]
        items: list[str] = []
        for item in raw_items:
            if isinstance(item, dict):
                head = str(item.get("value") or "").strip()
                note = str(item.get("note") or "").strip()
                text = f"{head}（{note}）" if head and note else head or note
            else:
                text = str(item or "").strip()
            if text:
                items.append(text)
        if not items:
            return f"{summary_head}没有给出可用候选，可重试。"
        return digest_candidates(
            f"{summary_head}候选已出", items, lambda x: x,
            tail="（还没写进书里，在题材面板勾选采纳后才生效）",
        )
    if field in ("forbidden_list", "battlefield"):
        labels = _vocab_labels("forbidden" if field == "forbidden_list" else "battlefield")
        items = []
        for item in value if isinstance(value, list) else []:
            if isinstance(item, dict):
                tag = str(item.get("tagId") or "")
                items.append(labels.get(tag) or str(item.get("text") or "") or tag)
            else:
                items.append(str(item or ""))
        items = [x for x in items if x.strip()]
        if not items:
            return f"{summary_head}没有给出可用候选，可重试。"
        return digest_candidates(
            f"{summary_head}候选已出", items, lambda x: x,
            tail="（还没写进书里，在题材面板勾选采纳后才生效）",
        )
    body = flatten_fields(value) if isinstance(value, dict) else one_line(value)
    return digest_text(f"{summary_head}候选已出", body, tail="（还没写进书里，过目后填回对应设置项）")


async def _settings_field(
    ctx: ToolContext,
    stype: str,
    field: str,
    summary_head: str,
) -> ToolResult:
    """万能量：单字段生成核（generate_field 直调——与 HTTP 端点同核同提示词）。"""
    project = await _load_project(ctx)
    if project is None:
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    from assistant.caps.settings import CapabilityError, generate_settings_field

    report_tool_progress(ctx, f"正在生成「{summary_head}」候选…")
    try:
        result = await generate_settings_field(
            ctx.novel_id,
            stype,
            field,
            ctx.user_id,
            title=str(getattr(project, "name", "") or ""),
        )
    except CapabilityError as e:
        return ToolResult(ok=False, summary=e.message)
    value = result.get("value")
    payload = {"stype": stype, "field": field, "value": value}
    return ToolResult(
        ok=True,
        summary=_field_digest(summary_head, field, value),
        card={"kind": "text", "payload": payload},
    )


_INTRO_VERDICT = {"strong": "稳", "ok": "过得去", "weak": "偏弱"}


def _intro_check_digest(result: dict) -> str:
    """简介体检：六段缺口＋禁忌触线逐条，达标段只计数。"""
    items: list[dict[str, Any]] = []
    for seg in result.get("six_segments") or []:
        if not isinstance(seg, dict):
            continue
        items.append(
            {
                "status": seg.get("status"),
                "name": seg.get("name") or "未命名段",
                "note": seg.get("note") or seg.get("excerpt") or "",
            }
        )
    taboo = result.get("taboo") if isinstance(result.get("taboo"), dict) else {}
    for hit in taboo.get("hits") or []:
        if not isinstance(hit, dict):
            continue
        excerpts = "；".join(str(x) for x in (hit.get("excerpts") or []) if str(x).strip())
        items.append(
            {
                "status": "warn",
                "name": f"触线·{hit.get('rule') or '禁忌'}",
                "note": excerpts or "踩到简介禁忌",
            }
        )
    verdict = _INTRO_VERDICT.get(str(result.get("verdict") or ""), "")
    head = f"简介体检完成（判定：{verdict}）" if verdict else "简介体检完成"
    return digest_report(
        head,
        items,
        status_of=lambda it: str(it.get("status") or ""),
        render=lambda it: f"{it['name']}：{it['note'] or '需要补'}",
    )


def _intro_draft_digest(result: dict) -> str:
    """简介起草：三条候选逐条全文（c-card-digest 的主因场景）。"""
    candidates = [c for c in result.get("candidates") or [] if isinstance(c, dict)]
    if not candidates:
        return digest_text("简介候选已出", flatten_fields(result))
    return digest_candidates(
        "简介候选已出",
        candidates,
        lambda c: f"{c.get('label') or '候选'}：{c.get('synopsis') or ''}",
    )


_INTRO_ANSWER_KEYS = ("protagonist", "taste", "musts")

# Shared DraftSpec：缺回答时由 DraftCoordinator 通过 agent_questions/QuestionComposer
# 提问；不再返回一段“请先问作家三问”的页面专属文本。
_SETTINGS_INTRO_SPEC = DraftSpec(
    id="settings.intro",
    slots=(
        DraftSlot(
            id="protagonist",
            header="主角",
            question="主角是谁、什么处境？",
            detail="不用写完整人设，一两句就行。",
        ),
        DraftSlot(
            id="taste",
            header="想要什么味道",
            question="想要什么味道、什么困境？",
            detail="例如被压着打、慢慢翻盘，或一路遇到危险。",
        ),
        DraftSlot(
            id="musts",
            header="保留 / 避开",
            question="有什么必须保留、必须避开的？",
            detail="没有也可以跳过。",
        ),
    ),
)


def _truthy(value: Any) -> bool:
    """布尔入参容错（文本协议可能把 true 传成字符串；看不懂一律按 false＝先问）。"""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "skip", "skipped", "是", "跳过")


async def _saved_synopsis(ctx: ToolContext) -> str:
    """已保存的简介（体检的输入；面板传当前编辑值，agent 侧只能读落盘的）。"""
    from filesystem.storage import get_storage

    story = await get_storage().read_yaml(ctx.root_path, "story.yaml") or {}
    return str(story.get("synopsis") or "").strip()


async def _settings_intro_generate_draft(
    ctx: ToolContext,
    inputs: dict[str, str],
    skipped: bool = False,
) -> ToolResult:
    """DraftAdapter generate: only the domain prompt/capability call lives here."""
    project = await _load_project(ctx)
    if project is None:
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    clean = {
        key: str(inputs.get(key) or "").strip()[:200]
        for key in _INTRO_ANSWER_KEYS
        if str(inputs.get(key) or "").strip()
    }
    body: dict[str, Any] = {
        "title": str(getattr(project, "name", "") or ""),
        "answers": clean,
    }
    from assistant.caps.settings import CapabilityError, intro_ai_action

    try:
        result = await intro_ai_action(ctx.novel_id, "draft", ctx.user_id, body=body)
    except CapabilityError as e:
        return ToolResult(ok=False, summary=e.message)
    payload: dict[str, Any] = {"action": "draft", "result": result}
    # 卡面可采纳（c-agent-intro-card-adopt）：把候选提到 payload 顶层并带写回位置。
    payload["stype"] = "story"
    payload["field"] = "synopsis"
    payload["candidates"] = [
        c for c in result.get("candidates") or []
        if isinstance(c, dict) and str(c.get("synopsis") or "").strip()
    ]
    return ToolResult(
        ok=True,
        summary=_intro_draft_digest(result),
        card={"kind": "text", "payload": payload},
    )


async def _settings_intro(
    ctx: ToolContext,
    action: str,
    answers: dict[str, Any] | None = None,
    skipped: bool = False,
) -> ToolResult:
    """简介 AI 核（caps.settings.intro_ai_action——与面板端点同核）。

    draft 走共享 DraftCoordinator：缺主角/味道/保留避开时由统一问题面板
    提问（同一 run 阻塞等待），拿到答案再调生成核；不再把三问作为页面专属
    文本回给模型。
    """
    action = str(action or "").strip()
    if action == "draft":
        return await run_draft(
            ctx,
            get_draft_adapter("settings.intro"),
            supplied=answers,
            skipped=_truthy(skipped),
        )

    project = await _load_project(ctx)
    if project is None:
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    title = str(getattr(project, "name", "") or "")
    # 体检吃简介正文：面板传当前编辑值；agent 侧读已保存值（未保存改动会提示）。
    synopsis = await _saved_synopsis(ctx)
    if not synopsis:
        if "设定面板" in (getattr(ctx, "page_unsaved", ()) or ()):
            return ToolResult(
                ok=False,
                summary=(
                    "读不到已保存的简介——本页还有没保存的改动，"
                    "先把简介保存再体检；如果还没写，就先写两句。"
                ),
            )
        return ToolResult(ok=False, summary="简介还是空的——先写两句再体检。")
    body = {"title": title, "content": synopsis}

    from assistant.caps.settings import CapabilityError, intro_ai_action

    report_tool_progress(ctx, "正在体检简介…")
    try:
        result = await intro_ai_action(ctx.novel_id, "check", ctx.user_id, body=body)
    except CapabilityError as e:
        return ToolResult(ok=False, summary=e.message)
    summary = _intro_check_digest(result)
    if "设定面板" in (getattr(ctx, "page_unsaved", ()) or ()):
        summary = "（体检的是已保存的简介；本页还有没保存的改动，先保存再体检更准。）\n" + summary
    return ToolResult(
        ok=True,
        summary=summary,
        card={"kind": "text", "payload": {"action": "check", "result": result}},
    )


register_draft(
    DraftAdapter(
        id="settings.intro",
        spec=_SETTINGS_INTRO_SPEC,
        generate=_settings_intro_generate_draft,
        stage="正在生成简介候选…",
    )
)


def _hooks_draft_lines(result: dict) -> list[str]:
    """伏笔候选逐条（[类型·优先级] 描述）——摘要与卡面共用同一份人话行。"""
    from settings.hooks_model import priority_label, type_label

    lines: list[str] = []
    for i, c in enumerate(result.get("candidates") or [], 1):
        if not isinstance(c, dict):
            continue
        head = str(c.get("label") or c.get("name") or "").strip()
        desc = str(c.get("description") or c.get("synopsis") or "").strip()
        tag = "·".join(
            x for x in (type_label(c.get("type")), priority_label(c.get("priority"))) if x
        )
        tag_text = f"[{tag}] " if tag else ""
        if head and desc:
            lines.append(f"{tag_text}{head}：{desc}")
        else:
            lines.append(f"{tag_text}{desc or head or f'候选{i}'}")
    return [x for x in lines if x.strip()]


def _hooks_check_lines(result: dict) -> list[str]:
    """伏笔体检逐条（code：note）——卡面看全量，摘要只给问题条目。"""
    lines: list[str] = []
    for c in result.get("checks") or []:
        if not isinstance(c, dict):
            continue
        code = str(c.get("code") or c.get("name") or "伏笔")
        note = str(c.get("note") or "").strip()
        lines.append(f"{code}：{note}" if note else code)
    return [x for x in lines if x]


def _make_hooks_tool(action: str, desc: str, *, name: str | None = None) -> Tool:
    """Hooks AI 薄工具：draft / audit 无需入参；payoff / check 带选中伏笔作用域。"""
    body_fields = (
        ("hook_id", "description", "type", "priority", "code", "planned_chapter_id")
        if action in ("payoff", "check")
        else ()
    )
    params = {
        "type": "object",
        "properties": {
            key: {"type": "integer" if key == "priority" else "string", "description": key}
            for key in body_fields
        },
    }
    if action in ("payoff", "check"):
        params["required"] = ["hook_id", "description"]
    if action == "payoff":
        params["properties"]["planned_chapter_id"] = {
            "type": ["string", "null"],
            "description": "当前计划收束章（null/空串表示本次生成按未定期处理；不修改台账）",
        }

    async def _fn(ctx: ToolContext, **kwargs: Any) -> ToolResult:
        if not await _project_ok(ctx):
            return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
        from assistant.caps.settings import CapabilityError, hooks_ai_action

        label = {
            "draft": "正在起草伏笔候选…",
            "audit": "正在检查伏笔埋设与回收…",
            "payoff": "正在拟收束方案…",
            "check": "正在检查指定伏笔的一致性…",
        }.get(action, "正在处理伏笔…")
        report_tool_progress(ctx, label)
        body = {key: kwargs[key] for key in body_fields if kwargs.get(key) not in (None, "")}
        if (
            action == "payoff"
            and "planned_chapter_id" in kwargs
            and kwargs["planned_chapter_id"] in (None, "")
        ):
            body["planned_chapter_id"] = None
        base_hook_snapshot = None
        if action == "payoff" and body.get("hook_id"):
            from assistant.agent_hook_effect_adapter import hook_snapshot
            from db import async_session
            from models.hook import NovelHook
            from settings.hooks_model import (
                DESCRIPTION_MAX,
                HOOK_TYPE_KEYS,
                normalize_priority,
            )

            async with async_session() as db:
                row = await db.get(NovelHook, str(body["hook_id"]))
                if row is not None and row.novel_id == ctx.novel_id:
                    # 可选参数省略＝沿用当前 hook 的保存值；显式传 null 才是清空。
                    if "type" not in kwargs:
                        body["type"] = row.type
                    if "priority" not in kwargs:
                        body["priority"] = row.priority
                    if "planned_chapter_id" not in kwargs:
                        body["planned_chapter_id"] = row.planned_chapter_id
                    base_hook_snapshot = hook_snapshot(row)
                    # 生成核吃的是面板当前（可能尚未自动保存）的值；base 快照
                    # 必须与本次生成使用的值同口径，避免随后 autosave 落库被误判 stale。
                    base_hook_snapshot["description"] = str(
                        body.get("description") or ""
                    ).strip()[:DESCRIPTION_MAX]
                    base_hook_snapshot["type"] = (
                        body.get("type")
                        if body.get("type") in HOOK_TYPE_KEYS
                        else HOOK_TYPE_KEYS[0]
                    )
                    try:
                        base_hook_snapshot["priority"] = normalize_priority(
                            body.get("priority")
                        )
                    except ValueError:
                        base_hook_snapshot["priority"] = 2
                    # 清空计划收束章时 chip args/schema 会省略该 nullable 字段；
                    # 生成核按“未定期”使用它，base 快照也必须同步为 None。
                    base_hook_snapshot["planned_chapter_id"] = (
                        body.get("planned_chapter_id") or None
                    )
        try:
            result = await hooks_ai_action(
                ctx.novel_id, action, ctx.user_id, body or None
            )
        except CapabilityError as e:
            return ToolResult(ok=False, summary=e.message)

        if action in ("check", "audit"):
            checks = [c for c in result.get("checks") or [] if isinstance(c, dict)]
            summary = digest_report(
                "伏笔体检完成",
                checks,
                status_of=lambda c: str(c.get("status") or ""),
                render=lambda c: f"{c.get('code') or c.get('name') or '伏笔'}：{c.get('note') or '需处理'}",
            )
            draft = "\n".join(_hooks_check_lines(result)) or "体检完成，没有要处理的问题。"
            payload: dict[str, Any] = {"action": action, "draft": draft}
        elif action == "payoff":
            resolved_ref = str(result.get("resolved_chapter_ref") or "").strip()
            payoff_note = str(result.get("payoff_note") or "").strip()
            summary = digest_text("收束方案已拟", flatten_fields(result))
            draft = (
                f"建议收束章 {resolved_ref}：{payoff_note}"
                if resolved_ref and payoff_note
                else payoff_note or "AI 没有给出收束建议，可重试。"
            )
            payload = {
                "action": action,
                "hooks_action": "payoff",
                "hook_id": str(body.get("hook_id") or ""),
                "resolved_chapter_ref": resolved_ref,
                "payoff_note": payoff_note,
                "base_hook_snapshot": base_hook_snapshot,
                "draft": draft,
            }
        else:
            from settings.hooks_model import priority_label, type_label

            lines = _hooks_draft_lines(result)
            summary = (
                digest_candidates("伏笔候选已出", lines, lambda x: x)
                if lines
                else digest_text("伏笔 AI 完成", flatten_fields(result))
            )
            draft = "\n".join(lines) or "AI 没有给出可用候选，可重试。"
            candidates = []
            for c in result.get("candidates") or []:
                if not isinstance(c, dict) or not str(c.get("description") or "").strip():
                    continue
                desc = str(c["description"]).strip()
                candidates.append(
                    {
                        **c,
                        "label": desc[:20],
                        "synopsis": (
                            f"{desc}（{type_label(c.get('type'))} · "
                            f"{priority_label(c.get('priority'))}）"
                        ),
                    }
                )
            payload = {
                "action": action,
                "hooks_action": "draft",
                "candidates": candidates,
                "draft": draft,
            }
        payload["project_id"] = ctx.novel_id
        return ToolResult(
            ok=True,
            summary=summary,
            card={"kind": "text", "payload": payload},
        )

    return Tool(
        name=name or f"settings_hooks_{action}",
        kind="card",
        feature_key="settings-ai-fields",
        parameters=params,
        description=desc,
        fn=_fn,
    )


# 题材四问（generate_field 直调；genre field 白名单见 _GENRE_PROMPTS）
_GENRE_FIELD_HEADS = {
    "core_promise": "主要看什么",
    "forbidden_list": "绝对禁止",
    "cost_ratio": "吃苦指数",
    "battlefield": "本小说斗什么",
}


def _register_genre_field_adapters() -> None:
    """题材四问统一注册为零槽位 one-shot adapter。

    四问没有必填澄清槽位，仍保留各自薄工具名作为模型入口；工具只负责转发
    run_draft(settings.genre.<field>)，不再各自直调能力核。
    """

    def _adapter(field: str) -> DraftAdapter:
        head = _GENRE_FIELD_HEADS[field]

        async def _generate(
            ctx: ToolContext,
            inputs: dict[str, str],
            skipped: bool = False,
        ) -> ToolResult:
            return await _settings_field(ctx, "genre", field, head)

        return DraftAdapter(
            id=f"settings.genre.{field}",
            spec=DraftSpec(id=f"settings.genre.{field}", slots=()),
            generate=_generate,
        )

    for _field in _GENRE_FIELD_HEADS:
        register_draft(_adapter(_field))


def _make_genre_tool(field: str, desc: str) -> Tool:
    async def _fn(ctx: ToolContext, **_model_extra: Any) -> ToolResult:
        return await run_draft(ctx, get_draft_adapter(f"settings.genre.{field}"))

    return Tool(
        name=f"settings_genre_{field}",
        kind="card",
        feature_key="settings-ai-fields",
        parameters={"type": "object", "properties": {}},
        description=desc,
        fn=_fn,
    )


_register_genre_field_adapters()




# ── 当前设定页字段（c-agent-page-fields-tool）────────────────────────────
# 只读工具：agent 在作家说「这个/这格/这里」时自己调；不自动注入提示词。
# 当前面板由请求 thread（set:<panel>）决定，模型零参数。


async def _read_page_fields(ctx: ToolContext) -> ToolResult:
    from assistant.page_context import build_panel_fields

    thread = str(getattr(ctx, "thread", "") or "").strip()
    panel = thread.split(":", 1)[1] if thread.startswith("set:") else ""
    text = await build_panel_fields(
        ctx.root_path,
        ctx.novel_id,
        panel,
        tuple(getattr(ctx, "page_unsaved", ()) or ()),
    )
    return ToolResult(ok=True, summary=text)


async def _read_page_schema(ctx: ToolContext) -> ToolResult:
    from assistant.page_schema import render_page_schema

    thread = str(getattr(ctx, "thread", "") or "").strip()
    return ToolResult(ok=True, summary=render_page_schema(thread))


# ── 01 题材目录（c-agent-genre-pick）──────────────────────────────────────
# 「题材」有两层：01 目录（theme/sub_genre）与 02-05 四格。四问工具不能代替
# 选题材——模型没有目录时只能拿 core_promise 顶替（2026-11-21 真机实锤）。
# 缺故事描述时走共享 DraftSpec/DraftCoordinator（QuestionComposer 同 run 收答），
# 不再返回页面专属的聊天访谈稿。


_GENRE_SPEC = DraftSpec(
    id="settings.genre",
    slots=(
        DraftSlot(
            id="story",
            header="题材",
            question="想写个什么故事？一两句就行。",
            detail=(
                "可以说说主角是什么人、在什么世界、最主要的矛盾或对手，"
                "或者有没有特别想写的桥段；说不清也可以直接点一个方向。"
            ),
            options=(
                DraftOption("都市异能"),
                DraftOption("西式奇幻"),
                DraftOption("现实职场"),
            ),
            allow_custom=True,
        ),
    ),
    skip_policy="use_defaults",
)


async def _genre_draft_generate(
    ctx: ToolContext,
    inputs: dict[str, str],
    skipped: bool = False,
) -> ToolResult:
    """DraftAdapter generate: only hand the clarified story back to the model."""
    story = str(inputs.get("story") or "").strip()
    if skipped or not story:
        return ToolResult(
            ok=True,
            summary=(
                "作家跳过故事描述，让你按目录替他定题材：先 read_genre_catalog"
                "（若还没读），再从目录选合适的大类/子类，调 settings_genre_pick"
                "(theme=<大类>, sub_genre=<子类可空>, basis='author') 出卡；"
                "不要在普通聊天里再追问。"
            ),
            meta={"genre_story": "", "genre_basis": "author"},
        )
    return ToolResult(
        ok=True,
        summary=(
            f"作家描述的故事：「{story}」。先 read_genre_catalog（若还没读），"
            "按描述从目录匹配大类/子类；再调 settings_genre_pick"
            f"(theme=<大类>, sub_genre=<子类可空>, note=<一句匹配理由>, "
            f"story='{story}', basis='description') 出卡；"
            "story 原样放进调用，不要在普通聊天里再问一遍。"
        ),
        meta={"genre_story": story, "genre_basis": "description"},
    )


register_draft(
    DraftAdapter(
        id="settings.genre",
        spec=_GENRE_SPEC,
        generate=_genre_draft_generate,
        stage="正在整理题材选择…",
    )
)


def _genre_basis(value: Any) -> str:
    """匹配依据归一（文本协议可能传中文；看不懂一律按 description＝先问）。"""
    v = str(value or "").strip().lower()
    if v in ("title", "book", "书名", "标题", "按标题", "按书名"):
        return "title"
    if v in ("author", "you", "你定", "随便", "作者", "听你的"):
        return "author"
    return "description"


async def _read_genre_catalog(ctx: ToolContext, **_model_extra: Any) -> ToolResult:
    """读封闭题材目录（大类+子类+解读/案例）——供模型按描述匹配，读类不落库。"""
    from genres.theme_catalog import THEMES

    lines: list[str] = []
    for theme in THEMES:
        lines.append(f"{theme['name']}：{theme['desc']}")
        for sub in theme["sub_types"]:
            lines.append(
                f"  - {sub['name']}：{sub['desc']}（例：{sub['example']}）"
            )
    return ToolResult(
        ok=True,
        summary=(
            "题材目录（只能从这里选）：\n"
            + "\n".join(lines)
            + "\n\n下一步：按作家描述的故事选一个最贴合的 theme（可带 sub_genre），"
            "调 settings_genre_pick 出采纳卡（story 放描述，basis=description）；"
            "若作家还没说想写什么故事，直接调 settings_genre_pick()（theme 可空），"
            "本工具会用统一问题面板问作家，不要自己在聊天里列问题；别只凭书名猜。"
            "给已有书判断题材时先看简介，把简介当 story 传；"
            "作家明说『根据标题选』才 basis=title，且不要先追问世界观。"
            "不要用题材四问代替选题材。"
        ),
    )


async def _settings_genre_pick(
    ctx: ToolContext,
    theme: str = "",
    sub_genre: str = "",
    note: str = "",
    story: str = "",
    basis: str = "description",
) -> ToolResult:
    """题材目录推荐卡：只产卡不写库；theme/sub_genre 按封闭目录校验。

    缺故事且 basis=description 时经共享 DraftCoordinator 在统一问题面板提问；
    作家回答后同一 run 返回描述，再按目录匹配出卡。明说按标题选/让你定时跳过。
    """
    from genres.theme_catalog import THEMES, sub_type_entry, theme_entry

    th = str(theme or "").strip()
    sub = str(sub_genre or "").strip()
    why = _clip(str(note or "").strip(), 400)
    basis_key = _genre_basis(basis)
    if basis_key == "description" and not str(story or "").strip():
        return await run_draft(ctx, get_draft_adapter("settings.genre"))
    entry = theme_entry(th)
    if entry is None:
        names = "、".join(t["name"] for t in THEMES)
        return ToolResult(
            ok=False,
            summary=(
                f"没有「{th or '空'}」这个题材。只能从目录里选：{names}。"
                "先调 read_genre_catalog 看每类写的是什么，再选一个。"
            ),
        )
    if sub and sub_type_entry(th, sub) is None:
        subs = "、".join(s["name"] for s in entry["sub_types"])
        return ToolResult(
            ok=False,
            summary=(
                f"「{th}」下没有「{sub}」这个子类。可选：{subs}；"
                "也可以只定大类（sub_genre 留空）。"
            ),
        )
    label = f"{th} / {sub}" if sub else th
    tail = f"。{why}" if why else ""
    basis_note = {
        "description": "按你的故事描述匹配",
        "title": "按书名匹配",
        "author": "按你的要求定",
    }[basis_key]
    return ToolResult(
        ok=True,
        summary=f"题材建议：{label}{tail}（{basis_note}；过目后采纳写入 01 题材）",
        card={
            "kind": "text",
            "payload": {
                "stype": "genre",
                "field": "catalog",
                "value": {"theme": th, "sub_genre": sub, "note": why},
            },
        },
    )


# ── 章纲补全缺失（#5 样板：agent 识别→直调 fill-gaps 核→产物卡）──────────────

_FILLABLE = ("summary", "characters", "changes", "prohibitions", "mood")
_GAP_LABELS = {
    "summary": "一句话概要",
    "characters": "出场角色",
    "changes": "必须完成的变化",
    # 逐字对齐章纲页格名：prohibitions 落「禁止事项」格、mood 落「主情绪」格
    # （「必须维持悬念/阶段」是两代前的页面叫法，2026-12-11 纠偏）。
    "prohibitions": "禁止事项",
    "mood": "主情绪",
}


async def _settings_og_fill(ctx: ToolContext, chapter_ref: str) -> ToolResult:
    """补全章纲缺失字段（openwriter fill-gaps 核直调；产物不落库，作家过目后
    在章纲表单采纳——写回走前端既有保存链）。"""
    if not await _project_ok(ctx):
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    from chapters.ai_draft import _FILLABLE_KEYS, fill_outline_gaps

    async with async_session() as db:
        body = {"missing": list(_FILLABLE_KEYS)}
        try:
            result = await fill_outline_gaps(
                ctx.novel_id, chapter_ref, body,
                {"id": ctx.user_id}, True, True, db,
            )
        except HTTPException as e:
            return ToolResult(ok=False, summary=str(e.detail))
    fills = result.get("fills") or {}
    if not fills:
        return ToolResult(ok=True, summary=f"{chapter_ref} 章纲五项齐全，没有要补的。")
    lines = [f"{_GAP_LABELS.get(k, k)}：{_clip(str(v), 300)}" for k, v in fills.items()]
    return ToolResult(
        ok=True,
        summary=digest_candidates(
            f"{chapter_ref} 章纲补全",
            lines,
            lambda x: x,
            tail="（还没写进书里，过目后在章纲表单采纳）",
        ),
        card={"kind": "text", "payload": {"chapter_ref": chapter_ref, "fills": fills}},
    )


def _make_og_fill_tool() -> Tool:
    async def _fn(ctx: ToolContext, chapter_ref: str = "") -> ToolResult:
        # 章锚：作家给章 ref 就用；没给则用聚焦对象/当前 frontier
        from chapters.frontier import frontier_info
        from db import async_session

        ref = (chapter_ref or "").strip() or (ctx.focus_ref or "").strip()
        if not ref:
            async with async_session() as db:
                info = await frontier_info(db, ctx.novel_id)
            fr = info.get("frontier") or {}
            ref = str(fr.get("ref") or "")
        if not ref:
            return ToolResult(ok=False, summary="定位不到章——给我章号或章名。")
        return await _settings_og_fill(ctx, ref)

    return Tool(
        name="settings_og_fill",
        kind="card",
        feature_key="settings-ai-fields",
        parameters={
            "type": "object",
            "properties": {
                "chapter_ref": {"type": "string", "description": "章 ref，如 vol-1-ch-7（可空＝当前章）"},
            },
        },
        description="章纲补全缺失：查本章章纲五项（概要/角色/变化/悬念/阶段）缺什么，AI 补候选（不落库，过目后采纳）",
        fn=_fn,
        risk_level="low",
    )


OG_FILL_TOOL = _make_og_fill_tool()


# ── 创建角色（boss 拍板 2026-11-15）：访谈→拿稳→确认卡→确认后才建卡──────────
# 必需要素评估在工具侧（不是模型自觉）：缺一项就返回追问清单，agent 继续访谈；
# 齐了才出草案确认卡（confirmed=False），作家点确认后前端调建卡 API 落卡。

_CHAR_REQUIRED = ("identity", "relation", "function")  # 身份背景/与现有角色关系/剧情功能
_CHAR_LABELS = {
    "name": "名字",
    "gender_age": "性别与年龄",
    "identity": "身份背景",
    "relation": "与现有角色的关系",
    "function": "剧情功能",
    "personality": "性格特质",
}


async def _cast_names(ctx: ToolContext) -> list[str]:
    from assistant.tools import _read_settings

    res = await _read_settings(ctx, area="cast")
    names = []
    for line in (res.summary or "").split("\n"):
        line = line.lstrip("- ")
        if "（" in line:
            names.append(line.split("（")[0].strip())
        elif line:
            names.append(line.strip())
    return names


async def _draft_character(
    ctx: ToolContext,
    fields: dict[str, Any] | None = None,
) -> ToolResult:
    """创建角色·评估与草案（两态）：
    - 必需要素没拿齐 → 返回追问清单（agent 转问作家，继续访谈）
    - 拿齐 → 校验＋撞名检查 → 出草案确认卡（confirmed=False；作家点确认才建卡）"""
    fields = {k: str(v).strip() for k, v in (fields or {}).items() if str(v or "").strip()}
    names = await _cast_names(ctx)

    missing = [k for k in _CHAR_REQUIRED if not fields.get(k)]
    if missing:
        labels = "、".join(_CHAR_LABELS.get(k, k) for k in missing)
        have = {k: v for k, v in fields.items() if v}
        return ToolResult(
            ok=True,
            summary=(
                f"创建角色还缺：{labels}。"
                + (f"已记下：{'、'.join(f'{_CHAR_LABELS.get(k, k)}={v}' for k, v in have.items())}。" if have else "")
                + "逐项问作家，别一次全问。"
            ),
            meta={
                "char_intake": {"missing": missing, "collected": have},
                "_display": {"stage": "intake"},
            },
        )

    name = fields.get("name") or ""
    collide = name in names
    if collide:
        return ToolResult(
            ok=False,
            summary=f"名字「{name}」和现有角色撞了——换个名字再出草案。",
        )

    draft = {
        "name": name or "（待定）",
        "gender_age": fields.get("gender_age", ""),
        "identity": fields["identity"],
        "relation": fields["relation"],
        "function": fields["function"],
        "personality": fields.get("personality", ""),
    }
    summary = (
        f"角色草案拿稳了：{draft['name']}（{draft['gender_age']}）——"
        f"{_clip(draft['identity'], 120)}。推确认卡给作家。"
    )
    return ToolResult(
        ok=True,
        summary=summary,
        card={
            "kind": "text",
            "payload": {"character_draft": draft, "confirmed": False, "collide_check": "ok"},
        },
    )


_CHARACTER_SPEC = DraftSpec(
    id="settings.character",
    slots=(
        DraftSlot(
            id="name",
            header="名字",
            question="这个角色叫什么名字？",
            detail="还没想好可以跳过，草案先记「待定」。",
            required=False,
        ),
        DraftSlot(
            id="gender_age",
            header="性别与年龄",
            question="他/她的性别与年龄大概是什么样？",
            detail="可不填，跳过即可。",
            required=False,
        ),
        DraftSlot(
            id="identity",
            header="身份背景",
            question="他/她是什么身份、什么背景？",
            detail="一句话就够，比如职业、出身或经历。",
            required=True,
        ),
        DraftSlot(
            id="relation",
            header="与现有角色的关系",
            question="和书里已经有的角色是什么关系？",
            detail="比如旧识、对手、亲人或陌生人；没有直接关系也可以说明。",
            required=True,
        ),
        DraftSlot(
            id="function",
            header="剧情功能",
            question="这个角色在故事里负责什么？",
            detail="比如提供线索、阻碍主角、承担冲突或推动感情线。",
            required=True,
        ),
        DraftSlot(
            id="personality",
            header="性格特质",
            question="他/她是什么性格？",
            detail="可不填，跳过即可。",
            required=False,
        ),
    ),
    skip_policy="require_answers",
)


async def _character_draft_generate(
    ctx: ToolContext,
    inputs: dict[str, str],
    skipped: bool = False,
) -> ToolResult:
    return await _draft_character(ctx, dict(inputs))


register_draft(
    DraftAdapter(
        id="settings.character",
        spec=_CHARACTER_SPEC,
        generate=_character_draft_generate,
        stage="正在整理角色草案…",
    )
)


def _make_draft_character_tool() -> Tool:
    async def _fn(ctx: ToolContext, fields: dict[str, Any] | None = None) -> ToolResult:
        return await run_draft(
            ctx,
            get_draft_adapter("settings.character"),
            supplied=fields,
        )

    return Tool(
        name="draft_character",
        kind="card",
        feature_key="settings-ai-fields",
        parameters={
            "type": "object",
            "properties": {
                "fields": {
                    "type": "object",
                    "description": "已收集的角色要素（缺什么传什么，工具评估必需要素）",
                    "properties": {
                        "name": {"type": "string", "description": "名字"},
                        "gender_age": {"type": "string", "description": "性别与年龄"},
                        "identity": {"type": "string", "description": "身份背景"},
                        "relation": {"type": "string", "description": "与现有角色的关系"},
                        "function": {"type": "string", "description": "剧情功能"},
                        "personality": {"type": "string", "description": "性格特质"},
                    },
                },
            },
            "required": [],
        },
        description=(
            "创建角色·评估与草案。作家想新建角色时直接调用（fields 可空，已有信息可传）："
            "缺必需要素（身份背景/与现有角色关系/剧情功能）时，工具会用统一问题面板逐项问作家"
            "（可一页一页填，也可跳过可选项；必填漏了会再补问一次），同一轮拿到回答后出草案确认卡，"
            "作家点确认后才真正建卡；不要在聊天里先列一长串问题让作家逐条回复。"
        ),
        fn=_fn,
        risk_level="low",  # 只出草案卡不落库——建卡执行在作家确认之后（前端采纳）
    )


DRAFT_CHARACTER_TOOL = _make_draft_character_tool()

# ── 文风起草（c-style-quant-retire-draft-style）────────────────────
_STYLE_DRAFT_FIELDS = ("role", "rules", "craft", "banned", "tics", "samples")


def _style_draft_digest(result: dict) -> str:
    """起草卡摘要：六组逐组一行（组名＋条数/首条），有值组标「保留现值」。"""
    keep = result.get("keep") or {}
    lines: list[str] = []
    role = str(result.get("role") or "").strip()
    if role:
        suffix = "（保留现值，不覆盖）" if keep.get("role") else ""
        lines.append(f"叙事身份：{role}{suffix}")
    for key, label, cap in (
        ("rules", "硬约束", 3),
        ("craft", "描写手法", 3),
    ):
        items = [str(x).strip() for x in (result.get(key) or []) if str(x).strip()]
        if items:
            suffix = "（保留现值，不覆盖）" if keep.get(key) else ""
            head = "；".join(items[:cap])
            more = f" 等 {len(items)} 条" if len(items) > cap else ""
            lines.append(f"{label}：{head}{more}{suffix}")
    banned = result.get("banned") or []
    tics = result.get("tics") or []
    samples = result.get("samples") or []
    if banned:
        lines.append(f"禁用词：{len(banned)} 条候选（知识库）")
    if tics:
        lines.append(f"句式规则：{len(tics)} 条候选（知识库）")
    if samples:
        lines.append(f"示范段：{len(samples)} 段（知识库·拆书原文，只学笔法）")
    empty = [lbl for lbl, has in (
        ("禁用词", banned), ("句式规则", tics), ("示范段", samples)) if not has]
    if empty:
        lines.append("知识库暂无：" + "、".join(empty) + "——可后补，不挡采纳")
    return "\n".join(lines)


async def _style_draft_generate(
    ctx: ToolContext,
    inputs: dict[str, str],
    skipped: bool = False,
) -> ToolResult:
    """文风起草（DraftAdapter.generate）：只调用领域能力核并返回标准卡。

    三区有值只补空组（keep 标记随卡下发，采纳端不覆盖作家已写内容）；
    禁用词/句式/示范段取知识库原条目，模型只起草三区。免发提示词包
    （模板复用提示词仓 settings_style；原生 FC，registry schema 即契约）。"""
    if not await _project_ok(ctx):
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    from settings.ai_kernel import draft_style_core

    try:
        async with async_session() as db:
            result = await draft_style_core(ctx.novel_id, {"id": ctx.user_id}, db)
    except LookupError:
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    except HTTPException as e:
        return ToolResult(ok=False, summary=str(e.detail))

    summary = _style_draft_digest(result)
    if "设定面板" in (getattr(ctx, "page_unsaved", ()) or ()):
        summary = (
            "（文风页有没保存的改动——AI 读的是已保存值；先保存再起草更准。）\n" + summary
        )
    return ToolResult(
        ok=True,
        summary=summary,
        card={"kind": "style_draft", "payload": {"stype": "style", **result}},
    )


register_draft(
    DraftAdapter(
        id="settings.style",
        spec=DraftSpec(id="settings.style", slots=()),
        generate=_style_draft_generate,
        stage="正在起草文风三区…",
    )
)


async def _draft_style(ctx: ToolContext) -> ToolResult:
    """文风起草薄入口：统一走 run_draft(settings.style)，不在工具内另写流程。"""
    return await run_draft(ctx, get_draft_adapter("settings.style"))


DRAFT_STYLE_TOOL = Tool(
    name="draft_style",
    kind="card",
    feature_key="settings-ai-fields",
    parameters={"type": "object", "properties": {}, "required": []},
    description=(
        "文风起草：综合题材/简介/主线＋知识库同题材写法，起草叙事身份/硬约束/"
        "描写手法三区候选，并附知识库的禁用词/句式规则/示范段候选。"
        "作家在文风面板说「起草文风/帮我起草文风」时调；产物卡过目后作家点采纳"
        "才写进文风页（空区才填，已写的内容不覆盖）。不用先读设定——工具自带书情。"
    ),
    fn=_draft_style,
)


async def _character_bootstrap_generate(
    ctx: ToolContext,
    inputs: dict[str, str],
    skipped: bool = False,
) -> ToolResult:
    """DraftAdapter.generate(settings.character.bootstrap)：与面板端点共用能力核。"""
    from fastapi import HTTPException

    if not await _project_ok(ctx):
        return ToolResult(ok=False, summary="书不存在或不属于当前作家。")
    from settings.characters_ai_kernel import bootstrap_protagonist_core

    try:
        async with async_session() as db:
            result = await bootstrap_protagonist_core(
                ctx.novel_id, {}, {"id": ctx.user_id}, db
            )
    except HTTPException as e:
        return ToolResult(ok=False, summary=str(e.detail))
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return ToolResult(ok=False, summary="立主角草案没有生成出来，可重试。")
    name = str(data.get("name") or "").strip()
    persona = str(data.get("persona") or "").strip()
    cells = data.get("cells") if isinstance(data.get("cells"), list) else []
    if not (name or persona or cells):
        return ToolResult(ok=False, summary="AI 没给出可用的主角草案，可重试。")
    parts: list[str] = []
    if name:
        parts.append(f"名字：{name}")
    if persona:
        parts.append(f"人设：{_clip(persona, 120)}")
    if cells:
        parts.append(f"补齐 {len(cells)} 格档案/认知")
    summary = "从简介立主角草案已出（过目后在共享采纳面板确认建卡）：\n" + "\n".join(parts)
    return ToolResult(
        ok=True,
        summary=summary,
        card={
            "kind": "text",
            "payload": {
                "label": "从简介立主角草案",
                "character_bootstrap": data,
                # 页面选择/填入表现兼容 shape；采纳仍以 character_bootstrap 为准。
                "character_draft": {
                    "name": name,
                    "personality": persona,
                    "aliases": data.get("aliases") or [],
                },
            },
        },
    )


register_draft(
    DraftAdapter(
        id="settings.character.bootstrap",
        spec=DraftSpec(id="settings.character.bootstrap", slots=()),
        generate=_character_bootstrap_generate,
        stage="正在从简介立主角…",
    )
)


async def _settings_character_bootstrap(ctx: ToolContext) -> ToolResult:
    return await run_draft(ctx, get_draft_adapter("settings.character.bootstrap"))


CHARACTER_BOOTSTRAP_TOOL = Tool(
    name="settings_character_bootstrap",
    kind="card",
    feature_key="settings-ai-fields",
    parameters={"type": "object", "properties": {}, "required": []},
    description=(
        "从简介立主角：读取本书题材/简介/世界，出主角草案卡（名字、别名、人设、"
        "档案与认知空格），作家过目后经共享采纳确认建卡。只在角色页作家明确要"
        "「从简介立主角」时调用；已有角色卡时改用手动编辑或 draft_character 补新角色。"
    ),
    fn=_settings_character_bootstrap,
)


_STYLE_FIELD_LABELS = {
    "role": "叙事身份",
    "rules": "硬约束",
    "craft": "描写手法",
    "banned_words": "禁用词",
    "tic_patterns": "句式规则",
    "style_samples": "示范段",
}


def _runtime_write_fields(ctx: ToolContext) -> tuple[str, str, str, Any] | None:
    receipt_id = str(getattr(ctx, "runtime_receipt_message_id", "") or "")
    tool_call_id = str(getattr(ctx, "runtime_tool_call_id", "") or "")
    run_id = str(getattr(ctx, "runtime_run_id", "") or "")
    tx = getattr(ctx, "runtime_write_transaction", None)
    if tx is None or not run_id or not tool_call_id or not receipt_id:
        return None
    return receipt_id, tool_call_id, run_id, tx


async def _write_style_fields(ctx: ToolContext, fields: dict[str, Any] | None = None) -> ToolResult:
    clean = dict(fields) if isinstance(fields, dict) else {}
    rt = _runtime_write_fields(ctx)
    if rt is None:
        return ToolResult(ok=False, summary="运行时写上下文缺失，文风这一步没有写入。")
    receipt_id, tool_call_id, run_id, tx = rt
    from assistant import agent_write_effect_service as effect_service
    from assistant.agent_style_effect_adapter import (
        write_style_fields_with_runtime_receipt,
    )

    async def _writer(db, _now):
        return await write_style_fields_with_runtime_receipt(
            db,
            run_id=run_id,
            user_id=ctx.user_id,
            fields=clean,
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_id,
            step_id=str(getattr(ctx, "runtime_step_id", "") or ""),
            attempt_id=getattr(ctx, "runtime_attempt_id", None),
        )

    try:
        result = await tx(_writer)
    except effect_service.WriteEffectError as exc:
        return ToolResult(ok=False, summary=str(exc))
    return ToolResult(
        ok=True,
        summary=str(result.get("summary") or "已写入文风。"),
        meta={"runtime_receipt_message_id": str(result.get("receipt_message_id") or receipt_id)},
    )


async def _preview_write_style_fields(args: dict, project):
    fields = args.get("fields") if isinstance(args.get("fields"), dict) else {}
    if not fields:
        raise PreviewRejected("没说要改文风页的哪些字段，这一步先不写。")
    unknown = [k for k in fields if k not in _STYLE_FIELD_LABELS]
    if unknown:
        raise PreviewRejected(
            "文风页没有这些字段："
            + "、".join(map(str, unknown))
            + "。能写的是："
            + "、".join(_STYLE_FIELD_LABELS.values())
            + "。"
        )
    before: dict[str, Any] = {}
    if project is not None:
        try:
            from assistant.tools import async_session
            from filesystem.db_storage import read_yaml_in_session
            from filesystem.paths import KEY_TO_PATH
            from settings.style_model import read_style

            async with async_session() as db:
                raw = await read_yaml_in_session(db, project.root_path, KEY_TO_PATH["style"]) or {}
            view = read_style(raw if isinstance(raw, dict) else {})
            before = {k: view.get(k) for k in fields}
        except Exception:  # noqa: BLE001
            before = {}
    return {
        "tool": "write_style_fields",
        "entity": f"settings:style:{','.join(fields)}",
        "changes": [
            {"field": k, "label": _STYLE_FIELD_LABELS[k], "before": before.get(k), "after": v}
            for k, v in fields.items()
        ],
    }


async def _write_story_arc(ctx: ToolContext, arc: dict[str, Any] | None = None) -> ToolResult:
    clean = dict(arc) if isinstance(arc, dict) else {}
    rt = _runtime_write_fields(ctx)
    if rt is None:
        return ToolResult(ok=False, summary="运行时写上下文缺失，主线这一步没有写入。")
    receipt_id, tool_call_id, run_id, tx = rt
    from assistant import agent_write_effect_service as effect_service
    from assistant.agent_setting_effect_adapter import (
        write_settings_field_with_runtime_receipt,
    )

    async def _writer(db, _now):
        return await write_settings_field_with_runtime_receipt(
            db,
            run_id=run_id,
            user_id=ctx.user_id,
            stype="story",
            field="arc",
            value=clean,
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_id,
            step_id=str(getattr(ctx, "runtime_step_id", "") or ""),
            attempt_id=getattr(ctx, "runtime_attempt_id", None),
            tool_name="write_story_arc",
            tool_args={"arc": clean},
        )

    try:
        result = await tx(_writer)
    except effect_service.WriteEffectError as exc:
        return ToolResult(ok=False, summary=str(exc))
    return ToolResult(
        ok=True,
        summary="已写入主线。",
        meta={"runtime_receipt_message_id": str(result.get("receipt_message_id") or receipt_id)},
    )


async def _preview_write_story_arc(args: dict, project):
    arc = args.get("arc") if isinstance(args.get("arc"), dict) else {}
    allowed = {"fullstory", "ending", "premise", "volumes"}
    if not arc or any(k not in allowed for k in arc):
        raise PreviewRejected("主线卡没有要写的字段；给 arc（全景/结局三问等）后再写。")
    if isinstance(arc.get("ending"), dict):
        bad = [k for k in arc["ending"] if k not in ("scene", "hero", "tone")]
        if bad:
            raise PreviewRejected("主线结局里没有这些字段：" + "、".join(map(str, bad)))
    before: dict[str, Any] = {}
    if project is not None:
        try:
            from filesystem.storage import get_storage
            raw = await get_storage().read_yaml(project.root_path, "story.yaml") or {}
            before = raw.get("story_arc") if isinstance(raw, dict) else {}
            if not isinstance(before, dict):
                before = {}
        except Exception:  # noqa: BLE001
            before = {}
    labels = {"fullstory": "故事全景", "premise": "故事全景", "ending": "结局三问", "volumes": "分卷"}
    return {
        "tool": "write_story_arc",
        "entity": "settings:story:arc",
        "changes": [
            {
                "field": k,
                "label": labels.get(k, k),
                "before": before.get(k),
                "after": v,
            }
            for k, v in arc.items()
        ],
    }


async def _write_character_fields(
    ctx: ToolContext,
    character_id: str = "",
    name: str = "",
    fields: dict[str, Any] | None = None,
) -> ToolResult:
    clean = dict(fields) if isinstance(fields, dict) else {}
    rt = _runtime_write_fields(ctx)
    if rt is None:
        return ToolResult(ok=False, summary="运行时写上下文缺失，角色字段这一步没有写入。")
    receipt_id, tool_call_id, run_id, tx = rt
    from assistant import agent_write_effect_service as effect_service
    from assistant.agent_character_effect_adapter import (
        write_character_fields_with_runtime_receipt,
    )

    async def _writer(db, _now):
        return await write_character_fields_with_runtime_receipt(
            db,
            run_id=run_id,
            user_id=ctx.user_id,
            character_id=str(character_id or ""),
            name=str(name or ""),
            fields=clean,
            tool_call_id=tool_call_id,
            receipt_message_id=receipt_id,
            step_id=str(getattr(ctx, "runtime_step_id", "") or ""),
            attempt_id=getattr(ctx, "runtime_attempt_id", None),
        )

    try:
        result = await tx(_writer)
    except effect_service.WriteEffectError as exc:
        return ToolResult(ok=False, summary=str(exc))
    return ToolResult(
        ok=True,
        summary=str(result.get("summary") or "已更新角色。"),
        meta={"runtime_receipt_message_id": str(result.get("receipt_message_id") or receipt_id)},
    )


async def _preview_write_character_fields(args: dict, project):
    from collections.abc import Mapping as _Mapping

    cid = str(args.get("character_id") or "").strip()
    name = str(args.get("name") or "").strip()
    fields = args.get("fields") if isinstance(args.get("fields"), dict) else {}
    if not (cid or name):
        raise PreviewRejected("没说要改哪个角色（给 character_id 或 name）。")
    if not fields:
        raise PreviewRejected("没说要改这个角色的哪些字段。")
    allowed = {"name", "role", "persona", "aliases", "dossier", "cog"}
    bad = [
        key
        for key, value in fields.items()
        if key not in allowed
        and not key.startswith(("dossier.", "cog."))
        or (key in ("dossier", "cog") and not isinstance(value, _Mapping))
    ]
    if bad:
        raise PreviewRejected("不支持的角色字段：" + "、".join(sorted(map(str, bad))))
    if "name" in fields and not str(fields.get("name") or "").strip():
        raise PreviewRejected("角色名不能写成空。")
    if "role" in fields and str(fields.get("role") or "").strip() not in (
        "主角",
        "配角",
        "反派",
        "路人",
    ):
        raise PreviewRejected("角色类型只能是 主角/配角/反派/路人。")
    if "aliases" in fields and not isinstance(fields.get("aliases"), list):
        raise PreviewRejected("角色别名必须是字符串数组。")
    if project is None:
        raise PreviewRejected("找不到当前作品，无法确认要修改的角色。")
    before: dict[str, Any] = {}
    label = "角色"
    from sqlalchemy import select

    from models.character import Character

    async with async_session() as db:
        stmt = select(Character).where(Character.novel_id == project.id)
        row = (
            await db.scalar(stmt.where(Character.id == cid))
            if cid
            else await db.scalar(stmt.where(Character.name == name))
        )
        if row is None:
            raise PreviewRejected(f"没找到角色「{name or cid}」。")
        import json as _json

        label = str(row.name or name or cid)
        for k, v in fields.items():
            if k == "name":
                before[k] = row.name
            elif k == "role":
                before[k] = row.role
            elif k == "persona":
                before[k] = row.persona
            elif k == "aliases":
                before[k] = _json.loads(row.aliases or "[]")
            elif k in ("dossier", "cog"):
                raw = _json.loads(getattr(row, k) or "{}")
                before[k] = {sk: raw.get(sk) for sk in v}
            elif k.startswith(("dossier.", "cog.")):
                bucket, sub = k.split(".", 1)
                raw = _json.loads(getattr(row, bucket) or "{}")
                before[k] = raw.get(sub, "")
    return {
        "tool": "write_character_fields",
        "entity": f"character:{label}",
        "changes": [
            {"field": k, "label": k, "before": before.get(k), "after": v}
            for k, v in fields.items()
        ],
    }


WRITE_STYLE_FIELDS_TOOL = Tool(
    name="write_style_fields",
    kind="write",
    risk_level="high",
    requires_feature="assistant-execute",
    effect_domain="settings",
    parameters={
        "type": "object",
        "properties": {
            "fields": {
                "type": "object",
                "description": "要写的文风字段（role/rules/craft/banned_words/tic_patterns/style_samples）",
                "properties": {
                    k: {"description": f"写入后页面字段：{label}"}
                    for k, label in _STYLE_FIELD_LABELS.items()
                },
            }
        },
        "required": ["fields"],
    },
    description=(
        "写/改文风页字段（三区/禁用词/句式规则/示范段）；只传本次要改的字段，"
        "写前走作家授权确认，成功后记录可撤销 effect 并返回回执。"
    ),
    fn=_write_style_fields,
    preview_builder=_preview_write_style_fields,
)

WRITE_STORY_ARC_TOOL = Tool(
    name="write_story_arc",
    kind="write",
    risk_level="high",
    requires_feature="assistant-execute",
    effect_domain="settings",
    parameters={
        "type": "object",
        "properties": {
            "arc": {
                "type": "object",
                "description": "主线整卡新值（fullstory/ending{scene,hero,tone}/premise/volumes）",
                "properties": {
                    "fullstory": {"type": "string", "description": "故事全景"},
                    "premise": {"type": "string", "description": "全景旧别名"},
                    "ending": {
                        "type": "object",
                        "description": "结局三问",
                        "properties": {
                            "scene": {"type": "string", "description": "最后一幕"},
                            "hero": {"type": "string", "description": "主角终态"},
                            "tone": {"type": "string", "description": "读后感觉"},
                        },
                    },
                    "volumes": {
                        "type": "array",
                        "description": "分卷列表（保留现值则原样带上）",
                        "items": {"type": "object", "description": "分卷条目"},
                    },
                },
            }
        },
        "required": ["arc"],
    },
    description=(
        "改写主线页字段：传主线整卡 arc（全景与结局三问；未提及值先 read_settings 读现值）。"
        "写前授权确认，写后记录可撤销 effect 并返回回执。"
    ),
    fn=_write_story_arc,
    preview_builder=_preview_write_story_arc,
)

WRITE_CHARACTER_FIELDS_TOOL = Tool(
    name="write_character_fields",
    kind="write",
    risk_level="high",
    requires_feature="assistant-execute",
    effect_domain="settings",
    parameters={
        "type": "object",
        "properties": {
            "character_id": {"type": "string", "description": "角色 id（与 name 二选一）"},
            "name": {"type": "string", "description": "角色名（与 character_id 二选一）"},
            "fields": {
                "type": "object",
                "description": "要改的角色字段（name/role/persona/aliases/dossier/cog）",
                "properties": {
                    "name": {"type": "string", "description": "角色名"},
                    "role": {"type": "string", "description": "主角/配角/反派/路人"},
                    "persona": {"type": "string", "description": "一句话人设"},
                    "aliases": {
                        "type": "array",
                        "description": "别名数组",
                        "items": {"type": "string", "description": "别名"},
                    },
                    "dossier": {"type": "object", "description": "档案格键值"},
                    "cog": {"type": "object", "description": "认知格键值"},
                },
            },
        },
        "required": ["fields"],
    },
    description=(
        "写/改既有角色字段（名字/角色类型/人设/别名/档案格/认知格）；按角色 id 或名定位，"
        "写前授权确认，写后逐格记录可撤销 effect 并返回回执。新建角色用 draft_character 草案采纳。"
    ),
    fn=_write_character_fields,
    preview_builder=_preview_write_character_fields,
)

SETTINGS_FIELD_TOOLS: tuple[Tool, ...] = (
    DRAFT_CHARACTER_TOOL,
    CHARACTER_BOOTSTRAP_TOOL,
    WRITE_STYLE_FIELDS_TOOL,
    WRITE_STORY_ARC_TOOL,
    WRITE_CHARACTER_FIELDS_TOOL,
    OG_FILL_TOOL,
    Tool(
        name="read_page_fields",
        kind="read",
        parameters={"type": "object", "properties": {}},
        description=(
            "读当前设定页的面板字段清单与已保存现值（题材五格/简介/世界八格/主线/文风/"
            "角色）。作家说「这个/这格/这里/这一项」没点名字段、要按现值改/补、"
            "问本页哪些填了哪些没填时，先调它。"
            "不返回别的面板/书、正文或章纲全文、未保存的输入、选中的文字、题材可选目录；"
            "这些用 read_settings/read_chapter/read_outline/read_genre_catalog。"
            "字段键/类型/写入口用 read_page_schema；本工具只给现值，不要当开场例行读取。"
        ),
        fn=_read_page_fields,
    ),
    Tool(
        name="read_page_schema",
        kind="read",
        parameters={"type": "object", "properties": {}},
        description=(
            "读当前页面的字段说明书：页面说法（含别名）→ 字段键、类型/上限、写入口"
            "（题材/简介/世界/章纲/卷纲）。作家点名某个字段要写/改、或说「这个/这格」"
            "时，先调本工具把说法对到字段键，再按写入口调对应写工具；精确匹配页面说法，"
            "近义走别名/近义词，仍不唯一就按字段名问一句，不猜。只给元数据；"
            "现值用 read_page_fields（设定）/read_chapter（章纲）/read_outline（卷纲）。"
        ),
        fn=_read_page_schema,
    ),
    Tool(
        name="read_genre_catalog",
        kind="read",
        parameters={"type": "object", "properties": {}},
        description=(
            "读题材目录（36 个大类+子类，含每类的解读与案例）。作家要选题材/判断题材时："
            "若作家还没说想写什么故事，直接调 settings_genre_pick()（theme 可空），"
            "它会用统一问题面板问作家，不要在聊天里把问题写成文字；"
            "拿到描述后再按目录匹配并用 settings_genre_pick 出卡。"
            "给已有书判断题材时先看简介/故事；只有作家明说「根据标题选」才直接从标题判断。"
            "不要用题材四问（爽点/红线/代价/斗什么）代替选题材。"
        ),
        fn=_read_genre_catalog,
    ),
    Tool(
        name="settings_genre_pick",
        kind="card",
        feature_key="settings-ai-fields",
        parameters={
            "type": "object",
            "properties": {
                "theme": {"type": "string", "description": "题材大类（必须来自 read_genre_catalog；缺故事时可空以触发统一问题面板）"},
                "sub_genre": {"type": "string", "description": "子类（可空；必须属于该大类）"},
                "note": {"type": "string", "description": "推荐理由（一句话，给作家看；说清描述里哪点对上了）"},
                "story": {"type": "string", "description": "作家描述的故事（一两句；匹配题材的依据）"},
                "basis": {
                    "type": "string",
                    "enum": ["description", "title", "author"],
                    "description": (
                        "匹配依据：description=按作家描述（默认，story 必填）；"
                        "title=作家让按书名选；author=作家让你定/随便"
                    ),
                },
            },
            "required": [],
        },
        description=(
            "把选定的 01 题材（大类+子类）做成采纳卡，作家点「采纳·写入」后落到题材面板。"
            "作家说想选题材/定题材/推荐题材而作品故事还没说清时，直接调本工具"
            "（theme 可空、story 留空、basis=description）：它用统一问题面板问「想写个什么故事」"
            "（可点方向或自己写、也可跳过），同一轮等回答；不要在聊天里用文字访谈。"
            "作家已经给了故事描述就放 story 并传 matching theme；已有简介就把简介当 story 传，"
            "note 说清主角/世界哪点对上了。只有作家明说「根据标题选」（basis=title）或"
            "「你定/随便」（basis=author，含问题面板跳过）才跳过故事直接出卡。"
            "只用于选题材；爽点/红线/吃苦/战场用对应的题材四问工具。"
        ),
        fn=_settings_genre_pick,
    ),
    _make_genre_tool("core_promise", "题材·主要看什么：给几个核心看点候选（勾选采纳）"),
    _make_genre_tool("forbidden_list", "题材·绝对禁止：这本书绝不出现什么（红线清单候选）"),
    _make_genre_tool("cost_ratio", "题材·吃苦指数：主角得到好处要付多大代价（代价配比建议）"),
    _make_genre_tool("battlefield", "题材·本小说斗什么：全书主要斗的是什么（对抗物候选）"),
    _make_hooks_tool("draft", "伏笔·起草：按简介＋题材＋世界＋主线给 3 条候选，配收束章"),
    _make_hooks_tool(
        "audit",
        "伏笔·埋坑体检：扫活跃伏笔×已写章纲，埋了没还的点名",
        name="settings_hooks_check",
    ),
    _make_hooks_tool(
        "payoff",
        "伏笔·拟收束方案：针对选中的一条伏笔给收束章节与说明",
        name="hooks_payoff",
    ),
    _make_hooks_tool(
        "check",
        "伏笔·查单条一致性：核对选中伏笔与已写台账是否一致",
        name="hooks_check_one",
    ),
    Tool(
        name="settings_intro",
        kind="card",
        feature_key="settings-ai-fields",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["draft", "check"],
                    "description": "draft 起草候选 / check 体检",
                },
                "answers": {
                    "type": "object",
                    "description": (
                        "作家对三问的回答（都可空）：protagonist=主角是谁/什么处境；"
                        "taste=想要的味道/困境；musts=必须保留/必须避开。"
                    ),
                    "properties": {
                        "protagonist": {"type": "string", "description": "主角是谁、什么处境"},
                        "taste": {"type": "string", "description": "想要的味道/困境"},
                        "musts": {"type": "string", "description": "必须保留/必须避开"},
                    },
                },
                "skipped": {
                    "type": "boolean",
                    "description": "作家明确说跳过三问、直接按题材出稿时传 true",
                },
            },
            "required": ["action"],
        },
        description=(
            "简介 AI：draft 直接调用即可——缺主角/味道/保留避开时工具会用统一问题面板"
            "弹三问（都可跳过），同一轮等作家回答后再出三条候选，不要在对话里直接把三问"
            "写成文字；作家已给回答就放 answers，明确说跳过才传 skipped=true。"
            "工具自带书名＋题材目录＋五格，不用先读设定。check 体检简介是否只有设定没钩子。"
            "draft 出卡后作家可在卡上选一条，点「采纳 · 写入」；"
            "作家在对话里说「采纳第 N 条」时，先看摘要里那一条："
            "末尾标着「…（本条续在卡上）」，说明这条在摘要里没给全——"
            "别写回，也别自己补写，请作家在卡上选中第 N 条，点「采纳 · 写入」；"
            "没这个标记就照常调 write_settings_field"
            "（stype=story、field=synopsis、value=该条正文，不带序号和候选名）写回。"
        ),
        fn=_settings_intro,
    ),
    DRAFT_STYLE_TOOL,
)
