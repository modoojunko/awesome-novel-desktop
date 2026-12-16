"""c-agent-kb-memory 5.2 正文生成前后对照（API 级 e2e，仅测试）。

证明真实 ``POST /api/novels/{pid}/chapters/{ref}/write`` 链路里：

* 已确认/有效的 ``writing_rule`` 进入送入模型的正文 prompt；
* ``note`` / ``decision``、作家画像都不进正文 prompt（画像负向）；
* 同账号另一本书、其它账号书上的写作规矩不进本书 prompt（跨书/跨账号隔离）；
* 用当前账号去写别人的书 → 404，且不发起模型调用。

用 FastAPI TestClient + 假流式客户端 + 临时假提示词模板（``PROMPT_PACK_DEV_DIR``）
跑，不碰真实模型/真实数据目录。数据库与 ``test_write_model_override.py`` 同法
设隔离临时库；验收命令：

    cd client/backend
    .venv/bin/python -m pytest tests/test_writing_rules_generation_e2e.py -q
"""

import asyncio
import datetime
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

# ── Test environment (isolated temp DB + data root) ──────────────────────
_tmp_db = tempfile.NamedTemporaryFile(suffix="_wre.db", delete=False)  # noqa: SIM115
_tmp_db.close()
_tmp_data_root = tempfile.mkdtemp(prefix="test_writing_rules_generation_e2e_")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_data_root

import ai_client as ai_client_mod  # noqa: E402
import auth_local.service as _service  # noqa: E402
from auth_local.deps import require_novel_model, require_project_limit  # noqa: E402
from auth_local.middleware import get_current_user  # noqa: E402
from db import Base, async_session, engine, get_db  # noqa: E402
from main import app  # noqa: E402
from models.project import Novel  # noqa: E402
from models.user import User  # noqa: E402
from sqlalchemy import select  # noqa: E402

USER_ID = "wre_body_user"
OTHER_ID = "wre_other_user"
_CFG_PATH = os.path.join(_tmp_data_root, "config.json")

# 真解析函数（patch 前捕获）：只把流式调用换假客户端
_REAL_GET_AI_CLIENT = ai_client_mod.get_ai_client_for_novel

_RULE_A = "RULE_BODY_A：正文只用短句，禁止心理独白。"
_RULE_B = "RULE_BODY_B_ONLY：另一本书的规矩，绝不能闯进 A 书正文。"
_RULE_OTHER_ACCOUNT = "RULE_OTHER_ACCOUNT_ONLY：别的账号的规矩。"
_NOTE_A = "NOTE_CHAT_ONLY：只给助手看的笔记。"
_PROFILE_MARKER = "PROFILE_SECRET_ONLY_FOR_DRAFTING：画像只用于助手起草。"


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _set_member():
    _service.CONFIG_FILE = _CFG_PATH
    _service.save_local_config(
        {
            "tier": "max",
            "expires_at": (
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(days=30)
            ).date().isoformat(),
            "api_key": "sk-test",
        }
    )


@pytest.fixture(scope="session", autouse=True)
def _setup_db():
    async def _create():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_session() as session:
            for uid in (USER_ID, OTHER_ID):
                found = await session.scalar(select(User).where(User.id == uid))
                if found is None:
                    session.add(
                        User(
                            id=uid,
                            email=f"{uid}@test.com",
                            password_hash="*",
                            display_name=uid,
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


@pytest.fixture(autouse=True)
def _setup_overrides():
    # 会员态在 TestClient 启动前落盘（启动期可能有后台快照/缓存读取；先写再拉
    # 客户端，避免「首个测试读到的还是免费态」的次序竞态）。
    _set_member()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_current_user
    app.dependency_overrides[require_novel_model] = lambda: True
    app.dependency_overrides[require_project_limit] = lambda: True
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


# ── 造数助手 ─────────────────────────────────────────────────────────────


def _mk_config(name: str) -> str:
    from api_configs.crypto import encrypt_api_key

    async def _seed() -> str:
        from models.api_config import ApiConfig

        async with async_session() as session:
            cfg = ApiConfig(
                user_id=USER_ID,
                name=name,
                vendor="deepseek",
                api_format="openai",
                api_key=encrypt_api_key("sk-test"),
                base_url="https://deepseek.example.com/v1",
                models='["deepseek-v4-pro"]',
                status="active",
                last_test_status="ok",
            )
            session.add(cfg)
            await session.commit()
            await session.refresh(cfg)
            return cfg.id

    return _run_async(_seed())


def _bind(novel_id: str, config_id: str) -> None:
    async def _seed():
        async with async_session() as session:
            novel = await session.get(Novel, novel_id)
            novel.ai_config_id = config_id
            novel.ai_model = "deepseek-v4-pro"
            await session.commit()

    _run_async(_seed())


def _create_project_and_chapter(client) -> tuple[str, str]:
    import uuid

    name = f"wre-{uuid.uuid4().hex[:6]}"
    r = client.post("/api/novels", json={"name": name})
    assert r.status_code in (200, 201), r.text
    pid = r.json()["id"]
    client.post(f"/api/novels/{pid}/volumes", json={"vol_num": 1, "title": "第一卷"})
    r2 = client.post(
        f"/api/novels/{pid}/volumes/vol-1/chapters", json={"title": "第1章"}
    )
    assert r2.status_code in (200, 201), r2.text
    ref = r2.json()["chapter_ref"]
    return pid, ref


def _seed_memory(novel_id: str, content: str, kind: str) -> None:
    async def _seed():
        from assistant import memory

        async with async_session() as session:
            await memory.upsert_memory(session, novel_id, content, kind=kind)

    _run_async(_seed())


def _seed_profile(novel_id: str) -> None:
    async def _seed():
        from assistant import profile

        async with async_session() as session:
            await profile.update_sections(
                session,
                user_id=USER_ID,
                novel_id=novel_id,
                updates={"style": [_PROFILE_MARKER]},
                kind="manual",
            )

    _run_async(_seed())


def _create_foreign_project(name: str) -> str:
    import uuid

    pid = f"wre_other_{uuid.uuid4().hex[:8]}"

    async def _seed():
        async with async_session() as session:
            session.add(
                Novel(
                    id=pid,
                    user_id=OTHER_ID,
                    name=name,
                    slug=pid,
                    root_path=os.path.join(_tmp_data_root, pid),
                    source="manual",
                    current_phase="outline",
                )
            )
            await session.commit()

    os.makedirs(os.path.join(_tmp_data_root, pid, "volumes"), exist_ok=True)
    os.makedirs(os.path.join(_tmp_data_root, pid, "chapters"), exist_ok=True)
    _run_async(_seed())
    return pid


class _FakeStreamClient:
    def __init__(self, text: str):
        self._text = text
        self.calls: list[dict] = []

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls.append(kwargs)
        yield StreamEvent(text=self._text)
        yield StreamEvent(is_done=True, tokens=12, tokens_in=3)


def _patch_fake_stream(monkeypatch, fake: _FakeStreamClient) -> None:
    async def _fake(novel_id, *, api_config_id=None, model=None):
        return fake

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _fake)


def _write_prompt_dir(monkeypatch) -> str:
    """最小提示词模板源：只给 write_chapter 的 system 段（正文规矩注入不走它）。"""
    from prompts import DEV_DIR_ENV

    prompt_dir = os.path.join(_tmp_data_root, "prompt-fixture")
    os.makedirs(prompt_dir, exist_ok=True)
    with open(os.path.join(prompt_dir, "write_chapter.prompt"), "w", encoding="utf-8") as f:
        f.write("<<system>>\n你是本书的正文写作者。\n<<user>>\n（正文素材由调用方组装）\n")
    monkeypatch.setenv(DEV_DIR_ENV, prompt_dir)
    return prompt_dir


PROSE = "雨下了一夜。\n他把伞收在门后。\n「走了。」他说。\n" * 6


# ── 5.2：正文生成前后对照（真实路由 + 假模型） ─────────────────────────────


def test_write_prompt_contains_only_this_books_effective_writing_rules(
    client, monkeypatch
):
    _set_member()
    _write_prompt_dir(monkeypatch)
    pid, ref = _create_project_and_chapter(client)
    other_book, _ = _create_project_and_chapter(client)
    cfg = _mk_config("wre-rule-book")
    _bind(pid, cfg)
    _bind(other_book, cfg)

    # 本书：有效规矩 + 只用于对话的 note；另一本同账号书 / 别的账号书 各有规矩；
    # 画像（user 级）手动写入 —— 正文生成时三者必须被挡住。
    _seed_memory(pid, _RULE_A, "writing_rule")
    _seed_memory(pid, _NOTE_A, "note")
    _seed_memory(other_book, _RULE_B, "writing_rule")
    foreign_book = _create_foreign_project("别人的书")
    _seed_memory(foreign_book, _RULE_OTHER_ACCOUNT, "writing_rule")
    _seed_profile(pid)

    fake = _FakeStreamClient(PROSE)
    _patch_fake_stream(monkeypatch, fake)

    r = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
    assert r.status_code == 200, r.text
    assert fake.calls, "模型没有被调用（正文生成前置步骤失败）"
    call = fake.calls[0]
    system = str(call.get("system") or "")
    messages = call.get("messages") or []
    user_prompt = "\n".join(str(m.get("content") or "") for m in messages)
    entire = system + "\n" + user_prompt

    # 书级写作规矩生效（在 user 素材层）
    assert _RULE_A in user_prompt, "已确认 writing_rule 没进入正文 prompt"
    # 只用于对话的笔记、画像、另一本书/别的账号的规矩都不得进正文
    for forbidden, why in (
        (_NOTE_A, "note 只给助手，不能进正文"),
        (_RULE_B, "同账号另一本书的写作规矩串入本书正文"),
        (_RULE_OTHER_ACCOUNT, "别的账号的写作规矩串入本书正文"),
        (_PROFILE_MARKER, "作家画像进入了正文生成 prompt"),
    ):
        assert forbidden not in entire, why

    # 正文生成成功回传（不是 prompt 组装完就断流）
    assert '"type": "done"' in r.text or '"type":"done"' in r.text


def test_generation_prompt_is_stable_across_books_and_disabled_rule_drops_out(
    client, monkeypatch
):
    """前后对照：停用本书规矩后，新一次生成 prompt 不再含该规矩（其它书不受影响）。"""
    _set_member()
    _write_prompt_dir(monkeypatch)
    pid, ref = _create_project_and_chapter(client)
    other_book, _ = _create_project_and_chapter(client)
    cfg = _mk_config("wre-toggle")
    _bind(pid, cfg)
    _bind(other_book, cfg)
    _seed_memory(pid, _RULE_A, "writing_rule")
    _seed_memory(other_book, _RULE_B, "writing_rule")

    fake = _FakeStreamClient(PROSE)
    _patch_fake_stream(monkeypatch, fake)

    r1 = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
    assert r1.status_code == 200 and fake.calls, r1.text
    prompt1 = "\n".join(
        str(m.get("content") or "") for m in fake.calls[-1].get("messages") or []
    )
    assert _RULE_A in prompt1 and _RULE_B not in prompt1

    # 停用本书规矩（作者在「设定 › 写作记忆」逐条停用）
    async def _disable():
        from assistant import memory

        async with async_session() as session:
            rows = await memory.list_memories(session, pid, kind="writing_rule")
            rule = next(m for m in rows if m.content == _RULE_A)
            await memory.set_memory_disabled(session, pid, rule.id, disabled=True)

    _run_async(_disable())

    r2 = client.post(f"/api/novels/{pid}/chapters/{ref}/write", json={})
    assert r2.status_code == 200, r2.text
    assert len(fake.calls) == 2, "第二次生成没有发起"
    prompt2 = "\n".join(
        str(m.get("content") or "") for m in fake.calls[-1].get("messages") or []
    )
    assert _RULE_A not in prompt2, "停用后的 writing_rule 仍被注进正文 prompt"
    assert _RULE_B not in prompt2


def test_generation_on_another_accounts_book_is_404_and_never_calls_model(
    client, monkeypatch
):
    """跨账号隔离：当前账号写别人的书被服务端拒绝，模型调用记录为空。"""
    _set_member()
    _write_prompt_dir(monkeypatch)
    foreign = _create_foreign_project("别人的书")
    fake = _FakeStreamClient(PROSE)
    _patch_fake_stream(monkeypatch, fake)

    r = client.post(
        f"/api/novels/{foreign}/chapters/vol-1-ch-1/write", json={}
    )
    assert r.status_code == 404, r.text
    assert fake.calls == [], "跨账号写章被拒前不应发起模型调用"
