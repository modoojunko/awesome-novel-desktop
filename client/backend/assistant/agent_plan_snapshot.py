"""c-agent-runtime-sqlite 2.6：运行期计划快照（只读历史，不驱动执行）。

``update_plan`` 的产物经 ``AgentLoop`` 的 ``plan`` 事件交给 executor。这里把它
按 ``agent_artifacts`` 的 ``kind='plan_snapshot'`` 持久化，供线程 snapshot
（含运行中）与重启后回看；也是旧 plan 导入的同一 kind，不新增第二套计划类型。

几个边界：

- 只读展示：artifact ``status='read_only'``、``adopted_at=None``；本模块不提供
  任何从计划创建/恢复 run 的函数，也没有“从断点继续”的入口。任何新 run 仍
  只能由普通 ``submit_input`` 新消息创建。
- 同一计划原地更新：同一个 ``(session, run, plan_id)`` 用确定性 artifact id，
  多次 ``update_plan`` 只更新该行（幂等，不产生重复快照、不改 old 快照）。
  新 run / 新 plan id 使用新的 artifact id，旧快照保留。
- 终态收口：``active`` 项在 run 终态后改为 ``pending``（未完成）；原有
  ``done`` / ``failed`` 项原样保留，不把任何未完成项改成 done。
- 只改 artifact 的 payload，不改 ``created_at`` / ``status`` / ``adopted_at``。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.agent_runtime import AgentArtifact

ARTIFACT_KIND_PLAN_SNAPSHOT = "plan_snapshot"
ARTIFACT_STATUS_READ_ONLY = "read_only"
ARTIFACT_ORIGIN_RUNTIME = "runtime"

PLAN_ITEM_ACTIVE = "active"
PLAN_ITEM_PENDING = "pending"
PLAN_ITEM_FAILED = "failed"

#: 固定命名空间，保证同一 (session, run, plan) 的 artifact id 跨进程稳定。
_PLAN_SNAPSHOT_NAMESPACE = uuid.UUID("6f4b9d72-1f2c-4d5e-9a63-1b7e3c8f5a20")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def plan_artifact_id(*, session_id: str, run_id: str, plan_id: str) -> str:
    """同一 run 内同一计划复用的确定性 artifact id（不跨 run 复用）。"""
    return str(
        uuid.uuid5(
            _PLAN_SNAPSHOT_NAMESPACE,
            f"runtime-plan:{session_id}:{run_id}:{plan_id}",
        )
    )


def _plan_from_payload(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    plan = raw.get("plan")
    return dict(plan) if isinstance(plan, Mapping) else None


def _decode_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _copy_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(plan)
    raw_items = plan.get("items")
    out["items"] = [
        dict(item) if isinstance(item, Mapping) else item
        for item in raw_items
    ] if isinstance(raw_items, list) else []
    return out


def finalize_plan_for_terminal(plan: Mapping[str, Any]) -> dict[str, Any]:
    """终态安全网：残留 ``active`` 改为未完成（pending），不伪造 done。

    与既有 ``assistant.loop._finalize_plan`` 实际收口语义一致（终态后的“在做”
    显示为未完成；done/failed/pending 原样保留，失败徽标由 run 终态决定）。
    """
    out = _copy_plan(plan)
    items: list[Any] = []
    for item in out.get("items", []):
        if isinstance(item, dict) and item.get("status") == PLAN_ITEM_ACTIVE:
            item = {**item, "status": PLAN_ITEM_PENDING}
        items.append(item)
    out["items"] = items
    return out


def plan_snapshot_payload(plan: Mapping[str, Any]) -> dict[str, Any]:
    """与旧 plan 导入的 artifact payload 形状一致：``{"plan": {...}}``。"""
    return {"plan": _copy_plan(plan)}


def has_active_items(payload: Mapping[str, Any]) -> bool:
    plan = _plan_from_payload(payload)
    if plan is None:
        return False
    items = plan.get("items")
    return isinstance(items, list) and any(
        isinstance(item, Mapping) and item.get("status") == PLAN_ITEM_ACTIVE
        for item in items
    )


async def upsert_plan_snapshot(
    db: AsyncSession,
    *,
    session_id: str,
    run_id: str,
    plan: Mapping[str, Any],
    message_id: str | None = None,
    now: datetime | None = None,
) -> AgentArtifact | None:
    """写入/更新本次 run 的计划快照 artifact（不 commit）。

    - 无稳定 plan id 的畸形计划不落 artifact（不生成随机新计划类型/id）；
    - 同一 (session, run, plan id) 只更新 payload（以及首次已知的 message_id），
      不新增重复行，不覆盖其它 run / 其它 plan 的快照；
    """
    plan_id = str(plan.get("id") or "").strip()
    if not plan_id:
        return None
    artifact_id = plan_artifact_id(
        session_id=session_id, run_id=run_id, plan_id=plan_id
    )
    existing = await db.get(AgentArtifact, artifact_id)
    if existing is not None:
        # 确定性 id 已包含 run/session；仍防御性复核，绝不改写别的快照。
        if (
            existing.session_id != session_id
            or existing.run_id != run_id
            or existing.kind != ARTIFACT_KIND_PLAN_SNAPSHOT
        ):
            raise ValueError(
                f"plan artifact id 冲突，拒绝覆盖其它快照: {artifact_id}"
            )
        current = _decode_payload(existing.payload_json)
        new_payload = {**current, "plan": _copy_plan(plan)}
        encoded = json.dumps(new_payload, ensure_ascii=False)
        changed = encoded != (existing.payload_json or "")
        if changed:
            existing.payload_json = encoded
        message_changed = False
        if message_id is not None and existing.message_id is None:
            existing.message_id = message_id
            message_changed = True
        if changed or message_changed:
            await db.flush()
        return existing

    finalized = _copy_plan(plan)
    artifact = AgentArtifact(
        id=artifact_id,
        session_id=session_id,
        run_id=run_id,
        message_id=message_id,
        kind=ARTIFACT_KIND_PLAN_SNAPSHOT,
        payload_json=json.dumps(
            plan_snapshot_payload(finalized), ensure_ascii=False
        ),
        target_key=plan_id,
        target_version=None,
        status=ARTIFACT_STATUS_READ_ONLY,
        adopted_at=None,
        created_at=now or _utcnow(),
        origin=ARTIFACT_ORIGIN_RUNTIME,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def settle_plan_snapshots(
    db: AsyncSession,
    *,
    run_ids: Iterable[str],
) -> list[str]:
    """run 终态收口：把其计划快照中残留的 active 降为未完成（不删快照）。

    幂等：第二次调用没有 active 项时不再写回，返回空列表。只按 run_id 命中
    当前 run 自己的快照；其它 run / 旧计划的历史快照不受影响。
    """
    ids = list(dict.fromkeys(str(run_id) for run_id in run_ids if run_id))
    if not ids:
        return []
    rows = list(
        (
            await db.scalars(
                select(AgentArtifact).where(
                    AgentArtifact.run_id.in_(ids),
                    AgentArtifact.kind == ARTIFACT_KIND_PLAN_SNAPSHOT,
                )
            )
        ).all()
    )
    settled: list[str] = []
    for row in rows:
        payload = _decode_payload(row.payload_json)
        plan = _plan_from_payload(payload)
        if plan is None or not has_active_items(payload):
            continue
        payload["plan"] = finalize_plan_for_terminal(plan)
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        settled.append(row.id)
    if settled:
        await db.flush()
    return settled


__all__ = [
    "ARTIFACT_KIND_PLAN_SNAPSHOT",
    "ARTIFACT_ORIGIN_RUNTIME",
    "ARTIFACT_STATUS_READ_ONLY",
    "PLAN_ITEM_ACTIVE",
    "PLAN_ITEM_FAILED",
    "PLAN_ITEM_PENDING",
    "finalize_plan_for_terminal",
    "has_active_items",
    "plan_artifact_id",
    "plan_snapshot_payload",
    "settle_plan_snapshots",
    "upsert_plan_snapshot",
]
