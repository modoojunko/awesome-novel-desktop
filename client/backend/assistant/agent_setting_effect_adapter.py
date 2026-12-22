"""设定字段（``write_settings_field``）的写 effect adapter 与同事务写链（2.5）。

覆盖 ``write_settings_field`` 的三种面板存储：

- ``story.synopsis`` → ``project_settings`` KV（key ``story``，旧称 story.yaml）；
- ``world.<field>`` → ``project_settings`` KV（key ``world``，world-setting.yaml），
  写路径复用 ``build_world_field_patch`` 的合并/原生类型/WorldIn 校验；
- ``genre.<field>`` → ``novel_genre`` + 关系表，写路径走 ``validate_genre_card_patch``
  + ``put_novel_genre(commit=False)``（新增 commit 开关，默认仍 commit 兼容旧路由）。

三类字段统一为实体 ``setting``（entity_id=novel_id，field_path=``<stype>.<field>``）。
版本来源：story/world 的 ``ProjectSetting.version`` 与 genre 的 ``NovelGenre.version``
（各自写路径推进），撤销要求当前实体版本 == version_after 且当前值 == after。
离线 ``write_settings_field_cap`` 仍自开 session 完成业务写；旧 write_log
撤销元数据已随 v1 router 退役。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant import agent_repository as repo
from assistant import agent_write_effect_service as effects
from assistant.caps.settings import (
    SETTINGS_FIELD_AGENT_WRITE,
    SETTINGS_FIELD_WRITE,
    SETTINGS_PANEL_ZH,
    CapabilityError,
    _core_promise_fields,
    agent_write_error,
    build_world_field_patch,
    settings_field_overlong,
    validate_genre_card_patch,
)
from filesystem.db_storage import read_yaml_in_session, write_yaml_in_session
from filesystem.paths import KEY_TO_PATH
from genres.novel_genre_service import get_novel_genre, put_novel_genre
from genres.theme_catalog import sub_type_or_none, theme_or_none
from models.novel_genre import NovelGenre
from models.project import Novel
from models.project_setting import ProjectSetting
from settings.world_model import WorldIn, normalize_world, put_world_merged

ENTITY_TYPE_SETTING = "setting"
SETTING_EFFECT_FIELDS: dict[str, frozenset[str]] = {
    stype: frozenset(fields)
    for stype, fields in SETTINGS_FIELD_AGENT_WRITE.items()
}
# 可选采纳卡（不是 agent 字段写工具的白名单）：题材目录（theme/sub_genre 成对）
# 与主线（story_arc 整卡）。它们仍走同一 effect/版本保护，供产物采纳与撤销。
SETTING_EFFECT_FIELDS["genre"] = SETTING_EFFECT_FIELDS["genre"] | {"catalog"}
SETTING_EFFECT_FIELDS["story"] = SETTING_EFFECT_FIELDS["story"] | {"arc"}
SETTING_EFFECT_FIELDS["genre"] = SETTING_EFFECT_FIELDS["genre"] | {"core_promise"}
_EXTRA_EFFECT_FIELDS = frozenset(
    {("genre", "catalog"), ("genre", "core_promise"), ("story", "arc")}
)
_ARC_ENDING_FIELDS = ("scene", "hero", "tone")
_STORY_PATH = KEY_TO_PATH["story"]
_WORLD_PATH = KEY_TO_PATH["world"]
_STORY_KEY = "story"
_WORLD_KEY = "world"


def parse_field_path(field_path: str) -> tuple[str, str] | None:
    stype, sep, field = str(field_path or "").partition(".")
    if not sep or not stype or not field:
        return None
    if field not in SETTING_EFFECT_FIELDS.get(stype, frozenset()):
        return None
    return stype, field


def _same_value(left: Any, right: Any) -> bool:
    try:
        return effects.to_effect_json(left) == effects.to_effect_json(right)
    except effects.WriteEffectError:
        return left == right


def _genre_canonical(field: str, value: Any) -> Any:
    """规整到 ``get_novel_genre`` 的读侧形状（forbidden_list 不带 None 兄弟键）。"""
    if field == "core_promise" and isinstance(value, Mapping):
        return {
            "core_promise": str(value.get("core_promise") or ""),
            "promise_note": str(value.get("promise_note") or ""),
        }
    if field == "forbidden_list":
        out: list[dict[str, str]] = []
        for item in value or []:
            if not isinstance(item, dict):
                continue
            tag = item.get("tagId")
            text = item.get("text")
            if tag:
                out.append({"tagId": str(tag)})
            elif text:
                out.append({"text": str(text)})
        return out
    if field == "battlefield":
        return [str(item) for item in (value or []) if str(item)]
    if field == "promise_note":
        return str(value or "")
    return value


def _arc_normalized(value: Any) -> dict[str, Any]:
    """story_arc 的 effect 读写形状（双写 premise 镜像，保留 volumes 原值）。"""
    if not isinstance(value, Mapping):
        raise effects.WriteEffectValidationError("主线卡内容形状不对，不能写入。")
    fullstory = str(value.get("fullstory") or value.get("premise") or "").strip()
    ending_in = value.get("ending") if isinstance(value.get("ending"), Mapping) else {}
    ending = {
        key: str(ending_in.get(key) or "").strip() for key in _ARC_ENDING_FIELDS
    }
    volumes_in = value.get("volumes")
    volumes = list(volumes_in) if isinstance(volumes_in, list) else []
    return {
        "fullstory": fullstory,
        "premise": fullstory,
        "ending": ending,
        "volumes": volumes,
    }


def _catalog_normalized(value: Any, *, allow_empty: bool = False) -> dict[str, str]:
    """题材目录值：theme/sub_genre 按目录封闭校验后成对返回。"""
    if not isinstance(value, Mapping):
        raise effects.WriteEffectValidationError("题材卡没带 01 题材内容。")
    try:
        theme = theme_or_none(value.get("theme")) or ""
        sub = sub_type_or_none(theme, value.get("sub_genre")) or ""
    except ValueError as exc:
        raise effects.WriteEffectValidationError(str(exc)) from exc
    if not theme and not allow_empty:
        raise effects.WriteEffectValidationError("题材卡没带 01 题材——回题材面板手动选一下。")
    return {"theme": theme, "sub_genre": sub}


async def _load_project(
    db: AsyncSession, *, novel_id: str, entity_id: str
) -> Novel:
    if str(entity_id) != str(novel_id):
        raise effects.WriteEffectConflictError(
            "设定 effect 的目标书与所属 run 不一致，拒绝撤销。",
            details={"reason": "entity_scope_mismatch", "entity_id": entity_id},
        )
    project = await db.get(Novel, novel_id)
    if project is None:
        raise effects.WriteEffectConflictError(
            "目标书已不存在，不能撤销设定写入。",
            details={"reason": "entity_missing", "novel_id": novel_id},
        )
    return project


async def _read_state(
    db: AsyncSession, project: Novel, stype: str, field: str
) -> tuple[Any, int]:
    if stype == "genre":
        if field == "catalog":
            raw = await read_yaml_in_session(db, project.root_path, _STORY_PATH)
            row = await db.get(ProjectSetting, (project.root_path, _STORY_KEY))
            version = int(row.version or 0) if row is not None else 0
            return {
                "theme": str(raw.get("genre") or "").strip(),
                "sub_genre": str(raw.get("sub_genre") or "").strip(),
            }, version
        row = await db.get(NovelGenre, project.id)
        version = int(row.version or 0) if row is not None else 0
        card = await get_novel_genre(db, project.id)
        if field == "core_promise":
            # core_promise 采纳会同时写标签（core_promise）与主句
            # （promise_note）两栏；effect 以两栏组合快照比较/撤销。
            return {
                "core_promise": str(card.get("core_promise") or ""),
                "promise_note": str(card.get("promise_note") or ""),
            }, version
        return card.get(field), version
    if stype == "story":
        raw = await read_yaml_in_session(db, project.root_path, _STORY_PATH)
        row = await db.get(ProjectSetting, (project.root_path, _STORY_KEY))
        version = int(row.version or 0) if row is not None else 0
        if field == "arc":
            # 首次起草主线时 story 行可能只有 synopsis（story_arc 为空）。缺省
            # 视为空主线，不能抛校验错——否则 artifact 取不到当前版本，会被
            # 误落成不可采纳的 read_only。
            raw_arc = raw.get("story_arc")
            return _arc_normalized({} if raw_arc is None else raw_arc), version
        return str(raw.get("synopsis") or ""), version
    if stype == "world":
        raw = await read_yaml_in_session(db, project.root_path, _WORLD_PATH)
        row = await db.get(ProjectSetting, (project.root_path, _WORLD_KEY))
        version = int(row.version or 0) if row is not None else 0
        return normalize_world(raw).get(field), version
    raise effects.WriteEffectValidationError(f"不支持的设定面板：{stype}")


async def _apply_setting_write(
    db: AsyncSession,
    project: Novel,
    stype: str,
    field: str,
    value: Any,
) -> dict[str, Any]:
    """按三面板既有校验/合并语义写入同一 session；只 flush 不 commit。"""
    before, version_before = await _read_state(db, project, stype, field)
    if stype == "genre" and field == "catalog":
        after_value = _catalog_normalized(value)
        if _same_value(before, after_value):
            return {
                "before": before,
                "after": before,
                "version_before": version_before,
                "version_after": version_before,
                "changed": False,
            }
        raw = await read_yaml_in_session(db, project.root_path, _STORY_PATH)
        if after_value["theme"]:
            raw["genre"] = after_value["theme"]
        else:
            raw.pop("genre", None)
        if after_value["sub_genre"]:
            raw["sub_genre"] = after_value["sub_genre"]
        else:
            raw.pop("sub_genre", None)
        row = await write_yaml_in_session(db, project.root_path, _STORY_PATH, raw)
        version_after = int(row.version or 0) if row is not None else 0
        return {
            "before": before,
            "after": after_value,
            "version_before": version_before,
            "version_after": version_after,
            "changed": True,
        }
    if stype == "story" and field == "arc":
        after_value = _arc_normalized(value)
        if not after_value["volumes"] and isinstance(before, Mapping):
            after_value["volumes"] = list(before.get("volumes") or [])
        if _same_value(before, after_value):
            return {
                "before": before,
                "after": before,
                "version_before": version_before,
                "version_after": version_before,
                "changed": False,
            }
        raw = await read_yaml_in_session(db, project.root_path, _STORY_PATH)
        raw["story_arc"] = after_value
        row = await write_yaml_in_session(db, project.root_path, _STORY_PATH, raw)
        version_after = int(row.version or 0) if row is not None else 0
        return {
            "before": before,
            "after": after_value,
            "version_before": version_before,
            "version_after": version_after,
            "changed": True,
        }
    if stype == "genre":
        if field == "core_promise":
            fields = _core_promise_fields(value)
            card = await get_novel_genre(db, project.id)
            payload = card
            for part in ("core_promise", "promise_note"):
                if part not in fields:
                    continue
                part_value = str(fields.get(part) or "")
                over = settings_field_overlong(stype, part, part_value)
                if over is not None:
                    limit, length = over
                    label = SETTINGS_FIELD_WRITE["genre"][part]
                    raise effects.WriteEffectValidationError(
                        f"「{label}」最多 {limit} 字，这次给了 {length} 字，写不进去。"
                    )
                try:
                    payload = validate_genre_card_patch(payload, part, part_value)
                except CapabilityError as exc:
                    raise effects.WriteEffectValidationError(str(exc.message)) from exc
            before_c = _genre_canonical(field, before)
            after_c = {
                "core_promise": str(payload.get("core_promise") or ""),
                "promise_note": str(payload.get("promise_note") or ""),
            }
            if _same_value(before_c, after_c):
                return {
                    "before": before,
                    "after": before,
                    "version_before": version_before,
                    "version_after": version_before,
                    "changed": False,
                }
            await put_novel_genre(db, project.id, payload, commit=False)
            await db.flush()
            row = await db.get(NovelGenre, project.id)
            card_after = await get_novel_genre(db, project.id)
            return {
                "before": before,
                "after": {
                    "core_promise": str(card_after.get("core_promise") or ""),
                    "promise_note": str(card_after.get("promise_note") or ""),
                },
                "version_before": version_before,
                "version_after": int(row.version or 0) if row is not None else 0,
                "changed": True,
            }
        over = settings_field_overlong(stype, field, value)
        if over is not None:
            limit, length = over
            label = SETTINGS_FIELD_WRITE["genre"][field]
            raise effects.WriteEffectValidationError(
                f"「{label}」最多 {limit} 字，这次给了 {length} 字，写不进去。"
            )
        card = await get_novel_genre(db, project.id)
        try:
            payload = validate_genre_card_patch(card, field, value)
        except CapabilityError as exc:
            raise effects.WriteEffectValidationError(str(exc.message)) from exc
        before_c = _genre_canonical(field, before)
        after_c = _genre_canonical(field, payload.get(field))
        if _same_value(before_c, after_c):
            return {
                "before": before,
                "after": before,
                "version_before": version_before,
                "version_after": version_before,
                "changed": False,
            }
        await put_novel_genre(db, project.id, payload, commit=False)
        await db.flush()
        row = await db.get(NovelGenre, project.id)
        card_after = await get_novel_genre(db, project.id)
        after = card_after.get(field)
        version_after = int(row.version or 0) if row is not None else 0
        return {
            "before": before,
            "after": after,
            "version_before": version_before,
            "version_after": version_after,
            "changed": True,
        }
    if stype == "story":
        raw = await read_yaml_in_session(db, project.root_path, _STORY_PATH)
        before = str(raw.get("synopsis") or "")
        after = str(value).strip()
        if _same_value(before, after):
            return {
                "before": before,
                "after": before,
                "version_before": version_before,
                "version_after": version_before,
                "changed": False,
            }
        raw["synopsis"] = after
        row = await write_yaml_in_session(
            db, project.root_path, _STORY_PATH, raw
        )
        version_after = int(row.version or 0) if row is not None else 0
        return {
            "before": before,
            "after": after,
            "version_before": version_before,
            "version_after": version_after,
            "changed": True,
        }
    if stype == "world":
        raw = await read_yaml_in_session(db, project.root_path, _WORLD_PATH)
        try:
            merged, before, after = build_world_field_patch(raw, field, value)
        except CapabilityError as exc:
            raise effects.WriteEffectValidationError(str(exc.message)) from exc
        if _same_value(before, after):
            return {
                "before": before,
                "after": before,
                "version_before": version_before,
                "version_after": version_before,
                "changed": False,
            }
        row = await write_yaml_in_session(
            db, project.root_path, _WORLD_PATH, merged
        )
        version_after = int(row.version or 0) if row is not None else 0
        return {
            "before": before,
            "after": after,
            "version_before": version_before,
            "version_after": version_after,
            "changed": True,
        }
    raise effects.WriteEffectValidationError(f"不支持的设定面板：{stype}")


async def apply_setting_write(
    db: AsyncSession,
    project: Novel,
    stype: str,
    field: str,
    value: Any,
) -> dict[str, Any]:
    """设定字段公开写核（只 flush 不 commit）：供面板 AI 采纳等非 run 路径复用。

    与 ``write_settings_field_with_effect`` 共用同一写前读取、校验/合并与版本推进，
    不另起一套写逻辑；回执/可撤销 effect 仍由 run 写链负责。
    """
    return await _apply_setting_write(db, project, stype, field, value)


def _setting_summary(stype: str, field: str) -> str:
    panel = SETTINGS_PANEL_ZH.get(stype, stype)
    shown = SETTINGS_FIELD_WRITE.get(stype, {}).get(field, field)
    where = shown if shown == panel else f"{panel} · {shown}"
    return f"已写入：{where}。"


async def setting_target_version(
    db: AsyncSession, *, novel_id: str, stype: str, field: str
) -> int | None:
    """approval target_versions 用：当前设定字段实体版本（不支持/无书返回 None）。"""
    if (stype, field) not in _EXTRA_EFFECT_FIELDS and agent_write_error(stype, field) is not None:
        return None
    project = await db.get(Novel, novel_id)
    if project is None:
        return None
    _value, version = await _read_state(db, project, stype, field)
    return int(version)


async def write_settings_field_with_effect(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    stype: str,
    field: str,
    value: Any,
    tool_call_id: str | None = None,
    receipt_message_id: str | None = None,
    emit_events: bool = True,
) -> dict[str, Any]:
    """同事务写设定字段 + ``agent_write_effects`` + ``write.effect`` 事件。"""
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    project = await db.get(Novel, run.novel_id)
    if project is None or project.user_id != user_id or project.status == "deleted":
        raise effects.WriteEffectNotFoundError(
            "书不存在或不属于当前作家。",
            code="novel_not_found",
            details={"novel_id": run.novel_id},
        )
    st = str(stype or "").strip()
    fd = str(field or "").strip()
    if not st or not fd:
        raise effects.WriteEffectValidationError("没说要写哪个面板的哪个字段。")
    err = None if (st, fd) in _EXTRA_EFFECT_FIELDS else agent_write_error(st, fd)
    if err is not None:
        raise effects.WriteEffectValidationError(str(err.message))
    field_path = f"{st}.{fd}"
    out = await _apply_setting_write(db, project, st, fd, value)
    if not out["changed"]:
        return {
            "ok": True,
            "changed": False,
            "entity_type": ENTITY_TYPE_SETTING,
            "entity_id": run.novel_id,
            "field_path": field_path,
            "version_before": out["version_before"],
            "version_after": out["version_before"],
            "before": out["before"],
            "after": out["before"],
            "fields": [],
            "effects": [],
            "receipt_message_id": receipt_message_id,
        }
    version_before = out["version_before"]
    version_after = out["version_after"]
    if version_after <= version_before:
        raise effects.WriteEffectError(
            "设定版本未推进，不能记录可撤销 effect。",
            code="version_not_advanced",
            details={
                "version_before": version_before,
                "version_after": version_after,
            },
        )
    effect = await effects.record_effect(
        db,
        run_id=run_id,
        entity_type=ENTITY_TYPE_SETTING,
        entity_id=run.novel_id,
        field_path=field_path,
        before=out["before"],
        after=out["after"],
        version_before=version_before,
        version_after=version_after,
        undoable=effects.supports_effect(ENTITY_TYPE_SETTING, field_path),
        tool_call_id=tool_call_id,
        receipt_message_id=receipt_message_id,
    )
    if emit_events:
        await effects.emit_effect_event(db, effect, run=run)
    await db.flush()
    return {
        "ok": True,
        "changed": True,
        "entity_type": ENTITY_TYPE_SETTING,
        "entity_id": run.novel_id,
        "field_path": field_path,
        "version_before": version_before,
        "version_after": version_after,
        "before": out["before"],
        "after": out["after"],
        "fields": [field_path],
        "effects": [effects.effect_to_dict(effect)],
        "receipt_message_id": receipt_message_id,
    }


async def write_settings_field_with_runtime_receipt(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    stype: str,
    field: str,
    value: Any,
    tool_call_id: str,
    receipt_message_id: str,
    step_id: str = "",
    attempt_id: str | None = None,
    tool_name: str = "write_settings_field",
    tool_args: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """新 runtime：设定写 + effect + 预分配 tool_result 回执 + write.effect 事件。"""
    if not str(receipt_message_id or "").strip():
        raise effects.WriteEffectValidationError("runtime 回执 message id 不能为空")
    run = await repo.get_run(db, run_id, user_id=user_id)
    if run is None:
        raise effects.WriteEffectNotFoundError(
            f"run 不存在或不属于该用户: {run_id}",
            code="run_not_found",
            details={"run_id": run_id},
        )
    out = await write_settings_field_with_effect(
        db,
        run_id=run_id,
        user_id=user_id,
        stype=stype,
        field=field,
        value=value,
        tool_call_id=tool_call_id,
        receipt_message_id=None,
        emit_events=False,
    )
    summary = _setting_summary(stype, field)
    from assistant.scopes import domain_of_thread

    receipt = await repo.append_message(
        db,
        run.session_id,
        role="tool",
        kind="tool_result",
        content=summary,
        payload_json={
            "tool": tool_name,
            "args": (
                dict(tool_args)
                if tool_args is not None
                else {"stype": stype, "field": field, "value": value}
            ),
            "ok": True,
            "stepId": step_id,
            "domain": domain_of_thread(str(run.thread_key or "")),
            "run_id": run_id,
        },
        run_id=run_id,
        attempt_id=attempt_id,
        tool_call_id=tool_call_id,
        user_id=user_id,
        message_id=receipt_message_id,
    )
    attached: list[Any] = []
    if out["effects"]:
        attached = await effects.attach_receipt(
            db,
            effect_ids=[str(e["id"]) for e in out["effects"]],
            receipt_message_id=receipt.id,
        )
        for row in attached:
            await effects.emit_effect_event(db, row, run=run)
    await db.flush()
    return {
        **out,
        "summary": summary,
        "receipt_message_id": receipt.id,
        "effects": (
            [effects.effect_to_dict(row) for row in attached]
            if attached
            else out["effects"]
        ),
    }


class SettingEffectAdapter(effects.WriteEffectAdapter):
    """设定字段（story/world/genre）的版本/值读取与版本保护恢复。"""

    entity_type = ENTITY_TYPE_SETTING

    def supports_field(self, field_path: str) -> bool:
        return parse_field_path(field_path) is not None

    async def read_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
    ) -> effects.EntityFieldState:
        parsed = parse_field_path(field_path)
        if parsed is None:
            raise effects.WriteEffectNotUndoableError(
                f"设定字段 {field_path!r} 没有写 effect adapter",
                details={
                    "entity_type": ENTITY_TYPE_SETTING,
                    "field_path": field_path,
                    "reason": "field_not_supported",
                },
            )
        project = await _load_project(
            db, novel_id=novel_id, entity_id=entity_id
        )
        stype, field = parsed
        value, version = await _read_state(db, project, stype, field)
        return effects.EntityFieldState(value=value, version=version)

    async def restore_field(
        self,
        db: AsyncSession,
        *,
        novel_id: str,
        entity_id: str,
        field_path: str,
        before: Any,
        after: Any,
        expected_version: int,
    ) -> int:
        parsed = parse_field_path(field_path)
        if parsed is None:
            raise effects.WriteEffectNotUndoableError(
                f"设定字段 {field_path!r} 没有写 effect adapter",
                details={"reason": "field_not_supported", "field_path": field_path},
            )
        project = await _load_project(
            db, novel_id=novel_id, entity_id=entity_id
        )
        stype, field = parsed
        current_value, current_version = await _read_state(
            db, project, stype, field
        )
        if current_version != expected_version:
            raise effects.WriteEffectConflictError(
                "这项设定在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "version_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if not _same_value(current_value, after):
            raise effects.WriteEffectConflictError(
                "这项设定在你之后又被修改过，不能再撤销这次更新；当前内容没有被覆盖。",
                details={
                    "reason": "value_mismatch",
                    "expected_version": expected_version,
                    "current_version": current_version,
                },
            )
        if stype == "genre" and field == "catalog":
            raw = await read_yaml_in_session(
                db, project.root_path, _STORY_PATH
            )
            old_catalog = _catalog_normalized(before, allow_empty=True)
            if old_catalog["theme"]:
                raw["genre"] = old_catalog["theme"]
            else:
                raw.pop("genre", None)
            if old_catalog["sub_genre"]:
                raw["sub_genre"] = old_catalog["sub_genre"]
            else:
                raw.pop("sub_genre", None)
            row = await write_yaml_in_session(
                db, project.root_path, _STORY_PATH, raw
            )
            new_version = int(row.version or 0) if row is not None else 0
        elif stype == "genre" and field == "core_promise":
            old = before if isinstance(before, Mapping) else {}
            card = await get_novel_genre(db, project.id)
            try:
                payload = validate_genre_card_patch(
                    card, "core_promise", str(old.get("core_promise") or "")
                )
                payload = validate_genre_card_patch(
                    payload, "promise_note", str(old.get("promise_note") or "")
                )
            except CapabilityError as exc:
                raise effects.WriteEffectConflictError(
                    "写入前的旧值不再通过当前设定校验，不能自动撤销。",
                    details={"reason": "before_invalid"},
                ) from exc
            await put_novel_genre(db, project.id, payload, commit=False)
            await db.flush()
            row = await db.get(NovelGenre, project.id)
            new_version = int(row.version or 0) if row is not None else 0
        elif stype == "genre":
            card = await get_novel_genre(db, project.id)
            try:
                payload = validate_genre_card_patch(card, field, before)
            except CapabilityError as exc:
                raise effects.WriteEffectConflictError(
                    "写入前的旧值不再通过当前设定校验，不能自动撤销。",
                    details={"reason": "before_invalid"},
                ) from exc
            await put_novel_genre(db, project.id, payload, commit=False)
            await db.flush()
            row = await db.get(NovelGenre, project.id)
            new_version = int(row.version or 0) if row is not None else 0
        elif stype == "story" and field == "arc":
            raw = await read_yaml_in_session(
                db, project.root_path, _STORY_PATH
            )
            raw["story_arc"] = _arc_normalized(before)
            row = await write_yaml_in_session(
                db, project.root_path, _STORY_PATH, raw
            )
            new_version = int(row.version or 0) if row is not None else 0
        elif stype == "story":
            raw = await read_yaml_in_session(
                db, project.root_path, _STORY_PATH
            )
            raw["synopsis"] = str(before or "")
            row = await write_yaml_in_session(
                db, project.root_path, _STORY_PATH, raw
            )
            new_version = int(row.version or 0) if row is not None else 0
        else:  # world
            raw = await read_yaml_in_session(
                db, project.root_path, _WORLD_PATH
            )
            payload = normalize_world(raw)
            payload[field] = before
            try:
                validated = WorldIn.model_validate(payload).model_dump()
            except Exception as exc:  # noqa: BLE001 - pydantic ValidationError
                raise effects.WriteEffectConflictError(
                    "写入前的旧值不再通过当前世界设定校验，不能自动撤销。",
                    details={"reason": "before_invalid"},
                ) from exc
            merged = put_world_merged(raw, validated)
            row = await write_yaml_in_session(
                db, project.root_path, _WORLD_PATH, merged
            )
            new_version = int(row.version or 0) if row is not None else 0
        if new_version <= expected_version:
            raise effects.WriteEffectConflictError(
                "撤销没有推进设定版本，已中止；当前内容没有被覆盖。",
                details={
                    "reason": "version_not_advanced",
                    "expected_version": expected_version,
                    "current_version": new_version,
                },
            )
        return new_version


def register_setting_effect_adapter() -> None:
    effects.register_adapter(SettingEffectAdapter())


register_setting_effect_adapter()


__all__ = [
    "ENTITY_TYPE_SETTING",
    "SETTING_EFFECT_FIELDS",
    "SettingEffectAdapter",
    "parse_field_path",
    "register_setting_effect_adapter",
    "setting_target_version",
    "write_settings_field_with_effect",
    "write_settings_field_with_runtime_receipt",
]
