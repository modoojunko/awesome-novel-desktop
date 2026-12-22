"""页签独立流程（c-agent-fleet 改型）契约测试。

- thread→域映射：封闭校验（30 工具无漏挂无越引用）＋声明面收窄（og 15/vol 19…）
- 域外调用不执行：settings 线程调卷纲工具＝引导话术收口，零工具执行
- 域标签：step 事件带 domain（共享读省略）；目录按线程过滤；纪律分节随域
- 线程独立性：双线程并发 run 各自落位互不串写
"""

import asyncio

import pytest

from assistant import loop as loop_mod
from assistant.loop import AgentLoop, LoopConfig
from assistant.scopes import (
    discipline_of_thread,
    domain_label_of_thread,
    tools_for_thread,
    validate_scopes,
)
from assistant.tools import TOOL_REGISTRY, Tool, ToolResult


def test_scope_closure_and_coverage():
    """启动校验：注册表 30 工具无漏挂（任何页签都够得着）无越引用。"""
    errs = validate_scopes({t.name for t in TOOL_REGISTRY})
    assert errs == [], f"域映射漏配：{errs}"


def test_declared_tools_narrowed_per_thread():
    """声明面按线程收窄：og 15 个（含共享读），且不含卷纲写工具。"""
    og = tools_for_thread("ch:og")
    assert len(og) < len(TOOL_REGISTRY)
    assert "draft_chapter_plot" in og
    assert "write_volume_fields" not in og
    # 共享读恒在
    assert "read_progress" in og and "read_settings" in og
    # 全量目录 vs 域目录（text 协议路径）
    from assistant.tools import tool_catalog_text

    full = tool_catalog_text()
    og_text = tool_catalog_text("ch:og")
    assert len(og_text) < len(full)
    assert "draft_chapter_plot" in og_text and "write_volume_fields" not in og_text
    # 空 thread＝不收窄（旧调用/兜底路径兼容）
    assert len(tool_catalog_text()) == len(full)


def test_catalog_has_kind_labels_and_boundary_block():
    """能力边界与产卡语义由注册表派生注入（c-agent-action-contract）。

    生成正文边界随 c-agent-dialog-prose 改写：三段式编排＋方案卡＋不代笔。"""
    from assistant.tools import tool_catalog_text

    text = tool_catalog_text()
    assert "〔读〕" in text and "〔产卡·不写书〕" in text and "〔写·授权〕" in text
    assert "清单外不存在" in text
    assert "生成正文走方案卡" in text
    assert "draft_prose_plan" in text
    assert "不得在对话里直接输出章节正文代笔" in text
    assert "不得说「已落库" in text
    # 字节稳定（前缀缓存）：同注册表快照两次输出一致
    assert text == tool_catalog_text()
    # 域收窄仍带边界块
    assert "生成正文走方案卡" in tool_catalog_text("ch:og")


def test_discipline_per_thread(monkeypatch):
    """域纪律分节随域切换；共享段（身份）不受影响。"""
    # 单测钉 C 端兜底稿：强制 pack 缺失，避免本机装了包时断言漂移
    from assistant import prompt_text

    monkeypatch.setattr(prompt_text, "json_map", lambda name: None)
    assert discipline_of_thread("ch:og").startswith("章纲纪律")
    assert discipline_of_thread("ch:prose").startswith("正文纪律")
    assert discipline_of_thread("vol").startswith("卷纲纪律")
    assert discipline_of_thread("set:x").startswith("设定纪律")
    # 拆卷/章纲引导纪律（c-agent-plan-discipline，awesome-novel 实践引入）：
    # 卷纲=入口分人＋问最后一幕＋三向核对＋结构提案兜底；章纲=备料四样＋底座
    # 校准＋差不多追问＋分工铁律＋「哪部分要调整」收尾。
    vol_disc = discipline_of_thread("vol")
    for kw in ("两条铁律", "严格按序", "最后一幕", "三向核对", "边走边看", "记「待定」", "add_volume", "draft_volume_expand", "跟作家说话全用日常话", "ask_user_question"):
        assert kw in vol_disc, f"卷纲纪律缺特征串：{kw}"
    og_disc = discipline_of_thread("ch:og")
    for kw in ("两条铁律", "把卷纲里已经定好的安排说给作家听", "假设前提", "材料里没有的不编", "哪部分要调整", "钩子账本", "read_settings(hooks)", "跟作家说话全用日常话", "结尾停在下件事马上要发生的那一刻", "ask_user_question"):
        assert kw in og_disc, f"章纲纪律缺特征串：{kw}"
    # 设定顺序与简介访谈（c-agent-intro-interview）：前项是后项的输入，起草当前项
    # 不预读后面的项；简介先问三问再出卡，不在对话里直接写。
    set_disc = discipline_of_thread("set:intro")
    for kw in (
        "题材→简介→世界→角色→主线", "不要预读后面的项", "想写个什么故事",
        "直接调 settings_genre_pick", "basis=description", "basis=title",
        "统一问题面板", "同一轮等作家回答", "answers",
        "skipped=true", "draft_arc 的 material",
    ):
        assert kw in set_disc
    # 默认域＝仅全局背景段（c-agent-writing-flow-context：背景全域注入，域纪律仍随域）
    from assistant.scopes import WORKFLOW_BACKGROUND

    assert discipline_of_thread("") == WORKFLOW_BACKGROUND
    from assistant.prompts import build_system_prompt

    og_sys = build_system_prompt("身份", "书情", thread="ch:og",
                                 domain_discipline=discipline_of_thread("ch:og"))
    prose_sys = build_system_prompt("身份", "书情", thread="ch:prose",
                                    domain_discipline=discipline_of_thread("ch:prose"))
    assert "章纲纪律" in og_sys and "章纲纪律" not in prose_sys
    assert "正文纪律" in prose_sys and "人味红线" in prose_sys
    # 书级通用 vs 章级场景的裁决口径（c-agent-prose-kb-picks）：去重与剧情判断、
    # 作者影子优先——纪律层可见，agent 出卡时照此写理由。
    prose_disc = discipline_of_thread("ch:prose")
    for kw in (
        "书级三区是全书通用基线", "同义/近义", "贴场面节奏", "章级文风影子优先",
        # c-prose-plan-word-target：已有正文先问范围＋不得压低系统字数线
        "已有正文", "整章重写", "续写", "补足字数", "已达标",
        "不得在提示词里另立", "不得写每场/每节/每段多少字",
    ):
        assert kw in prose_disc
    assert "身份" in og_sys  # 共享身份段不变


def test_workflow_background_in_every_thread(monkeypatch):
    """写作流程背景段全域注入（c-agent-writing-flow-context）：概念＋能力指针＋判断启发。

    事故实锤（2026-11-19）：模型不知「归档＝本章完结信号」，对已写完未归档的前沿章
    锚死「下一章」。背景段给概念与 read_progress 指针，行为决策留给模型（boss 拍板：
    不铸硬闸、不搞窄正则 prime）。"""
    from assistant import prompt_text
    from assistant.scopes import WORKFLOW_BACKGROUND, discipline_of_thread

    monkeypatch.setattr(prompt_text, "json_map", lambda name: None)
    # 关键语义钉：归档＝完结信号；拿不准先查进度——启发式，非强制脚本
    assert "归档是「这一章完结」的唯一信号" in WORKFLOW_BACKGROUND
    assert "read_progress" in WORKFLOW_BACKGROUND
    assert "拿不准就先调 read_progress" in WORKFLOW_BACKGROUND
    # 全域可及（含默认域）：写作流程是书级背景，不随页签缺席
    for t in ("ch:og", "ch:prose", "vol", "set:x", "preview", ""):
        assert "写作流程背景" in discipline_of_thread(t), t
    # 字节稳定：常量单源，重复拼装不漂移
    assert discipline_of_thread("ch:og").count("写作流程背景") == 1


def test_discipline_reads_prompt_pack_override(monkeypatch):
    """包里有 assistant_discipline 就整键覆盖；章节页签仍追加导航。"""
    from assistant import prompt_text

    pack = {
        "设定": "包里的设定纪律",
        "workflow": "包里的写作流程背景",
        "nav": "包里的导航纪律",
    }
    monkeypatch.setattr(prompt_text, "json_map", lambda name: pack)

    set_text = discipline_of_thread("set:intro")
    assert "包里的设定纪律" in set_text
    assert "包里的写作流程背景" in set_text
    assert "包里的导航纪律" not in set_text  # 设定页签不追加章节导航

    og_text = discipline_of_thread("ch:og")
    assert "包里的导航纪律" in og_text
    # 包没给章纲键 → 回落 C 端兜底稿，不整段丢
    assert "章纲纪律" in og_text


class _ScriptedClient:
    """按脚本回工具调用/收口（带 supports_native_tools）。"""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        text, calls = self.turns.pop(0) if self.turns else ("到这儿。", [])
        self.calls.append(
            {"messages": kwargs.get("messages"), "tools": kwargs.get("tools")}
        )
        yield StreamEvent(thinking="嗯")
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(text=text, is_done=True, tokens=5, tokens_in=10)

    async def chat(self, **kwargs):
        return "摘要"


def _tc(idx, name, args, call_id=None):
    import json

    return {
        "id": call_id or f"call_{idx}",
        "name": name,
        "arguments": args,
        "args_raw": json.dumps(args, ensure_ascii=False),
    }


def _fake_tool(monkeypatch, names: set[str]):
    executed: list[str] = []

    async def fake_run_tool(ctx, name, args):
        executed.append(name)
        return ToolResult(ok=True, summary=f"{name} 结果")

    def fake_get_tool(n):
        return Tool(name=n, kind="card", description="d", fn=fake_run_tool) if n in names else None

    monkeypatch.setattr(loop_mod, "get_tool", fake_get_tool)
    monkeypatch.setattr(loop_mod, "run_tool", fake_run_tool)
    return executed


@pytest.mark.asyncio
async def test_out_of_scope_tool_guided_not_executed(monkeypatch):
    """设定线程调卷纲工具（draft_volume_expand）＝引导收口，零执行。"""
    executed = _fake_tool(monkeypatch, {"draft_volume_expand"})
    client = _ScriptedClient(
        [
            ("", [_tc(0, "draft_volume_expand", {"line": "x"})]),
            ("这个是卷纲页签的事。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys",
        transcript=[], tool_ctx=None, config=LoopConfig(), harness="native",
    )
    loop.tool_ctx = type("Ctx", (), {"thread": "set:default"})()
    events = [e async for e in loop.run("帮我铺卷")]
    assert executed == [], "域外工具不得执行"
    assert loop.result.tool_calls == 0
    assert not [e for e in events if e["type"] == "step_start"]
    row = next(m for m in loop.transcript if m.get("role") == "tool")
    assert "卷纲" in row["content"]
    assert loop.result.final_reply == "这个是卷纲页签的事。"


@pytest.mark.asyncio
async def test_in_scope_tool_executes_and_labels_domain(monkeypatch):
    """卷纲线程调本域工具＝执行＋step 事件带 domain=卷纲。"""
    executed = _fake_tool(monkeypatch, {"draft_volume_expand"})
    client = _ScriptedClient(
        [
            ("", [_tc(0, "draft_volume_expand", {"line": "逃出船坞"})]),
            ("铺好了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys",
        transcript=[], tool_ctx=None, config=LoopConfig(), harness="native",
    )
    loop.tool_ctx = type("Ctx", (), {"thread": "vol"})()
    events = [e async for e in loop.run("铺卷")]
    assert executed == ["draft_volume_expand"]
    step_start = next(e for e in events if e["type"] == "step_start")
    assert step_start.get("domain") == "卷纲"
    step_end = next(e for e in events if e["type"] == "step_end")
    assert step_end.get("domain") == "卷纲"
    assert domain_label_of_thread("vol") == "卷纲助手"


@pytest.mark.asyncio
async def test_shared_read_carries_thread_domain(monkeypatch):
    """域标签＝当前线程域（轨迹即本页签助手的流程——共享读也随页签标域）；
    thread 空＝不标（旧调用/兜底路径向后兼容口径）。"""
    _fake_tool(monkeypatch, {"read_progress"})
    client = _ScriptedClient(
        [
            ("", [_tc(0, "read_progress", {})]),
            ("第 7 章。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys",
        transcript=[], tool_ctx=None, config=LoopConfig(), harness="native",
    )
    loop.tool_ctx = type("Ctx", (), {"thread": "set:default"})()
    events = [e async for e in loop.run("进度")]
    step_start = next(e for e in events if e["type"] == "step_start")
    assert step_start.get("domain") == "设定"
    # thread 空＝无域标签（旧路径兼容）
    client2 = _ScriptedClient(
        [("", [_tc(0, "read_progress", {})]), ("好。", [])]
    )
    loop2 = AgentLoop(
        client=client2, system="sys",
        transcript=[], tool_ctx=None, config=LoopConfig(), harness="native",
    )
    events2 = [e async for e in loop2.run("进度")]
    step_start2 = next(e for e in events2 if e["type"] == "step_start")
    assert "domain" not in step_start2


@pytest.mark.asyncio
async def test_two_threads_concurrent_isolated(monkeypatch):
    """跨线程并发：两会话各自跑完，消息/结果互不串写（独立流程守卫）。"""
    _fake_tool(monkeypatch, {"read_progress"})

    async def slow_tool(ctx, name, args):
        await asyncio.sleep(0.02)
        return ToolResult(ok=True, summary=f"结果-{args.get('mark', '')}")

    fake = Tool(name="read_progress", kind="read", description="d", fn=slow_tool)
    monkeypatch.setattr(loop_mod, "get_tool", lambda n: fake)
    monkeypatch.setattr(loop_mod, "run_tool", slow_tool)

    results: dict[str, str] = {}

    async def run_one(tag: str, thread: str) -> None:
        client = _ScriptedClient(
            [("", [_tc(0, "read_progress", {"mark": tag})]), (f"答{tag}", [])]
        )
        loop = AgentLoop(
            client=client, system="sys", transcript=[], tool_ctx=None,
            config=LoopConfig(), harness="native",
        )
        loop.tool_ctx = type("Ctx", (), {"thread": thread})()
        _ = [e async for e in loop.run(f"问{tag}")]
        results[tag] = loop.result.final_reply

    await asyncio.gather(run_one("A", "ch:og"), run_one("B", "set:default"))
    assert results == {"A": "答A", "B": "答B"}


def test_chips_agent_tools_declared_in_their_threads():
    """chips↔域对照回归钉（2026-11-16 实锤：check_consistency 出现在 5 个页签
    chips 里但域映射只配了 og/vol——体检 chip 断）。前端 chatRegistry 的
    agent 工具 chip→thread 表镜像于此；前端动作类 chip（open 面板）不在表内。"""
    # 镜像 chatRegistry.ts byTab/byPanel（agent 工具 key only）
    chip_tools_by_thread = {
        "ch:og": ["draft_chapter_split", "draft_chapter_plot", "check_consistency", "settings_og_fill"],
        "ch:settings": ["check_consistency"],
        "ch:relations": ["check_consistency"],
        "ch:hooks": [
            "check_consistency",
            "settings_hooks_draft",
            "settings_hooks_check",
            "hooks_payoff",
            "hooks_check_one",
        ],
        "ch:actions": [],  # ch:style 页签随章级文风影子退役
        "ch:prose": [],
        "vol": ["draft_volume_expand", "draft_chapter_split", "check_consistency"],
        "set:chars": ["draft_arc", "check_consistency"],
        "set:genre": ["settings_genre_core_promise", "settings_genre_forbidden_list",
                      "settings_genre_cost_ratio", "settings_genre_battlefield"],
        "set:intro": ["settings_intro"],
        "set:foreshadow": [
            "settings_hooks_draft",
            "settings_hooks_check",
            "hooks_payoff",
            "hooks_check_one",
        ],
        "set:arc": ["draft_arc", "check_consistency"],
        "set:style": ["draft_style"],  # 按题材填文风＝open chip 不在表内
        "preview": [],
    }
    registry = {t.name for t in TOOL_REGISTRY}
    for thread, tools in chip_tools_by_thread.items():
        declared = tools_for_thread(thread)
        for tool in tools:
            assert tool in registry, f"chip 引用了注册表外工具：{thread} {tool}"
            assert tool in declared, f"页签 {thread} 的 chip 工具 {tool} 未在该线程域内声明——chip 会吃到域外引导"


@pytest.mark.asyncio
async def test_consecutive_duplicate_call_blocked(monkeypatch):
    """连续同工具同参数＝模型原地重跑劝退（抽卡连抽类）：第二次不执行，
    回喂去重话术；异参调用不受影响。"""
    executed = _fake_tool(monkeypatch, {"read_progress"})
    client = _ScriptedClient(
        [
            ("", [_tc(0, "read_progress", {"n": 1}), _tc(1, "read_progress", {"n": 1})]),
            ("都看完了。", []),
        ]
    )
    loop = AgentLoop(
        client=client, system="sys",
        transcript=[], tool_ctx=None, config=LoopConfig(), harness="native",
    )
    loop.tool_ctx = type("Ctx", (), {"thread": "vol"})()
    _ = [e async for e in loop.run("hi")]
    assert executed == ["read_progress"], "同参重复调用只执行第一次"
    assert loop.result.tool_calls == 1
    assert loop.result.final_reply == "都看完了。"
