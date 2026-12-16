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
from assistant.caps.settings import SETTINGS_FIELD_WRITE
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
    """target_key（``<stype>.<field>``）的当前设定实体版本；不支持返回 None。"""
    parsed = _parse_target(target_key)
    if parsed is None:
        return None
    stype, field = parsed
    try:
        return await setting_target_version(
            db, novel_id=novel_id, stype=stype, field=field
        )
    except Exception:  # noqa: BLE001 - 视图计算不因坏数据打断整张 snapshot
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
    current = await current_target_version(
        db, novel_id=novel_id, target_key=artifact.target_key
    )
    # stale 只对尚未采纳的 draft 有意义：adopted 后 target_version 与当前版本
    # 天然不同（正是这次采纳推进了版本），不能把已采纳卡误标旧版。
    stale = (
        artifact.status == ARTIFACT_STATUS_DRAFT
        and _is_stale(artifact, current)
    )
    adoptable = (
        artifact.status == ARTIFACT_STATUS_DRAFT
        and classify_world_draft(artifact.kind, decode_payload(artifact.payload_json))
        is not None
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
        return existing

    safe_payload = payload if isinstance(payload, Mapping) else {}
    target = classify_world_draft(kind, safe_payload)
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
        message_id=None,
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
        and classify_world_draft(artifact.kind, decode_payload(artifact.payload_json))
        is not None
    )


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
    "WorldDraftTarget",
    "artifact_event_payload",
    "artifact_is_adoptable",
    "artifact_view_state",
    "classify_world_draft",
    "current_target_version",
    "decode_payload",
    "tool_artifact_id",
    "upsert_tool_artifact",
    "world_topic_key",
]
