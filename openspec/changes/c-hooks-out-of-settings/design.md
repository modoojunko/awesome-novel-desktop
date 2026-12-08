# Design: c-hooks-out-of-settings

## Context

- 伏笔域三段链路现状（本 change 只动第一段的宿主，链路语义零改动）：
  1. 设定页「07 伏笔」＝`HooksSettingForm`（台账 CRUD＋自动保存＋ops 撤销＋AI 四行），挂载于 `SettingsView.tsx`（`settingsKey: "hooks"` 注册表项），占 readiness 第 07 项＋确认集（`VALID_TYPES = set(READINESS_KEYS)` 单一来源）。
  2. 写作期：`prompt/context.active_hooks_for_chapter` 注入活跃伏笔 ≤8 条；`chapter_writer` 校验「活跃伏笔混入已兑现记录」。
  3. 归档期：`archive/reconcile.py` 对账（patch）＋登记（create），真伏笔判据护栏；`chapters/frontier.py` 支线 ghost 回切。
- `HooksPane`（章内第 8 页签／卷内投影）为只读投影，挂载于 `ChapterWorkspace.tsx:1580`（chapterRef）与 `VolumeWorkspace.tsx:593`（volumeScope）。
- 助手侧：`assistant/context.py` 真值行「已填 N/7」由 READINESS_CHECKERS 派生；`page_schema.py:172` `"set:foreshadow": "设定 · 伏笔"`；`page_context.py` foreshadow 字段源 `load_active_hooks`；`scopes.py:232` 设定纪律含「→伏笔」步；`settings_hooks_draft/check` 两工具经 `caps/settings.hooks_ai_action → settings/ai_router.run_hooks_ai`，与设定页 UI 无关。
- 硬性流程（openspec/config.yaml）：用户可见改动原型先行（prototypes＋ADJUSTMENTS.md）→ 实现 → design:lint/design:check → tsc → e2e。伏笔 UI 属业务层 L3，不触碰共享段，免 design-cross。

## Goals / Non-Goals

**Goals:**
- readiness／确认集 7→6（单一来源摘 hooks，`_check_hooks` 退役）。
- 台账维护口（原卡全能力）迁入章内「伏笔」页签；卷视图保持只读。
- 设定页伏笔挂载点、确认管线、助手 set:foreshadow 写入口退役；助手 draft/check 工具与 read_settings(hooks) 分区保留。
- 存量数据与 API 契约零迁移（novel_hooks、hooks CRUD、AI 四端点、归档识别全不动）。

**Non-Goals:**
- 不改台账 CRUD／撤销／AI 四行的任何行为契约（只搬家）。
- 不做归档识别增强（如识别时建议 planned 收束章）——另立 change。
- 不动卷视图投影形态、完本核对清单（FinishModal）、「该收」泡泡判定。
- 不清理存量 settings-status.yaml 的 hooks 记录（保留不读）。

## Decisions

1. **维护区挂载点＝章内 HooksPane，卷视图不挂**（D1）
   - HooksPane 章内页签呈两段：投影（现状保留）＋「全书台账」维护区（原 HooksSettingForm 面板原样搬迁）。
   - 备选「HooksPane 拆新页签」「设定页留只读卡」均否：前者爆炸工作台页签数、后者保留语义尴尬的「不算完成度的设定卡」。
   - 单活编辑器：ChapterWorkspace 与 VolumeWorkspace 不同时挂载（工作台单视图切换），章内切章复用同组件由 `useHooksLedger` 重取；维护区用 `projectId` 全书域 props，不接 chapterRef/volumeScope。
2. **组件搬迁形态＝平移改名＋缩 Props**（D2）
   - `HooksSettingForm.tsx` → `workbench/HooksLedgerPanel.tsx`：退役 `settingKey/confirmed/markConfirmed/onSaveStateChange/onPanelState/空表预检上报`（确认流宿主消失）；保留 CRUD/自动保存/撤销/AI 四行/回执自管/`onDirtyChange`（维护区切换守卫自用）与 `aiState/onBlocked`（ChapterWorkspace 已有 useModelStatus 可接）。
   - 徽标五态→三态在组件内部收敛（empty/warn/ok），指纹（fingerprint）与 localStorage 快照随确认流删除。
   - 备选「原地复用旧名」否：workbench 域命名与 settings 域解耦，旧名含语义债（SettingSaveHandle/确认语义）。
3. **SettingsView 摘除面＝注册表项＋全部管线**（D3）
   - `SETTINGS_TABS` 摘 `{ k: "foreshadow", ... }`（顺序注释 07 行同步）；摘 HooksSettingForm import/mount、`hooks` 确认门禁预检、徽标映射、空表 warnline、`canDefer` 脏守卫特判、挂载即上报 effect。
   - `settingsKey→跳转键` 映射（`hooks: "foreshadow"`）摘除；jump 目标含 hooks 的入口随 readiness 收窄自然消失。
4. **后端摘除点＝判定表一处＋助手四处**（D4）
   - `workflow/readiness.py`：READINESS_CHECKERS 摘 `("hooks", ...)` 行＋`_check_hooks` 函数（先全仓 grep 确认无第二调用方）；`compute_readiness` docstring「7-item」改 6。
   - `settings/status.py`：VALID_TYPES 单一来源自动收窄，零改动（本 change 验证断言处）。
   - `assistant/page_schema.py`：`"set:foreshadow"` 映射退役；`"ch:hooks"`（章域）保留。
   - `assistant/page_context.py`：`"foreshadow": _hooks_fields` 字段源退役（`format_hook_fields`/`_hooks_fields` 函数随删；read_settings hooks 分区不动）。
   - `assistant/scopes.py`：设定纪律「题材→…→文风→伏笔 往后走」摘「→伏笔」；`tools_settings.py:750`「角色/伏笔」文案同步。
   - `assistant/context.py`：真值行不改代码（len 派生自动 7→6），仅验证。
5. **原型先行批次＝storyline＋foreshadow-settings 双登记**（D5）
   - `prototypes/storyline.html`：伏笔页签补维护区形态（原 foreshadow-settings 卡结构内嵌）；`prototypes/foreshadow-settings.html` 头部登记「卡迁出设定域，转 storyline 页签承载」；ADJUSTMENTS.md 逐处记因。
   - design:check 基线涉及 storyline 屏 → 原型改完再动实现，避免像素门禁双红。
6. **e2e 策略＝迁移改写而非删除**（D6）
   - `foreshadow-settings.spec.ts`（39 处）：挂载路径改章内伏笔页签（data-od-id 维护区锚点沿用原卡 testid 命名），确认门禁/徽标用例改三态断言；`creation-flow.spec.ts` 摘伏笔确认步与 8 项断言；`settings-forms`/`walkthrough-full`/`chat-dock`/`reconcile` 按新挂载路径修 selector；`works-finish-flow`/`workbench-features` 抽查伏笔相关步骤。
   - 判例沿用：e2e 全红先 grep bundle 有无该 testid 定责。

## Risks / Trade-offs

- [章内页签信息密度翻倍（投影＋维护区两段）] → 投影段保持紧凑行高、维护区沿用原卡形态；走查时若拥挤再立 ADJUSTMENTS（收起折叠属设计侧拍板，不在本 change 预埋）。
- [维护区在章内挂载后随切章重渲染打断输入] → 台账数据按 novel_id 取（与章无关），切章仅投影段变化；防抖串行队列不受切章影响（卸载才 flush 语义沿原实现核对）。
- [助手「填设定」旧线程回放含 set:foreshadow 效果卡] → 回放只读渲染历史卡，退役不影响存档展示；新增写入口在 page_schema 白名单摘除即模型侧不可达（c-agent-page-ops 封闭词表语义）。
- [readiness 真值行 N/7 出现在提示词包纪律外（desktop 注入）] → `context.py` 派生自动收敛，无包侧改动；冒烟验「已填 N/6」字样。
- [漏识别兜底弱化（维护口更深一层）] → 维护区随章内页签一步可达＋「该收」泡泡仍在页签行，节奏提醒不弱化；真机走查项加「从空台账添加首条」。

## Migration Plan

1. 批次 1 原型（storyline＋ADJUSTMENTS）→ 批次 2 后端摘除（判定表＋助手）→ 批次 3 前端搬迁（SettingsView 摘、HooksLedgerPanel 迁、HooksPane 挂）→ 批次 4 e2e/单测 → 批次 5 真机走查。
2. 无数据迁移、无 API 破坏；回滚＝revert 前端批次即可恢复旧挂载（后端摘除与前端同 PR，回滚整链）。
3. 提示词包不发版闸：`assistant_discipline.prompt` 若含伏笔走查步，随 desktop 批次在 prompts 仓开独立小 PR（不发版，随下次发包顺载）。

## Open Questions

（无——挂载拓扑、徽标收敛、助手口径均已在/spec 钉死；维护区默认展开形态走查后如需折叠由设计侧拍板，不影响任务拆分。）
