"""AI 分层与题材/简介 AI 端点契约（genre-signup-redesign tasks 6.0/6.1/6.2/7.3）。

覆盖：
- 判定层 `compute_ai_state` 纯函数矩阵（含 R8 删除残留、O-8 存量错配）
- 解析层 `effective_model` / `parse_models` 容错
- 门控层 `require_novel_model`：ready 放行、其余 503 + detail.reason 同枚举、无书 404
- 绑定校验 `set_project_model`：不成对 400、model 不在列表 400、显式 clear 放行
- `GET /novels/{id}/ai-model` 下发 ai_state/effective_model
- 题材字段 AI：归一化（候选 slug 映射 / 自定义文本 / 数值 clamp / 非法 JSON 502 / 非法字段 400）
- 简介 AI：体检归一化兜底、补缺失、润色、起草（c-intro-draft-interview：三问＋三候选/旧单稿包裹/世界锚）、非法 action 400
- 计量：operation 细分 + model 记实际本书模型
"""

import asyncio
import json
import os
import tempfile
import uuid

import pytest
from fastapi.testclient import TestClient

_tmp_db = tempfile.NamedTemporaryFile(suffix="_ai_layers.db", delete=False)  # noqa: SIM115
_tmp_db.close()
_tmp_data_root = tempfile.mkdtemp(prefix="test_ai_layers_")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_data_root

from sqlalchemy import select  # noqa: E402

import auth_local.service as _service  # noqa: E402
from ai_state import compute_ai_state, effective_model, parse_models  # noqa: E402
from auth_local.deps import require_ai_access, require_novel_model  # noqa: E402
from auth_local.middleware import get_current_user  # noqa: E402
from db import Base, async_session, engine, get_db  # noqa: E402
from filesystem.db_storage import write_yaml_in_session  # noqa: E402
from models.api_config import ApiConfig  # noqa: E402
from models.project import Novel  # noqa: E402
from models.project_setting import ProjectSetting  # noqa: E402
from models.token_log import TokenLog  # noqa: E402
from models.user import User  # noqa: E402
from settings import ai_kernel as ai_router  # noqa: E402
from tests.legacy_ai_test_app import app  # noqa: E402

USER_ID = "ai_layers_user"
_CFG_PATH = os.path.join(_tmp_data_root, "config.json")


def _set_member():
    """会员态：ai_state 的 member_required 由门控层前置，本模块测的是模型链路。"""
    from datetime import UTC, datetime, timedelta

    _service.CONFIG_FILE = _CFG_PATH
    expires = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    _service.save_local_config({"tier": "monthly", "expires_at": expires})


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _FakeClient:
    """记录调用参数，返回预设文本。"""

    def __init__(self, text: str = "{}"):
        self.text = text
        self.last_kwargs: dict = {}

    async def chat(self, **kwargs):
        self.last_kwargs = kwargs
        usage = kwargs.get("usage")
        if usage is not None:
            usage["tokens_in"] = 10
            usage["tokens_out"] = 20
        return self.text


@pytest.fixture(scope="session", autouse=True)
def _setup_db():
    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_session() as session:
            session.add(
                User(
                    id=USER_ID,
                    email=f"{USER_ID}@test.com",
                    password_hash="*",
                    display_name=USER_ID,
                )
            )
            await session.commit()

    _run_async(_create())
    yield


async def _override_get_db():
    async with async_session() as session:
        yield session


async def _override_current_user():
    return {"id": USER_ID}


async def _override_true():
    return True


@pytest.fixture(autouse=True)
def _setup_overrides():
    _set_member()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_current_user
    app.dependency_overrides[require_ai_access] = _override_true
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


async def _make_novel(
    ai_config_id: str | None = None, ai_model: str | None = None
) -> str:
    async with async_session() as session:
        novel = Novel(
            user_id=USER_ID,
            name=f"AI分层-{uuid.uuid4().hex[:8]}",
            slug=f"ai-layers-{uuid.uuid4().hex[:8]}",
            root_path=f"{_tmp_data_root}/ai-layers-{uuid.uuid4().hex[:8]}",
            ai_config_id=ai_config_id,
            ai_model=ai_model,
        )
        session.add(novel)
        await session.commit()
        await session.refresh(novel)
        return novel.id


async def _make_config(
    models: list[str] | None = None, key: str = "sk-x", vendor: str = "openai"
) -> str:
    async with async_session() as session:
        cfg = ApiConfig(
            user_id=USER_ID,
            name=f"cfg-{uuid.uuid4().hex[:6]}",
            vendor=vendor,
            api_key=key,
            base_url="https://api.example.com",
            models=json.dumps(models) if models is not None else None,
        )
        session.add(cfg)
        await session.commit()
        await session.refresh(cfg)
        return cfg.id


async def _get_novel(novel_id: str) -> Novel:
    async with async_session() as session:
        return await session.get(Novel, novel_id)


async def _get_config(config_id: str) -> ApiConfig:
    async with async_session() as session:
        return await session.get(ApiConfig, config_id)


# ── 解析层 ─────────────────────────────────────────────────────────────────


class TestParseModels:
    def test_parses_json_text(self):
        assert parse_models('["a","b"]') == ["a", "b"]

    def test_tolerates_none_empty_invalid(self):
        assert parse_models(None) == []
        assert parse_models("") == []
        assert parse_models("{not json") == []
        assert parse_models('{"a":1}') == []
        assert parse_models('[1, null, "x"]') == ["x"]

    def test_effective_model_ignores_blank(self):
        novel = Novel(ai_model="  gpt-4o  ")
        assert effective_model(novel) == "gpt-4o"
        assert effective_model(None) == ""


# ── 判定层矩阵 ─────────────────────────────────────────────────────────────


class TestComputeAiState:
    def test_no_novel_missing_model(self):
        assert compute_ai_state(None, None, True) == "missing_model"

    def test_r8_delete_leftover_invalid(self):
        """删配置后 ai_config_id 空、ai_model 保留 → invalid（不是 missing_model）。"""
        novel = Novel(ai_config_id=None, ai_model="gpt-4o")
        assert compute_ai_state(novel, None, True) == "invalid"

    def test_no_key(self):
        novel = Novel(ai_config_id="c1", ai_model="gpt-4o")
        assert compute_ai_state(novel, None, False) == "no_key"

    def test_missing_model_when_unbound(self):
        novel = Novel(ai_config_id=None, ai_model=None)
        assert compute_ai_state(novel, None, True) == "missing_model"
        novel2 = Novel(ai_config_id="c1", ai_model=None)
        assert compute_ai_state(novel2, None, True) == "missing_model"

    def test_config_deleted_invalid(self):
        novel = Novel(ai_config_id="gone", ai_model="gpt-4o")
        assert compute_ai_state(novel, None, True) == "invalid"

    def test_model_not_in_config_invalid(self):
        """O-8 存量错配：model ∉ config.models 不再报 ready。"""
        novel = Novel(ai_config_id="c1", ai_model="removed-model")
        cfg = ApiConfig(api_key="sk-x", models=json.dumps(["gpt-4o"]))
        assert compute_ai_state(novel, cfg, True) == "invalid"

    def test_empty_models_invalid(self):
        novel = Novel(ai_config_id="c1", ai_model="gpt-4o")
        cfg = ApiConfig(api_key="sk-x", models=None)
        assert compute_ai_state(novel, cfg, True) == "invalid"

    def test_ready(self):
        novel = Novel(ai_config_id="c1", ai_model="gpt-4o")
        cfg = ApiConfig(api_key="sk-x", models=json.dumps(["gpt-4o", "gpt-4o-mini"]))
        assert compute_ai_state(novel, cfg, True) == "ready"

    def test_o9_key_present_but_test_failed_not_ready(self):
        """O-9：Key 非空但最近一次连接测试失败 → no_key（不能误判就绪）。"""
        novel = Novel(ai_config_id="c1", ai_model="gpt-4o")
        cfg = ApiConfig(
            api_key="sk-x",
            models=json.dumps(["gpt-4o"]),
            last_test_status="auth_error",
        )
        assert compute_ai_state(novel, cfg, True) == "no_key"

    def test_no_key_granularity_is_bound_config(self):
        """no_key 粒度＝本书绑定配置级：绑定的配置没 Key 就是 no_key，与用户其他配置无关。"""
        novel = Novel(ai_config_id="c1", ai_model="gpt-4o")
        cfg = ApiConfig(api_key="", models=json.dumps(["gpt-4o"]))
        assert compute_ai_state(novel, cfg, True) == "no_key"


# ── 门控层 require_novel_model ─────────────────────────────────────────────


class TestRequireNovelModel:
    async def _call(self, novel_id: str):
        async with async_session() as session:
            return await require_novel_model(novel_id, {"id": USER_ID}, session)

    def test_ready_passes(self):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        assert _run_async(self._call(nid)) is True

    def test_missing_model_503_reason(self):
        from fastapi import HTTPException

        nid = _run_async(_make_novel(None, None))
        with pytest.raises(HTTPException) as ei:
            _run_async(self._call(nid))
        assert ei.value.status_code == 503
        assert ei.value.detail["reason"] == "missing_model"

    def test_invalid_503_reason(self):
        from fastapi import HTTPException

        gone = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(gone, "gpt-4o"))

        async def _delete_cfg():
            async with async_session() as session:
                row = await session.get(ApiConfig, gone)
                await session.delete(row)
                await session.commit()

        _run_async(_delete_cfg())
        with pytest.raises(HTTPException) as ei:
            _run_async(self._call(nid))
        assert ei.value.status_code == 503
        assert ei.value.detail["reason"] == "invalid"

    def test_unknown_novel_404(self):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as ei:
            _run_async(self._call("nope"))
        assert ei.value.status_code == 404


# ── 绑定校验 ───────────────────────────────────────────────────────────────


class TestModelBinding:
    def test_set_valid_pair(self, client):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel())
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "gpt-4o"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["ai_model"] == "gpt-4o"

    def test_unpaired_rejected_400(self, client):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel())
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model", json={"api_config_id": cid, "model": None}
        )
        assert r.status_code == 400, r.text

    def test_model_not_in_config_400(self, client):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel())
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "not-listed"},
        )
        assert r.status_code == 400, r.text

    def test_empty_models_400(self, client):
        cid = _run_async(_make_config(None))
        nid = _run_async(_make_novel())
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "gpt-4o"},
        )
        assert r.status_code == 400, r.text

    def test_explicit_clear_allowed(self, client):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": None, "model": None},
        )
        assert r.status_code == 200, r.text


# ── ai-model 读端点下发 ai_state ──────────────────────────────────────────


class TestGetAiModel:
    def test_ready_payload(self, client):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        r = client.get(f"/api/v1/novels/{nid}/ai-model")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ai_state"] == "ready"
        assert body["effective_model"] == "gpt-4o"
        assert body["model"] == "gpt-4o"
        assert body["reason"] == "ready"

    def test_missing_model_payload(self, client):
        nid = _run_async(_make_novel())
        body = client.get(f"/api/v1/novels/{nid}/ai-model").json()
        assert body["ai_state"] == "missing_model"


# ── 题材字段 AI ────────────────────────────────────────────────────────────


class TestGenreFieldAi:
    def _novel_ready(self) -> str:
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._seed_story(nid)
        return nid

    def _seed_story(self, novel_id: str) -> None:
        from filesystem.storage import get_storage

        async def _write():
            novel = await _get_novel(novel_id)
            await get_storage().write_yaml(
                novel.root_path, "story.yaml", {"synopsis": "一个凡人逆袭的故事"}
            )

        _run_async(_write())

    def _patch_client(self, monkeypatch, text: str):
        fake = _FakeClient(text)

        async def _get(novel_id):
            return fake

        monkeypatch.setattr(ai_router, "get_ai_client_for_novel", _get)
        return fake

    def test_core_promise_returns_value_and_note(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(
            monkeypatch, '{"value": "以弱破强的痛快", "note": "读者要看弱者翻盘"}'
        )
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/core_promise", json={"title": "书"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["value"] == {"value": "以弱破强的痛快", "note": "读者要看弱者翻盘"}

    def test_forbidden_list_maps_slug_and_custom(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(
            monkeypatch,
            '["no-villain-idiot", {"text": "禁穿越"}, {"tagId": "forbidden:no-foresight"}]',
        )
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/forbidden_list", json={"title": "书"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["value"] == [
            {"tagId": "forbidden:no-villain-idiot"},
            {"text": "禁穿越"},
            {"tagId": "forbidden:no-foresight"},
        ]

    def test_cost_ratio_clamped(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(monkeypatch, '{"value": 42}')
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/cost_ratio", json={"title": "书"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["value"] == 10

    def test_battlefield(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(monkeypatch, '["resources", {"text": "街口那条巷子"}]')
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/battlefield", json={"title": "书"}
        )
        assert r.json()["value"] == [
            {"tagId": "battlefield:resources"},
            {"text": "街口那条巷子"},
        ]

    def test_invalid_json_502(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(monkeypatch, "这不是 JSON")
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/battlefield", json={"title": "书"}
        )
        assert r.status_code == 502, r.text

    def test_unknown_genre_field_400(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(monkeypatch, "{}")
        for field in ("promise_note", "track"):  # track 已随 2026-09-10 退役
            r = client.post(
                f"/api/novels/{nid}/settings/ai/genre/{field}", json={"title": "书"}
            )
            assert r.status_code == 400, (field, r.text)

    def test_usage_records_operation_and_actual_model(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(monkeypatch, '{"value": "x"}')
        client.post(f"/api/novels/{nid}/settings/ai/genre/battlefield", json={"title": "书"})

        async def _rows():
            async with async_session() as session:
                res = await session.execute(
                    select(TokenLog).where(TokenLog.project_id == nid)
                )
                return res.scalars().all()

        rows = _run_async(_rows())
        assert rows and rows[-1].operation == "settings_genre_battlefield"
        assert rows[-1].model == "gpt-4o"

    def test_json_mode_and_temperature_passed(self, client, monkeypatch):
        nid = self._novel_ready()
        fake = self._patch_client(monkeypatch, '{"value": "x"}')
        client.post(f"/api/novels/{nid}/settings/ai/genre/battlefield", json={"title": "书"})
        assert fake.last_kwargs["json_mode"] is True
        assert fake.last_kwargs["temperature"] <= 0.3
        assert fake.last_kwargs["max_tokens"] >= 2048

    def test_empty_synopsis_still_generates(self, client, monkeypatch):
        """c-genre-first-order：题材升第一格后新书简介恒空——不再 400，
        空简介声明进提示词，AI 仅凭题材+书名出候选。"""
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))  # 不 seed story.yaml → 简介为空
        fake = self._patch_client(monkeypatch, '{"value": "以弱破强的痛快", "note": "n"}')
        r = client.post(
            f"/api/novels/{nid}/settings/ai/genre/core_promise", json={"title": "书"}
        )
        assert r.status_code == 200, r.text
        prompt = fake.last_kwargs["messages"][0]["content"] + (fake.last_kwargs.get("system") or "")
        assert "作者还没写简介" in prompt


# ── 简介 AI ────────────────────────────────────────────────────────────────


class TestIntroAi:
    def _novel_ready(self) -> str:
        cid = _run_async(_make_config(["gpt-4o"]))
        return _run_async(_make_novel(cid, "gpt-4o"))

    def _patch_client(self, monkeypatch, text: str):
        fake = _FakeClient(text)

        async def _get(novel_id):
            return fake

        monkeypatch.setattr(ai_router, "get_ai_client_for_novel", _get)
        return fake

    def test_unknown_action_400(self, client):
        nid = self._novel_ready()
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/nope",
            json={"title": "书", "content": "内容"},
        )
        assert r.status_code == 400, r.text

    def test_empty_content_400(self, client):
        nid = self._novel_ready()
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/introspect",
            json={"title": "书", "content": "   "},
        )
        assert r.status_code == 400, r.text

    def test_introspect_normalizes_names_status_verdict(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(
            monkeypatch,
            json.dumps(
                {
                    "six_segments": [
                        {"name": "主角身份", "status": "ok", "excerpt": "外门杂徒"},
                        {"name": "瞎编的段名", "status": "weird"},
                    ],
                    "taboo": {"hits": [{"rule": "结局剧透", "excerpts": ["他最后死了"]}]},
                    "verdict": "unknown",
                },
                ensure_ascii=False,
            ),
        )
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/introspect",
            json={"title": "书", "content": "内容"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert [s["name"] for s in body["six_segments"]] == [
            "主角身份",
            "本来的生活",
            "突发状况",
            "必须面对的矛盾",
            "不做的后果",
            "做了的可能结局",
        ]
        assert body["six_segments"][0]["status"] == "ok"
        assert body["six_segments"][1]["status"] == "missing"
        assert body["taboo"]["hits"][0]["rule"] == "剧透"  # 归一化到白名单
        assert body["verdict"] in ("strong", "ok", "weak")

    def test_fill_returns_missing_candidates(self, client, monkeypatch):
        nid = self._novel_ready()
        self._patch_client(
            monkeypatch,
            json.dumps(
                {"missing": [{"name": "不做的后果", "candidate": "三个月后丹田枯竭。"}]},
                ensure_ascii=False,
            ),
        )
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/fill",
            json={"title": "书", "content": "内容", "missing_segments": ["不做的后果"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["missing"][0]["name"] == "不做的后果"
        assert r.json()["act"] == "insert"

    def test_polish_returns_before_after(self, client, monkeypatch):
        nid = self._novel_ready()
        fake = self._patch_client(
            monkeypatch,
            json.dumps({"original": "原文", "polished": "改后"}, ensure_ascii=False),
        )
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/polish",
            json={"title": "书", "content": "原文"},
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"original": "原文", "polished": "改后", "act": "replace"}
        # 长文生成类：temperature 0.7（与 JSON 判定类区分）
        assert fake.last_kwargs["temperature"] == 0.7


class TestIntroSynopsisAdopt:
    """面板 AI 简介采纳：服务端唯一写入口，不调模型；幂等/校验/越权。"""

    def _novel(self) -> str:
        cid = _run_async(_make_config(["gpt-4o"]))
        return _run_async(_make_novel(cid, "gpt-4o"))

    def _seed_story(self, nid: str, synopsis: str = "旧简介") -> None:
        async def _write() -> None:
            async with async_session() as session:
                novel = await session.get(Novel, nid)
                await write_yaml_in_session(
                    session,
                    novel.root_path,
                    "story.yaml",
                    {"synopsis": synopsis, "genre": "悬疑"},
                )
                await session.commit()

        _run_async(_write())

    def _story_state(self, nid: str) -> tuple[dict, int]:
        async def _read() -> tuple[dict, int]:
            async with async_session() as session:
                novel = await session.get(Novel, nid)
                row = await session.get(ProjectSetting, (novel.root_path, "story"))
                return json.loads(row.content), int(row.version)

        return _run_async(_read())

    def _adopt(self, client, nid: str, value):
        return client.post(
            f"/api/novels/{nid}/settings/ai/intro/adopt",
            json={"value": value},
        )

    def test_adopt_writes_once_bumps_version_and_never_calls_model(
        self, client, monkeypatch
    ):
        nid = self._novel()
        self._seed_story(nid, "旧简介")

        async def _no_model(_novel_id):
            raise AssertionError("adopt must not call the model")

        monkeypatch.setattr(ai_router, "get_ai_client_for_novel", _no_model)
        r = self._adopt(client, nid, "  新简介  ")
        assert r.status_code == 200, r.text
        assert r.json() == {
            "ok": True,
            "value": "新简介",
            "before": "旧简介",
            "version": 2,
            "changed": True,
        }
        story, version = self._story_state(nid)
        assert story["synopsis"] == "新简介"
        assert story["genre"] == "悬疑"  # 只改 synopsis，不覆盖同文件其它键
        assert version == 2
        assert client.get(f"/api/novels/{nid}/story").json()["synopsis"] == "新简介"

    def test_adopt_same_value_replay_is_idempotent(self, client):
        nid = self._novel()
        self._seed_story(nid, "旧简介")

        first = self._adopt(client, nid, "新简介")
        assert first.status_code == 200, first.text
        assert first.json()["changed"] is True
        assert first.json()["version"] == 2

        replay = self._adopt(client, nid, "新简介")
        assert replay.status_code == 200, replay.text
        assert replay.json() == {
            "ok": True,
            "value": "新简介",
            "before": "新简介",
            "version": 2,
            "changed": False,
        }
        story, version = self._story_state(nid)
        assert story["synopsis"] == "新简介"
        assert version == 2

        third = self._adopt(client, nid, "第三版")
        assert third.status_code == 200, third.text
        assert third.json()["changed"] is True
        assert third.json()["version"] == 3
        assert self._story_state(nid)[1] == 3

    def test_adopt_rejects_empty_and_overlong_without_writing(self, client):
        nid = self._novel()
        self._seed_story(nid, "旧简介")
        payloads = (
            {"value": ""},
            {"value": "   "},
            {},
            {"value": None},
            {"value": 12},
            {"value": "字" * 501},
        )
        for payload in payloads:
            r = client.post(
                f"/api/novels/{nid}/settings/ai/intro/adopt", json=payload
            )
            assert r.status_code == 400, (payload, r.text)
        story, version = self._story_state(nid)
        assert story["synopsis"] == "旧简介"
        assert version == 1

    def test_adopt_accepts_exact_max_length(self, client):
        nid = self._novel()
        self._seed_story(nid, "旧简介")
        value = "字" * 500
        r = self._adopt(client, nid, value)
        assert r.status_code == 200, r.text
        assert r.json()["value"] == value
        assert r.json()["changed"] is True

    def test_adopt_other_users_or_missing_novel_is_404(self, client):
        nid = self._novel()
        self._seed_story(nid, "旧简介")

        async def _make_foreign() -> str:
            async with async_session() as session:
                novel = Novel(
                    user_id="someone_else",
                    name="别人的书",
                    slug=f"foreign-{uuid.uuid4().hex[:8]}",
                    root_path=f"{_tmp_data_root}/foreign-{uuid.uuid4().hex[:8]}",
                )
                session.add(novel)
                await session.commit()
                await session.refresh(novel)
                return novel.id

        foreign_id = _run_async(_make_foreign())
        r = self._adopt(client, foreign_id, "别人的简介")
        assert r.status_code == 404, r.text
        r = self._adopt(client, "does-not-exist", "简介")
        assert r.status_code == 404, r.text
        story, version = self._story_state(nid)
        assert story["synopsis"] == "旧简介"
        assert version == 1


class TestIntroDraft:
    """c-intro-draft-interview：起草＝三问＋三候选——空简介放行、注入题材五格与作者补充、
    不吃已有文本、旧单稿契约平滑包裹。"""

    def _patch_client(self, monkeypatch, text: str):
        fake = _FakeClient(text)

        async def _get(novel_id):
            return fake

        monkeypatch.setattr(ai_router, "get_ai_client_for_novel", _get)
        return fake

    def _seed_genre(self, novel_id: str) -> None:
        """story.yaml 题材目录＋五格全填（preset id 与自定义文本混合）。"""
        from filesystem.storage import get_storage
        from genres.novel_genre_service import ensure_seed_genre_vocab, put_novel_genre

        async def _write():
            await ensure_seed_genre_vocab()
            novel = await _get_novel(novel_id)
            await get_storage().write_yaml(
                novel.root_path,
                "story.yaml",
                {"genre": "现实题材", "sub_genre": "市井生存"},
            )
            async with async_session() as session:
                await put_novel_genre(
                    session,
                    novel_id,
                    {
                        "core_promise": "小人物一分一分把钱挣回来",
                        "cost_ratio": 7,
                        "forbidden_list": [
                            {"tagId": "forbidden:no-free-powerup"},
                            {"text": "禁穿越"},
                        ],
                        "battlefield": ["battlefield:resources", "街口那条巷子"],
                    },
                )

        _run_async(_write())

    def _prompt_of(self, fake: _FakeClient) -> str:
        return (fake.last_kwargs.get("system") or "") + fake.last_kwargs["messages"][0]["content"]

    @staticmethod
    def _three(payload: str = "草稿") -> str:
        return json.dumps(
            {
                "candidates": [
                    {"label": f"核{i + 1}", "synopsis": f"{payload}{i + 1}"}
                    for i in range(3)
                ]
            },
            ensure_ascii=False,
        )

    def test_draft_empty_content_allowed(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))  # 无 story.yaml、无五格
        fake = self._patch_client(monkeypatch, self._three())
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["act"] == "replace"
        assert [(c["label"], c["synopsis"]) for c in body["candidates"]] == [
            ("核1", "草稿1"),
            ("核2", "草稿2"),
            ("核3", "草稿3"),
        ]
        prompt = self._prompt_of(fake)
        # 题材＋五格全未填：占位声明进提示词（题材目录解读走另一兜底文案）
        assert prompt.count("（作者还没填）") >= 5
        # 三问跳过时不误报作者补充（走「跳过了」占位）
        assert prompt.count("（作者跳过了，按题材典型盘）") == 3
        # 三候选要拉开差异：temperature 0.9
        assert fake.last_kwargs["temperature"] == 0.9

    def test_draft_injects_genre_and_ignores_content(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._seed_genre(nid)
        fake = self._patch_client(monkeypatch, self._three())
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "长夜灯", "content": "这是不该被喂给模型的旧简介"},
        )
        assert r.status_code == 200, r.text
        prompt = self._prompt_of(fake)
        assert "现实题材（市井生存）" in prompt  # 题材目录标签
        assert "小人物一分一分把钱挣回来" in prompt  # 核心承诺原文
        assert "禁白捡神器" in prompt and "禁穿越" in prompt  # preset id 译回标签＋自定义文本
        assert "越大越虐）：7" in prompt  # 吃苦指数
        assert "抢资源" in prompt and "街口那条巷子" in prompt  # 战场同上
        assert "旧简介" not in prompt  # 起草不吃已有文本

    def test_draft_passes_answers_into_prompt(self, client, monkeypatch):
        """三问答案（c-intro-draft-interview）：填了就进提示词，且为空时走占位。"""
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        fake = self._patch_client(monkeypatch, self._three())
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={
                "title": "书",
                "content": "",
                "answers": {
                    "protagonist": "守卫队新兵，只想在兵营混口饭吃",
                    "taste": "每一步都在替全城人挡夜里的东西",
                    "musts": "必须保留钟楼；不写神器",
                },
            },
        )
        assert r.status_code == 200, r.text
        prompt = self._prompt_of(fake)
        assert "守卫队新兵，只想在兵营混口饭吃" in prompt
        assert "每一步都在替全城人挡夜里的东西" in prompt
        assert "必须保留钟楼；不写神器" in prompt
        assert "（作者跳过了，按题材典型盘）" not in prompt

    def test_draft_injects_parent_theme_world_anchor(self, client, monkeypatch):
        """世界体系锚：大类解读（世界定义）＋子类基调都要进提示词——只给基调会让模型
        拿书名/示例凑世界观（西式奇幻起草出中式乡土意象的实锤病灶）。"""
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))

        async def _seed():
            from filesystem.storage import get_storage

            novel = await _get_novel(nid)
            await get_storage().write_yaml(
                novel.root_path, "story.yaml", {"genre": "西式奇幻", "sub_genre": "黑暗奇幻"}
            )

        _run_async(_seed())
        fake = self._patch_client(monkeypatch, self._three())
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "我在夜晚打吸血鬼", "content": ""},
        )
        assert r.status_code == 200, r.text
        prompt = self._prompt_of(fake)
        assert "剑与魔法、种族与神系的西方幻想世界" in prompt  # 大类 desc（世界名词来源）
        assert "（基调：世界本就残酷" in prompt  # 子类基调拼在同一行

    def test_draft_prefers_promise_note_over_short_tag(self, client, monkeypatch):
        """02 主输入＝作者写的那句 promise_note（core_promise 只是短标签、不单独设输入框）：
        原句优先注入，不得误报「作者还没填」。"""
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))

        async def _seed():
            from filesystem.storage import get_storage
            from genres.novel_genre_service import put_novel_genre

            novel = await _get_novel(nid)
            await get_storage().write_yaml(novel.root_path, "story.yaml", {"genre": "现实题材"})
            async with async_session() as session:
                await put_novel_genre(
                    session, nid, {"promise_note": "小人物一分一分把钱挣回来"}
                )

        _run_async(_seed())
        fake = self._patch_client(monkeypatch, self._three())
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 200, r.text
        prompt = self._prompt_of(fake)
        assert "小人物一分一分把钱挣回来" in prompt  # 作者原句进了看点行
        assert "核心承诺（主要看点）：（作者还没填）" not in prompt  # 不得误报未填

    def test_draft_clamped_to_500(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._patch_client(monkeypatch, self._three("长" * 600))
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 200, r.text
        assert [len(c["synopsis"]) for c in r.json()["candidates"]] == [500, 500, 500]

    def test_draft_legacy_single_shape_wrapped(self, client, monkeypatch):
        """旧版模板只回 {"synopsis"}（当前线上包可能还是 v3）→ 包成 1 条候选，平滑降级。"""
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._patch_client(monkeypatch, json.dumps({"synopsis": "单稿"}, ensure_ascii=False))
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 200, r.text
        assert r.json()["candidates"] == [{"label": "候选 1", "synopsis": "单稿"}]

    def test_draft_empty_candidates_502(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._patch_client(monkeypatch, '{"candidates": []}')
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 502, r.text

    def test_draft_invalid_json_502(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._patch_client(monkeypatch, "不是 JSON")
        r = client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft",
            json={"title": "书", "content": ""},
        )
        assert r.status_code == 502, r.text

    def test_draft_usage_records_operation(self, client, monkeypatch):
        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel(cid, "gpt-4o"))
        self._patch_client(monkeypatch, self._three())
        client.post(
            f"/api/novels/{nid}/settings/ai/intro/draft", json={"title": "书", "content": ""}
        )

        async def _rows():
            async with async_session() as session:
                res = await session.execute(select(TokenLog).where(TokenLog.project_id == nid))
                return res.scalars().all()

        rows = _run_async(_rows())
        assert rows and rows[-1].operation == "settings_intro_draft"
        assert rows[-1].model == "gpt-4o"


# ── 幂等（9.2.13）──────────────────────────────────────────────────────────


class TestSetModelIdempotency:
    def test_same_pair_twice_no_duplicate_audit(self, client):
        from models.audit_log import ProjectModelAuditLog

        cid = _run_async(_make_config(["gpt-4o"]))
        nid = _run_async(_make_novel())
        payload = {"api_config_id": cid, "model": "gpt-4o"}
        for _ in range(2):
            r = client.put(f"/api/v1/novels/{nid}/ai-model", json=payload)
            assert r.status_code == 200, r.text

        async def _count():
            async with async_session() as session:
                res = await session.execute(
                    select(ProjectModelAuditLog).where(
                        ProjectModelAuditLog.project_id == nid
                    )
                )
                return len(res.scalars().all())

        assert _run_async(_count()) == 1

    def test_different_model_writes_audit(self, client):
        from models.audit_log import ProjectModelAuditLog

        cid = _run_async(_make_config(["gpt-4o", "gpt-4o-mini"]))
        nid = _run_async(_make_novel())
        client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "gpt-4o"},
        )
        client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "gpt-4o-mini"},
        )

        async def _count():
            async with async_session() as session:
                res = await session.execute(
                    select(ProjectModelAuditLog).where(
                        ProjectModelAuditLog.project_id == nid
                    )
                )
                return len(res.scalars().all())

        assert _run_async(_count()) == 2


# ── 手动补模型（供应商不提供 /models 列表时的出口）───────────────────────────


class TestManualModels:
    def test_put_models_writes_json_text(self, client):
        cid = _run_async(_make_config(None))
        r = client.put(
            f"/api/v1/api-configs/{cid}",
            json={"models": ["deepseek-chat", " deepseek-chat ", "deepseek-reasoner"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["models"] == ["deepseek-chat", "deepseek-reasoner"]
        # 落库是 JSON 文本（列是 Text），且判定层能解析
        cfg = _run_async(_get_config(cid))
        assert json.loads(cfg.models) == ["deepseek-chat", "deepseek-reasoner"]

    def test_manual_models_enable_binding(self, client):
        """补完模型后即可绑定本书（原本空列表会 400）。"""
        cid = _run_async(_make_config(None))
        nid = _run_async(_make_novel())
        r = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "deepseek-chat"},
        )
        assert r.status_code == 400, r.text  # 空列表先拒

        client.put(f"/api/v1/api-configs/{cid}", json={"models": ["deepseek-chat"]})
        r2 = client.put(
            f"/api/v1/novels/{nid}/ai-model",
            json={"api_config_id": cid, "model": "deepseek-chat"},
        )
        assert r2.status_code == 200, r2.text

    def test_models_over_limit_rejected(self, client):
        # c-model-list-cap-300：手动路径超限阈值随上限抬至 300
        cid = _run_async(_make_config(None))
        r = client.put(
            f"/api/v1/api-configs/{cid}",
            json={"models": [f"m{i}" for i in range(301)]},
        )
        assert r.status_code == 422, r.text


# ── 「端点不提供 /models」的候选兜底（anthropic 兼容端点常见）──────────────


class TestModelCandidates:
    def test_candidates_endpoint_returns_vendor_list(self, client):
        cid = _run_async(_make_config(None, vendor="deepseek"))
        r = client.get(f"/api/v1/api-configs/{cid}/model-candidates")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["candidates"] == [
            "deepseek-flash",
            "deepseek-v4-pro",
        ]
        assert "不提供模型列表" in body["note"]

    def test_candidates_unknown_vendor_empty(self, client):
        cid = _run_async(_make_config(None))
        # 默认 vendor 是 openai → 无候选（有 /models 的 vendor 不需要兜底）
        assert client.get(f"/api/v1/api-configs/{cid}/model-candidates").json()[
            "candidates"
        ] == []

    def test_candidates_missing_config_404(self, client):
        r = client.get("/api/v1/api-configs/nope/model-candidates")
        assert r.status_code == 404

    def test_anthropic_404_fallback_carries_candidates(self, monkeypatch):
        """anthropic 端点 /models 404 → 降级探活成功时带候选与说明（不写库）。"""
        from api_configs import connection as conn

        class _Resp:
            def __init__(self, code, payload=None):
                self.status_code = code
                self._payload = payload or {}
                self.text = ""
                # 真 httpx.Response 恒有 headers（连接判据「200 必须是 API JSON」读它）
                self.headers = {"content-type": "application/json"}

            def json(self):
                return self._payload

        calls: list[tuple[str, str]] = []

        class _Client:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, url, headers=None):
                calls.append(("GET", url))
                return _Resp(404)

            async def post(self, url, headers=None, json=None):
                calls.append(("POST", url))
                # 降级探针＝「你好」最小生成：需回格式正确的回复才算通（2026-10-05 拍板）
                return _Resp(200, {"content": [{"type": "text", "text": "你好！"}]})

        monkeypatch.setattr(conn.httpx, "AsyncClient", _Client)
        out = _run_async(
            conn.test_connection("deepseek", "sk-x", "https://api.deepseek.com/anthropic", "anthropic")
        )
        assert out["ok"] is True
        assert out["models"] == []
        assert out["candidates"][0] == "deepseek-flash"
        assert "不提供模型列表" in out["note"]
        assert calls[0][1].endswith("/v1/models") and calls[1][1].endswith("/v1/messages")


# ── 本地库瞬时 I/O 错误 → 503 storage_busy（不裸 500）──────────────────────


class TestStorageBusyHandler:
    def test_disk_io_error_maps_to_503(self):
        import asyncio
        import json as _json

        from sqlalchemy.exc import OperationalError

        from main import _storage_busy_handler

        exc = OperationalError("SELECT 1", {}, Exception("disk I/O error"))
        resp = asyncio.run(_storage_busy_handler(None, exc))
        assert resp.status_code == 503
        body = _json.loads(resp.body)
        assert body["detail"]["reason"] == "storage_busy"
        assert "暂时不可读" in body["detail"]["message"]

    def test_locked_also_maps(self):
        import asyncio

        from sqlalchemy.exc import OperationalError

        from main import _storage_busy_handler

        exc = OperationalError("SELECT 1", {}, Exception("database is locked"))
        resp = asyncio.run(_storage_busy_handler(None, exc))
        assert resp.status_code == 503

    def test_other_operational_error_reraises(self):
        import asyncio

        import pytest
        from sqlalchemy.exc import OperationalError

        from main import _storage_busy_handler

        exc = OperationalError("SELECT 1", {}, Exception("no such table: x"))
        with pytest.raises(OperationalError):
            asyncio.run(_storage_busy_handler(None, exc))


# ── 本地 config.json 读写健壮性（外部写入撞读 → 不 500）─────────────────────


class TestLocalConfigRobustness:
    def test_partial_json_without_cache_returns_empty(self, tmp_path, monkeypatch):
        """首次读到半截（没有任何上次好值）→ 空配置，不 500。"""
        import auth_local.service as svc

        svc._reset_config_cache()
        cfg = tmp_path / "fresh-config.json"
        cfg.write_text('{"token": "abc", "username": "x"', encoding="utf-8")  # 半截
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        assert svc.get_local_config() == {}

    def test_partial_json_keeps_last_good(self, tmp_path, monkeypatch):
        """外部正在写（半截）时保留**上一次好值**——不把已登录用户降级成未登录。"""
        import auth_local.service as svc

        svc._reset_config_cache()
        cfg = tmp_path / "cfg.json"
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(svc, "CONFIG_DIR", str(tmp_path))
        svc.save_local_config({"token": "good", "tier": "pro"})
        cfg.write_text('{"token": "good", "tier": "pr', encoding="utf-8")  # 外部半截
        assert svc.get_local_config()["token"] == "good"

    def test_cache_avoids_reread(self, tmp_path, monkeypatch):
        """热路径读内存：连续两次读只解析一次文件。"""
        import json as _json

        import auth_local.service as svc

        svc._reset_config_cache()
        cfg = tmp_path / "c.json"
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(svc, "CONFIG_DIR", str(tmp_path))
        svc.save_local_config({"token": "t", "tier": "pro"})

        calls = {"n": 0}
        real_load = _json.load

        def counting_load(fp, *a, **kw):
            calls["n"] += 1
            return real_load(fp, *a, **kw)

        monkeypatch.setattr(svc.json, "load", counting_load)
        for _ in range(5):
            assert svc.get_local_config()["token"] == "t"
        assert calls["n"] == 0  # 全程命中缓存，未解析文件

    def test_external_change_invalidates_cache(self, tmp_path, monkeypatch):
        """外部改动（备份还原/手改/e2e 注入）→ 签名失效后重读生效。"""
        import auth_local.service as svc

        svc._reset_config_cache()
        cfg = tmp_path / "ext.json"
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(svc, "CONFIG_DIR", str(tmp_path))
        svc.save_local_config({"token": "old"})
        cfg.write_text('{"token": "e2e-injected", "tier": "trial"}', encoding="utf-8")
        assert svc.get_local_config()["token"] == "e2e-injected"

    def test_returned_dict_is_copy(self, tmp_path, monkeypatch):
        """返回副本：调用方随手改不污染缓存。"""
        import auth_local.service as svc

        svc._reset_config_cache()
        cfg = tmp_path / "cp.json"
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(svc, "CONFIG_DIR", str(tmp_path))
        svc.save_local_config({"token": "t"})
        leaked = svc.get_local_config()
        leaked["token"] = "tampered"
        assert svc.get_local_config()["token"] == "t"

    def test_save_is_atomic(self, tmp_path, monkeypatch):
        """写盘后不应残留 .tmp；中途崩溃也不会让读方看到半截。"""
        import auth_local.service as svc

        cfg = tmp_path / "config.json"
        monkeypatch.setattr(svc, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(svc, "CONFIG_DIR", str(tmp_path))
        svc.save_local_config({"token": "t", "tier": "pro"})
        assert cfg.exists() and not (tmp_path / "config.json.tmp").exists()
        assert svc.get_local_config()["token"] == "t"


# ── 体检「标题对照」归一化（D21）───────────────────────────────────────────


class TestTitleCheckNormalization:
    def _introspect(self, monkeypatch, raw: dict):
        import json as _json

        import settings.ai_kernel as ar

        fake = _FakeClient(_json.dumps(raw, ensure_ascii=False))

        async def _get(novel_id):
            return fake

        monkeypatch.setattr(ar, "get_ai_client_for_novel", _get)
        return ar._normalize_introspect(raw)

    def test_three_fits_passthrough(self):
        import settings.ai_kernel as ar

        for fit in ("ok", "mismatch", "generic"):
            out = ar._normalize_introspect(
                {
                    "six_segments": [],
                    "taboo": {"hits": []},
                    "title_check": {"fit": fit, "note": "n", "suggestions": ["候选A"]},
                    "verdict": "ok",
                }
            )
            assert out["title_check"]["fit"] == fit
            # ok 时不带候选（无从建议）
            assert out["title_check"]["suggestions"] == ([] if fit == "ok" else ["候选A"])

    def test_invalid_fit_dropped(self):
        import settings.ai_kernel as ar

        out = ar._normalize_introspect(
            {"six_segments": [], "taboo": {"hits": []},
             "title_check": {"fit": "weird", "note": "n", "suggestions": []}, "verdict": "ok"}
        )
        assert "title_check" not in out  # 不得补 ok

    def test_missing_title_check_dropped(self):
        import settings.ai_kernel as ar

        out = ar._normalize_introspect(
            {"six_segments": [], "taboo": {"hits": []}, "verdict": "ok"}
        )
        assert "title_check" not in out

    def test_suggestions_clamped(self):
        import settings.ai_kernel as ar

        out = ar._normalize_introspect(
            {"six_segments": [], "taboo": {"hits": []}, "verdict": "weak",
             "title_check": {"fit": "generic", "note": "x",
                             "suggestions": ["一", "二", "三", "四", "五"]}}
        )
        s = out["title_check"]["suggestions"]
        assert len(s) == 3  # ≤3 条

    def test_suggestion_length_clamped(self):
        import settings.ai_kernel as ar

        out = ar._normalize_introspect(
            {"six_segments": [], "taboo": {"hits": []}, "verdict": "weak",
             "title_check": {"fit": "mismatch", "note": "x", "suggestions": ["字" * 30]}}
        )
        assert len(out["title_check"]["suggestions"][0]) == 16

    def test_verdict_unchanged_by_title_check(self):
        """verdict 只看六段 + 禁忌：标题不符也照原判（独立提示行）。"""
        import settings.ai_kernel as ar

        out = ar._normalize_introspect(
            {"six_segments": [], "taboo": {"hits": []}, "verdict": "strong",
             "title_check": {"fit": "mismatch", "note": "不符", "suggestions": ["新名"]}}
        )
        assert out["verdict"] == "strong"


class TestJudgeChatUsageAccumulation:
    """重试的两次尝试都要记账（首次失败也烧钱，不能被覆盖）。"""

    def test_retry_accumulates_both_attempts(self):
        from settings.ai_kernel import _judge_chat

        class _C:
            def __init__(self):
                self.n = 0

            async def chat(self, usage=None, **kw):
                self.n += 1
                if self.n == 1:
                    # 首次：烧了 token 但只回思考（空文本）
                    if usage is not None:
                        usage["tokens_in"] = 900
                        usage["tokens_out"] = 1200
                    raise ValueError("模型未返回文本内容（返回块：['thinking']），请重试")
                if usage is not None:
                    usage["tokens_in"] = 150
                    usage["tokens_out"] = 400
                return '{"missing": []}'

        c = _C()
        usage: dict = {}
        out = _run_async(_judge_chat(c, model="haiku", system="", messages=[], usage=usage))
        assert out == '{"missing": []}'
        assert usage["tokens_in"] == 900 + 150  # 两次都算
        assert usage["tokens_out"] == 1200 + 400

    def test_single_attempt_unchanged(self):
        from settings.ai_kernel import _judge_chat

        class _C:
            async def chat(self, usage=None, **kw):
                if usage is not None:
                    usage["tokens_in"] = 700
                    usage["tokens_out"] = 300
                return "{}"

        usage: dict = {}
        _run_async(_judge_chat(_C(), model="haiku", system="", messages=[], usage=usage))
        assert usage["tokens_in"] == 700 and usage["tokens_out"] == 300

    def test_other_error_flushes_usage(self):
        """非空响应类错误：已烧的 token 也要记账后再抛。"""
        from settings.ai_kernel import _judge_chat

        class _C:
            async def chat(self, usage=None, **kw):
                if usage is not None:
                    usage["tokens_in"] = 500
                    usage["tokens_out"] = 50
                raise ValueError("连接超时")

        usage: dict = {}
        with pytest.raises(ValueError, match="连接超时"):
            _run_async(_judge_chat(_C(), model="haiku", system="", messages=[], usage=usage))
        assert usage["tokens_in"] == 500

    def test_two_empty_attempts_accumulate_then_raise(self):
        from settings.ai_kernel import _judge_chat

        class _C:
            async def chat(self, usage=None, **kw):
                if usage is not None:
                    usage["tokens_in"] = 800
                    usage["tokens_out"] = 900
                raise ValueError("模型未返回文本内容，请重试")

        usage: dict = {}
        with pytest.raises(ValueError, match="模型未返回文本内容"):
            _run_async(_judge_chat(_C(), model="haiku", system="", messages=[], usage=usage))
        assert usage["tokens_in"] == 1600  # 两次都算
