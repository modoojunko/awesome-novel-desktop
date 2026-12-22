# Proposal: c-settings-unified-protocol（设定六页统一助手协议收口）

## Why

设定六页真机巡检已修复角色页错误 chips 与主线空 final 回退，页面的可见快捷指令基本可用；但按 `assistant-draft-flow` 与 writing-assistant 的协议规范逐层核查后，设定域仍是「主链部分合规、页面与写回尚未全部收编」：

- **活跃的旧 AI 直连仍存在**：角色页「从简介立主角」按钮仍直接调用旧 `/settings/ai/characters/bootstrap`（预览＋生成），在页面 `AiCardModal` 内自行过目后由前端创建角色并逐格写入，绕过 Agent 工具、共享问题/采纳 Dock、`adopt_artifact` 与写 effect。[CharacterManager.tsx](../../../client/frontend/src/components/novel/settings/CharacterManager.tsx#L729-L846)
- **写回链不统一**：文风采纳 `_adopt_style` 直接改 `style.yaml`，没有 `agent_write_effects`；角色草案采纳直接 `create_character`，返回 `effects: []`，没有版本保护撤销。只有简介/题材/世界/主线和字段写工具走统一 effect。[agent_artifact_adopt_service.py](../../../client/backend/assistant/agent_artifact_adopt_service.py#L255-L383)
- **DraftAdapter 覆盖不完整**：`DRAFT_ADAPTERS` 目前只有 `settings.intro`、`settings.genre`、`settings.character`；世界观缺 topic 的固定选项仍以工具内 `run_choice` 内联、主线/文风/题材四问直接调用能力核，未注册声明式 `DraftSpec` / `DraftAdapter`。
- **阶段进度有缺口**：简介 `check`、角色发散 `diverge_character_group` 等设定路径未接 `report_tool_progress`，运行中只能显示通用状态。
- **旧设定 AI REST / 前端 fallback 仍保留**：`/settings/ai/*` 路由、简介/主线/世界/题材面板的旧 `runRequest`/`AiCardModal`/`adoptIntroSynopsis` 路径仍在；其中部分靠 `onAskAssistant` 分流休眠，但代码与端点未下线，不能判定完成收编。
- **产物契约仍有例外**：命名/发散类候选没有统一采纳目标，部分产物只能返回只读结果，与「发散产物采纳路径与生成类一致」的规范目标仍有差距。
- **采纳后的页面反馈未逐域闭合**：本 change 明确要求题材、题材四问、简介、世界、角色、主线、文风的**所有可采纳产物**在作家采纳成功后，页面必须有对应字段/条目的填入或选择动画；不能只在 Dock 显示成功、或静默把值写进表单。当前 presentation 层只提供通用骨架，需逐域补目标与验收，不能漏掉角色选卡、条目行选中、题材子类选择和文风条目追加等「选择」型反馈。
- **必须保留双通道**：收口旧 AI 入口时**不得误删作家的直接界面操作**（手填、选择、保存、确认、手动建卡、增删条目等）。设定页必须同时保留人工 UI 操作与 Agent 操作两条入口，且二者共享同一服务端数据和校验；Agent 不是替代页面表单的聊天壳。

本轮只聚焦**设定六页**（题材、简介、世界、角色、主线、文风）。卷纲/章纲的迁移待办已记录在 `openspec/changes/c-agent-shared-draft-flow/tasks.md` 第 7 节；伏笔页签已迁出设定页，不纳入本 change 的页面收编验收。

## What Changes

1. **设定 AI 入口全部收编到统一助手协议**
   - 六页所有生成、起草、体检、发散动作只经页面 `onAskAssistant` → Agent 工具/命令 → 统一事件/快照/产物链。
   - 角色页「从简介立主角」新增薄 Agent 工具包装现有 bootstrap 能力核，产出标准 artifact；按钮只发对话指令，不再直连旧 REST、不再用页面 `AiCardModal` 自行创建卡。
   - 移除简介、主线、世界、题材及角色面板的旧 `runRequest` / `runAi` fallback 和旧 AI 弹窗路径；旧 `/settings/ai/*` 消费者从当前客户端下线。
   - **只清旧 AI 协议，不删人工操作**：保留六页所有人工控件与直接操作（表单手填/选择、全部字段保存与确认、手动建卡、增删改条目、手动选卡、风格列表编辑等）；Agent 对同一能力提供等价工具/命令，不强迫作家改用对话，也不在 Agent 操作后锁死人工修改。

2. **设定域 DraftSpec / DraftAdapter 全覆盖**
   - 所有会产出设定候选/草稿的域都注册 `DraftAdapter`：既有简介、题材目录、角色，加世界观（topic 固定选择进入 Spec）、主线、文风、题材四问；无必填澄清槽位的域使用显式零槽位 one-shot adapter 或经共享内核判定的等价契约，不在工具函数里内联另一套 `DraftSpec`。
   - `DraftCoordinator` 支持零槽位 adapter 直接进入 generate，不创建空问题 Dock；有槽位域继续在同一 run 阻塞等待、归一化、必填补问与跳过/取消语义。
   - `scopes.py` 只保留助手行为纪律，问题文案/选项/跳过策略回到声明式 Spec 单一来源。

3. **设定全路径共享阶段进度**
   - 所有会触发模型调用的设定工具（含简介 `check`、`diverge_character_group`、世界/主线/文风/题材四问生成与体检）在调用前通过共享 `report_tool_progress` 上报真实阶段。
   - 运行中工具卡持续显示阶段与已等秒数；不伪造百分比，不新增独立进度 UI。

4. **设定采纳统一走 WriteEffectAdapter / 回执 / 可撤销**
   - 为文风与角色补齐写 effect 适配与运行时同事务写链；文风采纳不再直接改 YAML，角色草案/bootstrap 采纳不再以裸 `create_character` 收口。
   - 所有可采纳设定 artifact 走统一 `adopt_artifact`（或明确确认动作桥接），保存 before/after、实体版本、run/tool 来源、回执与撤销；版本冲突拒绝覆盖，页面刷新走统一表现层。
   - 发散/命名等无写回目标的候选保持只读、不伪造采纳按钮；若提供采纳则必须进入同一写回/effect 协议。

5. **统一产物 Dock 与表现层**
   - 简介/题材/世界/主线/文风/角色的可采纳草案统一由输入区上方 `ArtifactAdoptDock` 接管并隐藏内联重复卡；先不采纳、采纳后历史、刷新恢复、stale 状态保持一致。
   - **六域全部补齐采纳后的填入/选择动画**：简介选中文本填入文本框、题材目录命中大类/子类并切换选中态、题材四问逐格填入/勾选/滑杆值响应、世界文本填入与条目行选中/追加、角色选卡并填入卡面、主线全景/结局三问填入、文风三区与禁用词/句式/示范段追加，均由语义 presentation registry 驱动，不按 payload 形状在页面组件中分叉。
   - 动画只在真实 `adopt_artifact`/确认动作成功后、依据服务端权威值播放；失败、拒绝、stale 或冲突不得抢先播放或保留半截填入。目标面板当时不可见时不得伪造动画，保留采纳回执，并在重新进入目标面板时按服务端权威值显示且可补播一次该呈现。

6. **旧协议退出与完整验收**
   - 移除设定六页对旧 AI REST、`lib/ai.ts` 旧封装、`AiCardModal` 旧流程的引用；保留下来的兼容端点不得被当前页面调用，且必须同核/同 effect。
   - 建立六域「人工 UI 操作 ↔ Agent 操作」双通道能力矩阵：人工操作继续走既有页面表单与保存链；Agent 操作覆盖同等字段编辑、选择、确认与生成采纳，并用同一后端写核校验；两种入口可交替使用，任何一方都不能把另一方的入口隐藏或替换掉。
   - 补契约、阶段进度、effect/撤销、页面不直连旧接口的测试，并在真实开发 app 的六页复测。

## Capabilities

### New Capabilities

- `settings-unified-protocol`: 设定六页统一助手协议——页面只经统一 Agent 入口、设定域 DraftAdapter 全覆盖、全路径阶段进度、产物采纳与写 effect/撤销、共享 Dock/表现层，以及旧 AI 接口和页面直连的退出。

### Modified Capabilities

（无——新增能力增量；不改卷/章与既有 `writing-assistant` 的通用契约。与 `c-agent-shared-draft-flow` 的 `assistant-draft-flow` 共用既有 Coordinator/问题/产物内核，但不修改其已完成条款。）

## Design Impact

- **受影响端**：C 端（设定页六项与共享输入区 Dock/工具卡）。
- **受影响屏/弹层**：
  - 题材、简介、世界、角色、主线、文风六个设定面板。
  - 共享 `QuestionComposer`（问题 Dock）、`ArtifactAdoptDock`（采纳 Dock）与运行中工具卡；
  - 移除/退役角色页「从简介立主角」旧 `AiCardModal`，简介/主线/世界/题材旧 `AiCardModal` 与页面 `runRequest` 路径。
- **对象状态**：沿用既有 `draft/adopted/stale`、`pending/answered/skipped/cancelled`、`running/done/failed`、`write effect/undone` 语义及既有填入/选中高亮视觉；不新增状态色、语气档或新胶囊形态，不新增独立视觉族。
- **共享段**：不触碰 `base.css` 令牌及基础组件类；不新增通用 UI 组件。沿用现有 Dock、工具卡和页面表单可见填入动画。若实现中出现任何新视觉控件或布局偏差，先补原型并登记 `ADJUSTMENTS.md`；否则仅核对原型中的按钮/弹窗文案与交互说明，并在变更中登记「实现侧自查」。
- **原型先行**：实现前核对 `docs/design-c/prototypes/character-settings.html`、`book.html`、`style-settings.html`、`settings-done-entry.html` 及 `ADJUSTMENTS.md`；逐域登记「采纳后填入/选择」的可见动画落点与状态（包括角色选卡、世界条目行、题材选中态、文风列表项），若原型没有对应动效基线则先补原型/ADJUSTMENTS 或明确复用既有 `.assistant-fill`/选中高亮动画并登记依赖；实现侧不得自造逐页动画分支。
- **双通道保留**：人工编辑/选择/保存/确认/手动建卡等既有 UI 与 REST 保存链原样保留；只移除页面直调旧 AI 的弹窗和 helper。Agent 工具对设定能力提供等价操作，写入后仍通过页面填入/选择动画反馈，作家可随时回到表单手改。

## Impact

- **后端**：`assistant/draft_flow.py`、`assistant/tools_settings.py`、`assistant/tools_cards.py`、`assistant/tools.py`、`assistant/scopes.py`；`assistant/agent_artifact_service.py`、`assistant/agent_artifact_adopt_service.py`、`assistant/agent_setting_effect_adapter.py` 或新增 style/character effect adapter；bootstrap 能力核抽取到 `assistant/caps/` 供端点/工具同核；`settings/ai_router.py`、`settings/characters_ai.py`、`assistant/agent_write_effect_service.py` 旧路径退役与测试；不触碰卷/章工具和协议。
- **前端**：`workbench/SettingsView.tsx`、`settings/CharacterManager.tsx`、`settings/GenreSettingForm.tsx`、`settings/StoryArcForm.tsx`、`settings/world/WorldSettingPanel.tsx`、`settings/StyleSettingForm.tsx`；`lib/ai.ts` 旧封装与相关 API helpers；复用 `Aui2Dock` / `ArtifactAdoptDock` / `presentation.ts`，不新增页面私有 AI 面板。
- **测试**：后端 DraftAdapter registry/one-shot/进度/effect+undo/旧端点不受页面调用；前端 `chatRegistry`、`Aui2DockSyncV2`、`presentation`、六页组件测试；真实 dev app 六页 Playwright/手工走查与打包安装回归。
- **非目标**：卷纲/章纲/拆章及其 AI 路由（另见 `c-agent-shared-draft-flow` 第 7 节）；伏笔页签（已迁出设定页）；修改模型 provider 或通用 `assistant-draft-flow` 内核语义；重排设定字段或做新视觉设计。
- **双通道边界**：不把人工表单改成 Agent-only，也不把正常人工 REST 表单保存误判为旧 AI 接口而删除；Agent 不可用时人工编辑、保存与确认仍应可用。
