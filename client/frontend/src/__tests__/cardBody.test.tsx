// CardBody 渲染契约钉（c-agent-decision-archive 覆盖债补齐）：按 kind/payload 形态
// 逐分支渲染——report/pick/struct/角色草案/章纲补全/设定字段/卷纲草稿/一句话列表/
// 人话 draft/通用兜底/空渲染。纯渲染组件，零 mock。
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CardBody } from "@/components/novel/chat/CardBody";

function renderBody(kind: string, payload: unknown) {
  render(<CardBody kind={kind} payload={payload} />);
}

describe("CardBody 渲染分支", () => {
  it("report：分组逐项渲染＋状态类；空报告提示", () => {
    const { unmount } = render(
      <CardBody
        kind="report"
        payload={{ report: [{ name: "体检", items: [{ status: "ok", text: "主线一致" }] }] }}
      />,
    );
    expect(screen.getByText("体检")).toBeTruthy();
    expect(screen.getByText("主线一致")).toBeTruthy();
    unmount();
    render(<CardBody kind="report" payload={{ report: [] }} />);
    expect(screen.getByText("（报告为空）")).toBeTruthy();
  });

  it("pick：候选名＋理由", () => {
    render(
      <CardBody kind="pick" payload={{ candidates: [{ name: "路子一", rationale: "代价真" }] }} />,
    );
    expect(screen.getByText("路子一")).toBeTruthy();
    expect(screen.getByText(/代价真/)).toBeTruthy();
  });

  it("struct：角色数组渲染（含发散徽标＋锚点）", () => {
    render(
      <CardBody
        kind="struct"
        payload={{
          characters: [
            { name: "林野", role: "主角", persona: "冷硬巡护员", origin_note: "第1章埋" },
            { name: "银铎", role: "配角", persona: "配", origin: "divergent" },
          ],
        }}
      />,
    );
    expect(screen.getByText("林野")).toBeTruthy();
    expect(screen.getByText(/冷硬巡护员/)).toBeTruthy();
    expect(screen.getByText("草案·发散")).toBeTruthy();
    expect(screen.getByText(/锚点：第1章埋/)).toBeTruthy();
  });

  it("角色草案卡（character_draft）：字段化渲染＋testid", () => {
    render(
      <CardBody
        kind="text"
        payload={{
          character_draft: { name: "阿蓟", gender_age: "女 24", identity: "哨站医士" },
        }}
      />,
    );
    expect(screen.getByTestId("char-draft-card")).toBeTruthy();
    expect(screen.getByText("阿蓟")).toBeTruthy();
    expect(screen.getByText("哨站医士")).toBeTruthy();
  });

  it("章纲补全卡（fills）：中文标签字段化＋过目提示", () => {
    render(
      <CardBody
        kind="text"
        payload={{ fills: { summary: "半蹲遭遇战", mood: "高潮爆发", changes: ["x"] } }}
      />,
    );
    expect(screen.getByText(/半蹲遭遇战/)).toBeTruthy();
    // mood 逐字对齐章纲页格名＝主情绪（「阶段」是两代前旧叫法，2026-12-11 纠偏）
    expect(screen.getByText("主情绪")).toBeTruthy();
    expect(screen.getByText(/采纳后写进章纲并保存/)).toBeTruthy();
  });

  it("设定字段卡：字符串值直渲染（cd-settings）", () => {
    render(<CardBody kind="text" payload={{ value: "题材是西式奇幻" }} />);
    expect(screen.getByText("题材是西式奇幻")).toBeTruthy();
  });

  it("设定字段卡：对象值走通用人话渲染（禁裸 JSON）", () => {
    render(<CardBody kind="text" payload={{ result: { directions: "往回收" } }} />);
    expect(screen.getByText(/往回收/)).toBeTruthy();
  });

  it("题材词表卡：tagId 翻中文并逐条成行，不裸奔英文 id（2026-12-06 真机实锤）", () => {
    renderBody("text", {
      stype: "genre",
      field: "forbidden_list",
      value: [
        { tagId: "forbidden:no-deus-ex-machina" },
        { tagId: "forbidden:no-free-powerup" },
        { text: "禁止用现实游戏攻略直接解决异界难题" },
        { tagId: "forbidden:not-in-vocab", text: "" },
      ],
    });
    expect(screen.getByText("禁天降外援")).toBeTruthy();
    expect(screen.getByText("禁白捡神器")).toBeTruthy();
    expect(screen.getByText("禁止用现实游戏攻略直接解决异界难题")).toBeTruthy();
    // 未知 id 原样保留（不静默吞），候选逐条带编号
    expect(screen.getByText("forbidden:not-in-vocab")).toBeTruthy();
    expect(screen.getByText("候选 1")).toBeTruthy();
    expect(screen.getByText("候选 4")).toBeTruthy();
    expect(screen.queryByText(/forbidden:no-deus-ex-machina/)).toBeNull();
  });

  it("本小说斗什么卡（battlefield）：同走词表翻译", () => {
    renderBody("text", {
      stype: "genre",
      field: "battlefield",
      value: [{ tagId: "battlefield:resources" }, { tagId: "battlefield:status" }],
    });
    expect(screen.getByText("抢资源")).toBeTruthy();
    expect(screen.getByText("爬地位")).toBeTruthy();
    expect(screen.queryByText(/battlefield:/)).toBeNull();
  });

  it("吃苦指数卡：数值带标尺与锚点例句，不再是光秃一个 7", () => {
    renderBody("text", { stype: "genre", field: "cost_ratio", value: 7 });
    expect(screen.getByText(/7 分（1 最轻、10 最重）→ 折寿十年，换一次出手/)).toBeTruthy();
  });

  it("卷纲草稿卡（draft 对象）：字段化＋埋设揭示行", () => {
    render(
      <CardBody
        kind="text"
        payload={{
          draft: {
            name: "第二卷",
            summary: "血案收束",
            ending: "真相揭开",
            plants: ["p1", "p2"],
            reveals: ["r1"],
          },
        }}
      />,
    );
    expect(screen.getByText(/第二卷/)).toBeTruthy();
    expect(screen.getByText(/埋设 2 条 · 揭示 1 条/)).toBeTruthy();
  });

  it("diff.one_liner：一句话有序列表", () => {
    render(<CardBody kind="text" payload={{ diff: { one_liner: ["甲句", "乙句"] } }} />);
    expect(screen.getByText("甲句")).toBeTruthy();
    expect(screen.getByText("乙句")).toBeTruthy();
  });

  it("人话 draft（字符串）：pre 渲染＋裁剪 1200", () => {
    render(<CardBody kind="text" payload={{ draft: "推演：血族扑窗" } } />);
    expect(screen.getByText(/推演：血族扑窗/)).toBeTruthy();
  });

  it("通用兜底：未知 payload 结构化人话渲染（中文标签＋列表条目）", () => {
    render(
      <CardBody
        kind="text"
        payload={{ things: [{ name: "哨站", note: "外檐影" }], place: "旧街区" }}
      />,
    );
    expect(screen.getByText(/旧街区/)).toBeTruthy();
    expect(screen.getByText(/哨站/)).toBeTruthy();
  });

  it("通用兜底：纯字符串列表走 strings 臂", () => {
    render(<CardBody kind="text" payload={{ hints: ["短句", "口语"] }} />);
    expect(screen.getByText("短句")).toBeTruthy();
    expect(screen.getByText("口语")).toBeTruthy();
  });

  it("通用兜底：对象值走 object 臂（字段中文标签＋裁剪＋genericValue 兜底路径）", () => {
    // null → ""（过滤，genericValue 空值路径）；超长 → _clip 截断
    const meta: Record<string, unknown> = {
      style: "冷硬",
      pace: "快",
      empty: null,
      long: "长".repeat(180),
    };
    render(<CardBody kind="text" payload={{ tone: meta }} />);
    expect(screen.getByText("冷硬")).toBeTruthy();
    expect(screen.getByText("快")).toBeTruthy();
    expect(screen.getAllByText(/…/).length).toBeGreaterThan(0); // 截断发生
  });

  it("通用兜底：genericValue 数值/嵌套对象路径（String/JSON 兜底）", () => {
    render(<CardBody kind="text" payload={{ count: 3, meta: { deep: { a: 1 } } }} />);
    expect(screen.getByText(/3/)).toBeTruthy();
    expect(screen.getByText(/deep/)).toBeTruthy();
  });

  it("设定字段卡：result 为空对象 → generic null → 不渲染", () => {
    const { container } = render(<CardBody kind="text" payload={{ result: {} }} />);
    expect(container.querySelector(".cd-settings")).toBeNull();
  });

  it("全空 payload → 不渲染（null）", () => {
    const { container } = render(<CardBody kind="text" payload={{}} />);
    expect(container.querySelector(".cd-generic")).toBeNull();
  });

  it("字符串 payload 兜底：通用逐字行不适用（空白串）→ cd-pre 兜底", () => {
    // 真实调用面 payload 恒为对象；字符串 payload 的最后兜底行用空白串触达
    // （非空白字符串会走通用逐字行渲染——现行为如此）
    const { container } = render(<CardBody kind="text" payload={"   "} />);
    expect(container.querySelector(".cd-pre")?.textContent).toBe("   ");
  });
});

describe("CardBody 写法约束回显（c-agent-action-contract）", () => {
  it("通用兜底：constraints_used 显示为「写法约束」", () => {
    renderBody("text", {
      result: { constraints_used: ["真谛前期不点，中期撕开", "冷硬短句"] },
    });
    expect(screen.getByText("写法约束")).toBeTruthy();
    expect(screen.getByText(/真谛前期不点/)).toBeTruthy();
    expect(screen.getByText(/冷硬短句/)).toBeTruthy();
  });
});

describe("CardBody 题材采纳卡（c-agent-genre-pick）", () => {
  it("catalog 卡显示题材/子类/理由，不露裸键", () => {
    renderBody("text", {
      stype: "genre",
      field: "catalog",
      value: { theme: "都市", sub_genre: "都市职场", note: "书名带夜班与异能组织" },
    });
    expect(screen.getByTestId("genre-pick-card")).toBeTruthy();
    expect(screen.getByText("题材")).toBeTruthy();
    expect(screen.getByText("都市职场")).toBeTruthy();
    expect(screen.getByText("理由")).toBeTruthy();
    expect(screen.queryByText("value")).toBeNull();
  });

  it("core_promise 字段卡用字段中文名＋备注，不露裸 value", () => {
    renderBody("text", {
      stype: "genre",
      field: "core_promise",
      value: { value: "以弱破强的痛快", note: "读者要看到弱者翻盘" },
    });
    expect(screen.getByText("主要看什么 · 标签")).toBeTruthy();
    expect(screen.getByText("备注")).toBeTruthy();
    expect(screen.queryByText("value")).toBeNull();
  });
});

describe("主线 arc 卡标签", () => {
  it("fullstory/ending 走人话标签，不露内部键", () => {
    renderBody("text", {
      stype: "story",
      field: "arc",
      value: {
        fullstory: "从矿工做到术士",
        ending: { scene: "关门那一刻", hero: "成了守门人", tone: "冷" },
      },
    });
    expect(screen.getByText("全书走向")).toBeTruthy();
    expect(screen.getByText("从矿工做到术士")).toBeTruthy();
    expect(screen.getByText("结局画面")).toBeTruthy();
    expect(screen.getByText("主角终态")).toBeTruthy();
    expect(screen.getByText("基调")).toBeTruthy();
    expect(screen.queryByText("fullstory")).toBeNull();
  });

  it("校准卡三问全部上卡面，note 只落备注（review P2 盲采纳）", () => {
    renderBody("text", {
      stype: "story",
      field: "arc",
      arc_action: "calibrate",
      value: {
        scene: "火烧钟楼那一夜",
        hero: "独自守住了城门",
        tone: "又冷又燃",
        note: "把结局收紧到一夜之内",
      },
    });
    expect(screen.getByText("结局画面")).toBeTruthy();
    expect(screen.getByText("火烧钟楼那一夜")).toBeTruthy();
    expect(screen.getByText("主角终态")).toBeTruthy();
    expect(screen.getByText("独自守住了城门")).toBeTruthy();
    expect(screen.getByText("基调")).toBeTruthy();
    expect(screen.getByText("备注")).toBeTruthy();
    expect(screen.getByText("把结局收紧到一夜之内")).toBeTruthy();
  });
});

describe("世界观条目卡（draft_worldbuilding kv/faction）", () => {
  it("势力条目按「名＋内容」逐行，不出 0/1 编号", () => {
    renderBody("text", {
      topic: "势力",
      draft: "教会：掌圣徽",
      shape: "faction",
      value: [
        { name: "教会", note: "掌圣徽与审判" },
        { name: "王室", note: "收税与征兵" },
      ],
    });
    expect(screen.getByText("教会")).toBeTruthy();
    expect(screen.getByText("掌圣徽与审判")).toBeTruthy();
    expect(screen.getByText("王室")).toBeTruthy();
    expect(screen.queryByText("0")).toBeNull();
    expect(screen.queryByText("1")).toBeNull();
  });

  it("铁律条目按「名目＋内容」逐行，不露英文键 key", () => {
    renderBody("text", {
      topic: "世界铁律",
      draft: "铁律一：不许复活",
      shape: "kv",
      value: [{ key: "铁律一", value: "不许复活" }],
    });
    expect(screen.getByText("铁律一")).toBeTruthy();
    expect(screen.getByText("不许复活")).toBeTruthy();
    expect(screen.queryByText("key")).toBeNull();
  });
});
