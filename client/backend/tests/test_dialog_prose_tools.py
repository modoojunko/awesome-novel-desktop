"""对话框编排生成正文·助手工具测试（c-agent-dialog-prose 批D）。

- kb_search_craft：题材域过滤／剧情重合打分排序／零重合＝未命中回话/concept 校验
- read_write_prompt：服务端组装稿单源（含概要与告警面）
- draft_prose_plan：章校验/prompt 上限/picks 三域解析与无效 id 如实回话/归档拒做
"""

import asyncio
import json
import tempfile
import uuid

import pytest
from sqlalchemy import select

from assistant.tools import ToolContext, _read_write_prompt
from assistant.tools_cards import _draft_prose_plan
from assistant.tools_kb import _kb_search_craft
from db import async_session
from kb.service import create_entry
from models.chapter import Chapter
from models.project import Novel
from models.project_setting import ProjectSetting
from models.user import User
from models.volume import Volume


def _run(coro):
    return asyncio.run(coro)


async def _seed(genre: str = "都市异能", archived: bool = False):
    """书＋章＋两条手法条目（一条贴「体温计」剧情、一条无关）。返回 (uid, novel_id, ctx, ids)。"""
    uid = f"dp{uuid.uuid4().hex[:8]}"
    root = tempfile.mkdtemp(prefix=f"dp_{uid}_")
    async with async_session() as db:
        db.add(User(id=uid, email=f"{uid}@t.local", password_hash="x", display_name="对话框正文"))
        novel = Novel(
            user_id=uid, name="对话框正文书", slug=uuid.uuid4().hex[:12],
            root_path=root, source="manual", current_phase="write",
        )
        db.add(novel)
        await db.flush()
        vol = Volume(project_id=novel.id, volume_no=1, title="卷")
        db.add(vol)
        await db.flush()
        ch = Chapter(
            project_id=novel.id, volume_id=vol.id, chapter_no=1, ref="vol-1-ch-1",
            title="第七章", summary="林野用体温计试探血族弱点", primary_mood="疑",
            challenge="弄清水银不动意味着什么",
            plot_items='["林野留下新体温计，水银不动"]',
            plot_stage="冲突初现",
            **({"archived_at": __import__("datetime").datetime.utcnow()} if archived else {}),
        )
        db.add(ch)
        id_a = (await create_entry(
            db, user_id=uid, genre=genre, concept="手法",
            title="体温计反转", payload={"instruction": "用体温计反应递减设陷阱，物件推进不新增剧情。", "scene": "日常"},
            instruction="体温计反转：给主角一件暗藏玄机的物件，借反应递减泄底。",
        ))[0].id
        id_b = (await create_entry(
            db, user_id=uid, genre=genre, concept="手法",
            title="今昔对比塑军", payload={"instruction": "今昔对比塑军：两段蒙太奇写军队变化。", "scene": "打斗"},
            instruction="今昔对比塑军：两段蒙太奇写军队变化。",
        ))[0].id
        await db.commit()
        novel_id = novel.id
    # story.yaml 在会话外写（storage 写面走 ProjectSetting KV——嵌套会话撞 SQLite 锁）
    from filesystem.storage import get_storage

    await get_storage().write_yaml(root, "story.yaml", {"genre": genre, "synopsis": "血族试探"})
    ctx = ToolContext(novel_id=novel_id, root_path=root, user_id=uid)
    return uid, novel_id, ctx, [id_a, id_b]


async def _add_entry(*, uid: str, genre: str, concept: str, title: str,
                     instruction: str, payload: dict, when: dict | None = None) -> str:
    """补一条知识条目（文风/文笔/手法）——分桶与书级草稿用例用。"""
    async with async_session() as db:
        entry = (await create_entry(
            db, user_id=uid, genre=genre, concept=concept, title=title,
            payload=payload, instruction=instruction, when_json=when or {},
        ))[0]
        await db.commit()
        return entry.id


async def _write_style(root: str, style: dict) -> None:
    """写本书文风三区（project_settings.style）——三区已配置/未配置对照用。"""
    async with async_session() as db:
        db.add(ProjectSetting(
            root_path=root, key="style",
            content=json.dumps(style, ensure_ascii=False),
        ))
        await db.commit()


async def _write_book_prefs(root: str, target: int) -> None:
    """写本书偏好「章节默认字数」（与写链同源的 per-book 默认）。"""
    from filesystem.paths import BOOK_PREFS_PATH
    from filesystem.storage import get_storage

    await get_storage().write_yaml(
        root, BOOK_PREFS_PATH, {"chapter_word_target": target}
    )


def test_kb_search_craft_按剧情重合排序_题材内():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _kb_search_craft(ctx, chapter_ref="vol-1-ch-1")

    res = _run(_go())
    assert res.ok
    assert "体温计反转" in res.summary and f"id: {ids[0]}" in res.summary
    # 章位接线（c-kb-craft-pos-style）：段头带本章章位与「开篇写法已加权」——
    # 种子条目无章位 when，中性不打 ✓ 标（打标只在条目自带章位时出现）
    assert "本章＝全书第 1 章（首章），开篇写法已加权" in res.summary


def test_kb_search_craft_零重合沉底仍列出_开篇加权补位():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _kb_search_craft(ctx, query="量子纠缠的实验室日常")

    res = _run(_go())
    assert res.ok
    # 新语义（c-kb-craft-pos-style）：零剧情重合条目不再整段隐藏——保底沉底
    # 仍列出（宁给候选给作者裁决），不再谎报「没有与这段剧情相关的条目」
    assert "没有与这段剧情相关的条目" not in res.summary
    assert "今昔对比塑军" in res.summary


def test_kb_search_craft_无题材不硬检():
    _uid, _nid, ctx, _ids = _run(_seed(genre=""))

    async def _go():
        return await _kb_search_craft(ctx, query="体温计")

    res = _run(_go())
    assert res.ok
    assert "还没设定题材" in res.summary


def test_kb_search_craft_concept_校验():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _kb_search_craft(ctx, query="体温计", concept="情节")

    res = _run(_go())
    assert not res.ok
    assert "手法" in res.summary


def test_kb_search_craft_非首章走stage接线不炸():
    # 回归钉（真机 12-13 实锤，随车 #1195 引入）：非首章（无 ch1/golden3 章位
    # 标签）走 plot_stage→章位接线分支，曾因 `from writing.write_block` 包名
    # 打错（实际包名 write）整工具 ModuleNotFoundError: No module named 'writing'。
    # 注意：库里有 ≥4 根主线章全局章号才 >3——只种 ch1+ch7 会把 ch7 算成全局
    # 第 2 章（golden3→cur_pos=开头）咬不到坏分支，故种满 ch2..ch7。
    async def _seed_ch2_7(novel_id: str) -> None:
        async with async_session() as db:
            vol = (
                await db.execute(
                    select(Volume).where(
                        Volume.project_id == novel_id, Volume.volume_no == 1
                    )
                )
            ).scalar_one()
            for no in range(2, 8):
                db.add(
                    Chapter(
                        project_id=novel_id, volume_id=vol.id, chapter_no=no,
                        ref=f"vol-1-ch-{no}", title=f"第{no}章",
                        summary=f"第{no}章概要", plot_stage="冲突初现",
                    )
                )
            await db.commit()

    _uid, novel_id, ctx, _ids = _run(_seed())
    _run(_seed_ch2_7(novel_id))

    async def _go():
        return await _kb_search_craft(ctx, chapter_ref="vol-1-ch-7")

    res = _run(_go())
    assert res.ok


def test_read_write_prompt_组装稿含本章素材():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _read_write_prompt(ctx, "vol-1-ch-1")

    res = _run(_go())
    assert res.ok
    assert "体温计" in res.summary  # 概要/剧情条目进组装稿
    assert "服务端组装稿" in res.summary


def test_draft_prose_plan_出卡_条目与提示词全文():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "【本章剧情走向（分条）】\n- 林野用体温计试探血族弱点",
            picks=[{"entry_id": ids[0], "reason": "章纲已安排物件试探桥段"}],
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert res.card["kind"] == "prose_plan"
    payload = res.card["payload"]
    assert payload["chapter_ref"] == "vol-1-ch-1"
    assert payload["chapter_title"] == "第七章"
    assert "体温计" in payload["prompt"]
    assert len(payload["picks"]) == 1
    assert payload["picks"][0]["entry_id"] == ids[0]
    assert payload["picks"][0]["title"] == "体温计反转"
    assert payload["picks"][0]["reason"] == "章纲已安排物件试探桥段"
    assert payload["has_existing_prose"] is False


def test_draft_prose_plan_无效id如实回话_零命中语义():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文", picks=[{"entry_id": "no-such-id"}, {"entry_id": ids[0]}]
        )

    res = _run(_go())
    assert res.ok
    payload = res.card["payload"]
    assert payload["invalid_entry_ids"] == ["no-such-id"]
    assert len(payload["picks"]) == 1
    assert "1 个条目 id 无效" in res.summary


def test_draft_prose_plan_零picks_未命中语义():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "提示词全文", picks=[])

    res = _run(_go())
    assert res.ok
    assert "未带写法条目" in res.summary
    assert "entry_id 放进 picks" in res.summary
    assert res.card["payload"]["picks"] == []


def test_draft_prose_plan_picks_JSON字符串形态剥壳():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文",
            picks=json.dumps([{"entry_id": ids[0], "reason": "章纲桥段"}], ensure_ascii=False),
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert len(res.card["payload"]["picks"]) == 1
    assert res.card["payload"]["picks"][0]["entry_id"] == ids[0]
    assert "已解析 1 条" in res.summary


@pytest.mark.asyncio
async def test_draft_prose_plan_字数线低于下限_共享面板问保留还是改目标():
    """agent 自写「约 400～600 字」盖掉系统 2500 的硬要求——共享面板拍板，不静默出卡。"""
    from assistant.tools import ToolResult

    _uid, _nid, ctx, _ids = await _seed()
    asked = {}

    async def waiter(payload):
        asked["questions"] = payload["questions"]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "choice", "selected": ["保留本章目标（2500 字）"]}],
                }
            },
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter), "vol-1-ch-1",
        "本次任务：只写收尾\n本次写法要求：只收尾，约 400～600 字。字数已远超下限。",
    )
    question = asked["questions"][0]
    assert question["id"] == "choice"
    assert question["allow_custom"] is False
    assert "低于本章下限" in question["question"]
    assert "2250" in question["question"]
    assert [o["label"] for o in question["options"]] == [
        "保留本章目标（2500 字）",
        "改本章目标字数",
    ]
    assert res.ok is False
    assert res.card is None
    assert "保留本章目标 2500 字" in res.summary
    assert "2250" in res.summary


@pytest.mark.asyncio
async def test_draft_prose_plan_字数线低于下限_选改目标再问新数字():
    from assistant.tools import ToolResult

    _uid, _nid, ctx, _ids = await _seed()
    calls = []

    async def waiter(payload):
        q = payload["questions"][0]
        calls.append(q["id"])
        if q["id"] == "choice":
            return ToolResult(
                ok=True,
                summary="用户已回答：",
                meta={
                    "user_question": {
                        "status": "answered",
                        "answers": [{"question_id": "choice", "selected": ["改本章目标字数"]}],
                    }
                },
            )
        assert q["id"] == "word_target"
        assert q["allow_custom"] is True
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "word_target", "selected": [], "custom": "3000"}],
                }
            },
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter), "vol-1-ch-1", "约 400～600 字"
    )
    assert calls == ["choice", "word_target"]
    assert res.ok is False
    assert res.card is None
    assert "从 2500 字改为 3000 字" in res.summary
    assert "write_chapter_fields" in res.summary
    assert res.meta["prose_word_target_request"] == 3000


@pytest.mark.asyncio
async def test_draft_prose_plan_字数线低于下限_改目标数字无效不写库():
    from assistant.tools import ToolResult

    _uid, _nid, ctx, _ids = await _seed()

    async def waiter(payload):
        q = payload["questions"][0]
        if q["id"] == "choice":
            answer = {"question_id": "choice", "selected": ["改本章目标字数"]}
        else:
            answer = {"question_id": "word_target", "selected": [], "custom": "99"}
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={"user_question": {"status": "answered", "answers": [answer]}},
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter), "vol-1-ch-1", "约 400～600 字"
    )
    assert res.ok is False
    assert res.card is None
    assert "500–6000" in res.summary
    assert "prose_word_target_request" not in res.meta


def test_draft_prose_plan_字数线符合下限_正常出卡():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1",
            "字数：写故事至少 2500 字，可以多，不可以少；低于 2250 字不合格。\n"
            "【本章剧情走向（分条）】\n- 林野用体温计试探血族弱点",
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert res.card["payload"]["word_target"] == 2500


def test_draft_prose_plan_逐节字数配额_拒绝出卡():
    """用户拍板：不投逐场字数配额——「每场 N 字」即使合计够也必须拒绝。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1",
            "本章目标 2500 字。每场 2500 字。",
        )

    res = _run(_go())
    assert not res.ok
    assert res.card is None
    assert "按场/节/段" in res.summary


def test_draft_prose_plan_每场写足_不误伤():
    """「每场写到自己收得住」是定性要求，不是字数配额——不得误拦。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1",
            "本章目标 2500 字。每场写到自己收得住，不设逐场字数。",
        )

    res = _run(_go())
    assert res.ok and res.card is not None


def test_draft_prose_plan_逐节配额括号全章_拒绝():
    """全章总字数写在括号/后半句，不能给逐节配额打掩护。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _one(prompt: str):
        return await _draft_prose_plan(ctx, "vol-1-ch-1", prompt)

    for prompt in (
        "每场 800 字（全章 2500 字）",
        "每场 800 字 全章 2500 字",
        "每场 800 字，共 3 场",
    ):
        res = _run(_one(prompt))
        assert not res.ok, prompt
        assert "按场/节/段" in res.summary, prompt


def test_draft_prose_plan_每场写足带全章字数_不误伤():
    """回归钉：逐节正则不得跨逗号吃掉后面的全章字数，也不能误报缺字数线。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1",
            "本章目标 2500 字。每场写到自己收得住，全章 2500 字。",
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert "未带字数线" not in res.summary


def test_draft_prose_plan_逐节配额空格汉字数字_拒绝():
    """空格/汉字数字写法同样是逐节配额——不能绕过。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _one(prompt: str):
        return await _draft_prose_plan(ctx, "vol-1-ch-1", prompt)

    for prompt in (
        "第 1 场 800 字",
        "场景 1 800 字",
        "每场八百字",
        "每场一千二百字",
    ):
        res = _run(_one(prompt))
        assert not res.ok, prompt
        assert "按场/节/段" in res.summary, prompt


def test_draft_prose_plan_否定句不误伤():
    """「不要每场 800 字」「不要写 400 字」是否定句，不是配额/低总字数。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _one(prompt: str):
        return await _draft_prose_plan(ctx, "vol-1-ch-1", prompt)

    for prompt in (
        "本章目标 2500 字。不要每场 800 字，每场写足。",
        "本章目标 2500 字。不要写 400 字，按目标写足。",
        "本章目标 2500 字。不要每场 400～600 字。",
    ):
        res = _run(_one(prompt))
        assert res.ok and res.card is not None, prompt
        assert "未带字数线" not in res.summary, prompt


def test_draft_prose_plan_目标字数走本书偏好_非2500():
    """守卫下限必须与写链同源：本书默认 3000 时，2400 低于 2700 会在共享面板提示。"""
    from assistant.tools import ToolResult

    _uid, _nid, ctx, _ids = _run(_seed())
    _run(_write_book_prefs(ctx.root_path, 3000))
    asked = {}

    async def waiter(payload):
        asked["question"] = payload["questions"][0]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "choice", "selected": ["保留本章目标（3000 字）"]}],
                }
            },
        )

    async def _go():
        return await _draft_prose_plan(
            _ctx_with_waiter(ctx, waiter),
            "vol-1-ch-1",
            "本章目标 2400 字。每场写足。",
        )

    res = _run(_go())
    assert not res.ok
    assert res.card is None
    assert "2700" in asked["question"]["question"]
    assert "2700" in res.summary


def test_draft_prose_plan_目标字数走本书偏好_卡头同步():
    _uid, _nid, ctx, _ids = _run(_seed())
    _run(_write_book_prefs(ctx.root_path, 3000))

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "本章目标 3000 字。每场写足。"
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert res.card["payload"]["word_target"] == 3000


def test_draft_prose_plan_无字数线_出卡但告警():
    """没写字数线不拦（可能只改了剧情段），但回执要提醒 agent 补回组装稿字数线。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "提示词全文")

    res = _run(_go())
    assert res.ok and res.card is not None
    assert "未带字数线" in res.summary


def test_draft_prose_plan_picks_坏JSON明确报错不出卡():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "提示词全文", picks="{not-json")

    res = _run(_go())
    assert not res.ok
    assert res.card is None
    assert "JSON" in res.summary


def test_draft_prose_plan_picks_非数组形态报错():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文", picks={"entry_id": ids[0]}
        )

    res = _run(_go())
    assert not res.ok
    assert res.card is None
    assert "数组" in res.summary


def test_draft_prose_plan_无效id点名():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文",
            picks=[{"entry_id": "no-such-id"}, {"entry_id": ids[0]}],
        )

    res = _run(_go())
    assert res.ok
    assert "no-such-id" in res.summary


def test_draft_prose_plan_三区空回执提示():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文", picks=[{"entry_id": ids[0]}]
        )

    res = _run(_go())
    assert res.ok
    assert "本书文风三区未配置" in res.summary


def test_draft_prose_plan_reason缺失提示补裁决理由():
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", "提示词全文", picks=[{"entry_id": ids[0]}]
        )

    res = _run(_go())
    assert res.ok
    assert "没写入选理由" in res.summary


def test_kb_search_craft_分桶_手法与场面级文笔文风():
    uid, _nid, ctx, _ids = _run(_seed())
    _run(_add_entry(
        uid=uid, genre="都市异能", concept="文笔", title="短句清点",
        instruction="短句清点：对峙时用短句逐项清点可用资源。",
        payload={"slot": "craft", "craft": "对峙时短句逐项清点资源", "name": "短句清点"},
        when={"scene": "对峙"},
    ))
    _run(_add_entry(
        uid=uid, genre="都市异能", concept="文风", title="压短句",
        instruction="压短句：对峙段压短句、少形容。",
        payload={"slot": "tone", "text": "对峙段压短句、少形容", "name": "压短句"},
        when={"scene": "对峙"},
    ))

    res = _run(_kb_search_craft(ctx, query="对峙 体温计"))
    assert res.ok
    assert "【手法候选】" in res.summary
    assert "【场面级文笔/文风候选】" in res.summary
    assert "短句清点" in res.summary and "压短句" in res.summary


def test_kb_search_craft_场面级为空_说明全书级不参与():
    uid, _nid, ctx, _ids = _run(_seed())
    _run(_add_entry(
        uid=uid, genre="都市异能", concept="文笔", title="白描克制",
        instruction="白描克制：叙述只写看得见的动作与物件。",
        payload={"slot": "craft", "craft": "叙述只写看得见的动作与物件", "name": "白描克制"},
        when={},
    ))

    res = _run(_kb_search_craft(ctx, query="体温计 动作"))
    assert res.ok
    assert "无场面级文笔/文风条目" in res.summary
    assert "全书级" in res.summary


def test_kb_search_craft_三区空_附书级草稿():
    uid, _nid, ctx, _ids = _run(_seed())
    _run(_add_entry(
        uid=uid, genre="都市异能", concept="文笔", title="白描克制",
        instruction="白描克制：叙述只写看得见的动作与物件。",
        payload={"slot": "craft", "craft": "叙述只写看得见的动作与物件", "name": "白描克制"},
        when={},
    ))

    res = _run(_kb_search_craft(ctx, query="体温计 动作"))
    assert res.ok
    assert "本书文风三区未配置" in res.summary
    assert "白描克制" in res.summary
    assert "不进 picks" in res.summary
    # 预算：分桶＋草稿合计仍受回执 2600 字上限
    assert len(res.summary) <= 2600


def test_kb_search_craft_三区已配置_不附草稿():
    uid, _nid, ctx, _ids = _run(_seed())
    _run(_add_entry(
        uid=uid, genre="都市异能", concept="文笔", title="白描克制",
        instruction="白描克制：叙述只写看得见的动作与物件。",
        payload={"slot": "craft", "craft": "叙述只写看得见的动作与物件", "name": "白描克制"},
        when={},
    ))
    _run(_write_style(ctx.root_path, {
        "role": "冷硬第三人称限知", "rules": ["短句"], "craft": [], "few_shot_examples": [],
    }))

    res = _run(_kb_search_craft(ctx, query="体温计 动作"))
    assert res.ok
    assert "本书文风三区未配置" not in res.summary


def test_draft_prose_plan_归档拒做():
    _uid, _nid, ctx, _ids = _run(_seed(archived=True))

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "提示词全文")

    res = _run(_go())
    assert not res.ok
    assert "已归档" in res.summary


def test_draft_prose_plan_缺prompt_服务端自动组装():
    """2026-12-14 真机实锤后的契约：prompt 缺省 = 服务端按本章素材现组。

    旧契约要求模型把整份 7000+ 字组装稿当 tool args 回传，输出撞 4096 token
    上限被截断，JSON 坏掉连出「参数不符合格式」错误卡。"""
    _uid, _nid, ctx, ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", picks=[{"entry_id": ids[0], "reason": "章纲桥段"}]
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    prompt = res.card["payload"]["prompt"]
    assert "体温计" in prompt  # 服务端组装稿（章纲素材）进卡
    assert len(res.card["payload"]["picks"]) == 1


def test_draft_prose_plan_extra_requirements_附在组装稿末尾():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", extra_requirements="多写对话，少用比喻"
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    prompt = res.card["payload"]["prompt"]
    assert "体温计" in prompt  # 组装稿在前
    assert "## 本次写作要求" in prompt
    assert "多写对话，少用比喻" in prompt
    assert prompt.index("体温计") < prompt.index("本次写作要求")


def test_draft_prose_plan_extra_requirements_描述性段长不误拦():
    """作家补充里描述现有段落字数（非配额指令）不得被字数线正则误拒。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(
            ctx, "vol-1-ch-1", extra_requirements="第 1 段只有 300 字，扩写一下；多写对话"
        )

    res = _run(_go())
    assert res.ok and res.card is not None
    assert "第 1 段只有 300 字" in res.card["payload"]["prompt"]


def test_draft_prose_plan_extra_requirements_超长拒收():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", extra_requirements="字" * 2001)

    res = _run(_go())
    assert not res.ok
    assert "extra_requirements 过长" in res.summary


def test_draft_prose_plan_组装为空_明确报错(monkeypatch):
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _empty(*_a, **_kw):
        return {"prompt": "", "has_outline": False, "warnings": []}

    monkeypatch.setattr("write.chapter_writer.assemble_write_prompt", _empty)

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1")

    res = _run(_go())
    assert not res.ok
    assert "组装稿为空" in res.summary


def test_draft_prose_plan_空章纲与告警_回执透出(monkeypatch):
    """服务端组装路径要与 read_write_prompt 同口径透出空章纲/组装告警（review P2）。

    旧流程模型必调 read_write_prompt，能拿到「章纲还是空的，先补再出卡」；
    新路径改成 draft_prose_plan 内部组装后不能把这个信号吞掉。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _empty_outline(*_a, **_kw):
        return {
            "prompt": "## 当前章节\n章纲：\n",
            "has_outline": False,
            "warnings": ["本章挑战为空"],
        }

    monkeypatch.setattr("write.chapter_writer.assemble_write_prompt", _empty_outline)

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1")

    res = _run(_go())
    assert res.ok and res.card is not None
    assert "章纲还是空的" in res.summary
    assert "组装告警" in res.summary and "本章挑战为空" in res.summary
    # 告警置顶：回执按 400 字截尾也不能被条目说明挤掉
    assert res.summary.index("章纲还是空的") < res.summary.index("正文方案已出")


def test_draft_prose_plan_组装稿超长_指向素材(monkeypatch):
    """服务端组装稿超长时模型无从「精简提示词」——话术要指向素材本身。"""
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _huge(*_a, **_kw):
        return {"prompt": "字" * 20001, "has_outline": True, "warnings": []}

    monkeypatch.setattr("write.chapter_writer.assemble_write_prompt", _huge)

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1")

    res = _run(_go())
    assert not res.ok
    assert "超长" in res.summary and "素材" in res.summary
    assert "精简提示词" not in res.summary


def test_draft_prose_plan_超长prompt拒收():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "字" * 20001)

    res = _run(_go())
    assert not res.ok
    assert "超长" in res.summary


def test_draft_prose_plan_上限边界_两万放行():
    _uid, _nid, ctx, _ids = _run(_seed())

    async def _go():
        return await _draft_prose_plan(ctx, "vol-1-ch-1", "字" * 20000)

    res = _run(_go())
    assert res.ok and len(res.card["payload"]["prompt"]) == 20000


def test_域收口_三工具全登记():
    from assistant.scopes import tools_for_thread, validate_scopes
    from assistant.tools import TOOL_REGISTRY

    names = {t.name for t in TOOL_REGISTRY}
    assert validate_scopes(names) == []
    thread_tools = tools_for_thread("ch:prose")
    assert {"kb_search_craft", "read_write_prompt", "draft_prose_plan"} <= thread_tools


def test_书副本全书级条目计入草稿来源():
    """c-agent-prose-kb-picks review 修复：启用库的书（书级副本）也要算全书级
    文笔/文风，不能因为 load_style_entries 只查账号库＋基线就误报「没有条目」。"""
    from models.kb import KbBookEntry

    uid, nid, _ctx, _ids = _run(_seed())
    # src_key 必须非空且唯一：kb_baseline_reconnect 的用例查全表副本集合，
    # 残留一行 src_key='' 会让它的集合断言多出一个空串（CI 全量顺序实锤）。
    copy_key = f"selftest:{uuid.uuid4().hex[:8]}"

    async def _add():
        async with async_session() as db:
            row = KbBookEntry(
                novel_id=nid, user_id=uid, genre="都市异能", concept="文笔",
                title="白描克制", instruction="白描克制：叙述只写看得见的动作。",
                payload_json="{}", when_json="{}", status="active",
                src_kind="book_copy", src_ref="", src_key=copy_key,
            )
            db.add(row)
            await db.commit()
            return row.id

    row_id = _run(_add())
    try:
        async def _go():
            from assistant.tools_kb import _book_base_style_entries

            async with async_session() as db:
                return await _book_base_style_entries(db, nid, "都市异能")

        rows = _run(_go())
        assert [getattr(r, "title", "") for r in rows] == ["白描克制"]
    finally:
        async def _clean():
            async with async_session() as db:
                row = await db.get(KbBookEntry, row_id)
                if row is not None:
                    await db.delete(row)
                    await db.commit()

        _run(_clean())


def test_书级文风过滤_用本书题材且排除跨题材副本():
    """c-agent-kb-memory 1.3：书副本存在时也要取本书 genre；跨题材副本不进
    文风检索/全书级草稿，避免空 genre 让同题材条目失配。"""
    from kb.service import _tags_for
    from models.kb import KbBookEntry, KbBookEntryTag

    uid, nid, ctx, _ids = _run(_seed(genre="都市异能"))

    async def _add_copies():
        added_ids = []
        specs = [
            ("SAME SCENE STYLE", "都市异能", {"scene": "日常"}),
            ("CROSS SCENE STYLE", "玄幻", {"scene": "日常"}),
            ("BASE SAME STYLE", "都市异能", {}),
            ("BASE CROSS STYLE", "玄幻", {}),
        ]
        async with async_session() as db:
            for title, genre, when in specs:
                payload = {"instruction": f"{title} 要写得克制", "slot": "craft"}
                row = KbBookEntry(
                    novel_id=nid, user_id=uid, genre=genre, concept="文笔",
                    concept_id=f"{genre}:文笔", title=title,
                    instruction=f"{title} 要写得克制",
                    payload_json=json.dumps(payload, ensure_ascii=False),
                    when_json=json.dumps(when, ensure_ascii=False), status="active",
                    src_kind="book_copy", src_ref=nid,
                    src_key=f"stylefilter:{uuid.uuid4().hex}",
                )
                db.add(row)
                await db.flush()
                added_ids.append(row.id)
                for dim, value in _tags_for(row, payload, when):
                    db.add(KbBookEntryTag(
                        entry_id=row.id, novel_id=nid, user_id=uid,
                        dim=dim, value=value,
                    ))
            await db.commit()
        return added_ids

    added_ids = _run(_add_copies())
    try:
        async def _go():
            return await _kb_search_craft(ctx, query="体温计 日常")

        res = _run(_go())
        assert res.ok
        assert "SAME SCENE STYLE" in res.summary
        assert "CROSS SCENE STYLE" not in res.summary
        assert "BASE SAME STYLE" in res.summary
        assert "BASE CROSS STYLE" not in res.summary
    finally:
        async def _clean():
            from sqlalchemy import delete as sa_delete

            async with async_session() as db:
                await db.execute(sa_delete(KbBookEntryTag).where(
                    KbBookEntryTag.entry_id.in_(added_ids)
                ))
                await db.execute(sa_delete(KbBookEntry).where(
                    KbBookEntry.id.in_(added_ids)
                ))
                await db.commit()

        _run(_clean())


async def _seed_with_existing_prose() -> tuple[ToolContext, str, list[str]]:
    from chapters.store import save_chapter

    uid, _nid, ctx, ids = await _seed()
    await save_chapter(ctx.root_path, "vol-1-ch-1", {"prose": "林野已经写下的正文段落。"})
    return ctx, uid, ids


def _ctx_with_waiter(ctx: ToolContext, waiter) -> ToolContext:
    from dataclasses import replace

    return replace(ctx, runtime_ask_user_question=waiter)


@pytest.mark.asyncio
async def test_draft_prose_plan_existing_prose_asks_shared_choice_and_rewrites():
    from assistant.tools import ToolResult

    ctx, _uid, ids = await _seed_with_existing_prose()
    asked = {}

    async def waiter(payload):
        asked["questions"] = payload["questions"]
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "scope", "selected": ["整章重写"]}],
                }
            },
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter),
        "vol-1-ch-1",
        "提示词全文",
        picks=[{"entry_id": ids[0], "reason": "切中冲突"}],
    )
    question = asked["questions"][0]
    assert question["id"] == "scope"
    assert question["allow_custom"] is False
    assert [o["label"] for o in question["options"]] == ["整章重写", "只续写 / 补结尾"]
    assert res.ok is True
    assert res.card["kind"] == "prose_plan"
    assert res.card["payload"]["has_existing_prose"] is True


@pytest.mark.asyncio
async def test_draft_prose_plan_existing_prose_continue_emits_no_plan_card():
    from assistant.tools import ToolResult

    ctx, _uid, _ids = await _seed_with_existing_prose()

    async def waiter(payload):
        return ToolResult(
            ok=True,
            summary="用户已回答：",
            meta={
                "user_question": {
                    "status": "answered",
                    "answers": [{"question_id": "scope", "selected": ["只续写 / 补结尾"]}],
                }
            },
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter), "vol-1-ch-1", "提示词全文"
    )
    assert res.ok is True
    assert res.card is None
    assert "不出整章方案卡" in res.summary
    assert "补足字数" in res.summary


@pytest.mark.asyncio
async def test_draft_prose_plan_existing_prose_skip_refuses_to_pick_a_scope():
    from assistant.tools import ToolResult

    ctx, _uid, _ids = await _seed_with_existing_prose()

    async def waiter(payload):
        return ToolResult(
            ok=True,
            summary="用户跳过了这个问题。",
            meta={"user_question": {"status": "skipped", "answers": []}},
        )

    res = await _draft_prose_plan(
        _ctx_with_waiter(ctx, waiter), "vol-1-ch-1", "提示词全文"
    )
    assert res.ok is False
    assert res.card is None
    assert "跳过" in res.summary


@pytest.mark.asyncio
async def test_draft_prose_plan_existing_prose_explicit_mode_skips_question():
    ctx, _uid, _ids = await _seed_with_existing_prose()
    rewrite = await _draft_prose_plan(
        ctx, "vol-1-ch-1", "提示词全文", mode="rewrite"
    )
    assert rewrite.ok is True
    assert rewrite.card["kind"] == "prose_plan"

    cont = await _draft_prose_plan(
        ctx, "vol-1-ch-1", "提示词全文", mode="continue"
    )
    assert cont.ok is True
    assert cont.card is None
    assert "不出整章方案卡" in cont.summary
