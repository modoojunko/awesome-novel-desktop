## Purpose

定义设定六页（题材、简介、世界、角色、主线、文风）在统一 Agent 助手协议下的交互、产物采纳、写 effect、采纳后页面填入/选择动画与旧入口退出规范。设定页不得继续保留与共享协议并行的页面专属 AI 流程。

## ADDED Requirements

### Requirement: 设定六页只通过统一助手入口发起 AI 与起草

作家在题材、简介、世界、角色、主线、文风六页触发的任何生成、起草、体检、发散或补缺动作，SHALL 通过页面 `onAskAssistant`、chips 或 Agent 工具/命令入口发起，并遵循统一的工具调用、问题 Dock、产物 Dock 与事件/快照生命周期；SHALL NOT 由页面组件直接请求 `/settings/ai/*`（含 characters bootstrap/draft-all/check）或使用页面私有 AI 弹窗自行完成生成与写回。

#### Scenario: 角色页从简介立主角

- **WHEN** 作家在角色页点击「从简介立主角」
- **THEN** 页面 SHALL 发起统一助手指令，由 Agent 调用对应薄工具返回可采纳草案 artifact；草案 SHALL 进入共享 `ArtifactAdoptDock`（确认建卡），采纳 SHALL 走 `adopt_artifact`，页面 SHALL NOT 直接调用旧 bootstrap 预览/生成接口或自行创建角色和逐格写入

#### Scenario: 六页所有 AI 入口无直连

- **WHEN** 分别通过六页可见入口或 chips 触发起草/体检动作
- **THEN** 页面测试 SHALL 观察到只走统一助手运行/工具路径，不出现 `/api/novels/{id}/settings/ai/*` 请求，不渲染旧页面专属 `AiCardModal` 流程

#### Scenario: 失败与取消仍在同一条助手链

- **WHEN** 设定生成被取消、模型失败或问题跳过
- **THEN** 结果 SHALL 沿统一工具/问题/产物生命周期的 skipped/cancelled/failed 语义收口，页面 SHALL NOT 用本地状态伪造完成或写回

### Requirement: 设定页人工直接操作与 Agent 操作双通道并存

设定六页 SHALL 同时保留作家直接界面操作与 Agent 操作两条一等通道。人工通道的表单字段、选择控件、列表编辑器、手动建卡、删改、保存、确认及普通表单 REST 保存链 SHALL 原样保留，不得因旧 AI 弹窗退役而删除，也不得在助手运行/采纳 Dock 打开/Agent 采纳后隐藏或禁用；Agent 通道 SHALL 通过统一工具/命令对同一能力提供等价操作（读当前字段、生成/修改设定字段、选择或采纳候选、建卡/填格、确认动作），并经同一服务端校验、授权与 effect/回执链落库。两条通道 SHALL 共享同一服务端事实源：任一方保存后另一方下次读取/操作 SHALL 看到最新已保存值；作者未保存手改 SHALL 继续受 dirty 快照保护，Agent 写入不得静默覆盖；Agent 的旧草案在页面手改/版本变化后 SHALL 失效或拒绝覆盖。仅页面直调旧 AI 协议的按钮/弹窗/helper 属于退役对象，人工直接操作与 Agent 等价能力均不属于。

#### Scenario: 收编后人工编辑仍可用

- **WHEN** 设定六页完成旧 AI 弹窗与直调清理后，作家不打开助手、直接用人工 UI 编辑任一设定字段或选择项并保存/确认
- **THEN** 该人工编辑、选择、保存、确认、手动建卡与删改流程 SHALL 与收编前一致可用；不得出现「只能通过对话编辑」的 Agent-only 页面

#### Scenario: 人工与 Agent 交替操作同一字段

- **WHEN** 作家先手改并保存某设定字段，随后让 Agent 修改/采纳同一字段；或先由 Agent 采纳写入，作家再直接手改
- **THEN** 两通道先后看到同一服务端最新值；手改未保存时不被 Agent 静默覆盖，Agent 采纳后的页面填入/选择动画呈现服务端权威值，人工控件立即可继续编辑或撤销

#### Scenario: Agent 可操作同等人选能力

- **WHEN** 作家要求 Agent 完成任一设定页上可人工完成的字段编辑、选择、建卡/补格、保存确认或知识库勾选等价操作
- **THEN** Agent SHALL 有对应的薄工具/命令路径（必要时新增 write effect 支持），使用同一能力核/校验与权限，不要求在页面点按钮才能生效

#### Scenario: 只退役旧 AI 协议，不误删人工入口

- **WHEN** 实现下线 `/settings/ai/*`、`AiCardModal` 旧 AI 流程与 `lib/ai.ts`/`charactersApi` 旧 AI helper
- **THEN** 只移除页面调用旧 AI 协议的代码与端点；正常人工表单修改、手动建卡、手工列表编辑等控件和 REST 保存端点 SHALL 保留并有回归测试

### Requirement: 设定域全部注册声明式 DraftSpec 与 DraftAdapter

所有会产出设定候选或草稿的域（简介、题材目录、题材四问、世界观、角色、主线、文风）SHALL 通过统一注册表声明 `DraftSpec` 与 `DraftAdapter`。有必填澄清槽位的域 SHALL 经共享 Coordinator 在同一 run 内在 `QuestionComposer` 收集回答；没有必填槽位的域 SHALL 使用显式零槽位 one-shot adapter 直接生成，SHALL NOT 创建空问题 Dock。工具函数 SHALL 只做薄入口与调用上下文转交，SHALL NOT 内联另一份 `DraftSpec`、在普通回复中让模型自由访谈、或绕过 `run_draft` 的跳过/取消/必填补问语义。

#### Scenario: 世界观缺主题时走声明式固定选择

- **WHEN** 作家要求起草世界观而未指定要素
- **THEN** `settings.world` 的注册 Spec 创建固定选项问题并在共享问题 Dock 等待；回答后同一 run 继续生成，工具函数内不再内联 `DraftSpec/run_choice`

#### Scenario: 单次设定起草不弹空问题

- **WHEN** 作家触发题材四问、主线、文风等零槽位设定起草
- **THEN** 对应已注册 adapter 直接上报阶段并生成候选/报告，不调用 `ask_user_question([])`，不要求作者填写本不需要的槽位

#### Scenario: 兼容旧工具名与入参

- **WHEN** 模型或历史调用使用既有 `settings_intro`、`settings_genre_pick`、`settings_genre_*`、`draft_worldbuilding`、`draft_character`、`draft_arc`、`draft_style` 等工具名与既有入参形状
- **THEN** 薄入口 SHALL 转发同一注册 adapter 与同一 Spec，结果与取消/跳过语义和直接调用一致

### Requirement: 设定全路径共享阶段进度可见

所有会发起模型调用的设定工具（包括简介体检、题材四问、世界观起草/体检、角色起草与角色发散/命名、主线起草/校准/体检/基调建议、文风起草）SHALL 在真正开始内层调用前通过共享 `report_tool_progress` 上报当前真实阶段；运行中工具卡 SHALL 通过共享临时进度帧显示阶段与已等秒数。纯校验/纯读取路径 SHALL NOT 上报伪造阶段或百分比，进度帧 SHALL NOT 创建持久节点、触发快照轮询或制造重复工具卡。

#### Scenario: 简介体检有真实阶段

- **WHEN** 作家触发简介体检且内层模型调用尚未返回
- **THEN** 运行中工具卡显示对应体检阶段与已等秒数，直到工具步骤完成原地转为结果

#### Scenario: 角色发散有真实阶段

- **WHEN** 作家触发角色组发散且模型请求在途
- **THEN** 运行中工具卡显示真实发散阶段，不得只显示无语义的通用等待

#### Scenario: 无假进度

- **WHEN** 工具只做参数校验或读已保存内容且不发模型请求
- **THEN** 不上报虚构百分比或阶段文案

### Requirement: 设定产物统一采纳、写 effect 与版本保护撤销

所有可采纳设定 artifact（简介候选、题材目录、题材四问、世界观草案、主线草稿/校准、文风草案、角色草案、角色 bootstrap 草案）SHALL 通过共享 `ArtifactAdoptDock` 展示并仅在作家确认后经 `adopt_artifact`（或明确的共享确认动作桥接）写回。写回 SHALL 在统一事务内记录实体 before/after、版本、run/tool 来源、receipt 与 `WriteEffectAdapter` effect；撤销 SHALL 校验当前版本和值仍等于 after 后恢复 before。文风与角色采纳 SHALL NOT 绕过 effect 直接写 YAML/实体；版本或值冲突 SHALL 返回可读拒绝并保留当前内容，SHALL NOT 覆盖作者后来的修改。无可写目标的命名/发散/只读报告 SHALL 保持 `read_only` 语义，不显示虚假采纳动作。

#### Scenario: 文风采纳可撤销

- **WHEN** 作家采纳一份文风草案写回文风页
- **THEN** 服务端在同一写链记录 effect、版本与回执，文风页可见内容更新；作家撤销时校验版本/当前值，成功后恢复采纳前内容，之后有人手改导致冲突则拒绝覆盖

#### Scenario: 角色建卡/补格可撤销

- **WHEN** 作家采纳角色草案或 bootstrap 草案建卡/补格
- **THEN** 写回记录角色实体 effect、快照、版本与回执；撤销按版本保护恢复/撤销本次新建，若角色已被后续修改或引用则拒绝并说明原因，不删除作者后来的改动

#### Scenario: 旧设定 artifact 不写回无 effect

- **WHEN** 作家采纳题材目录、四问字段、世界条目、主线或简介候选
- **THEN** 写回走对应统一 setting effect 适配器并返回可撤销回执；同一产物重复采纳不重复写库，stale/冲突不覆盖

#### Scenario: 只读结果不伪造采纳

- **WHEN** 工具返回命名候选、发散草案或体检报告等无可写目标结果
- **THEN** 共享 Dock 只提供只读结果（或明确确认动作），SHALL NOT 出现声称已写入的采纳按钮

### Requirement: 设定产物采纳成功后页面必须播放填入或选择动画

作家对任一可采纳设定产物确认采纳、服务端写与写 effect 成功后，对应设定页面 SHALL 依据服务端返回的语义目标和权威 after 值播放可见的填入/选择动画：简介选中文本填入文本框；题材目录更新并向作家展示大类/子类选中态；题材四问更新对应核心看点/红线/吃苦指数/战场字段并高亮或选中；世界观文本格填入、条目格追加/更新并高亮行；角色采纳后选中新卡/受影响卡并填入或高亮变化字段；主线按动作填入全景与结局三问或基调并高亮变化字段；文风填入三区并追加高亮禁用词/句式/示范段。动画 SHALL 由语义 presentation registry 驱动，SHALL NOT 只更新 Dock、只刷新页面或按 payload 形状在页面组件中逐页分叉。授权拒绝、失败、stale、版本/值冲突或先不采纳 SHALL NOT 播放或显示假成功填入；页面本地未保存修改仍按既有可见写协议快照保护。目标面板当时不可见时 SHALL NOT 伪造动画，保留回执与权威结果，并在重新进入目标面板后按服务端权威值显示且补播一次该次采纳的呈现（同一采纳不重复播放）。

#### Scenario: 简介候选填入

- **WHEN** 作家在简介候选 Dock 选中一条并点采纳成功
- **THEN** 简介文本框被填入该条服务端权威正文并播放填入高亮；不是只把 Dock 按钮改成已采纳而正文未动

#### Scenario: 题材目录与四问的填入/选择

- **WHEN** 作家采纳题材目录建议或任一条题材四问产物
- **THEN** 对应题材字段更新，大/子类、核心看点、红线/战场条目或吃苦指数控件呈现填入或选中态高亮；多条目按服务端归一结果追加/合并，不覆盖未涉及的作者内容

#### Scenario: 世界与文风的填入/选择

- **WHEN** 作家采纳世界观草案或文风草案
- **THEN** 世界文本格/条目行或文风三区/禁用词/句式/示范段显示填入或新增选中高亮；条目追加而非整表覆盖，三区已写内容不误覆盖

#### Scenario: 角色采纳后选中卡片并填入

- **WHEN** 作家采纳角色草案或从简介立主角草案并成功建卡/补格
- **THEN** 角色页选中新建或受影响的角色卡，右侧对应名字/人设/格位显示填入与变化高亮，左侧列表位置随之更新

#### Scenario: 主线按动作填入

- **WHEN** 作家采纳主线草稿、结局校准或基调建议
- **THEN** 页面只把该动作对应的全景/结局三问或基调填入并高亮；校准不覆盖未被校准的全景，体检报告不产生写入动画

#### Scenario: 失败、冲突与先不采纳不播放

- **WHEN** 采纳被拒绝、版本或值冲突、写入失败、artifact 已 stale，或作家选择先不采纳
- **THEN** 页面不播放填入/选择动画、不改变字段显示为假成功值；保留回执/重试/重新决定入口

#### Scenario: 目标页不可见不伪造，返回后补播

- **WHEN** 采纳成功时目标面板或目标字段未挂载/不可见
- **THEN** 当时不伪造动画并保留权威结果与回执；重新进入该设定面板后显示服务端权威值，并补播一次该次采纳的填入/选择动画；同一采纳重复进入不重复播放

### Requirement: 设定产物 Dock 与页面表现层契约统一

设定可采纳 artifact SHALL 以 `direct_adopt`、`choice_adopt` 或 `confirm_action` 之一进入共享 `ArtifactAdoptDock`；Dock 展示期间对话内 SHALL 隐藏同内容的重复内联卡，先不采纳/采纳后/刷新恢复/stale 状态 SHALL 与 artifact 状态机一致。Dock 标题和摘要 SHALL 使用作家可读的人话字段/卡片名，不得暴露内部 `stype` 键；采纳后的页面可见填入/选择 SHALL 由语义目标（`genre.*`/`story.*`/`world.*`/`style`/`character:*`）经 presentation registry 播放，不按 payload 形状在页面组件分叉。

#### Scenario: 简介多候选在 Dock 内选择

- **WHEN** 简介起草返回多条候选
- **THEN** 共享 Dock 展示全部候选并允许选择一条采纳，对话内不重复出现同内容可采纳内联卡

#### Scenario: 先不采纳与刷新恢复

- **WHEN** 作家先不采纳一张设定草案，或刷新/重连后仍有 pending artifact
- **THEN** 草案保持 draft 状态、仍可由 Dock 或内联入口重新决定，已采纳卡不重新变回可采纳

#### Scenario: 人话标题与语义呈现

- **WHEN** 文风/主线/世界等 artifact 进入 Dock 或被采纳
- **THEN** 标题显示可读卡片/字段名而非 `style`/`story` 等内部键，页面按语义目标接收可见填入，不由 Dock 按 payload 猜测动画

### Requirement: 旧设定 AI 接口与页面直连退出

设定六页完成迁移后，旧 `/api/novels/{id}/settings/ai/*` 生成/体检/采纳路由（含简介、世界、主线、题材、角色 bootstrap/draft-all/check）SHALL 无当前设定页消费者；优先下线删除。若为兼容临时保留，SHALL 复用同一能力核与统一写 effect 语义，SHALL NOT 保留无 effect 的采纳写回，且页面/客户端测试 SHALL 断言六页不发起旧请求。`lib/ai.ts` 与角色 API 中的旧页面 AI helper、旧 `AiCardModal` 流程 SHALL 一并清除；正常人工表单读写端点不受影响。

#### Scenario: 六页零旧 AI 请求

- **WHEN** 依次打开并操作六个设定页的可见 AI 入口
- **THEN** 网络记录中不出现旧 `/settings/ai/*` 请求，页面不依赖旧 helper 完成任何 AI 动作

#### Scenario: 兼容端点不绕过 effect

- **WHEN** 任一临时保留的旧端点仍收到请求
- **THEN** 它复用迁移后的能力核与统一 effect 写链，不生成新的无 effect 采纳回执；若请求已退役则返回可读的移除说明

#### Scenario: 旧历史保持可读

- **WHEN** 打开包含旧设定消息/artifact 的已有会话
- **THEN** 旧记录与已采纳状态仍可读取展示，迁移不对已落库内容做破坏性改写，新动作只走新协议
