"""文风设定 v2（style-settings-v2）后端测试：

- normalize_style：旧键归一（视角→role、原则/错误→rules、技法→craft）、幂等、
  _legacy_style 首次留底、白名单零写回
- style-quant 端点：GET 空/PUT 仅锁定（数值忽略）/通用 /{type} 拒绝
- style-samples：两路计数＋区间判定＋路径穿越拒绝
- 蒸馏三步＋commit：draft 续跑、step3 force 重跑、commit 幂等、禁用词服务端去重、
  会员门控 403
- 提示词组装：三区文风段、量化段 confidence 分档注入/不注入、旧键归一后内容不丢
- 伏笔 due_now：计划收束章＝当前章 → 注入「建议本章收束」

Usage:
    cd client/backend
    python -m pytest tests/test_style_settings_v2.py -v
"""

import os
import tempfile
import uuid

import pytest
from fastapi.testclient import TestClient

# ── Test environment ─────────────────────────────────────────────────────
_tmp_db = tempfile.NamedTemporaryFile(suffix="_test_style_v2.db", delete=False)  # noqa: SIM115
_tmp_db.close()
_tmp_data_root = tempfile.mkdtemp(prefix="test_style_v2_")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_data_root

from auth_local.deps import (  # noqa: E402
    require_ai_access,
    require_novel_model,
    require_project_limit,
)
from auth_local.middleware import get_current_user  # noqa: E402
from settings.style_model import (  # noqa: E402
    normalize_style,
    put_style,
    read_style,
)
from tests.legacy_ai_test_app import app  # noqa: E402


@pytest.fixture(autouse=True)
def _override_auth_gates():
    app.dependency_overrides[get_current_user] = lambda: {"id": "u1"}
    app.dependency_overrides[require_ai_access] = lambda: True
    app.dependency_overrides[require_novel_model] = lambda: True
    app.dependency_overrides[require_project_limit] = lambda: True
    yield
    for key in (get_current_user, require_ai_access, require_novel_model, require_project_limit):
        app.dependency_overrides.pop(key, None)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def pid(client) -> str:
    name = "文风V2" + uuid.uuid4().hex[:6]
    r = client.post("/api/novels", json={"name": name, "source": "manual"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


OLD_STYLE = {
    "role": "冷静叙事者",
    "core_principles": ["每章结尾必须有钩子"],
    "possible_mistakes": ["心理活动不用他感到开头"],
    "depiction_techniques": ["情绪靠动作外化：紧张时抠指甲"],
    "narrator_role": "第三人称限知",
    "tone": {
        "default_tone": "克制冷静",
        "atmosphere": ["千年沧桑"],
        "pov": ["全知片段每卷不超过一次"],
        "techniques": ["动词精准优先"],
    },
    "fatigue_words": ["忽然"],
}


# ── normalize_style ──────────────────────────────────────────────────────


class TestNormalizeStyle:
    def test_legacy_keys_merged(self):
        out = normalize_style(OLD_STYLE)
        assert "冷静叙事者" in out["role"] and "第三人称限知" in out["role"]
        assert "全知片段每卷不超过一次" in out["role"]
        assert "每章结尾必须有钩子" in out["rules"]
        assert "心理活动不用他感到开头" in out["rules"]
        assert "情绪靠动作外化：紧张时抠指甲" in out["craft"]
        assert "动词精准优先" in out["craft"]
        # 撤并键清除
        for k in ("narrator_role", "tone", "core_principles", "possible_mistakes", "chapter_types"):
            assert k not in out

    def test_atmosphere_dropped(self):
        """氛围归题材蓝图——归一后不落任何键。"""
        out = normalize_style(OLD_STYLE)
        assert "千年沧桑" not in str(out)
        assert "克制冷静" not in str(out)

    def test_idempotent(self):
        once = normalize_style(OLD_STYLE)
        twice = normalize_style(once)
        assert once == twice

    def test_v2_ghost_fatigue_words_merged_into_banned(self):
        """幽灵键 fatigue_words（6.0e 遗物）归一并入 banned_words 后剥离（banned-words-into-style）。"""
        raw = {"role": "r", "rules": ["a"], "craft": [], "few_shot_examples": ["s"], "fatigue_words": ["忽然"]}
        out = normalize_style(raw)
        assert out["banned_words"] == ["忽然"]
        assert "fatigue_words" not in out
        assert out["rules"] == ["a"]

    def test_pacing_rules_to_rules(self):
        out = normalize_style({"pacing_rules": ["一问一答不超过三回合"]})
        assert "一问一答不超过三回合" in out["rules"]

    def test_read_strips_legacy(self):
        data = put_style(OLD_STYLE, {})
        assert "_legacy_style" in data
        view = read_style(data)
        assert "_legacy_style" not in view
        assert "冷静叙事者" in view["role"]

    def test_put_whitelist_zero_writeback(self):
        """撤并键零写回：PUT 白名单之外不落盘（评审 P0）。"""
        base = normalize_style(OLD_STYLE)
        merged = put_style(base, {"role": "新身份", "rules": ["红线1"]})
        assert merged["role"] == "新身份"
        assert merged["rules"] == ["红线1"]
        for k in ("narrator_role", "tone", "core_principles", "possible_mistakes"):
            assert k not in merged
        # payload 未带 banned_words 不清空该键（白名单语义＝全量替换所带键）
        merged["banned_words"] = ["突然"]
        merged2 = put_style(merged, {"rules": ["红线2"]})
        assert merged2["banned_words"] == ["突然"]
        assert merged2["role"] == "新身份"  # payload 没带 role 不清空？——不，白名单语义是全量替换该键

    def test_few_shot_key_ignored_on_put(self):
        """例句键退役（c-style-quant-retire-draft-style）：新旧两分支 PUT 携带
        few_shot_examples 一律被忽略不报错，存量值留存不被覆写。"""
        base = normalize_style(OLD_STYLE)
        base["few_shot_examples"] = ["存量例句"]
        # 新前端分支：白名单推导不含例句键——携带被忽略
        merged = put_style(base, {"role": "新身份", "few_shot_examples": ["新例句"]})
        assert merged["few_shot_examples"] == ["存量例句"]
        assert merged["role"] == "新身份"
        # legacy 形状分支：normalize 恒产出例句键——循环不列它即「携带被忽略」
        legacy_body = {"narrator_role": "旧全知", "tone": {"pov": ["x"]}, "few_shot_examples": ["新例句"]}
        merged2 = put_style(base, legacy_body)
        assert merged2["few_shot_examples"] == ["存量例句"]



class TestStyleEndpoints:
    def test_get_put_roundtrip_v2(self, client, pid):
        r = client.put(f"/api/novels/{pid}/settings/style", json={"role": "冷静", "rules": ["钩子"], "craft": ["动作外化"], "few_shot_examples": ["句子"]})
        assert r.status_code == 200
        r = client.get(f"/api/novels/{pid}/settings/style")
        assert r.status_code == 200
        data = r.json()
        assert data["role"] == "冷静"
        assert data["rules"] == ["钩子"]
        assert "_legacy_style" not in data

    def test_style_samples_roundtrip_and_cap(self, client, pid):
        """示范段（c-deconstruct-style-transfer）：七键白名单读写＋≤6 条×500 字截断。"""
        payload = {
            "role": "冷静",
            "style_samples": [f"示范段{i}。" for i in range(1, 9)] + ["   "],
        }
        assert client.put(f"/api/novels/{pid}/settings/style", json=payload).status_code == 200
        data = client.get(f"/api/novels/{pid}/settings/style").json()
        assert data["style_samples"] == [f"示范段{i}。" for i in range(1, 7)]
        long_seg = "段" * 600
        assert client.put(f"/api/novels/{pid}/settings/style", json={"style_samples": [long_seg]}).status_code == 200
        data = client.get(f"/api/novels/{pid}/settings/style").json()
        assert data["style_samples"] == ["段" * 500]

    def test_legacy_book_normalized_on_get(self, client, pid):
        # 直接经路由写入旧形状再读（PUT 走归一），验证旧内容不丢
        r = client.put(f"/api/novels/{pid}/settings/style", json=dict(OLD_STYLE))
        assert r.status_code == 200
        data = client.get(f"/api/novels/{pid}/settings/style").json()
        assert "第三人称限知" in data["role"]
        assert "心理活动不用他感到开头" in data["rules"]


def _install_fake_distill(monkeypatch, payloads):
    """按调用序出 JSON 的假 AI 客户端（照 test_characters_ai._install_fake 手法）。"""
    import settings.ai_kernel as ar

    calls = {"n": 0, "prompts": []}

    class _Fake:
        async def chat(self, **kwargs):
            calls["prompts"].append(kwargs["messages"][0]["content"])
            out = payloads[min(calls["n"], len(payloads) - 1)]
            calls["n"] += 1
            return out

    async def _fake(novel_id):
        return _Fake()

    monkeypatch.setattr(ar, "get_ai_client_for_novel", _fake)
    return calls



def _project_root(pid: str) -> str:
    """测试辅助：查项目真实 root_path（slug ≠ id，不能猜）。"""
    import asyncio

    from sqlalchemy import select

    from db import async_session
    from models.project import Novel

    async def _get():
        async with async_session() as s:
            return (await s.scalars(select(Novel).where(Novel.id == pid))).one().root_path

    return asyncio.run(_get())


class TestDistillEndpoints:
    def _seed_samples(self, pid):
        from config import book_disk_dir

        root = book_disk_dir(_project_root(pid))
        os.makedirs(os.path.join(root, "novel-samples"), exist_ok=True)
        body = "雨点砸在铁皮棚上。他没有抬头。" * 400  # 去空白后 3200 字
        with open(os.path.join(root, "novel-samples", "a.md"), "w", encoding="utf-8") as f:
            f.write(body)

    def _run_to_step3(self, client, pid, monkeypatch, learn_payload="{}"):
        payloads = [
            '{"sections": [{"label": "合账", "layer": "动作"}]}',
            '{"metrics": {"平均句长": "14.6 字"}}',
            '{"baseline": {"narrative": "第三人称限知"}, "portrait": "冷静的讲述者。", "banned": []}',
            learn_payload,
        ]
        _install_fake_distill(monkeypatch, payloads)
        assert client.post(f"/api/novels/{pid}/settings/ai/style-distill/step1", json={"text": self._PASTE}).status_code == 200
        assert client.post(f"/api/novels/{pid}/settings/ai/style-distill/step2", json={}).status_code == 200
        assert client.post(f"/api/novels/{pid}/settings/ai/style-distill/step3", json={}).status_code == 200

class TestReviewFixRegressions:
    def test_template_scale_rules_not_truncated(self):
        """评审 P2：模板全量归一（≈58 条）不得被上限截断——反 AI 红线一条不能丢。"""
        raw = {
            "role": "r",
            "core_principles": {f"cat{i}": [f"原则{i}-{j}" for j in range(6)] for i in range(5)},
            "possible_mistakes": [f"错误{i}" for i in range(20)],
            "pacing_rules": ["节奏规则"],
        }
        out = normalize_style(raw)
        assert len(out["rules"]) >= 50
        # 全部原则与错误都在（抽查首尾）
        assert "原则0-0" in out["rules"] and "原则4-5" in out["rules"]
        assert "错误19" in out["rules"]

    def test_auxiliary_style_read_goes_through_normalize(self):
        """评审 P2：辅助写作链（续写/润色/扩写）读 style 必须经归一——
        老书只填旧键时三区照常注入，不走未归一直读。"""

        from write.auxiliary import _format_style

        legacy = {
            "role": "冷静叙事者",
            "narrator_role": "第三人称限知",
            "tone": {"techniques": ["动作外化"]},
            "core_principles": ["每章结尾必须有钩子"],
            "depiction_techniques": ["情绪靠动作外化"],
        }
        normalized = read_style(legacy)
        sec = _format_style(normalized)
        assert "冷静叙事者" in sec
        assert "每章结尾必须有钩子" in sec
        assert "情绪靠动作外化" in sec
        # 未归一直读在迁移窗口期会丢这些内容——这里钉住归一后的行为


class TestPromptAssembly:
    def _ctx(self, tmp_root):
        from write.chapter_writer import ChapterContext

        return ChapterContext(), tmp_root

    def test_style_section_injected(self, pid, monkeypatch, tmp_path):

        # 直接用纯函数层断言（build_chapter_context 需要章行，另由 e2e 覆盖全链）：
        # 量化段已随蒸馏退役——style_section 只渲染三区（c-style-quant-retire-draft-style）
        from settings.render import style_section

        style = read_style(put_style(OLD_STYLE, {}))
        sec = style_section(style)
        assert "叙事身份：冷静叙事者" in sec
        assert "硬约束" in sec and "每章结尾必须有钩子" in sec
        assert "情绪靠动作外化" in sec
        assert "叙事基调" not in sec and "文风常见错误" not in sec
        assert "量化" not in sec and "±10%" not in sec

    def test_hook_view_due_now(self):
        from prompt.context import hook_view

        class H:
            seq = 3
            description = "残卷缺页"
            priority = 2
            type = "mystery"
            planned_chapter_id = "ch-9"

        v = hook_view(H(), "ch-9")
        assert v["due_now"] is True
        v2 = hook_view(H(), "ch-10")
        assert v2["due_now"] is False
