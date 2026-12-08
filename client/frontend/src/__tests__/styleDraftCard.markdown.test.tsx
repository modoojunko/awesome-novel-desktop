// c-style-draft-card-markdown：style_draft 卡正文 markdown 化（12-08 boss：卡内
// 文字无样式，按 markdown 渲染）——rules/craft/tics/samples 逐条成行（真 ol/ul
// 列表，不再 join 成字墙），行内 **粗体**/`code` 走 mdInline，HTML 逐字保留。
import { describe, expect, it } from "vitest";
import type { ReactElement } from "react";
import { render, screen } from "@testing-library/react";

import { CardBody, mdInline } from "@/components/novel/chat/CardBody";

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
