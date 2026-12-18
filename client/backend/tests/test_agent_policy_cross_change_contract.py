"""4.3/4.5：Policy/审批 ↔ client-sync 跨端字段契约。

后端 snapshot service 的审批/书级 grants 投影字段必须与前端 assistantSync 的
共享 fixture/protocol 同名字段一致；本测试直接读前端契约文件，防二端各自漂移。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from assistant import agent_approval_service as approval_service
from assistant import agent_scope_service as scope
from assistant import agent_snapshot_service as snapshot

FRONTEND_SYNC = Path(__file__).resolve().parents[2] / "frontend/src/lib/assistantSync"
FIXTURE = FRONTEND_SYNC / "__fixtures__" / "assistant_sync_contract.json"
PROTOCOL = FRONTEND_SYNC / "protocol.ts"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _approval_from_fixture(data: dict) -> SimpleNamespace:
    scalar_keys = (
        "id",
        "user_id",
        "novel_id",
        "thread_key",
        "session_id",
        "message_id",
        "run_id",
        "tool_call_id",
        "tool_name",
        "args_hash",
        "preview_hash",
        "human_only",
        "status",
        "origin",
        "legacy_status",
        "decided_by",
        "tool_policy_hash",
        "binding_hash",
        "supersedes_approval_id",
        "superseded_by_approval_id",
    )
    values = {key: data[key] for key in scalar_keys}
    values.update(
        {
            "args_json": json.dumps(data["args"], ensure_ascii=False),
            "preview_json": json.dumps(data["preview"], ensure_ascii=False),
            "target_versions_json": json.dumps(
                data["target_versions"], ensure_ascii=False
            ),
            "expires_at": _dt(data["expires_at"]),
            "created_at": _dt(data["created_at"]),
            "decided_at": _dt(data["decided_at"]),
            "superseded_at": _dt(data["superseded_at"]),
        }
    )
    return SimpleNamespace(**values)


def test_snapshot_approval_projection_matches_frontend_sync_fixture():
    snap = _fixture()["thread_snapshot"]["snapshot"]
    for item in snap["approval_history"]:
        projected = snapshot._approval_to_dict(
            _approval_from_fixture(item), actionable=item["actionable"]
        )
        # timeline_anchor is an additive server projection field (timeline work);
        # the shared fixture predates it and only asserts the older common shape.
        assert set(projected) == set(item) | {"timeline_anchor"}, item["id"]
        for field in (
            "status",
            "is_pending",
            "human_only",
            "supersedes_approval_id",
            "superseded_by_approval_id",
            "args_hash",
            "preview_hash",
            "target_versions",
        ):
            assert projected[field] == item[field], (item["id"], field)

    old = next(item for item in snap["approval_history"] if item["id"] == "ap-old")
    new = next(item for item in snap["approval_history"] if item["id"] == "ap-new")
    assert old["status"] == "superseded"
    assert old["superseded_by_approval_id"] == new["id"]
    assert new["supersedes_approval_id"] == old["id"]
    assert new["status"] == "pending"
    assert [item["id"] for item in snap["pending_approvals"]] == ["ap-new"]


def test_book_grant_projection_and_protocol_enum_match_backend():
    fixture = _fixture()
    snap = fixture["thread_snapshot"]["snapshot"]
    assert snapshot._grant_view(None) == snap["grants"]

    protocol = PROTOCOL.read_text(encoding="utf-8")
    match = re.search(
        r'export const GRANT_TIERS = \[(.*?)\] as const;', protocol, re.DOTALL
    )
    assert match is not None
    frontend_tiers = tuple(
        item.strip().strip('"').strip("'")
        for item in match.group(1).split(",")
        if item.strip()
    )
    assert frontend_tiers == scope.GRANT_TIERS

    approval_match = re.search(
        r"export const APPROVAL_STATUSES = \[(.*?)\] as const;",
        protocol,
        re.DOTALL,
    )
    assert approval_match is not None
    frontend_approval_statuses = tuple(
        item.strip().strip('"').strip("'")
        for item in approval_match.group(1).split(",")
        if item.strip()
    )
    assert frontend_approval_statuses == approval_service.STATUSES

    grants_event = next(
        event for event in fixture["scope_events"] if event["type"] == "grants.changed"
    )
    assert scope.EVENT_BOOK_GRANTS_CHANGED == "grants.changed"
    assert grants_event["payload"] == {
        "action": "changed",
        "user_id": "u1",
        "novel_id": "n1",
        "tier": "allow_book",
        "previous_tier": "confirm_each",
    }
