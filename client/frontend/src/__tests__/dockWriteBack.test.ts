// dock 产物卡写回器钉（c-agent-panel-consolidate，review 补测试债）：
// - core_promise 特例：{value,note} dict 拆写两字段（review P2——原实现整 dict
//   塞 core_promise 且丢 note）；其余字段原样直写
// - 角色卡：空书第一张＝主角、非空＝配角（review P3）
// - 世界卡：双层 JSON 串剥壳存纯文本；条目格拒绝直写
// 打桩层＝@/lib/api＋@/lib/charactersApi（与 plotFlow 同款最小桩）。
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiState = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
}));
const charsState = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  patch: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiState }));
vi.mock("@/lib/charactersApi", () => ({ charactersApi: charsState }));

import {
  worldCardAdoptable,
  writeBackCharacter,
  writeBackSettingsField,
  writeBackWorld,
} from "@/lib/dockWriteBack";

const P = "p1";

beforeEach(() => {
  apiState.get.mockReset();
  apiState.put.mockReset();
  apiState.put.mockResolvedValue({});
  charsState.list.mockReset();
  charsState.create.mockReset();
  charsState.patch.mockReset();
  charsState.create.mockImplementation(async (_p, _n, _o) => ({ id: "new-1" }));
  charsState.patch.mockResolvedValue({});
});

describe("settings 字段卡写回", () => {
  it("core_promise {value,note} dict 拆写两字段（review P2）", async () => {
    apiState.get.mockResolvedValue({ core_promise: "", promise_note: "", forbidden_list: [] });
    await writeBackSettingsField(P, {
      stype: "genre", field: "core_promise",
      value: { value: "以弱破强", note: "读者要看到弱者翻盘" },
    });
    expect(apiState.get).toHaveBeenCalledWith(`/novels/${P}/settings/genre`);
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.core_promise).toBe("以弱破强");
    expect(putBody.promise_note).toBe("读者要看到弱者翻盘");
    expect(putBody.forbidden_list).toEqual([]); // 既有字段不被破坏
  });

  it("catalog 卡成对写 theme/sub_genre，保留其余字段", async () => {
    apiState.get.mockResolvedValue({
      theme: "悬疑", sub_genre: "", core_promise: "旧承诺", forbidden_list: ["x"],
    });
    const receipt = await writeBackSettingsField(P, {
      stype: "genre", field: "catalog",
      value: { theme: "都市", sub_genre: "都市职场", note: "标题带夜班" },
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.theme).toBe("都市");
    expect(putBody.sub_genre).toBe("都市职场");
    expect(putBody.core_promise).toBe("旧承诺");
    expect(putBody.forbidden_list).toEqual(["x"]);
    expect(receipt).toContain("01 题材");
  });

  it("数值/数组字段原样直写（cost_ratio）", async () => {
    apiState.get.mockResolvedValue({ cost_ratio: 5 });
    await writeBackSettingsField(P, { stype: "genre", field: "cost_ratio", value: 7 });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.cost_ratio).toBe(7);
  });

  it("battlefield {tagId|text} 归一成字符串再写（定对手卡）", async () => {
    apiState.get.mockResolvedValue({ battlefield: [] });
    await writeBackSettingsField(P, {
      stype: "genre", field: "battlefield",
      value: [{ tagId: "battlefield:status" }, { text: "脸面" }, ""],
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.battlefield).toEqual(["battlefield:status", "脸面"]);
  });

  it("core_promise 多看点数组：core_promise 置空、note 拼接（镜像面板多选语义）", async () => {
    apiState.get.mockResolvedValue({ core_promise: "", promise_note: "旧的句子", forbidden_list: [] });
    await writeBackSettingsField(P, {
      stype: "genre", field: "core_promise",
      value: [
        { value: "以弱破强", note: "弱者翻盘" },
        { value: "绝处逢生", note: "死里逃生" },
      ],
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.core_promise).toBe("");
    expect(putBody.promise_note).toContain("弱者翻盘");
    expect(putBody.promise_note).toContain("死里逃生");
    expect(putBody.forbidden_list).toEqual([]);
  });

  it("单条 dict 无 note：不洗掉既有 promise_note", async () => {
    apiState.get.mockResolvedValue({ core_promise: "", promise_note: "作家已有的一段话" });
    await writeBackSettingsField(P, {
      stype: "genre", field: "core_promise", value: { value: "以弱破强" },
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.core_promise).toBe("以弱破强");
    expect(putBody.promise_note).toBe("作家已有的一段话");
  });

  it("缺 stype/field/value 拒写", async () => {
    await expect(writeBackSettingsField(P, { stype: "genre", field: "", value: 1 })).rejects.toThrow("写入位置");
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("空候选的题材卡拒写，不清已有禁区/战场/看点", async () => {
    await expect(
      writeBackSettingsField(P, { stype: "genre", field: "forbidden_list", value: [] }),
    ).rejects.toThrow("没有候选");
    await expect(
      writeBackSettingsField(P, { stype: "genre", field: "battlefield", value: [] }),
    ).rejects.toThrow("没有候选");
    await expect(
      writeBackSettingsField(P, { stype: "genre", field: "core_promise", value: "" }),
    ).rejects.toThrow("没有可用看点");
    expect(apiState.put).not.toHaveBeenCalled();
  });

  it("story.synopsis 走专端点 /story（不是 /settings/story）", async () => {
    const receipt = await writeBackSettingsField(P, {
      stype: "story", field: "synopsis", value: "新的简介全文",
    });
    expect(apiState.get).not.toHaveBeenCalled();
    expect(apiState.put).toHaveBeenCalledWith(`/novels/${P}/story`, { synopsis: "新的简介全文" });
    expect(receipt).toContain("简介");
  });

  it("story.arc 起草走 /story/arc：全景+结局覆盖，保留其余字段", async () => {
    apiState.get.mockResolvedValue({
      fullstory: "旧全景",
      ending: { scene: "旧幕", hero: "旧人", tone: "旧调" },
      volumes: [1],
    });
    const receipt = await writeBackSettingsField(P, {
      stype: "story", field: "arc", arc_action: "draft",
      value: { fullstory: "新全景", ending: { scene: "新幕", hero: "新人", tone: "冷" } },
    });
    expect(apiState.get).toHaveBeenCalledWith(`/novels/${P}/story/arc`);
    expect(apiState.put).toHaveBeenCalledWith(`/novels/${P}/story/arc`, {
      fullstory: "新全景",
      ending: { scene: "新幕", hero: "新人", tone: "冷" },
      volumes: [1],
    });
    expect(receipt).toContain("主线");
  });

  it("story.arc 校准只合并结局三问，不洗全景", async () => {
    apiState.get.mockResolvedValue({
      fullstory: "旧全景",
      ending: { scene: "旧幕", hero: "旧人", tone: "旧调" },
    });
    const receipt = await writeBackSettingsField(P, {
      stype: "story", field: "arc", arc_action: "calibrate",
      value: { scene: "新幕", hero: "新人", tone: "冷", note: "说明" },
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.fullstory).toBe("旧全景");
    expect(putBody.ending).toEqual({ scene: "新幕", hero: "新人", tone: "冷" });
    expect(receipt).toContain("结局");
  });

  it("空主线草稿/校准拒写，不清已有全景与结局", async () => {
    await expect(
      writeBackSettingsField(P, {
        stype: "story", field: "arc", arc_action: "draft",
        value: { fullstory: "", ending: { scene: "有画面" } },
      }),
    ).rejects.toThrow("没有全景");
    await expect(
      writeBackSettingsField(P, {
        stype: "story", field: "arc", arc_action: "calibrate",
        value: { scene: "", hero: "", tone: "" },
      }),
    ).rejects.toThrow("三问都是空的");
    expect(apiState.put).not.toHaveBeenCalled();
  });
});

describe("世界观卡写回", () => {
  it("文本格 merge 单 topic（双层 JSON 串剥壳）", async () => {
    apiState.get.mockResolvedValue({ stage: "灰港", power: "", factions: [] });
    await writeBackWorld(P, { topic: "power", draft: '{"value": "血源共鸣四阶"}' });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.power).toBe("血源共鸣四阶");
    expect(putBody.stage).toBe("灰港");
  });

  it("条目格（factions）拒绝文本直写", async () => {
    apiState.get.mockResolvedValue({ factions: [] });
    await expect(writeBackWorld(P, { topic: "factions", draft: "散文草稿" })).rejects.toThrow("条目格");
  });

  it("中文 topic 映射到 v2 键（力量体系→power）", async () => {
    apiState.get.mockResolvedValue({ stage: "灰港", power: "" });
    await writeBackWorld(P, { topic: "力量体系", draft: "血源共鸣四阶" });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.power).toBe("血源共鸣四阶");
    expect(putBody.stage).toBe("灰港");
  });

  it("势力条目卡按名去重追加，不洗掉作者已有条目", async () => {
    apiState.get.mockResolvedValue({ factions: [{ name: "旧教会", note: "旧" }] });
    const receipt = await writeBackWorld(P, {
      topic: "势力",
      draft: "教会：掌圣徽",
      value: [
        { name: "教会", note: "掌圣徽" },
        { name: "旧教会", note: "重复" },
      ],
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.factions).toEqual([
      { name: "旧教会", note: "旧" },
      { name: "教会", note: "掌圣徽" },
    ]);
    expect(receipt).toContain("1 条");
  });

  it("显式 text 的势力卡不可采纳；文本格/结构化条目可采纳", () => {
    expect(worldCardAdoptable("势力", "一段描述")).toBe(false);
    expect(worldCardAdoptable("势力", [{ name: "教会", note: "掌圣徽" }])).toBe(true);
    expect(worldCardAdoptable("力量体系", "血源共鸣")).toBe(true);
  });

  it("简写别名与后端 _WORLD_TOPIC_ALIASES 对齐（铁律/历史/代价）", async () => {
    expect(worldCardAdoptable("铁律", [{ key: "铁律一", value: "不许复活" }])).toBe(true);
    expect(worldCardAdoptable("历史", [{ key: "旧战争", value: "二十年前" }])).toBe(true);
    expect(worldCardAdoptable("代价", "每次施法折寿一年")).toBe(true);

    apiState.get.mockResolvedValue({ constraints: [], cost: "" });
    await writeBackWorld(P, {
      topic: "铁律",
      draft: "铁律一：不许复活",
      value: [{ key: "铁律一", value: "不许复活" }],
    });
    const putBody = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody.constraints).toEqual([{ key: "铁律一", value: "不许复活" }]);

    apiState.put.mockClear();
    await writeBackWorld(P, { topic: "代价", draft: "每次施法折寿一年" });
    const putBody2 = apiState.put.mock.calls[0][1] as Record<string, unknown>;
    expect(putBody2.cost).toBe("每次施法折寿一年");
  });
});

describe("角色卡写回", () => {
  it("空书第一张＝主角", async () => {
    charsState.list.mockResolvedValue({ count: 0, items: [] });
    await writeBackCharacter(P, {
      character_draft: { name: "林野", personality: "冷硬、不圣母" },
    });
    expect(charsState.create).toHaveBeenCalledWith(P, "林野", { role: "主角" });
    expect(charsState.patch).toHaveBeenCalledWith(P, "new-1", "persona", "冷硬、不圣母", 0);
  });

  it("已有卡＝配角", async () => {
    charsState.list.mockResolvedValue({ count: 1, items: [{ id: "c1" }] });
    await writeBackCharacter(P, { character_draft: { name: "阿蓟" } });
    expect(charsState.create).toHaveBeenCalledWith(P, "阿蓟", { role: "配角" });
  });

  it("无 character_draft 拒写", async () => {
    await expect(writeBackCharacter(P, {})).rejects.toThrow("角色草案");
    expect(charsState.create).not.toHaveBeenCalled();
  });
});
