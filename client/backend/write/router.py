import json
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ai_client import AIThinkingTimeoutError, AITimeoutError
from ai_state import effective_model
from auth_local.deps import (
    ai_feature,
    require_ai_access,
    require_novel_model,
    require_tier_access,
)
from auth_local.middleware import get_current_user
from db import get_db
from novels.service import get_novel
from workflow.engine import _validate_ref, advance_phase, load_chapter


def _advance_phase(project, target: str) -> None:
    """宽容推进（engine.advance_phase 单源）：阶段机只进不退，返工不允许回退——
    跳过推进而非抛 ValueError→500：生成结果本身已合法落库，阶段标记保持现状
    不影响后续操作（write/archive 均为幂等入口）。
    """
    advance_phase(project, target)
from write.quality import run_quality_checks

router = APIRouter(
    prefix="/api/novels/{project_id}/chapters/{chapter_ref}/write",
    tags=["write"],
)

logger = logging.getLogger(__name__)

# 正文级生成的守卫与输出预算（c-prose-generation-headroom）：深度思考模型
# 按「思考＋正文」合计给足——守卫只封顶「健康流式但迟迟无正文」的畸形态，
# 真挂死仍由相邻事件间隔 read 上限（120s）兜底；预算按实际用量计费，未用不
# 产生成本。判定类短调用不在此列，维持 ai_client 默认 90 秒。
# 上限 600→1800（c-prose-first-content-1800）：思考代际更迭快，600 秒系
# MiniMax M3 era 标定已不够用——PROSE_MAX_TOKENS 是思考＋正文合计预算，慢端点
# （20~30 tok/s）光思考烧满 32K 即需 18~27 分钟，600 秒会掐掉本来能跑完的
# 健康流；1800 秒覆盖到预算自然截断，个别更慢端点由 env 显式放大。
def _env_first_content_timeout() -> float:
    """守卫上限 env 覆盖（PROSE_FIRST_CONTENT_TIMEOUT，秒）——解析失败/非正值回默认（fail-soft，DECONSTRUCT_CAPS 同款）。"""
    raw = os.environ.get("PROSE_FIRST_CONTENT_TIMEOUT", "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return 1800.0


PROSE_FIRST_CONTENT_TIMEOUT = _env_first_content_timeout()
PROSE_MAX_TOKENS = 32768


# 正文生成的思考预算上限（c-prose-thinking-budget）：anthropic 协议里 thinking
# 与正文**共用** max_tokens；只发 thinking:{type:enabled} 而不带 budget_tokens
# 时，端点可把整份输出预算都让给思考（MiniMax-M4 2026-12-14 真机：32768 输出
# token 全烧在思考上、正文零字）。正文生成显式封顶，留出正文余量；env
# PROSE_THINKING_BUDGET 可覆盖，非法值/越界回默认（fail-soft，同首字守卫）。
def _env_prose_thinking_budget() -> int:
    raw = os.environ.get("PROSE_THINKING_BUDGET", "").strip()
    if raw:
        try:
            value = int(raw)
            if 1024 <= value < PROSE_MAX_TOKENS:
                return value
        except ValueError:
            pass
    return 12288


PROSE_THINKING_BUDGET = _env_prose_thinking_budget()

# 正文保底 token（c-modelconfig-max-output）：配置的输出上限再大，思考封顶后
# 至少给正文留这么多；上限本身较小时按「总预算 - 保底」反算思考预算（下限 1024）。
PROSE_MIN_PROSE_TOKENS = 8192
# 与配置表单/后端 schema 同口径：低于此值视为未配置（防备份/旧数据脏值）
PROSE_MIN_OUTPUT_TOKENS = 4096


def _prose_max_tokens(client) -> int:
    """正文调用输出上限：当前模型属性 > 系统默认（桩客户端无属性/脏值走默认）。"""
    configured = getattr(client, "max_output_tokens", 0) or 0
    return configured if configured >= PROSE_MIN_OUTPUT_TOKENS else PROSE_MAX_TOKENS


def _prose_thinking_budget(max_tokens: int) -> int:
    """思考预算封顶：不超过全局上限，且给正文留出保底空间。"""
    return min(PROSE_THINKING_BUDGET, max(1024, max_tokens - PROSE_MIN_PROSE_TOKENS))


def _empty_prose_message(finish_reason: str) -> str:
    """零正文终态的可读文案（finish_reason 区分「思考烧光预算」与普通空返回）。"""
    if finish_reason in ("max_tokens", "length"):
        return "模型把输出预算全用在思考上，没有产出正文——请把思考强度调低或关闭思考后重试"
    return "模型没有产出正文（返回为空），请重试或换一个模型"


async def _empty_prose_sse(
    db,
    project,
    chapter_ref: str,
    used_model: str,
    used_config_id: str,
    event,
    *,
    operation: str,
    saw_thinking: bool,
    log_tag: str,
) -> str:
    """零正文终态统一收尾：失败记账＋可读 error 事件（调用方直接 return，不落库）。"""
    finish_reason = getattr(event, "finish_reason", "") or ""
    logger.warning(
        "%s empty prose: project=%s ref=%s model=%s finish_reason=%s tokens_out=%s",
        log_tag, project.id, chapter_ref, used_model, finish_reason, event.tokens,
    )
    from api_configs.usage import record_usage

    await record_usage(
        db,
        user_id=project.user_id,
        project_id=project.id,
        api_config_id=used_config_id or None,
        chapter_id=chapter_ref,
        operation=operation,
        model=used_model,
        tokens_in=getattr(event, "tokens_in", 0),
        tokens_out=getattr(event, "tokens", 0),
        finish_reason=finish_reason,
        force=True,
    )
    return (
        "data: "
        + json.dumps(
            {
                "type": "error",
                "error": _empty_prose_message(finish_reason),
                "kind": "empty_prose",
                "thinking": saw_thinking,
                "finish_reason": finish_reason,
            },
            ensure_ascii=False,
        )
        + "\n\n"
    )


# 章前缀扫描路由（c-deai-wizard）：AI 味检查挂在章上而非 /write 下——它是读侧
# 规则扫描（0 模型 0 检测额度），不是写动作；与 zhuque-result 同章前缀惯例。
scan_router = APIRouter(
    prefix="/api/novels/{project_id}/chapters/{chapter_ref}",
    tags=["write"],
)


@scan_router.post("/renwei-check")
@ai_feature("human-taste")
async def renwei_check(
    project_id: str,
    chapter_ref: str,
    user: dict = Depends(get_current_user),
    _gate: bool = Depends(require_tier_access),
    db: AsyncSession = Depends(get_db),
):
    """人味检测（c-renwei-check）：纯本地确定性体检——19 项指纹＋人味率＋定位 findings。

    0 模型 0 额度 0 外发；MAX 专属（human-taste），标准/PRO 返回 feature_required。
    不写 TokenLog。短章（<1500 字）score=null＝「打不了分」，findings/不计分项照常。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    _validate_ref(chapter_ref)
    chapter = await load_chapter(project.root_path, chapter_ref) or {}
    if not chapter:
        raise HTTPException(404, "章不存在")
    prose = chapter.get("prose") or ""
    if not prose.strip():
        raise HTTPException(400, "先写正文，再做体检")

    from write.renwei_check import check_prose

    report = check_prose(prose)
    return {"ok": True, **report}


@router.post("/quality-check")
async def quality_check(
    project_id: str,
    chapter_ref: str,
    body: dict,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    _validate_ref(chapter_ref)

    full_text = body.get("full_text", "")
    results = await run_quality_checks(project.root_path, full_text)
    return results


async def _stream_chapter(
    db,
    project,
    root_path: str,
    chapter_ref: str,
    *,
    prompt_override: str = "",
    override_client=None,
    override_model: str = "",
    override_config_id: str = "",
    kb_picks: list[dict] | None = None,
):
    """Generate chapter text via AI streaming, save on completion (BE-01: 写完刷新 DB 元数据).

    事件契约（c-prose-gen-phases）：`phase`（assemble|prompt|model，标记当前阶段**开始**）
    → `chunk`* → `done`｜`error`。阶段事件按真实进度下发，供首字前等待呈现消费
    （SHALL NOT 用固定时长剧本充数）。

    三工序（ai-prompt-crafting）：①system 注入写作铁律；②完成时字数校验（<90% 提示不拦）；
    ③完成时叙事自查清单（提示性质）——随 done 事件返回。

    准备段（素材组装／提示词定稿／恒定层组装）在**流内**执行并包错误收尾：原实现该段在
    响应开始之后、try 之外，一失败即「200 + 干净空流」——客户端收不到任何终态事件
    （c-prose-stream-silent-hang 路径①）。可读 4xx 校验（会员/档位/模型就绪/排队门禁/
    按次模型对）仍留在路由层、开流前。

    c-prose-model-select：`override_client` 给定时走**按次覆盖对**（开流前已校验，仅本次
    生成），否则流内按本书绑定构造；记账恒记**实际生效模型 id ＋ 配置 id**（成功/超时/失败
    三处同口径——原记别名 `haiku` 且配置为空，违反「计量层记实际模型 id」）。
    """
    import logging

    from ai_client import get_ai_client_for_novel
    from chapters.service import save_chapter
    from prompt.store import load_prompt, save_prompt
    from write.chapter_writer import (
        WRITE_CLOSING_LINE,
        build_chapter_context,
        normalize_generated_prose,
        should_refresh_stored_prompt,
        word_target_floor,
    )

    logger = logging.getLogger(__name__)

    def _phase(name: str) -> str:
        return f"data: {json.dumps({'type': 'phase', 'phase': name}, ensure_ascii=False)}\n\n"

    ctx = None
    client = None
    system = ""
    prompt = ""
    used_model = ""
    used_config_id = ""
    try:
        # ① 组装本章素材（章纲／卷纲／设定／世界观／角色档案／伏笔／前情／故事状态）
        yield _phase("assemble")
        ctx = await build_chapter_context(
            root_path, chapter_ref, project.name, novel_id=project.id
        )
        # ② 定稿提示词（弹窗覆盖 > 存量回升 > 本次组装）＋恒定层组装；阶段推进与存稿同批
        yield _phase("prompt")
        if prompt_override:
            prompt = prompt_override
        else:
            stored = (await load_prompt(root_path, chapter_ref, "write-prompt")).strip()
            prompt = (
                ctx.to_user_material()
                if should_refresh_stored_prompt(stored, ctx)
                else (stored or ctx.to_user_material())
            )
        await save_prompt(root_path, chapter_ref, "write-prompt", prompt)
        # 无覆盖直写路径：outline→prompt→write 桥接；返工回退跳过
        if project.current_phase == "outline":
            _advance_phase(project, "prompt")
        _advance_phase(project, "write")
        await db.commit()
        # system 恒定层（c-write-prompt-layering）：本书设定组装、逐章字节一致，
        # 铁律与仲裁句在模板 prompts/write_chapter.prompt；身份句走 resolve_persona 单源
        system = ctx.build_system_prompt()
        if override_client is not None:
            client = override_client
            used_model = override_model
            used_config_id = override_config_id
        else:
            client = await get_ai_client_for_novel(project.id)
            used_model = effective_model(project)
            used_config_id = project.ai_config_id or ""
    except Exception as e:  # noqa: BLE001 — 准备段失败也必须有终态事件（SHALL NOT 静默空流）
        from prompts import PromptPackMissing

        if isinstance(e, PromptPackMissing):
            # 写作能力（提示词包）未就绪：与 503 收敛点同款留痕（c-prompt-pack-client 4.1）
            # ——缺包信号进日志（uvicorn.error）：前端四态卡口径与测试「缺源跳过」判据同源
            logging.getLogger("uvicorn.error").info(
                "event=prompts_missing path=write/%s", chapter_ref
            )
            msg = "写作能力还没就绪 — 登录后会自动获取；也可点「重新获取」重试"
        else:
            msg = f"准备生成失败，可重试：{e!s}"
        logger.warning(
            "write prepare failed: project=%s ref=%s err=%s",
            project.id, chapter_ref, e, exc_info=True,
        )
        yield (
            "data: " + json.dumps({"type": "error", "error": msg}, ensure_ascii=False) + "\n\n"
        )
        return

    # 符号别名：模型由构造期 self._model 决定（D12，不再读 writing_model）
    model = "haiku"
    # 输出上限（c-modelconfig-max-output）：模型配置值优先，未配置走系统默认；
    # 思考预算按同一上限反算，始终给正文留保底空间。
    prose_max_tokens = _prose_max_tokens(client)
    # 思考预算封顶（c-prose-thinking-budget）：桩客户端无 bounded_thinking 时
    # 不传该参数（既有测试/文本桩路径零变化）。
    stream_extra: dict = {}
    _bounded_thinking = getattr(client, "bounded_thinking", None)
    if callable(_bounded_thinking):
        _bounded = _bounded_thinking(_prose_thinking_budget(prose_max_tokens))
        if _bounded:
            stream_extra["thinking"] = _bounded
    # 本章写法块（c-kb-write-block / c-agent-dialog-prose）：agent 模式（body 含
    # kb_picks 键，空数组也算）按助手挑选条目组装、跳过规则选择器——零有效条目
    # ＝无块，回退本书文风设定；不含键走章纲信号规则选块（今日路径逐字不变）。
    # 存储稿选定之后、收尾行之前；不落库不进预览；重试复用 run（字节一致）；
    # 任何异常在组装函数内部吞掉（无块＝零变化）
    if kb_picks is not None:
        from write.write_block import build_block_from_picks

        block_text, run_id, block_items = await build_block_from_picks(
            db, novel_id=project.id, chapter_ref=chapter_ref, user_id=project.user_id,
            picks=kb_picks, prompt=prompt,
        )
    else:
        from write.write_block import prepare_write_block

        block_text, run_id, block_items = await prepare_write_block(
            db, novel_id=project.id, chapter_ref=chapter_ref, user_id=project.user_id
        )
    if block_text:
        prompt = f"{prompt.rstrip()}\n\n{block_text}"
        yield (
            "data: "
            + json.dumps(
                {"type": "write_block", "block": block_text, "run_id": run_id, "items": block_items},
                ensure_ascii=False,
            )
            + "\n\n"
        )
    # 收尾重申行：user 内容最末字节强制追加（同词不同句），不落库不进预览
    prompt = f"{prompt.rstrip()}\n\n{WRITE_CLOSING_LINE}"
    full_text = ""
    # ③ 调用模型（首字前停留最久的一段；等待呈现以此阶段为当前步）
    yield _phase("model")

    # 思考事件转发标记（c-thinking-display 3.1）：错误事件携带「已收到思考」
    # 标记，前端超时卡据此保留已到达的思考内容（思考全文缓存在前端，无需回传）
    saw_thinking = False
    try:
        async for event in client.chat_stream(
            model=model,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=prose_max_tokens,
            operation="write_chapter",
            # 思考太久即失败（c-prose-thinking-timeout）：开思考后思考与正文共用
            # max_tokens 预算，reasoning delta 不断流则 read 超时永不触发
            first_content_timeout=PROSE_FIRST_CONTENT_TIMEOUT,
            **stream_extra,
        ):
            if event.text:
                full_text += event.text
                yield f"data: {json.dumps({'type': 'chunk', 'text': event.text}, ensure_ascii=False)}\n\n"
            elif event.thinking:
                saw_thinking = True
                yield f"data: {json.dumps({'type': 'thinking', 'text': event.thinking}, ensure_ascii=False)}\n\n"
            elif event.is_done:
                # 分段归一（段间空行→单换行）：字数校验/自查/落库/done 全用同一份
                full_text = normalize_generated_prose(full_text)
                # 零正文终态不得当成功落库（c-prose-empty-guard）：思考型模型可把
                # 全部输出预算烧在思考上、一个正文 token 不出（MiniMax-M4 真机
                # 32K 烧满）；原实现会保存空串、下发 done，前端误报「已保存」。
                if not full_text.strip():
                    yield await _empty_prose_sse(
                        db,
                        project,
                        chapter_ref,
                        used_model,
                        used_config_id,
                        event,
                        operation="write_chapter_fail",
                        saw_thinking=saw_thinking,
                        log_tag="write",
                    )
                    return
                try:
                    chapter = await load_chapter(root_path, chapter_ref)
                    chapter["prose"] = full_text
                    # 统一写入口（修直写缺陷）：拆装落库 + 元数据派生 + 版本快照
                    await save_chapter(db, project, chapter_ref, chapter)
                except Exception as e:  # noqa: BLE001 — AI 已成功，落库失败不记 _fail
                    yield f"data: {json.dumps({'type': 'error', 'error': f'内容已生成，但保存失败：{e!s}'}, ensure_ascii=False)}\n\n"
                    return
                # 工序②：写完字数校验（低于下限＝目标-10%，与提示词同口径；提示不拦落库）
                target = getattr(ctx, "word_target", 2500) or 2500
                actual = len(full_text)
                word_check = {
                    "target": target,
                    "actual": actual,
                    "below_limit": actual < word_target_floor(target),
                }
                if word_check["below_limit"]:
                    word_check["message"] = f"字数不足：目标 {target}，实写 {actual}"
                # 写链遥测（c-shortfall-refill）：截断分桶＋档内命中现算——口径全部
                # 走同源函数（word_target_floor/plot_count_band），SHALL NOT 另立判据
                from chapters.ai_plot import plot_count_band

                hint_lo, hint_hi = plot_count_band(target)
                plot_n = len(getattr(ctx, "plot_items", []) or [])
                tier_hit = None if plot_n == 0 else hint_lo <= plot_n <= hint_hi
                from api_configs.usage import record_usage

                await record_usage(
                    db,
                    user_id=project.user_id,
                    project_id=project.id,
                    api_config_id=used_config_id or None,
                    chapter_id=chapter_ref,
                    operation="write_chapter",
                    model=used_model,
                    tokens_out=event.tokens,
                    tokens_in=event.tokens_in,
                    target_words=target,
                    actual_words=actual,
                    below_limit=word_check["below_limit"],
                    finish_reason=getattr(event, "finish_reason", "") or "",
                    plot_hint_low=hint_lo,
                    plot_hint_high=hint_hi,
                    tier_hit=tier_hit,
                )
                done: dict = {"type": "done", "full_text": full_text, "tokens": event.tokens}
                done["word_check"] = word_check
                # 工序③：写后叙事自查（七条规则确定性扫描，提示性质）
                from write.quality import run_narrative_self_check

                done["self_check"] = run_narrative_self_check(full_text)
                yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"
            elif event.error:
                yield f"data: {json.dumps({'type': 'error', 'error': event.error, 'thinking': saw_thinking}, ensure_ascii=False)}\n\n"
    except AIThinkingTimeoutError as e:
        # 思考太久即失败（c-prose-thinking-timeout）：首字守卫在 is_done 前把流掐断，
        # 走不到落库——已存稿保持原样，用户拿到可读文案而非 3 分钟静默后空收场。
        # kind=thinking_timeout（c-thinking-display 3.1）：前端据此转超时卡，
        # 保留已到达的思考内容供回看；思考全文缓存在前端，无需服务端回传
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=project.user_id,
            project_id=project.id,
            api_config_id=used_config_id or None,
            chapter_id=chapter_ref,
            operation="write_chapter_fail",
            model=used_model,
            force=True,
        )
        yield f"data: {json.dumps({'type': 'error', 'error': f'模型思考太久（{int(e.seconds)} 秒未产出正文），已停止——可直接重试；反复出现时把思考强度调低', 'kind': 'thinking_timeout', 'thinking': saw_thinking}, ensure_ascii=False)}\n\n"
    except AITimeoutError:
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=project.user_id,
            project_id=project.id,
            api_config_id=used_config_id or None,
            chapter_id=chapter_ref,
            operation="write_chapter_fail",
            model=used_model,
            force=True,
        )
        yield f"data: {json.dumps({'type': 'error', 'error': 'AI 服务响应超时，请稍后重试'}, ensure_ascii=False)}\n\n"
    except Exception as e:  # noqa: BLE001 — 流中断也留痕（调用已发生）
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=project.user_id,
            project_id=project.id,
            api_config_id=used_config_id or None,
            chapter_id=chapter_ref,
            operation="write_chapter_fail",
            model=used_model,
            force=True,
        )
        yield f"data: {json.dumps({'type': 'error', 'error': f'AI 生成失败，可重试：{e!s}'}, ensure_ascii=False)}\n\n"


# 路径为空串：本 router 的 prefix 已以 /write 结尾，再写 "/write" 会注册成
# /write/write（qa-night 2026-09-19 P1：前端调 /write 恒 404、AI 生成正文不可用）
@router.post("")
@ai_feature("ai-generate")
async def write_chapter(
    project_id: str,
    chapter_ref: str,
    request: Request,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """Stream an AI-written chapter based on all context data.

    可选 body {"prompt": "..."}：AI 弹窗编辑后的提示词覆盖（空/缺省 = 自动组装）。
    可选 body {"api_config_id": "...", "model": "..."}：**按次模型对**（c-prose-model-select
    「生成模型」选择位）——成对给出时本次生成用该配置+模型（不落库、不改本书绑定），
    开流前按绑定同源谓词校验，失败 400 可读错因；缺省 = 本书模型（今日路径逐字不变）。
    可选 body {"kb_picks": [{"entry_id", "reason"?}]}：**agent 模式**（c-agent-dialog-prose）
    ——含键即跳过规则选择器，写法块按助手挑选条目组装（空数组＝零命中无块，回退文风
    设定）；不含键走规则选块（今日路径逐字不变）。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    _validate_ref(chapter_ref)
    # 排队门禁（workbench-frontier）：拟态章按主线顺序开写
    from chapters.frontier import is_writable

    writable, reason = await is_writable(db, project.id, chapter_ref)
    if not writable:
        raise HTTPException(409, reason)

    prompt_override = ""
    api_config_id = ""
    model_override = ""
    kb_picks: list[dict] | None = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            prompt_override = str(body.get("prompt") or "").strip()
            api_config_id = str(body.get("api_config_id") or "").strip()
            model_override = str(body.get("model") or "").strip()
            if "kb_picks" in body:
                # agent 模式闸（c-agent-dialog-prose）：含键即 agent 模式（空数组也算）
                # ——写法块按助手挑选组装、跳过规则选择器；形状非法按空处理（无块）
                raw_picks = body.get("kb_picks")
                kb_picks = [p for p in (raw_picks or []) if isinstance(p, dict)]
    except (ValueError, UnicodeDecodeError):
        # 空体/非法 JSON = 无覆盖，走自动组装
        prompt_override = ""
        api_config_id = ""
        model_override = ""
        kb_picks = None

    # 按次模型对：开流前解析覆盖客户端——非法对 400（可读错因、可换模型重试），
    # 不产生流式响应、不发起调用、不落任何副作用；缺省时保持今日路径（流内按本书绑定构造）
    override_client = None
    if api_config_id or model_override:
        from ai_client import get_ai_client_for_novel

        try:
            override_client = await get_ai_client_for_novel(
                project.id,
                api_config_id=api_config_id or None,
                model=model_override or None,
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # c-prose-gen-phases：准备段（素材组装／提示词定稿／存稿／阶段推进／恒定层组装）
    # 移入流内执行——阶段事件要按真实进度下发，且该段失败须以 error 事件收尾
    # （原先在响应开始后、try 之外，失败即静默 200 空流）。开流前只保留可读 4xx 校验。
    return StreamingResponse(
        _stream_chapter(
            db,
            project,
            project.root_path,
            chapter_ref,
            prompt_override=prompt_override,
            override_client=override_client,
            override_model=model_override,
            override_config_id=api_config_id,
            kb_picks=kb_picks,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _stream_refill(db, project, root_path: str, chapter_ref: str, existing: str):
    """续写补足（c-shortfall-refill）：从已写正文末拍接着写，产物 **append** 落库——
    不重掷整章、不改写已写内容（作者手改部分同样原样保留）。

    与 /write 的差异：无提示词覆盖/按次模型对（沿用本书绑定与生成同款双门控）；
    user 层＝章级素材包＋已写正文尾窗＋续写指令行（build_refill_material 单源）；
    system 恒定层与收尾重申行同生成路径逐字复用（前缀缓存同享）；write-prompt
    存量行不动（续写指令不是本章提示词）。事件契约照 write：phase→chunk*→done｜error。
    """
    import logging

    from ai_client import get_ai_client_for_novel
    from chapters.service import save_chapter
    from write.chapter_writer import (
        WRITE_CLOSING_LINE,
        build_chapter_context,
        build_refill_material,
        normalize_generated_prose,
        word_target_floor,
    )

    logger = logging.getLogger(__name__)

    def _phase(name: str) -> str:
        return f"data: {json.dumps({'type': 'phase', 'phase': name}, ensure_ascii=False)}\n\n"

    try:
        yield _phase("assemble")
        ctx = await build_chapter_context(
            root_path, chapter_ref, project.name, novel_id=project.id
        )
        # 写法块（c-kb-write-block）：续写按章节复用当章最新 run 注入同块
        from write.write_block import prepare_write_block

        block_text, run_id, block_items = await prepare_write_block(
            db, novel_id=project.id, chapter_ref=chapter_ref,
            user_id=project.user_id, refill=True,
        )
        if block_text:
            yield (
                "data: "
                + json.dumps(
                    {"type": "write_block", "block": block_text, "run_id": run_id, "items": block_items},
                    ensure_ascii=False,
                )
                + "\n\n"
            )
        prompt = f"{build_refill_material(ctx, existing).rstrip()}\n\n{block_text}\n\n{WRITE_CLOSING_LINE}" if block_text else f"{build_refill_material(ctx, existing).rstrip()}\n\n{WRITE_CLOSING_LINE}"
        system = ctx.build_system_prompt()
        client = await get_ai_client_for_novel(project.id)
        used_model = effective_model(project)
        used_config_id = project.ai_config_id or ""
    except Exception as e:  # noqa: BLE001 — 准备段失败也必须有终态事件（同 write 纪律）
        logger.warning("refill prepare failed: ref=%s err=%s", chapter_ref, e, exc_info=True)
        yield (
            "data: "
            + json.dumps(
                {"type": "error", "error": f"准备续写失败，可重试：{e!s}"},
                ensure_ascii=False,
            )
            + "\n\n"
        )
        return

    yield _phase("model")
    full_text = ""
    saw_thinking_refill = False  # c-thinking-display：标记口径与 /write 对齐
    # 输出上限/思考预算：与整章生成同口径（配置值优先）
    prose_max_tokens = _prose_max_tokens(client)
    refill_extra: dict = {}
    _bounded_thinking = getattr(client, "bounded_thinking", None)
    if callable(_bounded_thinking):
        _bounded = _bounded_thinking(_prose_thinking_budget(prose_max_tokens))
        if _bounded:
            refill_extra["thinking"] = _bounded
    try:
        async for event in client.chat_stream(
            model="haiku",
            system=system,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=prose_max_tokens,
            operation="write_chapter_refill",
            first_content_timeout=PROSE_FIRST_CONTENT_TIMEOUT,
            **refill_extra,
        ):
            if event.text:
                full_text += event.text
                yield f"data: {json.dumps({'type': 'chunk', 'text': event.text}, ensure_ascii=False)}\n\n"
            elif event.thinking:
                saw_thinking_refill = True
                yield f"data: {json.dumps({'type': 'thinking', 'text': event.thinking}, ensure_ascii=False)}\n\n"
            elif event.is_done:
                # 评审 P2：归一只作用于 AI 产物（尾段）——normalize 的 docstring
                # 「不碰作者手写稿」对补足同样成立，已写正文仅去尾换行原样拼接
                tail_out = normalize_generated_prose(full_text)
                # 零尾段终态不得当续写成功（c-prose-empty-guard）：思考烧光预算
                # 时 tail 为空，原实现仍会以 merged=旧文 下发 done、谎报「续写完成」。
                if not tail_out.strip():
                    yield await _empty_prose_sse(
                        db,
                        project,
                        chapter_ref,
                        used_model,
                        used_config_id,
                        event,
                        operation="write_chapter_refill_fail",
                        saw_thinking=saw_thinking_refill,
                        log_tag="refill",
                    )
                    return
                existing_body = existing.rstrip()
                merged = existing_body + ("\n" + tail_out if tail_out else "")
                try:
                    chapter = await load_chapter(root_path, chapter_ref)
                    chapter["prose"] = merged
                    await save_chapter(db, project, chapter_ref, chapter)
                except Exception as e:  # noqa: BLE001 — AI 已成功，落库失败不记 _fail
                    yield f"data: {json.dumps({'type': 'error', 'error': f'续写已生成，但保存失败：{e!s}'}, ensure_ascii=False)}\n\n"
                    return
                target = getattr(ctx, "word_target", 2500) or 2500
                actual = len(merged)
                word_check = {
                    "target": target,
                    "actual": actual,
                    "below_limit": actual < word_target_floor(target),
                }
                if word_check["below_limit"]:
                    word_check["message"] = f"字数不足：目标 {target}，实写 {actual}"
                from chapters.ai_plot import plot_count_band

                hint_lo, hint_hi = plot_count_band(target)
                plot_n = len(getattr(ctx, "plot_items", []) or [])
                tier_hit = None if plot_n == 0 else hint_lo <= plot_n <= hint_hi
                from api_configs.usage import record_usage

                await record_usage(
                    db,
                    user_id=project.user_id,
                    project_id=project.id,
                    api_config_id=used_config_id or None,
                    chapter_id=chapter_ref,
                    operation="write_chapter_refill",
                    model=used_model,
                    tokens_out=event.tokens,
                    tokens_in=event.tokens_in,
                    target_words=target,
                    actual_words=actual,
                    below_limit=word_check["below_limit"],
                    finish_reason=getattr(event, "finish_reason", "") or "",
                    plot_hint_low=hint_lo,
                    plot_hint_high=hint_hi,
                    tier_hit=tier_hit,
                )
                done: dict = {"type": "done", "full_text": merged, "tokens": event.tokens}
                done["word_check"] = word_check
                from write.quality import run_narrative_self_check

                done["self_check"] = run_narrative_self_check(merged)
                yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"
            elif event.error:
                yield f"data: {json.dumps({'type': 'error', 'error': event.error, 'thinking': saw_thinking_refill}, ensure_ascii=False)}\n\n"
    except AIThinkingTimeoutError as e:
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=project.user_id,
            project_id=project.id,
            api_config_id=used_config_id or None,
            chapter_id=chapter_ref,
            operation="write_chapter_refill_fail",
            model=used_model,
            force=True,
        )
        yield f"data: {json.dumps({'type': 'error', 'error': f'模型思考太久（{int(e.seconds)} 秒未产出正文），已停止——可直接重试；反复出现时把思考强度调低', 'kind': 'thinking_timeout', 'thinking': saw_thinking_refill}, ensure_ascii=False)}\n\n"
    except Exception as e:  # noqa: BLE001 — 流中断也留痕（调用已发生；已写正文未动）
        from api_configs.usage import record_usage

        await record_usage(
            db,
            user_id=project.user_id,
            project_id=project.id,
            api_config_id=used_config_id or None,
            chapter_id=chapter_ref,
            operation="write_chapter_refill_fail",
            model=used_model,
            force=True,
        )
        yield f"data: {json.dumps({'type': 'error', 'error': f'续写失败，可重试：{e!s}'}, ensure_ascii=False)}\n\n"


@router.post("/refill")
@ai_feature("ai-generate")
async def refill_chapter(
    project_id: str,
    chapter_ref: str,
    user: dict = Depends(get_current_user),
    _: bool = Depends(require_ai_access),
    __: bool = Depends(require_novel_model),
    db: AsyncSession = Depends(get_db),
):
    """字数不足的一键续写（c-shortfall-refill）：append 语义、本书模型、无 body 参数。

    前置校验全部在开流前（可读 4xx）：章存在、排队门禁放行、已有正文非空
    （无正文＝该走整章生成，不是续写）。
    """
    project = await get_novel(db, project_id, user["id"])
    if not project:
        raise HTTPException(404, "Project not found")
    _validate_ref(chapter_ref)
    from chapters.frontier import is_writable

    writable, reason = await is_writable(db, project.id, chapter_ref)
    if not writable:
        raise HTTPException(409, reason)
    chapter = await load_chapter(project.root_path, chapter_ref)
    existing = str(chapter.get("prose") or "").strip()
    if not existing:
        raise HTTPException(422, "这一章还没有正文——先「生成正文」，再补足字数")

    return StreamingResponse(
        _stream_refill(db, project, project.root_path, chapter_ref, existing),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )




