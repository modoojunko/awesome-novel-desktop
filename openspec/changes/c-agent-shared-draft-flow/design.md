# Design: c-agent-shared-draft-flow

## Context

v2 分支已经具备三块共享基础：

- `assistant/agent_question_service.py` + `agent_questions` 表 + `question_answer` 命令 + `question.changed` 事件；前端 `QuestionComposer` / `userQuestions` 在输入区上方展示 pending 问题，刷新/重连可由 snapshot 恢复。
- `assistant/agent_loop_executor.py` 的 `_ask_user_question` 在当前工具调用内阻塞等待回答；用户回答后同一 run 继续。
- `Aui2Dock` 的 `ArtifactAdoptDock` 用同一问答 dock 外壳展示可采纳 artifact 内容；`promptInDock` 期间隐藏重复内联卡，采纳后 artifact 回到历史。

但“先问再起草”没有走这些共享设施。以简介为例，当前链路是：

1. 模型调 `settings_intro(action="draft")`（无回答）；
2. `_settings_intro` 返回 `_intro_interview_text()` 文本；
3. 助手用普通回复把三问发给作家；
4. 作家发新消息回答 → 新 run；
5. 模型再调 `settings_intro(answers=...)` → 内部 `intro_ai_action` 同步模型调用（实测 `ms=10125`）→ 才产出 artifact。

题材、世界观、角色、主线等域各有自己的“先问作家”分支和文案。共享的是外层 loop，不是流程契约。

本 change 把“缺信息 → 问 → 等 → 生成 → 过目采纳”抽成 **共享 Draft 流程**，字段只提供声明式规格和生成器。

## 目标

1. 任何页面的“起草字段/候选”走同一 `DraftCoordinator`，问题通过 `ask_user_question` 的同一套问题服务和 `QuestionComposer` dock 呈现。
2. 问完后的回答在同一个 run 的同一个工具调用内返回给 Coordinator，不产生额外用户消息/run，也不让模型用普通文本复述问题。
3. 生成期间共享工具卡持续显示 running、阶段和已用时；步骤结束后再补 durable snapshot，不能出现“助手说完、界面空白 10 秒”。
4. 生成的候选统一产出标准 artifact，并走现有 `ArtifactAdoptDock`；领域侧不实现采纳按钮或问答 widget。
5. 新域接入只需注册数据表和生成函数，禁止再写页面专属的“先问作家后再调工具”提示。

## 非目标

- 不把各领域的生成 prompt 合并成一个大 prompt；领域质量内容留在 Domain Adapter 的 `generate` 与提示词中。
- 不改变现有 artifact 采纳命令、写回 effect、撤销/版本检查语义；不新增第二套采纳命令。
- 不要求所有模型调用流式 token；P0 先保证运行中卡与阶段可见；能力支持流式时 SHALL 在同一共享运行卡内展示中间内容。
- 不把“把内层模型 10 秒压缩到 X 秒”作为本 change 验收条件；那是独立的性能优化，需单独立项测量。

## 共享契约

### 1. `DraftSpec`（声明式访谈规格）

放在后端 assistant 共享模块，例如 `assistant/draft_spec.py`，纯数据、无 DB 操作：

```python
@dataclass(frozen=True)
class DraftSlot:
    id: str
    question: str
    header: str = ""
    detail: str = ""
    options: tuple[DraftOption, ...] = ()
    multiple: bool = False
    allow_custom: bool = True
    required: bool = False
    skippable: bool = True

@dataclass(frozen=True)
class DraftSpec:
    id: str                         # 例如 settings.intro
    domain: str                     # settings / chars / outline / volume ...
    slots: tuple[DraftSlot, ...]
    skip_policy: str = "use_defaults"  # use_defaults / require_answers
```

`DraftSpec` 转 `UserQuestion` 的 `questions`：

- id 使用 slot id，明确 `header/question/detail/options/recommended/multiple/allow_custom`；
- 一次只生成 1..8 道题的批次；
- 所有问题走 `agent_question_service.normalize_questions` 校验；
- 用户选项文本不再由模型在对话里自由生成。

### 2. `DraftAdapter`（领域生成器）

```python
class DraftAdapter(Protocol):
    spec: DraftSpec
    def generate(self, inputs: DraftInputs, ctx: ToolContext, progress: ProgressFn) -> Awaitable[DraftResult]: ...
    def artifact(self, result: DraftResult) -> DraftArtifact: ...
```

Adapter 只包含：

- 领域 prompt / capability 调用；
- 把结构化 answers 映射为 capability body；
- 生成结果到标准 artifact `kind/payload` 的转换；
- 可选的 `progress("我正在…")` 文案。

Adapter 不创建问题、不处理 `question.changed`、不渲染 UI、不发送采纳命令。

### 3. 共享入口工具

统一模型工具面使用 `draft_field(field, answers?, skipped?)`（名字可讨论；`field` 取值 `settings.intro`、`settings.world` 等）。迁移期旧 `settings_intro`、`settings_world` 等保留为 alias，内部都只是查 `DRAFT_ADAPTERS[field]` 并调同一个 Coordinator；旧 alias 不得保留独立提问分支。

模型第一次调用不需要“先传答案”；Coordinator 在调用内处理缺项：

```text
模型: draft_field(field=settings.intro)
  -> DraftCoordinator: 缺 main 3 slots
  -> agent_question_service.create_question(questions=spec→UserQuestion)
  -> hub.register + await question.service.wait_until_answered (同一 run 阻塞)
  -> 用户在 QuestionComposer 点“提交回答”
  -> question_answer 命令 -> answers 规范化
  -> 继续同一工具调用
  -> adapter.generate(inputs)
  -> progress 更新（运行中工具卡）
  -> artifact 落库 + tool.artifact
  -> ToolResult 摘要
  -> 模型继续收口
```

若调用者已经带齐 answers（例如用户在同一轮补充信息、或终端重试），Coordinator 直接跳过提问阶段。用户跳过时按 `skip_policy`：`use_defaults` 使用字段默认/题材推导；`require_answers` 返回可读失败说明而不生成。

### 4. 单 run 与问题协议

- 回答直接走现有 `question_answer`，不是新的用户消息；不触发 `submit_input`，不排队新 run。
- 回答事件仍写入 `agent_questions` + `agent_events.question.changed`，pending 状态可刷新恢复；问题 revision/冲突/取消/跳过规则不变。
- 问题等待逻辑从 `agent_loop_executor._ask_user_question` 抽取为 `agent_question_service.wait_for_answer(...)`（或 `QuestionRuntime`）供 `ask_user_question` 与 `DraftCoordinator` 共享；不在两个地方复制轮询。
- `DraftCoordinator` 不向 UI 发送“请先问作家”的文本；问题 panel 是唯一提问界面。

### 5. 共享进度与工具卡生命周期

现有事件足够：

- 工具开始：`tool.step_started` transient → live process item；
- 生成中：`DraftCoordinator` 可更新共享 `progress`（复用 tool process item 字段，例如 `label`/`note`/`phase`，只在有真实阶段时）；
- 工具结束：`tool.step_finished` → done/failed；
- 前端 `AssistantSyncManager` 仅在 `tool.step_finished` 后发出一次 `thread_snapshot(messageMode="merge")`，把工具前的 assistant tool_call 消息补成 durable；**不得在 `tool.call` 时提前 merge**，否则 live candidate 被 durable 匹配后丢掉运行中工具卡（`db44a34e` 修复的回归）。
- `tool.step_started` 到 `step_finished` 之间工具卡保持可见，显示阶段和已用时；不显示假步数/假进度。
- snapshot 合并必须保留已有 message 对象引用以降低重渲染；不做全书刷新、不做每次 token 刷新。

### 6. 共享产物采纳

生成成功后 Adapter 返回标准 `DraftResult`；Coordinator 按既有 artifact 写入并触发 `tool.artifact`。前端：

- 当前可采纳 draft 进入 `ArtifactAdoptDock`（复用 `.cd-question-panel` 视觉/折叠）并展示 artifact 内容（`CardBody` 或 `ProsePlanBody`）；
- 该 artifact 对应的内联 `ArtifactCard` 在 dock 展示期间隐藏；`先不采纳` 释放下一条或让卡片恢复内联按钮；采纳后 dock 消失、artifact 以 adopted 状态回到历史；
- Adapter 不写 `data-testid="chat-adopt"`、不构造按钮、不写问卷。

### 7. 参数示例/提示一致性（已落共享前置）

`_args_hint_from_schema` 必须递归保持 JSON 类型：数组生成数组、对象生成对象、整数/布尔生成相应 JSON 值；不得把 schema 描述塞进字符串。`update_plan.items` 曾生成 `"items": "任务项列表（一件一行）"`，模型照抄导致每次首次调用 `参数不符合格式，未执行`，重试成功。所有域的工具参数共用同一个生成器与回归测试。

## 迁移

### 阶段 A（先落共享能力，不动领域）

1. 新增 `DraftSpec`/`DraftAdapter`/`DRAFT_ADAPTERS` 与 `DraftCoordinator`。
2. 抽取 `agent_question_service.wait_for_answer` 复用阻塞/取消清理；`ask_user_question` 与 `DraftCoordinator` 共用。
3. 新共享工具 `draft_field` 注册到 scopes/policy，设 feature 门控；旧工具保持原行为或转发新 coordinator。

### 阶段 B（先迁简介试点）

1. 把 `settings_intro` 的三问数据迁为 `DraftSpec("settings.intro", ...)`；`generate` 调 `intro_ai_action`；跳过策略为使用题材推导，绝不调自由文本访谈。
2. `_settings_intro` 缺 answers 时不再返回 `_intro_interview_text`；改由共享 Coordinator 提问。
3. 验证：用户说“帮我起草简介”→ 问题 dock 出现；作答后同一 run 生成、artifact dock 出内容并可采纳；全程只有一个 run；生成 10 秒期间运行中工具卡**从工具调用开始就可见**（旋转指示 + 阶段 + 已用时），用户不经历无信息空窗。

### 阶段 C（按注册表迁余下字段）

1. `settings.genre`（`settings_genre_pick`）、`settings.world`、`settings.characters`、`settings.arc`、`settings.style`、`settings.hooks` 依次迁移。
2. 同一域 `draft_*`/`settings_*` alias 查同一 Coordinator；旧 prompt 中“先访谈 … 先别调工具 … 直接把三问问作家”的段落删除。
3. 每迁一个域，删除该域旧 `_*_INTERVIEW` 文案、`if no answers return ...` 分支与对应 prompt 文案测试改为共享契约测试。

### 阶段 D（全量收束）

1. 页面域只保留 `DRAFT_ADAPTERS` 注册和生成 prompt；页面专属 `ask` 状态机删除。
2. 回归：所有域的“问→生成→采纳”路径都由共享 coordinator/QuestionComposer/ArtifactAdoptDock 驱动；无页面返回普通文本访谈。

## 兼容与风险

- 旧问题表记录、已生成的 `answered/skipped/cancelled` 状态不改；旧 snapshot 中 `questions` 继续进入前端 reducer。
- 旧工具名/参数保留至少一个版本，避免旧客户端/旧提示词边界；迁移 flag 可回退到旧工具实现，但共用同一 question/artifact 服务。
- 提问必须同样支持 IME、键盘、取消、revision 冲突与刷新恢复；复用现有 `QuestionComposer` 测试，不新造一套交互。
- 生成能力仍是模型的真实耗时：本 change 先保证“可见、可解释、少一次往返”，不虚报提速；后续可将生成器接入共享流式/进度回调。
- 隐私/清理：新增问题继续写 `agent_questions`，沿用已有 book/account/session cleanup 路径；DraftAdapter 不另建持久表。

## 主要文件

- 后端新增：`assistant/draft_spec.py`（或同职责模块）、`assistant/draft_coordinator.py`、`assistant/draft_adapters/`（或各域工具旁注册）、测试。
- 后端修改：`assistant/tools_settings.py`（intro 试点及后续各域 alias）、`assistant/tools.py`（`draft_field` 工具、boundary/catalog 文案）、`assistant/agent_question_service.py`（wait 复用）、`assistant/agent_loop_executor.py`、`assistant/agent_policy.py`、`assistant/scopes.py`、`assistant/agent_command_service.py`（若需要新 action，优先复用 question_answer）。
- 前端修改：`assistantSync/assistantSyncManager.ts`、`conversationAssembler.ts`（工具卡阶段/live-durable 合并、snapshot 时序）、`QuestionComposer.tsx`、`Aui2Dock.tsx`（如有运行中耗时显示）；保留现有 `ArtifactAdoptDock`。
- 设计/测试：`docs/design-c/prototypes/ask-user-question/`（复用）、`docs/design-c/prototypes/ADJUSTMENTS.md`（阶段/耗时偏差登记）、前后端共享 fixture。

## 六、MVP 后的统一收口设计

### 1. 一个提问内核，两类调用方式

从 `assistant/draft_flow.py` 的 `run_draft` 抽出：

```text
ask_slots(ctx, spec, supplied=None, skipped=False, *, first_batch="all"|"missing")
  → {slot_id: normalized_text}

run_draft(ctx, adapter)   # ask_slots + adapter.generate   （缺信息再起草）
run_choice(ctx, decision) # ask_slots + 返回所选项/失败     （先拍板再执行）
```

- `DraftSpec` 负责“要收集哪些信息”：槽位、选项、必填、可跳过、`skip_policy`。已有 `settings.intro`、`settings.genre`、`settings.character` 不改工具名，仅保留薄入口。
- 固定决策使用同一个 `DraftSlot` 数据形状（单选题、固定选项、`allow_custom=False`），`run_choice` 在同一个 run 工具调用里等待表单提交并返回选项 id；不落 artifact、不调生成器。
- 取消、跳过、必填补问、revision 冲突、刷新恢复全部沿用 `ask_slots` 的同一套状态机，不写两份。
- 旧工具名保持兼容并在内部转发 Coordinator；**不再新增 `draft_field` 泛化工具**，避免工具面重复和模型选错工具。未来新域直接加自己的薄工具 + Adapter/Spec 注册。

### 2. 开放追问统一走 `ask_user_question`

不是所有追问都能预先枚举。章纲/卷纲里“基于已读材料问一句剧情方向”仍由模型临场组织，但调用方式改为共享工具：

- 模型调用 `ask_user_question(questions=[{id, header, question, options?, allow_custom, multiple?}])`；
- 输入区上方 `QuestionComposer` 展示，作答作为工具返回值回到同一 run，不产生新用户消息/新 run；
- 约束由提示词纪律 + 单题问答测试保障：一次 1 题（最多 1-3 题），带已知事实，不先问已经能查到的东西；
- 固定决策不走这条路（避免选项被模型说漏），改用 `run_choice` 的领域薄工具或工具内分支。

迁移后 `scopes.py` 等处不再出现“先把问题直接问作家 / 先访谈 / 先别调工具、直接把问题问作家 / 逐项问作家，别一次全问”等页面专属文字；开放追问统一为 `ask_user_question` 纪律，确定性收集统一为共享 Coordinator。

### 3. 长耗时工具阶段进度

运行中工具卡已有共享“已等 N 秒”计时；再增加真实阶段文案通道：

1. `ToolContext` 注入 `report_progress(label: str)`（由 executor 绑定当前 `tool_call_id`/`nodeId`，只允许运行中调用）；
2. executor 在该工具当前 transient/live process item 上发布瞬态 `tool.progress` 帧（无 DB 事件、无 session_seq、不触发 snapshot）；
3. 管理器/装配器把 `label` 更新到同一 live 工具节点；`TraceToolCard` 以 `阶段文案 · 已等 N 秒` 显示，没有阶段帧时兜底“正在执行… · 已等 N 秒”；
4. `DraftAdapter`/领域工具在真正开始内层 AI 调用前上报阶段，例如“正在生成简介候选…”、“正在核对世界观…”；`tool.step_finished` 仍按原时序补齐 durable snapshot 并以结果收口；
5. 阶段必须对应真实调用节点，不编造百分比或子步骤；后续单域流式输出可复用同一卡片内的 transient 通道，不在本次要求内。

### 4. 产物 Dock 统一展示契约

当前前端 `ArtifactAdoptDock` 与 `isDockAdoptableArtifact` / `artifactIsIntroDraft` 已有直接采纳和简介多候选两种形态。下一步抽出前端纯转换函数（如 `resolveArtifactDockModel(artifact)`），返回四种展示模式之一：

| 模式 | 适用 | Dock 内容 | 确认动作 |
|---|---|---|---|
| `direct_adopt` | 单个值可直接采纳的 draft artifact | 字段/产物正文 | `adopt_artifact`（无 `choice_index`） |
| `choice_adopt` | 多候选里选一条采纳（简介、命名、方向候选等） | 候选列表 + 当前选择 | `adopt_artifact(choice_index)` |
| `confirm_action` | 需要作家确认后才执行/建卡的动作（角色草案、正文方案等） | 摘要/草案 + 动作说明 | 对应既有命令（确认建卡/开始生成等） |
| `read_only` | 报告/历史只读卡 | 不进入采纳 Dock | 无 |

约束：

- 选择哪种模式由 artifact 契约/payload 归一化结果决定，不按页面 id 或组件分支写死；
- 所有状态为 `draft + adoptable` 的产物（包括 choice/confirm 类）都优先由输入框上方 Dock 接管；接管期间原消息位置不显示重复卡；
- 采纳成功/确认后 Dock 收起，历史锚点保留已采纳/已完成记录；“先不采纳”只收起 Dock，恢复内联卡作为延后决定入口；
- 读入只读报告不做伪造采纳按钮；若要减少回翻，可后续另加“本次结果”跳转/托盘，不混进采纳状态机。

### 5. 分批施工与验收

- **W0 共享内核**：拆出 `ask_slots`/`run_choice`，补契约测试；不迁新域。
- **W1 固定决策**：正文重写/续写/补结尾 + 改章目标字数确认；卷纲入口分叉/结局确认；逐卷冲突确认按固定选项或 `ask_user_question` 分类迁。
- **W2 开放追问纪律**：章纲/卷纲 prompt 改为 `ask_user_question`，删文字访谈纪律并加 grep 回归。
- **W3 阶段进度**：`report_progress` → `tool.progress` → 运行中工具卡阶段 + 计时；先接文风/主线/世界观/章纲卷纲等长耗时工具。
- **W4 其余 DraftAdapter**：世界观、主线、文风、伏笔、题材四问等；每域带 Spec/Adapter 测试并删旧分支。
- **W5 产物 Dock 泛化**：抽出 `resolveArtifactDockModel`；命名/方向/拆章候选迁 `choice_adopt`；角色草案/正文方案迁 `confirm_action`；简介保持现有行为。

统一验收基线：回答不生成新用户消息/新 run；缺项和固定决策都在输入区上方统一面板；长工具运行即有反馈且阶段/已等时间递增；待决定产物在输入区上方 Dock 且对话中不重复；取消/跳过/必填补答/刷新恢复一致；旧文字访谈文案 grep 零残留；`time_to_first_snapshot` 不因逐 token/问题/进度事件增加。
