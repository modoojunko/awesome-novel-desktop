import { describe, expect, it } from "vitest";
import {
  chapterAssistantFieldsToOgForm,
  chapterAssistantFieldsToPartial,
  ogFormToAssistantFlat,
  ogUncapturedDirtyFields,
  ogToForm,
  ogToPartial,
} from "@/components/novel/workbench/chapterForm";

describe("chapterAssistantFields*（章纲可见写回）", () => {
  it("同一族多字段都保留（summary+characters / required_changes+prohibitions）", () => {
    const form = chapterAssistantFieldsToOgForm({
      summary: "新概要",
      characters: ["林野", "阿禾"],
      required_changes: ["拿到钥匙"],
      prohibitions: ["不许圣母"],
    });
    expect(form.summary).toBe("新概要");
    expect(form.chars).toBe("林野\n阿禾");
    expect(form.changes).toBe("拿到钥匙");
    expect(form.ban).toBe("不许圣母");

    const partial = chapterAssistantFieldsToPartial({
      summary: "新概要",
      characters: ["林野", "阿禾"],
      required_changes: ["拿到钥匙"],
      prohibitions: ["不许圣母"],
    });
    expect(partial.outline).toEqual({ summary: "新概要", characters: ["林野", "阿禾"] });
    expect(partial.memo).toEqual({
      required_changes: ["拿到钥匙"],
      prohibitions: ["不许圣母"],
    });
  });

  it("只提交本次字段：未传入的族不出现", () => {
    const partial = chapterAssistantFieldsToPartial({ challenge: "新挑战" });
    expect(partial).toEqual({ challenge: "新挑战" });
  });

  it("word_target / plot_items / mood / stage 映射", () => {
    const form = chapterAssistantFieldsToOgForm({
      word_target: 3200,
      plot_items: ["第一段", "第二段"],
      primary_mood: "压抑",
      plot_stage: "冲突初现",
    });
    expect(form.wt).toBe("3200");
    expect(form.plots).toEqual(["第一段", "第二段"]);
    expect(form.mood).toBe("压抑");
    expect(form.stage).toBe("冲突初现");

    const partial = chapterAssistantFieldsToPartial({
      word_target: 3200,
      plot_items: ["第一段"],
      primary_mood: "压抑",
      plot_stage: "冲突初现",
    });
    expect(partial.word_target).toBe(3200);
    expect(partial.plot_items).toEqual(["第一段"]);
    expect(partial.emotional_design).toEqual({ primary_mood: "压抑" });
    expect(partial.plot_stage).toBe("冲突初现");
  });

  it("兑现与约束映射：must_resolve/must_hold ↔ mres/mhold", () => {
    const form = chapterAssistantFieldsToOgForm({
      must_resolve: ["收旧刀"],
      must_hold: ["吊着真相"],
    });
    expect(form.mres).toBe("收旧刀");
    expect(form.mhold).toBe("吊着真相");
  });

  it("payoff 整表合同：单键写带上兄弟列表现值，双键写都取本次值", () => {
    // 单键写：兄弟列表来自 currentPayoff——不被保存端整表替换清空
    const partial = chapterAssistantFieldsToPartial(
      { must_resolve: ["新回收"] },
      { must_resolve: ["旧伏笔"], must_hold: ["旧悬念"] },
    );
    expect(partial.memo?.payoff_plan).toEqual({
      must_resolve: ["新回收"],
      must_hold: ["旧悬念"],
    });

    // 兄弟列表缺失（空表单）→ 空数组
    const fromEmpty = chapterAssistantFieldsToPartial(
      { must_hold: ["新悬念"] },
      {},
    );
    expect(fromEmpty.memo?.payoff_plan).toEqual({
      must_resolve: [],
      must_hold: ["新悬念"],
    });

    // 双键一次写：都取本次值，现值不渗入
    const both = chapterAssistantFieldsToPartial(
      { must_resolve: ["新回收"], must_hold: ["新悬念"] },
      { must_resolve: ["旧伏笔"], must_hold: ["旧悬念"] },
    );
    expect(both.memo?.payoff_plan).toEqual({
      must_resolve: ["新回收"],
      must_hold: ["新悬念"],
    });

    // 未提及 payoff：不出现在 partial（缺键＝保存端保持现值）
    const untouched = chapterAssistantFieldsToPartial(
      { challenge: "新挑战" },
      { must_resolve: ["旧伏笔"], must_hold: ["旧悬念"] },
    );
    expect(untouched.memo).toBeUndefined();
  });
});

describe("章纲旧表单覆盖回归（c-agent-visible-page-fill）", () => {
  it("助手写入后作家编辑其它字段并保存：助手字段保持新值", () => {
    const existing = { outline: { summary: "旧概要", characters: [] } };
    const oldForm = ogToForm(existing as never);
    const afterAssistant = {
      ...oldForm,
      ...chapterAssistantFieldsToOgForm({ summary: "助手新概要" }),
    };
    // 作家随后编辑另一个字段并触发保存
    const editing = { ...afterAssistant, challenge: "作家新挑战" };
    const partial = ogToPartial(editing, existing as never);
    expect(partial.outline?.summary).toBe("助手新概要");
    expect(partial.challenge).toBe("作家新挑战");
  });
});

describe("ogFormToAssistantFlat（章纲 dirty 判定）", () => {
  it("表单值扁平化后与后端字段键对齐", () => {
    const flat = ogFormToAssistantFlat({
      ...ogToForm({ outline: { summary: "概要", characters: ["甲", "乙"] } } as never),
      changes: "变化一\n变化二",
      mres: "收旧刀",
      mhold: "吊着真相",
      wt: "3000",
      plots: ["场景一"],
    });
    expect(flat.summary).toBe("概要");
    expect(flat.characters).toEqual(["甲", "乙"]);
    expect(flat.required_changes).toEqual(["变化一", "变化二"]);
    expect(flat.must_resolve).toEqual(["收旧刀"]);
    expect(flat.must_hold).toEqual(["吊着真相"]);
    expect(flat.word_target).toBe(3000);
    expect(flat.plot_items).toEqual(["场景一"]);
  });

  it("读者获得/标题未被助手快照 specs 覆盖：dirty 时必须可判定为非捕获字段", () => {
    const base = ogToForm({ outline: { summary: "概要", characters: [] } } as never);
    expect(ogUncapturedDirtyFields(base, base)).toEqual([]);
    expect(
      ogUncapturedDirtyFields(
        { ...base, payoffs: [{ k: "clue", d: "钥匙上刻着旧楼门牌" }] },
        base,
      ),
    ).toEqual(["payoffs"]);
    expect(ogUncapturedDirtyFields({ ...base, title: "新章名" }, base)).toEqual([
      "title",
    ]);
    // 已捕获的 summary 变化不算 uncaptured
    expect(ogUncapturedDirtyFields({ ...base, summary: "新概要" }, base)).toEqual([]);
  });
});
