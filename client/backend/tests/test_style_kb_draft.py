"""按题材从知识库取文风草稿（c-style-kb-fill）。

覆盖：无题材空草稿；文风/文笔全槽位映射；同题材优先＋跨题材通用兜底；
场景条目/别题材/archived 排除；身份 tone/pov/register 兜底；上限；
官方基线（c-kb-baseline）并入、hide 覆盖排除。
"""

import asyncio
import json
import uuid

from fastapi.testclient import TestClient

from auth_local import service as _service
from auth_local.middleware import get_current_user
from db import async_session
from kb.service import create_entry
from main import app
from models.kb import KbBaselineEntry, KbBaselineOverlay, KbEntry
from models.project import Novel
from models.user import User


def _run(coro):
    return asyncio.run(coro)


async def _seed(theme: str = "悬疑") -> dict:
    uid = f"skb{uuid.uuid4().hex[:8]}"
    slug = f"skb-{uuid.uuid4().hex[:8]}"
    async with async_session() as db:
        db.add(User(id=uid, email=f"{uid}@t.local", password_hash="x", display_name="文风草稿"))
        novel = Novel(
            user_id=uid,
            name="草稿测试书",
            slug=slug,
            root_path=f"./data/{slug}",
            source="manual",
            current_phase="settings",
        )
        db.add(novel)
        await db.commit()
    if theme:
        from filesystem.storage import get_storage

        await get_storage().write_yaml(novel.root_path, "story.yaml", {"genre": theme})
    return {"uid": uid, "novel_id": novel.id, "root": novel.root_path}


def _client(seed: dict) -> TestClient:
    async def _override():
        return {"id": seed["uid"]}

    app.dependency_overrides[get_current_user] = _override
    return TestClient(app)


def _mk(seed: dict, *, genre: str, concept: str, title: str, payload: dict, when=None) -> str:
    async def _go():
        async with async_session() as db:
            instr = (
                payload.get("role")
                or payload.get("rule")
                or payload.get("craft")
                or payload.get("banned")
                or payload.get("tic_pattern")
                or payload.get("sample")
                or payload.get("text")
                or title
            )
            entry, gate, err = await create_entry(
                db,
                user_id=seed["uid"],
                genre=genre,
                concept=concept,
                title=title,
                payload=payload,
                instruction=str(instr),
                when_json=when or {},
            )
            assert entry is not None, (err, gate.errors)
            return entry.id

    return _run(_go())


def _set_status(entry_id: str, status: str) -> None:
    async def _go():
        async with async_session() as db:
            row = await db.get(KbEntry, entry_id)
            row.status = status
            await db.commit()

    _run(_go())


def _get(c: TestClient, seed: dict) -> dict:
    # 按题材填文风读官方库，PRO 起；夹具直接给 PRO。
    _service.save_local_config({"tier": "pro", "expires_at": "2099-01-01"})
    r = c.get(f"/api/novels/{seed['novel_id']}/settings/style/kb-draft")
    assert r.status_code == 200, r.text
    return r.json()


def test_没定题材_返回空草稿():
    seed = _run(_seed(theme=""))
    data = _get(_client(seed), seed)
    assert data["theme"] == ""
    assert data["counts"]["total"] == 0
    assert data["role"] == "" and data["rules"] == [] and data["craft"] == []


def test_全槽位映射_同题材优先_通用兜底():
    seed = _run(_seed("悬疑"))
    _mk(seed, genre="悬疑", concept="文风", title="叙事身份",
        payload={"slot": "role", "role": "贴着主角写的第三人称"})
    _mk(seed, genre="悬疑", concept="文风", title="示范段 1",
        payload={"slot": "sample", "sample": "他把打火机按了三次才点着。"})
    _mk(seed, genre="悬疑", concept="文笔", title="身份硬约束",
        payload={"slot": "rule", "rule": "每章至少留一个没解释的细节"})
    _mk(seed, genre="悬疑", concept="文笔", title="物件代情绪",
        payload={"slot": "craft", "craft": "紧张就写手在做什么"})
    _mk(seed, genre="悬疑", concept="文笔", title="与此同时",
        payload={"slot": "banned_word", "banned": "与此同时"})
    _mk(seed, genre="悬疑", concept="文笔", title="不是而是句式",
        payload={"slot": "tic", "tic_pattern": "不是.{1,10}而是", "tic_severity": "high"})
    # 跨题材通用：身份重复 → 去重后仍用同题材那条；另加一条只存在于通用的规则
    _mk(seed, genre="", concept="文风", title="通用身份",
        payload={"slot": "role", "role": "通用叙事身份"})
    _mk(seed, genre="", concept="文笔", title="通用规则",
        payload={"slot": "rule", "rule": "先讲发生了什么，再烘托情绪"})

    data = _get(_client(seed), seed)
    assert data["theme"] == "悬疑"
    assert data["role"] == "贴着主角写的第三人称"
    assert data["rules"] == ["每章至少留一个没解释的细节", "先讲发生了什么，再烘托情绪"]
    assert data["craft"] == ["紧张就写手在做什么"]
    assert data["banned_words"] == ["与此同时"]
    assert data["style_samples"] == ["他把打火机按了三次才点着。"]
    assert data["tic_patterns"][0]["pattern"] == "不是.{1,10}而是"
    assert data["tic_patterns"][0]["severity"] == "high"
    assert data["counts"]["total"] == 7


def test_场景条目与别题材_archived_都不进来():
    seed = _run(_seed("悬疑"))
    _mk(seed, genre="悬疑", concept="文笔", title="场景规则",
        payload={"slot": "rule", "rule": "打斗句长不超过 12 字"}, when={"scene": "打斗"})
    _mk(seed, genre="都市", concept="文笔", title="别题材规则",
        payload={"slot": "rule", "rule": "别题材的规则"})
    gone = _mk(seed, genre="悬疑", concept="文笔", title="已归档规则",
                payload={"slot": "rule", "rule": "已经归档的规则"})
    _set_status(gone, "archived")
    # 概念不在 文风/文笔 的条目也不进来
    _mk(seed, genre="悬疑", concept="世界设定", title="世界",
        payload={"part": "stage", "content": "末世之后"})

    data = _get(_client(seed), seed)
    assert data["counts"]["total"] == 0
    assert data["rules"] == []


def test_身份兜底_tone_pov_register_拼一句():
    seed = _run(_seed("志怪/民俗灵异"))
    _mk(seed, genre="志怪/民俗灵异", concept="文风", title="基调",
        payload={"slot": "tone", "text": "冷、克制，不解释怪事"})
    _mk(seed, genre="志怪/民俗灵异", concept="文风", title="视角",
        payload={"slot": "pov", "text": "第三人称有限视角"})
    data = _get(_client(seed), seed)
    assert data["role"] == "冷、克制，不解释怪事；第三人称有限视角"
    assert data["counts"]["role"] == 1


def test_硬约束上限_20条():
    seed = _run(_seed("悬疑"))
    for i in range(25):
        _mk(seed, genre="悬疑", concept="文笔", title=f"规则 {i}",
            payload={"slot": "rule", "rule": f"规则第 {i} 条"})
    data = _get(_client(seed), seed)
    assert len(data["rules"]) == 20
    assert data["counts"]["rules"] == 20


def _mk_baseline(
    seed: dict, *, genre: str, concept: str, slot: str, payload: dict, instruction: str = ""
) -> str:
    """直接落一条官方基线（c-kb-baseline lower 层），返回 src_key。"""
    src_key = f"test:{uuid.uuid4().hex}"

    async def _go():
        async with async_session() as db:
            db.add(
                KbBaselineEntry(
                    entry_id=str(uuid.uuid4()),
                    src_key=src_key,
                    pack_version=1,
                    genre=genre,
                    concept=concept,
                    slot=slot,
                    title="官方基线",
                    instruction=instruction or str(payload.get("role") or payload.get("rule") or "官方基线"),
                    when_json="{}",
                    payload_json=json.dumps(payload, ensure_ascii=False),
                    content_sha256="x" * 64,
                )
            )
            await db.commit()

    _run(_go())
    return src_key


def test_官方基线也进草稿():
    # 基线是设备级（不按账号分行）→ 用本文件未用过的题材，避免跨用例串行
    seed = _run(_seed("谍战"))
    _mk_baseline(seed, genre="谍战", concept="文风", slot="role",
                 payload={"slot": "role", "role": "官方基线的叙事身份"})
    _mk_baseline(seed, genre="谍战", concept="文笔", slot="rule",
                 payload={"slot": "rule", "rule": "官方基线的硬约束"})
    data = _get(_client(seed), seed)
    assert data["role"] == "官方基线的叙事身份"
    assert data["rules"] == ["官方基线的硬约束"]


def test_隐藏的官方基线条目不进草稿():
    seed = _run(_seed("军事"))
    secret = f"被藏起来的身份{uuid.uuid4().hex[:6]}"
    src_key = _mk_baseline(seed, genre="军事", concept="文风", slot="role",
                           payload={"slot": "role", "role": secret})

    async def _hide():
        async with async_session() as db:
            db.add(
                KbBaselineOverlay(
                    user_id=seed["uid"], src_key=src_key, action="hide", content=""
                )
            )
            await db.commit()

    _run(_hide())
    data = _get(_client(seed), seed)
    assert secret not in data["role"]


def test_官方基线被作者编辑过_用编辑后的文本():
    """merged 语义：编辑副本只在 instruction，草稿 SHALL 以它为准（不回退原件）。"""
    seed = _run(_seed("美食"))
    src_key = _mk_baseline(seed, genre="美食", concept="文风", slot="role",
                           payload={"slot": "role", "role": "原件身份"})

    async def _edit():
        async with async_session() as db:
            db.add(
                KbBaselineOverlay(
                    user_id=seed["uid"],
                    src_key=src_key,
                    action="edit",
                    content="作者改过的身份",
                    base_content_sha256="",
                )
            )
            await db.commit()

    _run(_edit())
    data = _get(_client(seed), seed)
    assert data["role"] == "作者改过的身份"


def test_基线payload缺文本时用instruction兜底():
    """不同包形状（如 payload 用 value）：槽位有落点就走 instruction，不静默丢条目。"""
    seed = _run(_seed("体育"))
    _mk_baseline(seed, genre="体育", concept="文风", slot="role",
                 payload={"slot": "role", "value": "值形态的身份"},
                 instruction="值形态的身份")
    data = _get(_client(seed), seed)
    assert data["role"] == "值形态的身份"


def test_身份兜底拼接按500字截断():
    """tone/pov/register 拼句可能超长；草稿先截到落库上限，避免保存时静默丢字。"""
    seed = _run(_seed("无限流"))
    for slot, ch in (("tone", "甲"), ("pov", "乙"), ("register", "丙")):
        _mk(seed, genre="无限流", concept="文风", title=slot,
            payload={"slot": slot, "text": ch * 200})
    data = _get(_client(seed), seed)
    assert len(data["role"]) == 500


def test_覆盖编辑不改写禁用词与句式正则():
    """instruction 覆盖只对正文型落点生效；禁用词/正则保留结构化值，不被散文顶替。"""
    seed = _run(_seed("架空古王朝"))
    src_key = _mk_baseline(seed, genre="架空古王朝", concept="文笔", slot="tic",
                           payload={"slot": "tic", "tic_pattern": "不是.{1,10}而是",
                                    "tic_severity": "high"},
                           instruction="别老写不是而是")

    async def _edit():
        async with async_session() as db:
            db.add(
                KbBaselineOverlay(
                    user_id=seed["uid"], src_key=src_key, action="edit",
                    content="作者改过的说明文字",
                )
            )
            await db.commit()

    _run(_edit())
    data = _get(_client(seed), seed)
    assert [t["pattern"] for t in data["tic_patterns"]] == ["不是.{1,10}而是"]


def test_同题材基线优先于跨题材通用_即使它走instruction兜底():
    """兜底补成员不得打乱题材优先序：role 取同题材那条，不跨组被通用条目抢位。"""
    seed = _run(_seed("校园长篇"))
    _mk(seed, genre="", concept="文风", title="通用身份",
        payload={"slot": "role", "role": "跨题材通用身份"})
    _mk_baseline(seed, genre="校园长篇", concept="文风", slot="role",
                 payload={"slot": "role", "value": "同题材值身份"},
                 instruction="同题材值身份")
    data = _get(_client(seed), seed)
    assert data["role"] == "同题材值身份"


# ── 按题材填文风采纳（kb-adopt）：服务端唯一写入口 ────────────────────────


_STABLE_STYLE = {
    "role": "",
    "rules": [],
    "craft": [],
    "style_samples": [],
    "banned_words": [],
    "tic_patterns": [],
    "_banned_migrated": True,
}


def _seed_style(seed: dict, raw: dict | None = None) -> None:
    from filesystem.db_storage import write_yaml_in_session
    from filesystem.paths import KEY_TO_PATH

    async def _go():
        async with async_session() as db:
            novel = await db.get(Novel, seed["novel_id"])
            await write_yaml_in_session(
                db,
                novel.root_path,
                KEY_TO_PATH["style"],
                dict(_STABLE_STYLE if raw is None else raw),
            )
            await db.commit()

    _run(_go())


def _style_state(seed: dict) -> tuple[dict, int]:
    from filesystem.db_storage import read_yaml_in_session
    from filesystem.paths import KEY_TO_PATH
    from models.project_setting import ProjectSetting

    async def _go():
        async with async_session() as db:
            novel = await db.get(Novel, seed["novel_id"])
            raw = await read_yaml_in_session(
                db, novel.root_path, KEY_TO_PATH["style"]
            )
            row = await db.get(ProjectSetting, (novel.root_path, "style"))
            return raw, int(row.version or 0) if row is not None else 0

    return _run(_go())


def _post_adopt(c: TestClient, seed: dict, body: dict):
    _service.save_local_config({"tier": "pro", "expires_at": "2099-01-01"})
    return c.post(
        f"/api/novels/{seed['novel_id']}/settings/style/kb-adopt", json=body
    )


def test_adopt_写回并返回归一后的权威字段_同值重放不推版本():
    seed = _run(_seed("悬疑"))
    _seed_style(seed)
    c = _client(seed)
    body = {
        "role": "  贴着主角写的第三人称  ",
        "rules": ["  规则一  ", "规则一", "", "规则二"],
        "craft": ["手法一", "手法二", "手法一"],
        "banned": ["与此同时", "与此同时", "ＡＢＣ", " ABC "],
        "tics": [
            {
                "pattern": "不是.{1,10}而是",
                "name": " 不是而是 ",
                "threshold": 4,
                "severity": "high",
                "description": " 改 ",
            },
            {"pattern": "不是.{1,10}而是", "name": "重复", "threshold": 3,
             "severity": "low", "description": ""},
            {"pattern": "(", "name": "坏正则", "threshold": 3,
             "severity": "medium", "description": ""},
        ],
        "styleSamples": ["示范段一", "示范段一", " ", "示范段二"],
    }
    r = _post_adopt(c, seed, body)
    assert r.status_code == 200, r.text
    out = r.json()
    expected_style = {
        "role": "贴着主角写的第三人称",
        "rules": ["规则一", "规则二"],
        "craft": ["手法一", "手法二"],
        "banned": ["与此同时", "ＡＢＣ"],
        "tics": [
            {
                "pattern": "不是.{1,10}而是",
                "name": "不是而是",
                "threshold": 4,
                "severity": "high",
                "description": "改",
            }
        ],
        "styleSamples": ["示范段一", "示范段二"],
    }
    assert out == {
        "ok": True,
        "changed": True,
        "version": 2,
        "style": expected_style,
    }
    raw, version = _style_state(seed)
    assert version == 2
    assert raw["role"] == expected_style["role"]
    assert raw["rules"] == expected_style["rules"]
    assert raw["tic_patterns"] == expected_style["tics"]
    assert raw["_banned_migrated"] is True

    # GET 读到同一权威值，且读路径不再推进版本。
    got = c.get(f"/api/novels/{seed['novel_id']}/settings/style").json()
    assert got["role"] == expected_style["role"]
    assert got["banned_words"] == expected_style["banned"]
    assert got["tic_patterns"] == expected_style["tics"]
    assert got["style_samples"] == expected_style["styleSamples"]
    assert _style_state(seed)[1] == 2

    # 同值重放：changed=false、不写、不推版本；之后真改动再推进一版。
    replay = _post_adopt(c, seed, body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {
        "ok": True,
        "changed": False,
        "version": 2,
        "style": expected_style,
    }
    assert _style_state(seed)[1] == 2

    third = _post_adopt(c, seed, {"role": "新的身份"})
    assert third.status_code == 200, third.text
    assert third.json()["changed"] is True
    assert third.json()["version"] == 3
    assert third.json()["style"]["role"] == "新的身份"
    assert third.json()["style"]["rules"] == ["规则一", "规则二"]
    assert _style_state(seed)[1] == 3

    # 空数组字段＝本次没选，不当成清空；有其它有效字段仍可采纳。
    fourth = _post_adopt(
        c,
        seed,
        {
            "role": "第三版",
            "rules": [],
            "craft": [],
            "banned": [],
            "tics": [],
            "styleSamples": [],
        },
    )
    assert fourth.status_code == 200, fourth.text
    assert fourth.json()["changed"] is True
    assert fourth.json()["version"] == 4
    assert fourth.json()["style"]["role"] == "第三版"
    assert fourth.json()["style"]["rules"] == ["规则一", "规则二"]
    assert fourth.json()["style"]["banned"] == ["与此同时", "ＡＢＣ"]


def test_adopt_非法请求一律400且不改库不推版本():
    seed = _run(_seed("悬疑"))
    _seed_style(seed)
    c = _client(seed)
    bad_bodies = [
        {},
        {"wat": "x"},
        {"role": 12},
        {"role": "   "},
        {"role": None},
        {"rules": "规则一"},
        {"rules": [1]},
        {"rules": []},
        {"rules": ["  "]},
        {"craft": "手法一"},
        {"banned": [None]},
        {"styleSamples": "示范段"},
        {"tics": "x"},
        {"tics": []},
        {"tics": ["不是而是"]},
        {"tics": [{"pattern": ""}]},
        {"tics": [{"pattern": 1}]},
        {"tics": [{"pattern": "a", "extra": 1}]},
        {"tics": [{"pattern": "a", "name": 1}]},
        {"tics": [{"pattern": "a", "severity": 1}]},
        {"tics": [{"pattern": "a", "description": 1}]},
        {"tics": [{"pattern": "a", "threshold": "3"}]},
        {"tics": [{"pattern": "a", "threshold": True}]},
    ]
    for body in bad_bodies:
        r = _post_adopt(c, seed, body)
        assert r.status_code == 400, (body, r.text)
    for body in ([], "不是对象", None):
        _service.save_local_config({"tier": "pro", "expires_at": "2099-01-01"})
        r = c.post(
            f"/api/novels/{seed['novel_id']}/settings/style/kb-adopt",
            json=body,
        )
        assert r.status_code == 400, (body, r.text)
    _service.save_local_config({"tier": "pro", "expires_at": "2099-01-01"})
    no_body = c.post(
        f"/api/novels/{seed['novel_id']}/settings/style/kb-adopt"
    )
    assert no_body.status_code == 400, no_body.text
    raw, version = _style_state(seed)
    assert raw["role"] == ""
    assert version == 1


def test_adopt_同事务先迁移anti_ai旧词和旧键():
    """存量 anti-ai 数据在采纳前先迁入文风并在同一事务提交，不被采纳写覆盖。"""
    from filesystem.db_storage import write_yaml_in_session

    seed = _run(_seed("悬疑"))
    legacy = {
        "role": "旧身份",
        "core_principles": ["旧原则"],
        "banned_words": ["已有词"],
    }
    _seed_style(seed, legacy)

    async def _seed_anti():
        async with async_session() as db:
            novel = await db.get(Novel, seed["novel_id"])
            await write_yaml_in_session(
                db,
                novel.root_path,
                "settings/anti-ai.yaml",
                {
                    "fatigue_words_zh": {"腔调": ["旧AI腔"]},
                    "structural_tic_patterns": [
                        {"pattern": "不是.{1,5}而是", "threshold": 2,
                         "severity": "high"}
                    ],
                },
            )
            await db.commit()

    _run(_seed_anti())
    r = _post_adopt(_client(seed), seed, {"role": " 新身份 "})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["changed"] is True
    assert out["style"]["role"] == "新身份"
    assert out["style"]["rules"] == ["旧原则"]
    assert out["style"]["banned"] == ["已有词", "旧AI腔"]
    assert [t["pattern"] for t in out["style"]["tics"]] == ["不是.{1,5}而是"]
    raw, version = _style_state(seed)
    assert raw["_banned_migrated"] is True
    assert raw["role"] == "新身份"
    assert raw["banned_words"] == ["已有词", "旧AI腔"]
    assert version == out["version"]


def test_adopt_书不存在或不是自己的书404():
    seed = _run(_seed("悬疑"))
    _seed_style(seed)
    c = _client(seed)
    missing = _post_adopt(c, {"novel_id": "no-such-novel"}, {"role": "身份"})
    assert missing.status_code == 404

    other = _run(_seed("悬疑"))
    _seed_style(other)
    foreign = c.post(
        f"/api/novels/{other['novel_id']}/settings/style/kb-adopt",
        json={"role": "身份"},
    )
    assert foreign.status_code == 404
    assert _style_state(other)[0]["role"] == ""
    assert _style_state(other)[1] == 1


def test_adopt_免费或标准档403_kb_official需PRO():
    seed = _run(_seed("悬疑"))
    _seed_style(seed)
    c = _client(seed)
    prev = _service.get_local_config()
    try:
        _service.save_local_config({"tier": "standard", "expires_at": "2099-01-01"})
        r = c.post(
            f"/api/novels/{seed['novel_id']}/settings/style/kb-adopt",
            json={"role": "身份"},
        )
        assert r.status_code == 403, r.text
        detail = r.json()["detail"]
        assert detail["reason"] == "feature_required"
        assert detail["feature"] == "kb-official"
        assert detail["tier_required"] == "pro"
        assert _style_state(seed)[0]["role"] == ""
        assert _style_state(seed)[1] == 1
    finally:
        _service.save_local_config(prev)
