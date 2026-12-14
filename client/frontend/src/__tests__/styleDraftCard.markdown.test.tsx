// c-style-draft-card-markdown：style_draft 卡正文 markdown 化（12-08 boss：卡内
// 文字无样式，按 markdown 渲染）——rules/craft/tics/samples 逐条成行（真 ol/ul
// 列表，不再 join 成字墙），行内 **粗体**/`code` 走 mdInline，HTML 逐字保留。
import { describe, expect, it } from "vitest";
import type { ReactElement } from "react";
import { render, screen } from "@testing-library/react";

import { CardBody, mdBlocks, mdInline } from "@/components/novel/chat/CardBody";

const PAYLOAD = {
  role: "冷峻克制的**第三人称**视角",
  rules: ["规则甲：不得使用/**现代网络语**"],
  craft: [
    "冷开场：每章第一句直接甩一条系统消息，让主角被动接招。",
    "NPC一本正经对撞主角吐槽：让NPC用最官方的腔调说最离谱的话。",
    "带<em>标签</em>的原文逐字保留不解释",
    "行内`pattern`码照样式上屏",
  ],
  banned: ["与此同时"],
  tics: [{ name: "不是而是", pattern: "不是[^，。]{1,10}而是" }],
  samples: ["系统公告：玩家'渥恩'已被全服通缉。"],
  keep: { craft: true },
};

describe("style_draft 卡 markdown 渲染（12-08 boss）", () => {
  it("craft/rules 逐条成行：每条一个 li，不再 join 成一堵字墙", () => {
    render(<CardBody kind="style_draft" payload={PAYLOAD} />);
    // 四个列表：硬约束(ol)＋描写手法(ol)＋句式规则(ul)＋示范段(ol)
    expect(screen.getAllByRole("list")).toHaveLength(4);
    const craftItems = screen.getAllByRole("list").flatMap((l) => Array.from(l.querySelectorAll("li")));
    expect(craftItems.some((li) => li.textContent === "冷开场：每章第一句直接甩一条系统消息，让主角被动接招。")).toBe(
      true,
    );
    // 手法第二条也在自己的 li 里（旧渲染会全部挤进同一个 span）
    expect(craftItems.some((li) => li.textContent?.startsWith("NPC一本正经对撞主角吐槽"))).toBe(true);
  });

  it("行内 **粗体** 渲染成 strong（role 与条目正文都吃 markdown）", () => {
    render(<CardBody kind="style_draft" payload={PAYLOAD} />);
    expect(screen.getByText("第三人称").tagName).toBe("STRONG");
    expect(screen.getByText("现代网络语").closest("strong")).not.toBeNull();
  });

  it("行内 `code` 渲染成 code", () => {
    render(<CardBody kind="style_draft" payload={PAYLOAD} />);
    expect(screen.getByText("pattern").tagName).toBe("CODE");
    expect(screen.getByText("不是而是：不是[^，。]{1,10}而是").closest("li")).not.toBeNull();
  });

  it("HTML 逐字保留不被解释——文本节点天然转义，不注 DOM", () => {
    render(<CardBody kind="style_draft" payload={PAYLOAD} />);
    expect(screen.getByText((_, el) => el?.textContent === "带<em>标签</em>的原文逐字保留不解释")).not.toBeNull();
    expect(document.querySelectorAll("em")).toHaveLength(0);
    expect(document.querySelectorAll("script")).toHaveLength(0);
  });

  it("keep 组「保留现值」标注与非列表区（禁用词顿号 join）回归钉", () => {
    render(<CardBody kind="style_draft" payload={PAYLOAD} />);
    expect(screen.getByText("描写手法（保留现值）")).not.toBeNull();
    expect(screen.getByText("硬约束")).not.toBeNull();
    expect(screen.getByText("与此同时")).not.toBeNull();
    expect(screen.getByText(/采纳只补空区/)).not.toBeNull();
  });

  it("mdInline 纯函数：无标记原样返回、粗体＋码混排拆分正确", () => {
    expect(mdInline("普通一句")).toEqual(["普通一句"]);
    const mixed = mdInline("前**中**后`码`尾");
    expect(mixed).toHaveLength(5); // 前 / <strong>中</strong> / 后 / <code>码</code> / 尾
    expect((mixed[1] as ReactElement<{ children: string }>).props.children).toBe("中");
    expect((mixed[3] as ReactElement<{ children: string }>).props.children).toBe("码");
  });
});

// 12-08 P1/P2（审计实锤后 boss 拍板都修）：章纲补全卡 fills 列表裸 JSON 退役＋
// cd-settings/cd-pre 两分支 LLM 长文本块级 markdown 渲染。
describe("章纲补全卡 fills 列表化（P1 裸 JSON 退役）", () => {
  it("列表键逐条成行，不再 JSON.stringify 整串上卡", () => {
    const { container } = render(
      <CardBody
        kind="text"
        payload={{
          chapter_ref: "ch_003",
          fills: {
            summary: "半蹲遭遇战",
            characters: ["张三（配角）：哨站医士", "李四（反派）：收账人"],
            changes: ["拿回合剂", "撕破账单"],
          },
        }}
      />,
    );
    // 出场角色＋必须完成的变化 两个有序列表；概要是标量 span
    expect(screen.getAllByRole("list")).toHaveLength(2);
    expect(screen.getByText("张三（配角）：哨站医士").closest("li")).not.toBeNull();
    expect(screen.getByText("拿回合剂").closest("li")).not.toBeNull();
    expect(screen.getByText("半蹲遭遇战")).toBeTruthy();
    // 红线钉：卡面不出现 JSON 数组字面量
    expect(container.textContent).not.toMatch(/\["/);
    expect(container.textContent).not.toMatch("JSON");
  });

  it("空数组/空串键不渲染空行；中文标签与过目提示回归钉", () => {
    render(
      <CardBody
        kind="text"
        payload={{ fills: { summary: "  ", characters: [] as string[], mood: "压抑" } }}
      />,
    );
    expect(screen.queryByText("一句话概要")).toBeNull();
    expect(screen.queryByText("出场角色")).toBeNull();
    // mood 标签逐字对齐章纲页格名＝主情绪（2026-12-11 纠偏，同 cardBody.test）
    expect(screen.getByText("主情绪")).toBeTruthy();
    expect(screen.getByText(/采纳后写进章纲并保存/)).toBeTruthy();
  });
});

describe("cd-settings/cd-pre 块级 markdown 渲染（P2）", () => {
  it("value 字符串：空行分段＋编号列表收 ol＋行内粗体", () => {
    render(
      <CardBody
        kind="text"
        payload={{ value: "题材是西式奇幻。\n\n1. 冷开场\n2. 硬悬念\n\n结尾带**强调**。" }}
      />,
    );
    const lists = screen.getAllByRole("list");
    expect(lists).toHaveLength(1);
    expect(lists[0].tagName).toBe("OL");
    expect(screen.getByText("冷开场").closest("li")).not.toBeNull();
    expect(screen.getByText("题材是西式奇幻。").closest("p")).not.toBeNull();
    expect(screen.getByText("强调").closest("strong")).not.toBeNull();
  });

  it("draft 字符串（推演/伏笔行文本）：- 行收 ul，正文分段保留", () => {
    render(
      <CardBody
        kind="text"
        payload={{ action: "simulate", chapter_ref: "ch_002", draft: "进场：哨站\n退场：账清\n\n- 子弹甲\n- 子弹乙" }}
      />,
    );
    const lists = screen.getAllByRole("list");
    expect(lists).toHaveLength(1);
    expect(lists[0].tagName).toBe("UL");
    expect(screen.getByText("子弹甲").closest("li")).not.toBeNull();
    // 进场/退场是连续行→同一段落（pre-wrap 保换行），整段断言
    expect(screen.getByText(/进场：哨站/).closest("p")).not.toBeNull();
    expect(screen.getByText(/进场：哨站/).textContent).toContain("退场：账清");
    expect(document.querySelector(".cd-pre")).not.toBeNull();
  });

  it("HTML 逐字保留＋`1.1` 小数不吃进列表", () => {
    const { container } = render(
      <CardBody kind="text" payload={{ value: "带<b>标签</b>的原文\n\n1.1 小节说明" }} />,
    );
    expect(document.querySelectorAll("b")).toHaveLength(0);
    expect(container.textContent).toContain("带<b>标签</b>的原文");
    expect(screen.queryAllByRole("list")).toHaveLength(0); // "1.1" 无标记后空白→段落
    expect(screen.getByText(/1\.1 小节说明/)).toBeTruthy();
  });

  it("mdBlocks 纯函数：中文顿号标记、混合列表切换、空文本", () => {
    expect(mdBlocks("")).toEqual([]);
    const blocks = mdBlocks("首段\n\n1、甲\n2、乙\n- 丙");
    // <p>首段</p> ＋ <ol>甲乙</ol>（"- 丙" 换列表型：收 ol 开 ul）
    expect(blocks).toHaveLength(3);
  });

  it("review finding 钉：非 1 起始序号保真——年份行不吞号（ol start）", () => {
    const { container } = render(
      <CardBody kind="text" payload={{ value: "1998、冬天的事\n1999、开春讨债" }} />,
    );
    const ol = container.querySelector("ol");
    expect(ol).not.toBeNull();
    expect(ol?.getAttribute("start")).toBe("1998");
    expect(screen.getByText("冬天的事").closest("li")).not.toBeNull();
    expect(screen.getByText("开春讨债").closest("li")).not.toBeNull();
    // 非连续序号 3/4/5 也照原序渲染
    const { container: c2 } = render(
      <CardBody kind="text" payload={{ value: "3. 第三条\n4. 第四条" }} />,
    );
    expect(c2.querySelector("ol")?.getAttribute("start")).toBe("3");
  });
});
