"""AI 客户端超时纪律 + 失败记账（ai-client-timeout-and-usage-accounting）。

- AIClient 构造必须显式传 timeout/max_retries（不依赖 SDK 默认 600s×重试）
- 网络层失败（超时/连接不通）归一为 AITimeoutError；其余异常原样透传
- _judge_chat 任何退出路径都把累计用量回填调用方（finally 单点）
- record_usage(force=True) 允许零 token 的失败记录落库
- 端点失败路径落 `*_fail` 记录；成功零 token 仍不落库
"""

import asyncio
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import ai_client as ai_client_module
from ai_client import AIClient, AITimeoutError

_BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _KwargsCapture:
    """记录构造 kwargs 的 fake SDK 根。"""

    def __init__(self):
        self.init_kwargs: dict = {}


class _FakeOpenAICapture(_KwargsCapture):
    def __init__(self, **kwargs):
        super().__init__()
        self.init_kwargs = kwargs
        self.chat = type("Chat", (), {"completions": type("C", (), {"create": staticmethod(lambda **kw: (_ for _ in ()).throw(AssertionError("not called")))})()})()


class _FakeAnthropicCapture(_KwargsCapture):
    def __init__(self, **kwargs):
        super().__init__()
        self.init_kwargs = kwargs
        self.messages = type("Messages", (), {"create": staticmethod(lambda **kw: (_ for _ in ()).throw(AssertionError("not called")))})()


class TestTimeoutInjection:
    def test_openai_constructor_gets_timeout_and_retries(self, monkeypatch):
        monkeypatch.setattr(ai_client_module, "AsyncOpenAI", _FakeOpenAICapture)
        c = AIClient(api_key="sk-x", base_url="https://api.example.com/v1", model="m")
        kw = c._client.init_kwargs
        assert kw["max_retries"] == 1
        # 交出去的必须是 SDK 自家的 Timeout：httpx.Timeout 会被真 SDK 拒收（httpx2 迁移）
        assert not isinstance(kw["timeout"], httpx.Timeout)
        assert isinstance(kw["timeout"], ai_client_module.OpenAITimeout)
        assert kw["timeout"].read == 90.0

    def test_anthropic_constructor_gets_timeout_and_retries(self, monkeypatch):
        monkeypatch.setattr(ai_client_module, "AsyncAnthropic", _FakeAnthropicCapture)
        c = AIClient(
            api_key="sk-x", base_url="https://x/anthropic",
            model="m", api_format="anthropic",
        )
        kw = c._client.init_kwargs
        assert kw["max_retries"] == 1
        assert not isinstance(kw["timeout"], httpx.Timeout)
        assert isinstance(kw["timeout"], ai_client_module.AnthropicTimeout)
        assert kw["timeout"].read == 90.0

    def test_custom_timeout_overrides_default(self, monkeypatch):
        monkeypatch.setattr(ai_client_module, "AsyncOpenAI", _FakeOpenAICapture)
        custom = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
        c = AIClient(api_key="sk-x", timeout=custom, max_retries=0)
        passed = c._client.init_kwargs["timeout"]
        assert c._client.init_kwargs["max_retries"] == 0
        # 逐相位换算：自定义口径原样保留，只换 SDK 认的类（不是同一个对象）
        assert (passed.connect, passed.read, passed.write, passed.pool) == (
            5.0, 10.0, 5.0, 5.0,
        )


class _TimeoutRaisingOpenAI:
    """create 抛网络异常的 fake（chat.completions 与 messages 双分支）。"""

    def __init__(self, exc, **kwargs):
        self._exc = exc

        class _Completions:
            @staticmethod
            async def create(**kw):
                raise self._exc

        class _Messages:
            @staticmethod
            async def create(**kw):
                raise self._exc

        self.chat = type("Chat", (), {"completions": _Completions()})()
        self.messages = _Messages()


class TestAITimeoutError:
    def test_openai_timeout_normalized(self, monkeypatch):
        exc = ai_client_module.OpenAITimeoutError("timed out")
        monkeypatch.setattr(ai_client_module, "AsyncOpenAI", lambda **kw: _TimeoutRaisingOpenAI(exc))
        c = AIClient(api_key="sk-x", model="m")
        with pytest.raises(AITimeoutError):
            _run_async(c.chat(model="haiku", system="", messages=[]))

    def test_anthropic_timeout_normalized(self, monkeypatch):
        exc = ai_client_module.AnthropicConnectionError("conn refused")
        monkeypatch.setattr(ai_client_module, "AsyncAnthropic", lambda **kw: _TimeoutRaisingOpenAI(exc))
        c = AIClient(api_key="sk-x", model="m", api_format="anthropic")
        with pytest.raises(AITimeoutError):
            _run_async(c.chat(model="haiku", system="", messages=[]))

    def test_business_errors_not_normalized(self):
        class _C:
            async def chat(self, **kw):
                raise ValueError("模型未返回文本内容")

        c = AIClient.__new__(AIClient)  # 绕过构造，只测 chat 透传路径之外的分派
        # 业务异常在 _judge_chat 层原样抛，不归一为 AITimeoutError
        with pytest.raises(ValueError):
            _run_async(ai_client_module.AIClient._guarded(c, _coro_raise()))


async def _coro_raise():
    raise ValueError("业务异常")


class TestJudgeChatFinallyFlush:
    def test_error_after_partial_usage_flushes(self):
        """首次尝试烧 token 后抛不可重试异常，caller usage 仍拿到已烧 token。"""
        from settings.ai_kernel import _judge_chat

        class _C:
            def __init__(self):
                self.n = 0

            async def chat(self, **kw):
                self.n += 1
                kw["usage"]["tokens_in"] = 100
                kw["usage"]["tokens_out"] = 5
                raise ValueError("严重的供应商错误")

        usage: dict = {}
        c = _C()
        with pytest.raises(ValueError, match="严重的供应商错误"):
            _run_async(_judge_chat(c, model="haiku", system="", messages=[], usage=usage))
        assert usage == {"tokens_in": 100, "tokens_out": 5}
        assert c.n == 1

    def test_timeout_after_partial_usage_flushes(self):
        """首次尝试烧 token 后超时（AITimeoutError），caller usage 仍拿到已烧 token。"""
        from settings.ai_kernel import _judge_chat

        class _C:
            async def chat(self, **kw):
                kw["usage"]["tokens_in"] = 42
                kw["usage"]["tokens_out"] = 3
                raise AITimeoutError("AI 服务连接超时或失败")

        usage: dict = {}
        with pytest.raises(AITimeoutError):
            _run_async(_judge_chat(_C(), model="haiku", system="", messages=[], usage=usage))
        assert usage == {"tokens_in": 42, "tokens_out": 3}

    def test_success_still_flushes(self):
        from settings.ai_kernel import _judge_chat

        class _C:
            async def chat(self, **kw):
                kw["usage"]["tokens_in"] = 7
                kw["usage"]["tokens_out"] = 9
                return "ok"

        usage: dict = {}
        out = _run_async(_judge_chat(_C(), model="haiku", system="", messages=[], usage=usage))
        assert out == "ok"
        assert usage == {"tokens_in": 7, "tokens_out": 9}


class TestEndpointFailureAccounting:
    """端点失败路径落 `*_fail` 记录；成功零 token 仍不落库。

    复用 conftest 的会话级共享临时库（表已建、FK 不强制）；
    鉴权与门控走 dependency_overrides。
    """

    @pytest.fixture(scope="class", autouse=True)
    def _seed_user(self):
        """TokenLog.user_id FK 指向 users——usage.py 的 commit 失败会静默 rollback。"""
        from db import async_session
        from models.user import User

        async def _create():
            async with async_session() as session:
                session.add(
                    User(
                        id="timeout-user",
                        email="timeout-user@test.com",
                        password_hash="*",
                        display_name="timeout-user",
                    )
                )
                await session.commit()

        _run_async(_create())
        yield

    @pytest.fixture
    def client(self):
        from auth_local.deps import require_ai_access, require_novel_model
        from auth_local.middleware import get_current_user
        from db import async_session, get_db
        from tests.legacy_ai_test_app import app

        async def _override_get_db():
            async with async_session() as session:
                yield session

        async def _override_user():
            return {"id": "timeout-user"}

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_current_user] = _override_user
        app.dependency_overrides[require_ai_access] = lambda: True
        app.dependency_overrides[require_novel_model] = lambda: True
        yield app
        app.dependency_overrides.clear()

    def _rows_of(self, project_id):
        from sqlalchemy import select

        from db import async_session
        from models.token_log import TokenLog

        async def _rows():
            async with async_session() as session:
                result = await session.execute(
                    select(TokenLog).where(TokenLog.project_id == project_id)
                )
                return list(result.scalars())

        return _run_async(_rows())

    def _make_project(self, client) -> str:
        import tempfile

        from db import async_session
        from models import Novel

        async def _create():
            async with async_session() as session:
                proj = Novel(
                    user_id="timeout-user",
                    name="超时记账" + uuid.uuid4().hex[:6],
                    slug="timeout-" + uuid.uuid4().hex[:8],
                    root_path=tempfile.mkdtemp(prefix="timeout-novel-"),
                    source="manual",
                    current_phase="write",
                )
                session.add(proj)
                await session.commit()
                return proj.id

        return _run_async(_create())

    def test_timeout_returns_502_and_records_fail(self, monkeypatch, client):
        async def _failing_client(novel_id=None):
            return _FailingClient(fail=True)

        monkeypatch.setattr("settings.ai_kernel.get_ai_client_for_novel", _failing_client)
        with TestClient(client) as c:
            project_id = self._make_project(c)
            c.put(
                "/api/novels/" + project_id + "/story",
                json={"synopsis": "测试前提"},
            )
            resp = c.post(
                "/api/novels/" + project_id + "/settings/ai/world/draft",
                json={"topic": "力量体系"},
            )
            assert resp.status_code == 502, resp.text
            assert "超时" in resp.json()["detail"]

        rows = self._rows_of(project_id)
        assert [r.operation for r in rows] == ["settings_world_draft_力量体系_fail"]
        assert rows[0].tokens_in == 0 and rows[0].tokens_out == 0

    def test_success_zero_token_still_skipped(self, monkeypatch, client):
        """成功零 token 不落库（防噪音语义不变）。"""
        async def _zero_client(novel_id=None):
            return _FailingClient(tokens=0, fail=False)

        monkeypatch.setattr("settings.ai_kernel.get_ai_client_for_novel", _zero_client)
        with TestClient(client) as c:
            project_id = self._make_project(c)
            c.put(
                "/api/novels/" + project_id + "/story",
                json={"synopsis": "测试前提"},
            )
            resp = c.post(
                "/api/novels/" + project_id + "/settings/ai/world/draft",
                json={"topic": "力量体系"},
            )
            assert resp.status_code == 200, resp.text

        assert self._rows_of(project_id) == []


class _FailingClient:
    """draft 端点用的失败/零 token 双模式 fake。"""

    def __init__(self, tokens: int = 0, fail: bool = True):
        self.tokens = tokens
        self.fail = fail

    async def chat(self, model, system, messages, max_tokens=1024, usage=None, **kwargs):
        if self.fail:
            raise AITimeoutError("AI 服务连接超时或失败")
        if usage is not None:
            usage["tokens_in"] = self.tokens
            usage["tokens_out"] = 0
        return '{"value": "一段可用的世界设定"}'


class TestZeroTokenFailRecorded:
    """characters_ai 普通异常分支（零 token）也必须落 _fail 行（review 修复回归）。"""

    def test_zero_token_failure_records_fail(self, monkeypatch):
        import tempfile

        from sqlalchemy import select

        from db import async_session
        from models.character import Character
        from models.project import Novel
        from models.token_log import TokenLog
        from models.user import User

        async def _seed():
            uid = "zt-" + uuid.uuid4().hex[:8]
            slug = "zt-" + uuid.uuid4().hex[:8]
            root = tempfile.mkdtemp(prefix="zt-novel-")
            async with async_session() as session:
                session.add(User(id=uid, email=f"{uid}@t.local",
                                 password_hash="x", display_name="zt"))
                proj = Novel(user_id=uid, name="零token书", slug=slug,
                             root_path=root, source="manual",
                             current_phase="write", ai_model="haiku")
                session.add(proj)
                await session.commit()
                await session.refresh(proj)
                ch = Character(novel_id=proj.id, seq=1, name="林拾", role="主角")
                session.add(ch)
                await session.commit()
                await session.refresh(ch)
                return uid, proj.id, ch.id

        uid, nid, card_id = _run_async(_seed())

        from filesystem.storage import get_storage

        async def _root_of(nid):
            from models.project import Novel as N
            async with async_session() as session:
                proj = await session.get(N, nid)
                return proj.root_path

        root = _run_async(_root_of(nid))

        # draft 上下文读三方设定，缺失降级不拦 AI——写齐更贴近现役
        st = get_storage()
        _run_async(st.write_yaml(root, "story.yaml", {"synopsis": "s", "genre": "仙侠"}))
        _run_async(st.write_yaml(root, "settings/world-setting.yaml", {"stage": "九境"}))

        class _Boom:
            async def chat(self, **kwargs):
                raise RuntimeError("供应商 5xx")  # 不填 usage = 零 token 失败

        async def _fake(novel_id=None):
            return _Boom()

        monkeypatch.setattr("ai_client.get_ai_client_for_novel", _fake)
        monkeypatch.setattr("settings.characters_ai_kernel.get_ai_client_for_novel", _fake)

        from auth_local.deps import require_ai_access, require_novel_model
        from auth_local.middleware import get_current_user
        from db import async_session as _sess
        from db import get_db
        from tests.legacy_ai_test_app import app

        async def _override_get_db():
            async with _sess() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_current_user] = lambda: {"id": uid}
        app.dependency_overrides[require_ai_access] = lambda: True
        app.dependency_overrides[require_novel_model] = lambda: True
        try:
            with TestClient(app) as client:
                r = client.post(
                    f"/api/novels/{nid}/settings/ai/characters/{card_id}/draft",
                    json={"target": "cog"},
                )
                assert r.status_code == 502, r.text
        finally:
            app.dependency_overrides.clear()

        async def _rows():
            async with async_session() as session:
                result = await session.execute(
                    select(TokenLog).where(TokenLog.project_id == nid)
                )
                return list(result.scalars())

        rows = _run_async(_rows())
        assert [r.operation for r in rows] == ["settings_char_draft_cog_fail"]
        assert rows[0].tokens_in == 0 and rows[0].tokens_out == 0


class TestStreamSaveFailureNotMisclassified:
    """流式写章：落库失败 ≠ AI 失败——不落 _fail 行，文案区分（review 修复回归）。"""

    def test_save_failure_reports_save_error_without_fail_log(self, monkeypatch):
        from ai_client import StreamEvent

        class _FakeStream:
            async def chat_stream(self, **kwargs):
                yield StreamEvent(text="雨下了一夜。")
                yield StreamEvent(text="他把伞收在门后。")
                yield StreamEvent(is_done=True, tokens=42)

        async def _fake(novel_id=None):
            return _FakeStream()

        monkeypatch.setattr("ai_client.get_ai_client_for_novel", _fake)

        async def _broken_save(*a, **kw):
            raise RuntimeError("database is locked")

        import chapters.service

        monkeypatch.setattr(chapters.service, "save_chapter", _broken_save)

        from auth_local.deps import require_ai_access, require_novel_model
        from auth_local.middleware import get_current_user
        from db import async_session as _sess
        from db import get_db
        from tests.legacy_ai_test_app import app

        uid = "stream-user"

        async def _override_get_db():
            async with _sess() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_current_user] = lambda: {"id": uid}
        app.dependency_overrides[require_ai_access] = lambda: True
        app.dependency_overrides[require_novel_model] = lambda: True
        try:
            with TestClient(app) as client:
                name = "svf-" + uuid.uuid4().hex[:6]
                r = client.post("/api/novels", json={"name": name})
                assert r.status_code in (200, 201), r.text
                pid = r.json()["id"]
                r = client.post(f"/api/novels/{pid}/volumes",
                                json={"vol_num": 1, "title": "第一卷"})
                assert r.status_code in (200, 201), r.text
                r = client.post(f"/api/novels/{pid}/volumes/vol-1/chapters",
                                json={"title": "第1章"})
                assert r.status_code in (200, 201), r.text
                ref = r.json()["chapter_ref"]

                r = client.post(f"/api/novels/{pid}/chapters/{ref}/write",
                                json={})
                body = r.text
                assert "保存失败" in body, body
                assert "AI 生成失败" not in body, body
                assert "write_chapter_fail" not in body
        finally:
            app.dependency_overrides.clear()

        from sqlalchemy import select

        from db import async_session
        from models.token_log import TokenLog

        async def _rows():
            async with async_session() as session:
                result = await session.execute(
                    select(TokenLog).where(TokenLog.project_id == pid)
                )
                return list(result.scalars())

        assert _run_async(_rows()) == []


class TestRealSdkTimeoutContract:
    """真 SDK 守卫（构造级 + 请求级）。

    conftest 会把 anthropic/openai 换成 stub（套件因此从不触发 SDK 自身的参数
    校验，stub 也没有可校验请求级 kwargs 的方法），所以另起子进程按真 SDK 各
    构造一次并向死端口发一次流式请求：anthropic ≥1.4 迁 httpx2 后在构造与请求
    两级都拒收 httpx.Timeout，这道缝曾让发布包上所有走 anthropic 格式配置的
    AI 功能 500。
    """

    _PROBE = textwrap.dedent(
        """
        import asyncio
        import sys

        import httpx

        sys.path.insert(0, ".")
        from ai_client import AIClient, AITimeoutError

        # 死端口：连接秒拒（拒/超时都归 APIConnectionError → AITimeoutError）
        T = httpx.Timeout(connect=2.0, read=2.0, write=2.0, pool=2.0)


        async def main():
            for fmt, base in (
                ("anthropic", "http://127.0.0.1:9"),
                ("openai", "http://127.0.0.1:9/v1"),
            ):
                c = AIClient(
                    api_key="sk-test", base_url=base, model="m",
                    api_format=fmt, timeout=T, max_retries=0,
                )
                assert type(c._client).__module__.split(".")[0] == fmt, type(c._client)
                print("constructed", fmt)

                raised = ""
                try:
                    async for _ in c.chat_stream(
                        model="m", system="",
                        messages=[{"role": "user", "content": "hi"}], max_tokens=8,
                    ):
                        break
                except AITimeoutError:
                    raised = "aitimeout"  # 网络失败被归一 —— 请求级 timeout 已被 SDK 接受
                except TypeError as e:
                    raise SystemExit(f"FAIL {fmt}: request-level timeout rejected: {e}")
                if not raised:
                    raise SystemExit(f"FAIL {fmt}: expected a network error, got none")
                print("request-ok", fmt)


        asyncio.run(main())
        """
    )

    def test_both_formats_construct_against_real_sdk(self, tmp_path):
        env = dict(
            os.environ,
            DATA_ROOT=str(tmp_path),
            DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/novel.db",
        )
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-c", self._PROBE],
            capture_output=True, text=True, env=env, cwd=str(_BACKEND_DIR),
            timeout=120, check=False,
        )
        if "ModuleNotFoundError" in proc.stderr:
            pytest.skip("真 SDK 未安装（纯 stub 环境）")
        assert proc.returncode == 0, proc.stderr
        assert "constructed anthropic" in proc.stdout
        assert "constructed openai" in proc.stdout
        assert "request-ok anthropic" in proc.stdout
        assert "request-ok openai" in proc.stdout
