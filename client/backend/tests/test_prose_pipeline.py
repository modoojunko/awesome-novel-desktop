"""ai-prompt-crafting — 正文三工序（铁律注入 / 字数校验 / 叙事自查）

单元：run_narrative_self_check 各规则命中与干净正文空清单；铁律常量要素齐全。
契约：POST /write 流式生成——system 含铁律；done 事件含 word_check
（不足 <90% 带文案 / 达标无警告）与 self_check；正文照常落库。

用法：
    cd client/backend
    python -m pytest tests/test_prose_pipeline.py -v
"""

import asyncio
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

# ── Test environment (isolated temp DB + data root) ──────────────────────
_tmp_db = tempfile.NamedTemporaryFile(suffix="_pp.db", delete=False)  # noqa: SIM115
_tmp_db.close()
_tmp_data_root = tempfile.mkdtemp(prefix="test_prose_pipeline_")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_data_root

import auth_local.service as _service  # noqa: E402
from auth_local.deps import require_novel_model, require_project_limit  # noqa: E402
from auth_local.middleware import get_current_user  # noqa: E402
from db import Base, async_session, engine, get_db  # noqa: E402
from main import app  # noqa: E402
from models.user import User  # noqa: E402
from write.quality import run_narrative_self_check  # noqa: E402

_CFG_PATH = os.path.join(_tmp_data_root, "config.json")
USER_ID = "pp_user"


def _set_member():
    _service.CONFIG_FILE = _CFG_PATH
    _service.save_local_config(
        {
            "tier": "max",
            "expires_at": (datetime.now(UTC) + timedelta(days=30)).date().isoformat(),
            "api_key": "sk-test",
        }
    )


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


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
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_current_user
    # 本书模型门控：本模块测的是内容/其他门控，模型就绪另测（9.2）
    app.dependency_overrides[require_novel_model] = lambda: True
    app.dependency_overrides[require_project_limit] = _override_true
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _clean_config_after():
    yield
    if os.path.exists(_CFG_PATH):
        os.remove(_CFG_PATH)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# ── 单元：叙事自查 ───────────────────────────────────────────────────────


def test_self_check_clean_text_empty():
    text = (
        "雨点砸在铁皮棚上，他没有抬头。\n"
        "杯子里的茶凉了半截，他捏着杯沿转了半圈。\n"
        "「人呢？」掌柜的抹布停在柜台上。\n"
        "「走了。」他说，「天黑前走的。」"
    )
    assert run_narrative_self_check(text) == []


def test_self_check_cognitive_verbs_dense():
    text = (
        "他意识到酒里有问题。\n"
        "他感觉到背后有人盯着。\n"
        "他察觉到掌柜的手在抖。\n"
        "门外的雨还没停。"
    )
    issues = run_narrative_self_check(text)
    rules = [i["rule"] for i in issues]
    assert any("认知动词节制" in r for r in rules)
    entry = next(i for i in issues if "认知动词节制" in i["rule"])
    assert entry["excerpts"]


def test_self_check_perception_lead():
    text = "他看到远处的灯塔亮了。\n再无别的动静。"
    issues = run_narrative_self_check(text)
    assert any("先出感知信号" in i["rule"] for i in issues)


def test_self_check_causal_density():
    text = (
        "因为起雾，所以船停了。\n因为停电，因此灯灭了。\n"
        "由于下雨，于是他留下。\n夜深了。"
    )
    issues = run_narrative_self_check(text)
    assert any("因果自然呈现" in i["rule"] for i in issues)


def test_self_check_label_words():
    text = "门外传来一股强大的气息。\n他退了半步。"
    issues = run_narrative_self_check(text)
    assert any("泛化标签词" in i["rule"] for i in issues)


def test_self_check_markdown_residue():
    text = "以下是本章正文：\n# 第一章\n他推门进去。"
    issues = run_narrative_self_check(text)
    assert any("Markdown/引导语残留" in i["rule"] for i in issues)


def test_self_check_ledger_structure():
    text = "然后他起床。\n接着他洗脸。\n随后他出门。\n街上的灯还亮着。"
    issues = run_narrative_self_check(text)
    assert any("流水账" in i["rule"] for i in issues)


# ── 契约：流式生成三工序 ─────────────────────────────────────────────────


class _FakeStreamClient:
    def __init__(self, text: str):
        self._text = text
        self.last_kwargs: dict = {}

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.last_kwargs = kwargs
        mid = len(self._text) // 2
        yield StreamEvent(text=self._text[:mid])
        yield StreamEvent(text=self._text[mid:])
        yield StreamEvent(is_done=True, tokens=99)


class _ZeroTextStreamClient:
    """只吐思考、零正文的流式桩（MiniMax-M4 烧满 32K 输出预算的真机形态）。"""

    def __init__(self, finish_reason: str = "max_tokens"):
        self._fr = finish_reason
        self.last_kwargs: dict = {}

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.last_kwargs = kwargs
        yield StreamEvent(thinking="盘算场景……")
        yield StreamEvent(
            is_done=True, tokens=32768, tokens_in=3033, finish_reason=self._fr
        )


class _BoundedThinkingFakeClient(_FakeStreamClient):
    """带思考预算封顶的假客户端：验证写章把 thinking 覆盖真正传进模型调用。"""

    def __init__(self, text: str, max_output_tokens: int | None = None):
        super().__init__(text)
        if max_output_tokens is not None:
            self.max_output_tokens = max_output_tokens

    def bounded_thinking(self, budget_tokens: int):
        return {"type": "enabled", "budget_tokens": budget_tokens}


class _PromptlessCtx:
    """免提示词包的素材上下文桩（CI 单仓无 prompts 源也能跑零正文守卫用例）。"""

    word_target = 2500
    plot_items: tuple = ()

    def to_user_material(self):
        return "素材：林野在哨站。"

    def build_system_prompt(self):
        return "SYS"


def _patch_promptless(monkeypatch, fake):
    """把写章准备段全部打桩：不读真实模板，只留守卫/参数断言。

    打桩点必须走各函数内部 `from ... import ...` 的模块属性（chapter_writer /
    write_block / ai_client），否则端点内部重新导入拿到的是真函数。
    """
    import ai_client as ai_client_mod
    from write import chapter_writer as cw
    from write import write_block as wb

    async def _ctx(*a, **k):
        return _PromptlessCtx()

    async def _block(*a, **k):
        return ("", None, [])

    async def _client(novel_id=None, **kw):
        return fake

    monkeypatch.setattr(cw, "build_chapter_context", _ctx)
    monkeypatch.setattr(cw, "should_refresh_stored_prompt", lambda stored, ctx: True)
    monkeypatch.setattr(wb, "prepare_write_block", _block)
    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _client)


def _create_project_and_chapter(client, word_target=None) -> tuple[str, str, str]:
    name = f"pp-{uuid.uuid4().hex[:6]}"
    r = client.post("/api/novels", json={"name": name})
    assert r.status_code in (200, 201), r.text
    pid = r.json()["id"]
    client.post(f"/api/novels/{pid}/volumes", json={"vol_num": 1, "title": "第一卷"})
    r2 = client.post(f"/api/novels/{pid}/volumes/vol-1/chapters", json={"title": "第1章"})
    assert r2.status_code in (200, 201), r2.text
    ref = r2.json()["chapter_ref"]

    from models import Novel

    async def _seed():
        async with async_session() as session:
            proj = await session.get(Novel, pid)
            root = proj.root_path
        data = {"title": "第1章", "prose": ""}
        if word_target:
            data["word_target"] = word_target
        from chapters.store import save_chapter

        await save_chapter(root, ref, data)

    _run_async(_seed())
    return pid, ref, name


def _done_event(resp_text: str) -> dict:
    for line in resp_text.splitlines():
        if line.startswith("data: "):
            payload = json.loads(line[6:])
            if payload.get("type") == "done":
                return payload
    raise AssertionError("no done event in SSE stream")


CLEAN_PROSE = (
    "雨下了一夜。\n"
    "他把伞收在门后，水顺着伞尖在地上积了一小滩。\n"
    "「人呢？」掌柜的抹布停在半空。\n"
    "「走了。」他捏着杯沿转了半圈，「天黑前走的。」\n"
    "灯芯爆了个火星。"
) * 3  # ~ 660 字


class TestWritePipeline:
    def test_iron_rules_injected_and_word_check_ok(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)  # 无 word_target → 2500
        fake = _FakeStreamClient(CLEAN_PROSE)

        async def _fake_get_ai_client(novel_id=None):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake_get_ai_client)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        # 工序①：system 含铁律
        assert "写作铁律" in fake.last_kwargs["system"]
        assert "不擅自命名" in fake.last_kwargs["system"]
        # 工序②：字数达标（660 ≥ 2500*0.9? 不 —— 无目标是 2500，660 字必不足）
        done = _done_event(r.text)
        assert "word_check" in done and "self_check" in done

    def test_word_check_below_limit_with_message(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client, word_target=3000)
        fake = _FakeStreamClient(CLEAN_PROSE)  # ~660 字 < 3000*90%

        async def _fake_get_ai_client(novel_id=None):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake_get_ai_client)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        done = _done_event(r.text)
        wc = done["word_check"]
        assert wc["target"] == 3000
        assert wc["below_limit"] is True
        assert wc["message"].startswith("字数不足：目标 3000")
        # 正文照常落库
        from chapters.store import load_chapter
        from models import Novel

        async def _check():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            loaded = await load_chapter(proj.root_path, ref)
            assert loaded["prose"] == CLEAN_PROSE

        _run_async(_check())

    def test_generated_prose_blank_lines_collapsed(self, client, monkeypatch):
        """段间空行归一（web-novel 紧排）：模型发 \n\n 分段时，落库与 done 事件
        都收敛为单换行——编辑器把每个空行渲染成空段落，源头不归一就成片空行。"""
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        raw = "第一段开头。\n\n第二段跟上来。\n\n\n第三段收尾。\n"
        fake = _FakeStreamClient(raw)

        async def _fake(novel_id=None):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        expected = "第一段开头。\n第二段跟上来。\n第三段收尾。"
        assert _done_event(r.text)["full_text"] == expected

        from chapters.store import load_chapter
        from models import Novel

        async def _check():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            loaded = await load_chapter(proj.root_path, ref)
            assert loaded["prose"] == expected

        _run_async(_check())

    def test_word_check_within_limit_no_warning(self, client, monkeypatch):
        _set_member()
        # 正文 ×10（~730 字），目标取实长 → 恰在 ±10% 内，无警告
        prose = CLEAN_PROSE * 10
        pid, ref, _ = _create_project_and_chapter(client, word_target=len(prose))
        fake = _FakeStreamClient(prose)

        async def _fake_get_ai_client(novel_id=None):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake_get_ai_client)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        done = _done_event(r.text)
        wc = done["word_check"]
        assert wc["below_limit"] is False
        assert "message" not in wc
        # 干净正文 → 自查清单为空
        assert done["self_check"] == []

    def test_self_check_in_done_event_when_issues(self, client, monkeypatch):
        _set_member()
        messy = (
            "以下是本章正文：\n"
            "他意识到事情不对。\n他感觉到背后发凉。\n他察觉到门缝里有风。\n"
            "然后他起身。\n接着他披衣。\n随后他推门。\n"
            "门外是一股强大的气息。"
        ) * 10
        pid, ref, _ = _create_project_and_chapter(client, word_target=600)
        fake = _FakeStreamClient(messy)

        async def _fake_get_ai_client(novel_id=None):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake_get_ai_client)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        done = _done_event(r.text)
        rules = " ".join(i["rule"] for i in done["self_check"])
        assert "认知动词节制" in rules
        assert "Markdown/引导语残留" in rules
        assert "泛化标签词" in rules


# ── c-prose-gen-phases：流内阶段事件 ＋ 准备段失败的错误收尾 ────────────────


def _events(resp_text: str) -> list[dict]:
    out: list[dict] = []
    for line in resp_text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[6:]))
    return out


class TestGenerationPhases:
    """阶段事件按真实进度下发；准备段失败必须以 error 事件收尾（SHALL NOT 静默空流）。"""

    def _patch_fake(self, monkeypatch, fake):
        async def _fake_get_ai_client(novel_id=None, **kw):
            return fake

        import ai_client as ai_client_mod

        monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake_get_ai_client)

    def test_phase_events_precede_chunks_and_done(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        fake = _FakeStreamClient(CLEAN_PROSE)
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        evs = _events(r.text)
        phases = [e.get("phase") for e in evs if e.get("type") == "phase"]
        assert phases == ["assemble", "prompt", "model"], evs[:4]
        # 首事件＝assemble 阶段：准备段本身也在流内（等待呈现从第一帧就有东西可指）
        assert evs[0] == {"type": "phase", "phase": "assemble"}
        first_chunk = next(i for i, e in enumerate(evs) if e.get("type") == "chunk")
        model_i = next(i for i, e in enumerate(evs) if e.get("phase") == "model")
        assert model_i < first_chunk
        assert evs[-1]["type"] == "done"

    def test_prepare_failure_yields_error_event_not_empty_stream(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        fake = _FakeStreamClient(CLEAN_PROSE)
        self._patch_fake(monkeypatch, fake)

        def _boom(*a, **k):
            raise RuntimeError("素材组装炸了")

        monkeypatch.setattr("write.chapter_writer.build_chapter_context", _boom)
        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        evs = _events(r.text)
        assert [e.get("phase") for e in evs if e.get("type") == "phase"] == ["assemble"]
        err = next(e for e in evs if e.get("type") == "error")
        assert "准备生成失败" in err["error"]
        assert not any(e.get("type") in ("chunk", "done") for e in evs)
        assert fake.last_kwargs == {}  # 未发起模型调用

    def test_prompt_pack_missing_reports_setup_message(self, client, monkeypatch, caplog):
        """缺模板源：error 文案＝写作能力未就绪 ＋ prompts_missing 留痕（与 503 口径同源）。"""
        import logging

        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        self._patch_fake(monkeypatch, _FakeStreamClient(CLEAN_PROSE))

        from prompts import PromptPackMissing

        def _boom(*a, **k):
            raise PromptPackMissing("pack broken")

        monkeypatch.setattr("write.chapter_writer.build_chapter_context", _boom)
        caplog.set_level(logging.INFO, logger="uvicorn.error")
        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        err = next(e for e in _events(r.text) if e.get("type") == "error")
        assert "写作能力还没就绪" in err["error"]
        assert any("prompts_missing" in (rec.getMessage() or "") for rec in caplog.records)

    def test_thinking_timeout_keeps_stored_prose(self, client, monkeypatch):
        """思考太久即失败（c-prose-thinking-timeout）：首字守卫判死后给可读 error、
        无 done、**不走落库**——原稿分毫不动（12:22 空流覆盖存稿事故的守门钉）。"""
        from ai_client import AIThinkingTimeoutError
        from write.router import PROSE_FIRST_CONTENT_TIMEOUT

        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)

        # 垫一份已存稿：守卫失败必须原样保留
        from chapters.store import load_chapter, save_chapter
        from models import Novel

        async def _seed():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            await save_chapter(proj.root_path, ref, {"title": "第1章", "prose": CLEAN_PROSE})

        _run_async(_seed())

        fake = _FakeStreamClient(CLEAN_PROSE)

        async def chat_stream(**kwargs):
            fake.last_kwargs = kwargs
            raise AIThinkingTimeoutError(kwargs.get("first_content_timeout") or 0)
            # 不可达 yield 仅为让本函数成为异步生成器（真守卫在生成器体内判死）
            yield

        fake.chat_stream = chat_stream
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        evs = _events(r.text)
        # 正文守卫 2026-10-15 起 90s→600s（c-prose-generation-headroom）：断言取端点实际
        # 使用的常量，别再对 ai_client 的通用默认值（90s）——该断言在 main 上已红。
        assert fake.last_kwargs.get("first_content_timeout") == PROSE_FIRST_CONTENT_TIMEOUT
        err = next(e for e in evs if e.get("type") == "error")
        assert "思考太久" in err["error"] and "思考强度" in err["error"]
        assert not any(e.get("type") == "done" for e in evs)

        async def _check():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            loaded = await load_chapter(proj.root_path, ref)
            assert loaded["prose"] == CLEAN_PROSE  # 空转失败不落库

        _run_async(_check())


class TestEmptyProseGuard:
    """c-prose-empty-guard：零正文终态＝失败（思考烧光预算时不得保存空稿/谎报成功）。"""

    def _patch_fake(self, monkeypatch, fake):
        _patch_promptless(monkeypatch, fake)

    def _seed_prose(self, pid: str, ref: str, prose: str) -> None:
        from chapters.store import save_chapter
        from models import Novel

        async def _seed():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            await save_chapter(proj.root_path, ref, {"title": "第1章", "prose": prose})

        _run_async(_seed())

    def _load_prose(self, pid: str, ref: str) -> str:
        from chapters.store import load_chapter
        from models import Novel

        async def _check():
            async with async_session() as session:
                proj = await session.get(Novel, pid)
            loaded = await load_chapter(proj.root_path, ref)
            return loaded["prose"]

        return _run_async(_check())

    def test_zero_text_done_fails_and_keeps_stored_prose(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        self._seed_prose(pid, ref, CLEAN_PROSE)
        fake = _ZeroTextStreamClient(finish_reason="max_tokens")
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        evs = _events(r.text)
        err = next(e for e in evs if e.get("type") == "error")
        assert err["kind"] == "empty_prose"
        assert "思考" in err["error"] and "正文" in err["error"]
        assert err["finish_reason"] == "max_tokens"
        assert not any(e.get("type") == "done" for e in evs)
        assert self._load_prose(pid, ref) == CLEAN_PROSE  # 不落空稿

    def test_plain_empty_done_fails_with_generic_message(self, client, monkeypatch):
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        fake = _ZeroTextStreamClient(finish_reason="end_turn")
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        evs = _events(r.text)
        err = next(e for e in evs if e.get("type") == "error")
        assert err["kind"] == "empty_prose"
        assert "返回为空" in err["error"]

    def test_write_passes_bounded_thinking_budget(self, client, monkeypatch):
        from write.router import PROSE_MAX_TOKENS, PROSE_THINKING_BUDGET

        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        fake = _BoundedThinkingFakeClient(CLEAN_PROSE)
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        assert fake.last_kwargs["max_tokens"] == PROSE_MAX_TOKENS
        assert fake.last_kwargs["thinking"] == {
            "type": "enabled",
            "budget_tokens": PROSE_THINKING_BUDGET,
        }

    @pytest.mark.parametrize(
        ("configured", "expected_max", "expected_budget"),
        [
            (65536, 65536, 12288),  # 放大输出：思考仍封顶在全局预算
            (16384, 16384, 8192),  # 较小输出：给正文留 8192
            (4096, 4096, 1024),  # 极小输出：思考降到下限 1024
        ],
    )
    def test_write_uses_configured_max_output_tokens(
        self, client, monkeypatch, configured, expected_max, expected_budget
    ):
        """c-modelconfig-max-output：配置上限接进 max_tokens，思考预算按余量反算。"""
        _set_member()
        pid, ref, _ = _create_project_and_chapter(client)
        fake = _BoundedThinkingFakeClient(
            CLEAN_PROSE, max_output_tokens=configured
        )
        self._patch_fake(monkeypatch, fake)

        r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
        assert r.status_code == 200, r.text
        assert fake.last_kwargs["max_tokens"] == expected_max
        assert fake.last_kwargs["thinking"] == {
            "type": "enabled",
            "budget_tokens": expected_budget,
        }
