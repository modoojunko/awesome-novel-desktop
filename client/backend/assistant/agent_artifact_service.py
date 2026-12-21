"""c-agent-runtime-sqlite 1.4：tool 产物卡持久化与可采纳状态。

新 runtime 的工具产物事件（``tool.artifact``）此前只发事件不落库（只有
``plan_snapshot`` 与旧卡导入写 ``agent_artifacts``）。本模块把**真实工具产物**按
运行步幂等落 ``agent_artifacts``，并给出服务端计算的可采纳/过期视图供 snapshot
与命令使用：

- ``kind='text'`` 且 payload 是世界观起草形状（topic/draft 或 topic/value）时
  ``status='draft'``，并写入 ``target_key='world.<field>'`` 与生成时的
  ``target_version``（设定实体版本，与写 effect 的 version 同源）；
- 其它 text/report/pick 以及形状不全的 text 落 ``status='read_only'``，只做
  历史回看，绝不暗示可写入；
- 同一 run 的同一 cardId（``{run_id}-{step}``）使用确定性 uuid5 artifact id，
  重复事件不重复插入、不改已采纳状态；artifact id 始终为 36 字符，满足命令
  的 ``artifact_id`` 长度上限；
- ``stale`` 是**读时计算**（``target_version`` 与当前目标版本不同），不持久化
  成新状态；``adoptable`` 只在持久 ``status='draft'`` 且形状可写时为真。
  stale 的可采纳卡仍允许采纳（服务端写回当前版本并记 effect 供撤销）。

本模块只 ``flush`` 不 ``commit``；调用方负责事务、lease/fence 与事件。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from assistant.agent_setting_effect_adapter import setting_target_version
from assistant.caps.settings import SETTINGS_FIELD_AGENT_WRITE, SETTINGS_FIELD_WRITE
from models.agent_runtime import AgentArtifact

ARTIFACT_KIND_TEXT = "text"
ARTIFACT_STATUS_DRAFT = "draft"
ARTIFACT_STATUS_ADOPTED = "adopted"
ARTIFACT_STATUS_READ_ONLY = "read_only"
ARTIFACT_STATUS_STALE = "stale"
ARTIFACT_ORIGIN_RUNTIME = "runtime"

#: 固定命名空间，保证同一 (run, cardId) 的 artifact id 跨进程稳定。
_TOOL_ARTIFACT_NAMESPACE = uuid.UUID("4c36a9f1-7f52-4b8e-9d0a-2c6e8f1a5b70")

_WORLD_TEXT_FIELDS = frozenset({"stage", "power", "cost"})
_WORLD_ENTRY_FIELDS = frozenset({"history", "factions", "constraints", "extra"})
_ADOPTABLE_WORLD_FIELDS = _WORLD_TEXT_FIELDS | _WORLD_ENTRY_FIELDS

#: 世界要素中文名 → v2 键（标签从写白名单单源派生；与 tools._world_topic_key
#: 同口径，另收简写别名与英文键，旧前端映射也认这些）。
_WORLD_TOPIC_KEYS = {
    label: key
    for key, label in SETTINGS_FIELD_WRITE["world"].items()
    if key != "no_power"
}
_WORLD_TOPIC_ALIASES = {
    "舞台": "stage",
    "力量": "power",
    "代价": "cost",
    "历史": "history",
    "铁律": "constraints",
    "细节": "extra",
}


def world_topic_key(topic: str) -> str:
    """世界要素名/别名/英文键 → world 字段键；不认识返回空串。"""
    text = str(topic or "").strip()
    if text in _ADOPTABLE_WORLD_FIELDS:
        return text
    key = _WORLD_TOPIC_KEYS.get(text)
    if key:
        return key
    for alias, mapped in _WORLD_TOPIC_ALIASES.items():
        if alias in text:
            return mapped
    return ""


@dataclass(frozen=True)
class WorldDraftTarget:
    """一张可采纳世界观草案卡的写入目标与值。"""

    field: str
    target_key: str
    value: Any


def classify_world_draft(kind: str, payload: Any) -> WorldDraftTarget | None:
    """仅把真实世界草案 text 卡判为可采纳；其它一律 None（只读）。

    - 文本格（舞台/力量/代价）取 ``payload.draft``（非空字符串）；
    - 条目格（历史/势力/铁律/细节）取结构化 ``payload.value``（非空数组），
      写回由 ``build_world_field_patch`` 按幂等键合并，不整格覆盖作者旧条目。
    """
    if kind != ARTIFACT_KIND_TEXT or not isinstance(payload, Mapping):
        return None
    topic = str(payload.get("topic") or "").strip()
    key = world_topic_key(topic)
    if key in _WORLD_TEXT_FIELDS:
        value = payload.get("draft")
        if not isinstance(value, str) or not value.strip():
            return None
        return WorldDraftTarget(field=key, target_key=f"world.{key}", value=value)
    if key in _WORLD_ENTRY_FIELDS:
        value = payload.get("value")
        if not isinstance(value, list) or not value:
            return None
        return WorldDraftTarget(field=key, target_key=f"world.{key}", value=value)
    return None


@dataclass(frozen=True)
class ArtifactAdoptTarget:
    """非世界产物卡的采纳目标（按旧 dock 的卡种判定收口）。

    ``flavor`` 决定采纳服务走哪条写链；``target_key`` 用于服务端版本/stale。
    """

    flavor: str
    target_key: str
    stype: str = ""
    field: str = ""
    ref: str = ""


def _nonempty_text(value: Any) -> str:
    return str(value or "").strip()


def classify_adopt_target(kind: str, payload: Any) -> ArtifactAdoptTarget | None:
    """旧 dock 支持的产物卡 → 服务端采纳目标；不支持/形状不完整返回 None。

    覆盖：世界观草案、设定字段卡（含题材目录/主线/简介候选）、章纲补全、
    卷纲草案、角色草案、文风起草。只做形状判定，值校验在采纳写链里做。
    """
    if not isinstance(payload, Mapping):
        return None
    kind_text = _nonempty_text(kind)
    stype = _nonempty_text(payload.get("stype"))
    field = _nonempty_text(payload.get("field"))

    # 卷纲展开草案（旧 isVolumeDraft：text + 对象 draft + vol_no）。
    draft = payload.get("draft")
    if kind_text == "text" and isinstance(draft, Mapping) and payload.get("vol_no") is not None:
        try:
            vol_no = int(payload.get("vol_no"))
        except (TypeError, ValueError):
            vol_no = 0
        if vol_no > 0:
            return ArtifactAdoptTarget(
                flavor="volume", target_key=f"volume:vol-{vol_no}", ref=f"vol-{vol_no}"
            )

    # Hooks AI draft / payoff plans: adopt creates one hook or writes the
    # selected hook's resolved chapter + note; both record undoable effects.
    hooks_action = _nonempty_text(payload.get("hooks_action"))
    if kind_text == "text" and hooks_action == "draft":
        hook_candidates = payload.get("candidates")
        if isinstance(hook_candidates, list) and any(
            isinstance(c, Mapping) and _nonempty_text(c.get("description"))
            for c in hook_candidates
        ):
            return ArtifactAdoptTarget(
                flavor="hooks", target_key="hooks:draft", stype="hooks", field="draft"
            )
    if kind_text == "text" and hooks_action == "payoff":
        hook_id = _nonempty_text(payload.get("hook_id"))
        resolved_ref = _nonempty_text(payload.get("resolved_chapter_ref"))
        payoff_note = _nonempty_text(payload.get("payoff_note"))
        if hook_id and resolved_ref and payoff_note:
            return ArtifactAdoptTarget(
                flavor="hooks",
                target_key=f"hooks:payoff:{hook_id}",
                stype="hooks",
                field="payoff",
                ref=hook_id,
            )

    # 简介三候选（stype story / field synopsis / candidates，value 不预置）。
    candidates = payload.get("candidates")
    if (
        kind_text == "text"
        and stype == "story"
        and field == "synopsis"
        and isinstance(candidates, list)
        and any(
            isinstance(c, Mapping) and _nonempty_text(c.get("synopsis"))
            for c in candidates
        )
    ):
        return ArtifactAdoptTarget(
            flavor="intro",
            target_key="story.synopsis",
            stype="story",
            field="synopsis",
        )

    # 设定字段卡（旧 isSettingsField：stype/field/value 都存在；含题材目录、主线）。
    if kind_text == "text" and stype in SETTINGS_FIELD_WRITE and field and payload.get("value") is not None:
        value = payload.get("value")
        if field == "catalog":
            if stype == "genre" and isinstance(value, Mapping) and _nonempty_text(value.get("theme")):
                return ArtifactAdoptTarget(
                    flavor="setting", target_key="genre.catalog", stype="genre", field="catalog"
                )
        elif field == "arc":
            if stype == "story" and isinstance(value, Mapping):
                action = _nonempty_text(payload.get("arc_action")) or "draft"
                if action == "draft":
                    ok = bool(_nonempty_text(value.get("fullstory")))
                else:
                    ending = value.get("ending") if isinstance(value.get("ending"), Mapping) else value
                    ok = any(
                        isinstance(ending, Mapping) and _nonempty_text(ending.get(k))
                        for k in ("scene", "hero", "tone")
                    )
                if ok:
                    return ArtifactAdoptTarget(
                        flavor="setting", target_key="story.arc", stype="story", field="arc"
                    )
        elif field in SETTINGS_FIELD_AGENT_WRITE.get(stype, {}) or (
            stype == "genre" and field == "core_promise"
        ):
            # 空候选不写（旧前端同口径），避免把已有禁区/战场清空。
            if field in ("forbidden_list", "battlefield"):
                usable = isinstance(value, list) and len(value) > 0
            elif stype == "genre" and field == "core_promise":
                # 采纳白名单与「Agent 字段写工具」白名单分开：core_promise
                # 只能经采纳卡写入，卡值可是 {value,note}/候选数组/短文本。
                if isinstance(value, Mapping):
                    usable = bool(
                        _nonempty_text(value.get("value"))
                        or _nonempty_text(value.get("note"))
                        or _nonempty_text(value.get("core_promise"))
                    )
                elif isinstance(value, list):
                    usable = any(
                        isinstance(item, Mapping)
                        and (
                            _nonempty_text(item.get("value"))
                            or _nonempty_text(item.get("note"))
                        )
                        for item in value
                    )
                else:
                    usable = bool(_nonempty_text(value))
            else:
                usable = value is not None and not (
                    isinstance(value, str) and not value.strip()
                )
            if usable:
                return ArtifactAdoptTarget(
                    flavor="setting",
                    target_key=f"{stype}.{field}",
                    stype=stype,
                    field=field,
                )

    # 世界观文本/条目草案（原有实现）。
    world = classify_world_draft(kind_text, payload)
    if world is not None:
        return ArtifactAdoptTarget(
            flavor="world",
            target_key=world.target_key,
            stype="world",
            field=world.field,
        )

    # 章纲补全卡（stype=text，chapter_ref + fills）。
    chapter_ref = _nonempty_text(payload.get("chapter_ref"))
    fills = payload.get("fills")
    if (
        kind_text == "text"
        and chapter_ref
        and isinstance(fills, Mapping)
        and any(
            k in {"summary", "characters", "changes", "prohibitions", "mood"}
            and (not isinstance(v, str) or v.strip())
            and v is not None
            for k, v in fills.items()
        )
    ):
        return ArtifactAdoptTarget(
            flavor="chapter",
            target_key=f"chapter:{chapter_ref}",
            ref=chapter_ref,
        )

    # 从简介立主角草案（优先于兼容的 character_draft 展示形状）。
    bootstrap = payload.get("character_bootstrap")
    if (
        kind_text == "text"
        and isinstance(bootstrap, Mapping)
        and (
            _nonempty_text(bootstrap.get("name"))
            or _nonempty_text(bootstrap.get("persona"))
            or (
                isinstance(bootstrap.get("cells"), list)
                and len(bootstrap.get("cells") or []) > 0
            )
        )
    ):
        return ArtifactAdoptTarget(
            flavor="character", target_key="character:bootstrap"
        )

    # 角色草案（text，character_draft 对象带名字）。
    character = payload.get("character_draft")
    if (
        kind_text == "text"
        and isinstance(character, Mapping)
        and _nonempty_text(character.get("name"))
    ):
        return ArtifactAdoptTarget(flavor="character", target_key="character:draft")

    # 文风起草卡。
    if kind_text == "style_draft":
        return ArtifactAdoptTarget(flavor="style", target_key="style")

    return None


def decode_payload(payload_json: str | None) -> Any:
    if not payload_json:
        return {}
    try:
        return json.loads(payload_json)
    except (TypeError, ValueError):
        return {}


def tool_artifact_id(run_id: str, card_id: str) -> str:
    """同一 run 的同一 cardId 复用同一 artifact id；不在不同 run 间复用。"""
    return str(
        uuid.uuid5(_TOOL_ARTIFACT_NAMESPACE, f"tool-artifact:{run_id}:{card_id}")
    )


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _parse_target(target_key: str | None) -> tuple[str, str] | None:
    if not target_key or "." not in target_key:
        return None
    stype, _, field = target_key.partition(".")
    if stype not in ("world", "story", "genre") or not field:
        return None
    return stype, field


async def current_target_version(
    db: AsyncSession, *, novel_id: str, target_key: str | None
) -> int | None:
    """target_key 的当前实体版本（设定 / 卷 / 章 / 文风 / 角色）；不支持返回 None。"""
    key = str(target_key or "")
    try:
        if key.startswith("volume:"):
            from repositories import volume_repo

            ref = key.split(":", 1)[1]
            try:
                vol_no = int(ref.replace("vol-", ""))
            except ValueError:
                return None
            row = await volume_repo.get_by_volume_no(db, novel_id, vol_no)
            return int(row.version or 0) if row is not None else None
        if key.startswith("chapter:"):
            from repositories import chapter_repo
            from workflow.engine import strip_suffix

            ref = strip_suffix(key.split(":", 1)[1])
            row = await chapter_repo.get_by_ref(db, novel_id, ref)
            return int(row.version or 0) if row is not None else None
        if key.startswith("character:"):
            return 0
        if key.startswith("hooks:payoff:"):
            from assistant.agent_hook_effect_adapter import hook_version
            from models.hook import NovelHook

            hook_id = key.split(":", 2)[2]
            row = await db.get(NovelHook, hook_id)
            if row is None or row.novel_id != novel_id:
                return None
            return hook_version(row)
        if key == "hooks:draft":
            return 0
        if key == "style":
            from models.project import Novel
            from models.project_setting import ProjectSetting

            project = await db.get(Novel, novel_id)
            if project is None:
                return None
            row = await db.get(ProjectSetting, (project.root_path, "style"))
            return int(row.version or 0) if row is not None else 0
    except Exception:  # noqa: BLE001 - 视图计算不因坏数据打断整张 snapshot
        return None
    parsed = _parse_target(key)
    if parsed is None:
        return None
    stype, field = parsed
    try:
        return await setting_target_version(
            db, novel_id=novel_id, stype=stype, field=field
        )
    except Exception:  # noqa: BLE001
        return None


def _is_stale(artifact: AgentArtifact, current_version: int | None) -> bool:
    return (
        artifact.target_version is not None
        and current_version is not None
        and str(current_version) != str(artifact.target_version)
    )


async def artifact_view_state(
    db: AsyncSession, *, novel_id: str, artifact: AgentArtifact
) -> tuple[bool, bool]:
    """返回 (stale, adoptable) 的 service 计算视图（只读，不写状态）。"""
    payload = decode_payload(artifact.payload_json)
    target = classify_adopt_target(artifact.kind, payload)
    # stale 只对尚未采纳的 draft 有意义：adopted 后 target_version 与当前版本
    # 天然不同（正是这次采纳推进了版本），不能把已采纳卡误标旧版。
    stale = False
    if artifact.status == ARTIFACT_STATUS_DRAFT:
        if target is not None and target.flavor == "hooks" and target.field == "payoff":
            base = payload.get("base_hook_snapshot")
            if isinstance(base, Mapping):
                from assistant import agent_hook_effect_adapter as hook_adapter
                from models.hook import NovelHook

                row = await db.get(NovelHook, str(payload.get("hook_id") or ""))
                stale = (
                    row is None
                    or row.novel_id != novel_id
                    or not hook_adapter.hook_artifact_matches(
                        base, hook_adapter.hook_snapshot(row)
                    )
                )
            else:
                current = await current_target_version(
                    db, novel_id=novel_id, target_key=artifact.target_key
                )
                stale = _is_stale(artifact, current)
        else:
            current = await current_target_version(
                db, novel_id=novel_id, target_key=artifact.target_key
            )
            stale = _is_stale(artifact, current)
    adoptable = (
        artifact.status == ARTIFACT_STATUS_DRAFT
        and target is not None
        # 收束方案的 base 快照已过期时，服务端会拒绝写入；卡面也不再给采纳入口，
        # 避免永久“可采纳但每次失败”的死路。
        and not (stale and target.flavor == "hooks")
    )
    return stale, adoptable


async def upsert_tool_artifact(
    db: AsyncSession,
    *,
    session_id: str,
    novel_id: str,
    run_id: str,
    card_id: str,
    kind: str,
    payload: Any,
    message_id: str | None = None,
    now: datetime | None = None,
) -> AgentArtifact:
    """幂等写入一次工具产物事件对应的 artifact 行（只 flush）。

    重复的同一 run/step 事件直接返回原行：不重复插入，也不把已经 adopted 的
    卡改回 draft / 重算 target_version。
    """
    artifact_id = tool_artifact_id(run_id, card_id)
    existing = await db.get(AgentArtifact, artifact_id)
    if existing is not None:
        if existing.session_id != session_id or existing.run_id != run_id:
            raise ValueError(
                f"artifact id 与已有产物冲突: {artifact_id}"
            )
        # 旧运行/旧版本可能先落了一行 message_id=NULL；这次带归属时补上。
        if existing.message_id is None and message_id:
            existing.message_id = message_id
            await db.flush()
        return existing

    safe_payload = payload if isinstance(payload, Mapping) else {}
    target = classify_adopt_target(kind, safe_payload)
    status = ARTIFACT_STATUS_READ_ONLY
    target_key: str | None = None
    target_version: str | None = None
    if target is not None:
        version = await current_target_version(
            db, novel_id=novel_id, target_key=target.target_key
        )
        if version is not None:
            status = ARTIFACT_STATUS_DRAFT
            target_key = target.target_key
            target_version = str(version)

    artifact = AgentArtifact(
        id=artifact_id,
        session_id=session_id,
        run_id=run_id,
        message_id=message_id,
        kind=str(kind or ""),
        payload_json=json.dumps(dict(safe_payload), ensure_ascii=False),
        target_key=target_key,
        target_version=target_version,
        status=status,
        adopted_at=None,
        created_at=now or _utcnow(),
        origin=ARTIFACT_ORIGIN_RUNTIME,
    )
    db.add(artifact)
    await db.flush()
    return artifact


def artifact_is_adoptable(artifact: AgentArtifact) -> bool:
    return (
        artifact.status == ARTIFACT_STATUS_DRAFT
        and classify_adopt_target(artifact.kind, decode_payload(artifact.payload_json))
        is not None
    )


async def repair_core_promise_readonly_artifacts() -> int:
    """一次性修复历史误判：core_promise 采纳卡曾被排除出 adopt 白名单而落 read_only。

    只修复仍为 read_only、数据形状完整（genre/core_promise + 可用 value）的
    text 产物；重新绑定当前版本供 stale 判定。其它只读结果不动，幂等可重跑。
    """
    from sqlalchemy import select

    from db import async_session
    from models.agent_runtime import AgentSession

    repaired = 0
    async with async_session() as db:
        rows = (
            await db.scalars(
                select(AgentArtifact).where(
                    AgentArtifact.status == ARTIFACT_STATUS_READ_ONLY,
                    AgentArtifact.kind == ARTIFACT_KIND_TEXT,
                )
            )
        ).all()
        for artifact in rows:
            payload = decode_payload(artifact.payload_json)
            if not isinstance(payload, Mapping):
                continue
            stype = str(payload.get("stype") or "")
            field = str(payload.get("field") or "")
            if stype != "genre" or field != "core_promise":
                continue
            target = classify_adopt_target(artifact.kind, payload)
            if target is None:
                continue
            session = await db.get(AgentSession, artifact.session_id)
            if session is None:
                continue
            version = await current_target_version(
                db, novel_id=session.novel_id, target_key=target.target_key
            )
            if version is None:
                continue
            artifact.status = ARTIFACT_STATUS_DRAFT
            artifact.target_key = target.target_key
            artifact.target_version = str(version)
            repaired += 1
        if repaired:
            await db.commit()
    return repaired


def artifact_event_payload(
    artifact: AgentArtifact,
    *,
    card_id: str | None = None,
    stale: bool = False,
    adoptable: bool | None = None,
) -> dict[str, Any]:
    """``tool.artifact`` 事件里与持久 artifact 对应的完整服务端字段。

    旧客户端仍消费 ``cardId/kind/payload``；客户端用 ``artifact_id`` 对齐
    snapshot 的真实主键，并直接使用服务端 status/adopted_at/target 信息。
    """
    is_adoptable = (
        artifact_is_adoptable(artifact) if adoptable is None else bool(adoptable)
    )
    return {
        "artifactId": artifact.id,
        "artifact_id": artifact.id,
        "cardId": card_id or artifact.id,
        "kind": artifact.kind,
        "payload": decode_payload(artifact.payload_json),
        "status": artifact.status,
        "adopted": artifact.status == ARTIFACT_STATUS_ADOPTED,
        "adopted_at": (
            artifact.adopted_at.isoformat() if artifact.adopted_at else None
        ),
        "stale": bool(stale),
        "adoptable": is_adoptable,
        "target_key": artifact.target_key,
        "target_version": artifact.target_version,
        "origin": artifact.origin,
        "message_id": artifact.message_id,
        "run_id": artifact.run_id,
        "created_at": (
            artifact.created_at.isoformat() if artifact.created_at else None
        ),
    }


__all__ = [
    "ARTIFACT_KIND_TEXT",
    "ARTIFACT_ORIGIN_RUNTIME",
    "ARTIFACT_STATUS_ADOPTED",
    "ARTIFACT_STATUS_DRAFT",
    "ARTIFACT_STATUS_READ_ONLY",
    "ARTIFACT_STATUS_STALE",
    "ArtifactAdoptTarget",
    "WorldDraftTarget",
    "artifact_event_payload",
    "artifact_is_adoptable",
    "artifact_view_state",
    "classify_adopt_target",
    "classify_world_draft",
    "current_target_version",
    "decode_payload",
    "repair_core_promise_readonly_artifacts",
    "tool_artifact_id",
    "upsert_tool_artifact",
    "world_topic_key",
]
