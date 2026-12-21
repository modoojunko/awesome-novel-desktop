"""非世界观产物卡的采纳写链（c-agent-artifact-adopt）。

旧 dock 的「采纳 · 写入」按卡种走前端 PUT（题材目录/简介候选/章纲补全/卷纲/
角色/文风）。v2 把这些卡统一落 ``agent_artifacts`` 后，采纳只能经
``adopt_artifact`` 服务端命令；本模块按服务端判定出的目标执行真实写链，业务写
与产物 adopted/事件由 ``agent_command_service._handle_adopt_artifact`` 同一
SAVEPOINT 收口。

- 设定字段、章纲、卷纲走既有写 effect 链（同事务写业务 + effect + 事件）；
- 角色/文风没有 write.effect adapter，仍经服务端写核落业务后置 adopted；
- 不调用任何会自行 commit 的旧 HTTP/服务入口，保证失败整张卡回滚、不留半写。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_artifact_service as artifacts
from assistant import agent_setting_effect_adapter as setting_adapter
from assistant.agent_artifact_service import ArtifactAdoptTarget


class ArtifactAdoptError(Exception):
    """产物内容/状态不满足该卡种的采纳写入条件（转命令拒绝）。"""

    def __init__(
        self,
        message: str,
        code: str = "artifact_not_adoptable",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}


async def _adopt_setting(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
    args: Mapping[str, Any],
) -> dict[str, Any]:
    if target.flavor == "world":
        world = artifacts.classify_world_draft("text", payload)
        if world is None:
            raise ArtifactAdoptError("这张产物没有可写入的世界草案内容。")
        stype, field, value = "world", world.field, world.value
    elif target.flavor == "intro":
        candidates = [
            c for c in (payload.get("candidates") or []) if isinstance(c, Mapping)
        ]
        choice = args.get("choice_index", 0)
        if isinstance(choice, bool) or not isinstance(choice, int):
            choice = 0
        if choice < 0 or choice >= len(candidates):
            raise ArtifactAdoptError(
                "选中的简介候选不存在，请刷新卡片后再试。",
                code="artifact_invalid_choice",
                details={"choice_index": choice, "candidate_count": len(candidates)},
            )
        value = str(candidates[choice].get("synopsis") or "").strip()
        if not value:
            raise ArtifactAdoptError(
                "选中的简介候选是空的，换一条再采纳。",
                code="artifact_invalid_choice",
                details={"choice_index": choice},
            )
        stype, field = "story", "synopsis"
    else:
        stype, field = target.stype, target.field
        value = payload.get("value")
        if stype == "story" and field == "arc":
            value = await _resolve_arc_value(db, artifact_id=artifact_id, payload=payload)
        elif stype == "genre" and field == "battlefield" and isinstance(value, list):
            # 生成核给 [{tagId}|{text}]；题材写核的 battlefield 是 list[str]（与
            # 面板/Tools 的写回同口径归一，不能把 dict repr 写进书）。
            value = [
                str(
                    item.get("tagId")
                    or item.get("text")
                    or item.get("value")
                    or ""
                ).strip()
                if isinstance(item, Mapping)
                else str(item or "").strip()
                for item in value
            ]
            value = [item for item in value if item]

    out = await setting_adapter.write_settings_field_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        stype=stype,
        field=field,
        value=value,
        tool_call_id=f"adopt:{artifact_id}",
        emit_events=True,
    )
    out.setdefault("message", "已写入设定并保存。")
    return out


async def _resolve_arc_value(
    db: AsyncSession, *, artifact_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """主线卡：draft 覆盖全景+结局；calibrate 仅合并三问，不洗掉已有全景。"""
    # run 的 novel_id 由收益链校验过；这里从产物所属会话的书取当前 arc。
    from assistant import agent_repository as repo
    from filesystem.db_storage import read_yaml_in_session
    from filesystem.paths import KEY_TO_PATH
    from models.project import Novel

    art = await db.get(artifacts.AgentArtifact, artifact_id)
    if art is None:
        raise ArtifactAdoptError("产物卡不存在。", code="artifact_not_found")
    session = await repo.get_session(db, art.session_id)
    if session is None:
        raise ArtifactAdoptError("产物所属会话不存在。", code="artifact_not_found")
    project = await db.get(Novel, session.novel_id)
    if project is None:
        raise ArtifactAdoptError("产物所属的书不存在。", code="artifact_not_found")
    raw = await read_yaml_in_session(db, project.root_path, KEY_TO_PATH["story"])
    current_raw = raw.get("story_arc") if isinstance(raw, Mapping) else {}
    current = setting_adapter._arc_normalized(current_raw or {})
    value = payload.get("value")
    if not isinstance(value, Mapping):
        raise ArtifactAdoptError("这张主线卡没有可写入的内容。")
    action = str(payload.get("arc_action") or "draft").strip() or "draft"
    incoming_ending = value.get("ending") if isinstance(value.get("ending"), Mapping) else value
    ending = {
        k: str(incoming_ending.get(k) or "").strip() for k in ("scene", "hero", "tone")
    }
    if action == "draft":
        fullstory = str(value.get("fullstory") or value.get("premise") or "").strip()
        if not fullstory:
            raise ArtifactAdoptError("这张主线草稿没有全景内容，不能采纳——回主线面板重出。")
        return {
            "fullstory": fullstory,
            "premise": fullstory,
            "ending": ending,
            "volumes": list(current.get("volumes") or []),
        }
    if not any(ending.values()):
        raise ArtifactAdoptError("这张结局校准卡三问都是空的，不能采纳——回主线面板重出。")
    return {
        "fullstory": current.get("fullstory") or "",
        "premise": current.get("fullstory") or "",
        "ending": {
            k: ending[k] or current.get("ending", {}).get(k, "") for k in ("scene", "hero", "tone")
        },
        "volumes": list(current.get("volumes") or []),
    }


async def _adopt_volume(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from assistant import agent_volume_effect_adapter as volume_adapter

    draft = payload.get("draft")
    if not isinstance(draft, Mapping):
        raise ArtifactAdoptError("这张卷纲卡没有可写入的卷纲草稿。")
    aliases = {
        "name": "title",
        "title": "title",
        "summary": "summary",
        "conflict": "core_conflict",
        "core_conflict": "core_conflict",
        "ending": "ending",
        "chapter_target": "chapter_target",
        "antagonist_type": "antagonist_type",
        "antagonist_line": "antagonist_line",
    }
    fields: dict[str, Any] = {}
    for src, dst in aliases.items():
        if src in draft and dst not in fields and draft.get(src) is not None:
            fields[dst] = draft.get(src)
    fields = {k: v for k, v in fields.items() if k in volume_adapter.VOLUME_EFFECT_FIELDS}
    if not fields:
        raise ArtifactAdoptError("这张卷纲卡没有可写入的卷纲字段。")
    out = await volume_adapter.write_volume_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        ref=target.ref,
        fields=fields,
        tool_call_id=f"adopt:{artifact_id}",
        emit_events=True,
    )
    vol_no = target.ref.replace("vol-", "")
    out.setdefault("message", f"已写入第 {vol_no} 卷的卷纲要点。")
    return out


async def _adopt_chapter(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from assistant import agent_chapter_effect_adapter as chapter_adapter
    from chapters.ai_draft import _FILL_TO_CHAPTER_FIELD, _sanitize_fills
    from workflow.engine import strip_suffix

    raw_fills = payload.get("fills")
    fills = _sanitize_fills({"fills": raw_fills if isinstance(raw_fills, Mapping) else {}})
    fields = {
        _FILL_TO_CHAPTER_FIELD[k]: v
        for k, v in fills.items()
        if k in _FILL_TO_CHAPTER_FIELD
    }
    if not fields:
        raise ArtifactAdoptError("这张章纲补全卡没有可写入的字段。")
    out = await chapter_adapter.write_chapter_fields_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        chapter_ref=strip_suffix(target.ref),
        fields=fields,
        tool_call_id=f"adopt:{artifact_id}",
        emit_events=True,
    )
    out.setdefault("message", "已写进章纲并保存。")
    return out


async def _adopt_character(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    from assistant import agent_character_effect_adapter as character_adapter
    from assistant import agent_write_effect_service as effects
    from settings import character_service as svc

    bootstrap = payload.get("character_bootstrap")
    draft = payload.get("character_draft")
    is_bootstrap = isinstance(bootstrap, Mapping)
    if is_bootstrap:
        draft = bootstrap
    if not isinstance(draft, Mapping):
        raise ArtifactAdoptError("这张卡没带角色草案。")
    name = str(draft.get("name") or "").strip()
    if not name:
        raise ArtifactAdoptError("角色草案没有名字，不能建卡。")
    # 空书第一张卡＝主角；其余＝配角（与旧 dock / CharacterManager 同判据）。
    try:
        listing = await svc.list_characters(db, await _novel_id_of_artifact(db, artifact_id))
    except Exception:  # noqa: BLE001 - 列表失败不挡建卡判定（按非空书处理）
        listing = {"items": [1]}
    role = "主角" if not (listing.get("items") or []) else "配角"
    persona = str(
        (draft.get("persona") if is_bootstrap else draft.get("personality")) or ""
    ).strip()
    aliases = draft.get("aliases")
    dossier: dict[str, Any] | None = None
    cog: dict[str, Any] | None = None
    if is_bootstrap:
        dossier = {}
        cog = {}
        for cell in draft.get("cells") or []:
            if not isinstance(cell, Mapping):
                continue
            path = str(cell.get("path") or "").strip()
            value = str(cell.get("value") or "").strip()
            if not value or "." not in path:
                continue
            bucket, key = path.split(".", 1)
            if bucket == "dossier":
                dossier[key] = value
            elif bucket == "cog":
                cog[key] = value
    try:
        return await character_adapter.create_character_with_effect(
            db,
            run_id=run_id,
            user_id=user_id,
            name=name,
            role=role,
            persona=persona,
            aliases=aliases if isinstance(aliases, list) else None,
            dossier=dossier,
            cog=cog,
            tool_call_id=f"adopt:{artifact_id}",
            emit_events=True,
        )
    except effects.WriteEffectValidationError as exc:
        if "已有角色叫" in str(exc) or "name_taken" in str(exc):
            raise ArtifactAdoptError(
                "已有同名角色，不能重复建卡；可到角色页直接修改那位角色。",
                code="artifact_character_conflict",
                details={"detail": str(exc)},
            ) from exc
        raise ArtifactAdoptError(str(exc)) from exc
    except effects.WriteEffectNotFoundError as exc:
        raise ArtifactAdoptError(str(exc)) from exc
    except svc.Conflict as exc:
        raise ArtifactAdoptError(
            "已有同名角色，不能重复建卡；可到角色页直接修改那位角色。",
            code="artifact_character_conflict",
            details={"detail": str(exc)},
        ) from exc


async def _novel_id_of_artifact(db: AsyncSession, artifact_id: str) -> str:
    from assistant import agent_repository as repo

    art = await db.get(artifacts.AgentArtifact, artifact_id)
    if art is None:
        raise ArtifactAdoptError("产物卡不存在。", code="artifact_not_found")
    session = await repo.get_session(db, art.session_id)
    if session is None:
        raise ArtifactAdoptError("产物所属会话不存在。", code="artifact_not_found")
    return session.novel_id


async def _adopt_style(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
    user_id: str,
) -> dict[str, Any]:
    from assistant import agent_style_effect_adapter as style_adapter
    from assistant import agent_write_effect_service as effects
    from filesystem.db_storage import read_yaml_in_session
    from filesystem.paths import KEY_TO_PATH
    from settings.style_model import migrate_anti_ai_into_style_in_session, read_style

    novel_id = await _novel_id_of_artifact(db, artifact_id)
    from models.project import Novel

    project = await db.get(Novel, novel_id)
    if project is None:
        raise ArtifactAdoptError("产物所属的书不存在。", code="artifact_not_found")
    role = str(payload.get("role") or "").strip()
    keep = payload.get("keep") if isinstance(payload.get("keep"), Mapping) else {}
    rules = [str(x).strip() for x in (payload.get("rules") or []) if str(x).strip()]
    craft = [str(x).strip() for x in (payload.get("craft") or []) if str(x).strip()][:8]
    banned = [str(x).strip() for x in (payload.get("banned") or []) if str(x).strip()]
    tics = [x for x in (payload.get("tics") or []) if isinstance(x, Mapping)]
    samples = [str(x).strip() for x in (payload.get("samples") or []) if str(x).strip()]
    has_fields = bool(
        (role and not keep.get("role"))
        or (rules and not keep.get("rules"))
        or (craft and not keep.get("craft"))
        or banned
        or tics
        or samples
    )
    if not has_fields:
        raise ArtifactAdoptError("三区都有值了——这张卡没有要补的；想换内容直接在文风页改。")
    await migrate_anti_ai_into_style_in_session(db, project.root_path)
    style_path = KEY_TO_PATH["style"]
    raw = await read_yaml_in_session(db, project.root_path, style_path) or {}
    view = read_style(raw)
    fields: dict[str, Any] = {}
    if role and not keep.get("role"):
        fields["role"] = role
    if rules and not keep.get("rules"):
        fields["rules"] = rules
    if craft and not keep.get("craft"):
        fields["craft"] = craft
    if banned:
        existing = list(view.get("banned_words") or [])
        seen = set(existing)
        fields["banned_words"] = (existing + [x for x in banned if x not in seen])[:100]
    if tics:
        existing = list(view.get("tic_patterns") or [])
        seen = {str(t.get("pattern") or "").strip() for t in existing if isinstance(t, Mapping)}
        existing += [
            t for t in tics if str(t.get("pattern") or "").strip() not in seen
        ]
        fields["tic_patterns"] = existing[:20]
    if samples:
        existing = list(view.get("style_samples") or [])
        seen = set(existing)
        fields["style_samples"] = (existing + [x for x in samples if x not in seen])[:6]
    if not fields:
        raise ArtifactAdoptError("这张文风卡没有可写入的字段。")
    try:
        out = await style_adapter.write_style_fields_with_effect(
            db,
            run_id=run_id,
            user_id=user_id,
            fields=fields,
            tool_call_id=f"adopt:{artifact_id}",
            emit_events=True,
        )
    except (effects.WriteEffectValidationError, effects.WriteEffectNotFoundError) as exc:
        raise ArtifactAdoptError(str(exc)) from exc
    out.setdefault(
        "message",
        "已写进文风并保存。" if out.get("changed") else "文风没有实际变化。",
    )
    return out


async def _adopt_hooks(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    payload: Mapping[str, Any],
    args: Mapping[str, Any],
) -> dict[str, Any]:
    """采纳 hooks Agent 产物：可多选起草候选，或写入一条收束记录。"""
    from assistant import agent_hook_effect_adapter as hook_adapter
    from assistant import agent_write_effect_service as effects
    from models.hook import NovelHook
    from repositories import chapter_repo
    from settings import hooks_service as svc
    from settings.hooks_model import priority_label, type_label

    novel_id = await _novel_id_of_artifact(db, artifact_id)
    action = str(payload.get("hooks_action") or "").strip()
    hooks: list[NovelHook] = []
    before_states: list[dict[str, Any] | None] = []
    before_versions: list[int] = []
    if action == "draft":
        candidates = [
            c
            for c in (payload.get("candidates") or [])
            if isinstance(c, Mapping) and str(c.get("description") or "").strip()
        ]
        if not candidates:
            raise ArtifactAdoptError("这张伏笔起草卡没有可用候选，不能采纳。")
        raw_indices = args.get("choice_indices")
        if raw_indices is None:
            if "choice_index" not in args:
                raise ArtifactAdoptError(
                    "请先勾选至少一条伏笔候选。", code="artifact_invalid_choice"
                )
            raw_indices = [args["choice_index"]]
        if not isinstance(raw_indices, list) or not raw_indices:
            raise ArtifactAdoptError(
                "请先勾选至少一条伏笔候选。", code="artifact_invalid_choice"
            )
        indices: list[int] = []
        for raw in raw_indices:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ArtifactAdoptError(
                    "伏笔候选下标不合法，请刷新卡片后再试。",
                    code="artifact_invalid_choice",
                )
            if raw < 0 or raw >= len(candidates):
                raise ArtifactAdoptError(
                    "选中的伏笔候选不存在，请刷新卡片后再试。",
                    code="artifact_invalid_choice",
                    details={"choice_index": raw, "candidate_count": len(candidates)},
                )
            if raw in indices:
                raise ArtifactAdoptError(
                    "同一条伏笔候选不能重复采纳。", code="artifact_invalid_choice"
                )
            indices.append(raw)
        for choice in indices:
            candidate = candidates[choice]
            body = {"description": str(candidate.get("description") or "").strip()}
            if candidate.get("type") is not None:
                body["type"] = candidate["type"]
            if candidate.get("priority") is not None:
                body["priority"] = candidate["priority"]
            try:
                hook = await svc.create_hook(db, novel_id, body, commit=False)
            except (svc.Unprocessable, svc.Conflict) as exc:
                raise ArtifactAdoptError(
                    f"伏笔候选写入失败：{getattr(exc, 'detail', exc)}"
                ) from exc
            hooks.append(hook)
            before_states.append(None)
            before_versions.append(0)
        if len(hooks) == 1:
            first = hooks[0]
            message = (
                f"已采纳伏笔候选「{first.description[:24]}」——"
                f"{type_label(first.type)} · {priority_label(first.priority)}。"
            )
        else:
            message = f"已采纳 {len(hooks)} 条伏笔候选，加入伏笔台账。"
    elif action == "payoff":
        hook_id = str(payload.get("hook_id") or "").strip()
        resolved_ref = str(payload.get("resolved_chapter_ref") or "").strip()
        payoff_note = str(payload.get("payoff_note") or "").strip()
        if not hook_id or not resolved_ref or not payoff_note:
            raise ArtifactAdoptError("这张收束方案卡内容不完整，不能采纳。")
        existing = await db.get(NovelHook, hook_id)
        if existing is None or existing.novel_id != novel_id:
            raise ArtifactAdoptError(
                "这条伏笔已不在台账里，无法采纳收束方案。",
                code="artifact_hook_missing",
            )
        base_snapshot = payload.get("base_hook_snapshot")
        if isinstance(base_snapshot, Mapping) and not hook_adapter.hook_artifact_matches(
            base_snapshot, hook_adapter.hook_snapshot(existing)
        ):
            raise ArtifactAdoptError(
                "这条伏笔在方案生成后已被修改，请重新生成收束方案；当前内容没有被覆盖。",
                code="artifact_target_changed",
            )
        before = hook_adapter.hook_snapshot(existing)
        before_version = hook_adapter.hook_version(existing)
        chapter = await chapter_repo.get_by_ref(db, novel_id, resolved_ref)
        # 旧 UI 同口径：建议章还没建时仍可采纳收束记录，章节留空待补。
        chapter_id = chapter.id if chapter is not None else None
        try:
            hook = await svc.patch_hook(
                db,
                novel_id,
                hook_id,
                {
                    "status": "resolved",
                    "resolved_chapter_id": chapter_id,
                    "payoff_note": payoff_note,
                },
                commit=False,
            )
        except (svc.Unprocessable, svc.Conflict) as exc:
            raise ArtifactAdoptError(
                f"收束方案写入失败：{getattr(exc, 'detail', exc)}"
            ) from exc
        hooks.append(hook)
        before_states.append(before)
        before_versions.append(before_version)
        message = f"已采纳收束方案：#{hook.seq:04d} 移入已收束。"
    else:
        raise ArtifactAdoptError("这张产物不是可采纳的伏笔草稿或收束方案。")

    effects_out: list[dict[str, Any]] = []
    for hook, before, version_before in zip(hooks, before_states, before_versions):
        after = hook_adapter.hook_snapshot(hook)
        effect = await effects.record_effect(
            db,
            run_id=run_id,
            entity_type="hook",
            entity_id=hook.id,
            field_path="hook",
            before=before,
            after=after,
            version_before=version_before,
            version_after=hook_adapter.hook_version(hook),
            undoable=True,
            tool_call_id=f"adopt:{artifact_id}",
        )
        await effects.emit_effect_event(db, effect)
        effects_out.append(effects.effect_to_dict(effect))
    return {
        "ok": True,
        "changed": True,
        "entity_type": "hook",
        "entity_id": hooks[0].id,
        "field_path": "hook",
        "before": before_states[0],
        "after": hook_adapter.hook_snapshot(hooks[0]),
        "hook_id": hooks[0].id,
        "hook_ids": [hook.id for hook in hooks],
        "hook_code": f"#H-{hooks[0].seq:04d}",
        "effects": effects_out,
        "message": message,
    }


async def apply_artifact_adoption(
    db: AsyncSession,
    *,
    artifact_id: str,
    run_id: str,
    user_id: str,
    target: ArtifactAdoptTarget,
    payload: Mapping[str, Any],
    args: Mapping[str, Any],
) -> dict[str, Any]:
    """按服务端判定目标执行真实写链；只 flush，不 commit（调用方 SAVEPOINT）。"""
    if target.flavor in ("world", "setting", "intro"):
        return await _adopt_setting(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            user_id=user_id,
            target=target,
            payload=payload,
            args=args,
        )
    if target.flavor == "volume":
        return await _adopt_volume(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            user_id=user_id,
            target=target,
            payload=payload,
        )
    if target.flavor == "chapter":
        return await _adopt_chapter(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            user_id=user_id,
            target=target,
            payload=payload,
        )
    if target.flavor == "character":
        return await _adopt_character(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            user_id=user_id,
            target=target,
            payload=payload,
        )
    if target.flavor == "style":
        return await _adopt_style(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            target=target,
            payload=payload,
            user_id=user_id,
        )
    if target.flavor == "hooks":
        return await _adopt_hooks(
            db,
            artifact_id=artifact_id,
            run_id=run_id,
            user_id=user_id,
            payload=payload,
            args=args,
        )
    raise ArtifactAdoptError("这张产物不支持采纳写入。")


__all__ = ["ArtifactAdoptError", "apply_artifact_adoption"]
