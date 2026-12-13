# model-api-config Specification

## Purpose

模型配置屏的接口格式能力：让每条 API 配置显式声明 OpenAI 或 Anthropic 接口格式，系统按该格式调用大模型、探测连接，并保证存量配置与备份包平滑兼容。

## Requirements

### Requirement: 接口格式为配置的一级字段

每条模型配置 SHALL 持久化一个接口格式字段 `api_format`，取值仅为 `openai` 或 `anthropic`，默认 `openai`。接口格式与供应商正交：同一供应商的配置可分别声明两种格式。

#### Scenario: 新建配置默认 OpenAI 格式

- **WHEN** 用户添加配置且未显式选择接口格式
- **THEN** 该配置保存后 `api_format` 为 `openai`

#### Scenario: 厂商锁定矩阵

- **WHEN** 用户在添加弹窗选择 OpenAI、Anthropic、Ollama、Gemini 或豆包供应商
- **THEN** 接口格式控件呈置灰锁定态，分别固定为 OpenAI 格式、Anthropic 格式、OpenAI 格式、OpenAI 格式、OpenAI 格式，不可切换（豆包锁定 OpenAI 格式：火山方舟无 Anthropic 兼容口）
- **WHEN** 用户选择 OpenCode Go · 通用或 OpenCode Go · Claude 系供应商
- **THEN** 接口格式控件呈置灰锁定态，分别固定为 OpenAI 格式、Anthropic 格式，不可切换
- **WHEN** 用户选择 GLM、Kimi、DeepSeek、Qwen 或 OpenAI 兼容供应商
- **THEN** 接口格式控件可在 OpenAI 格式 / Anthropic 格式间切换

### Requirement: 供应商默认值预填

系统 SHALL 提供供应商默认值登记表（键＝供应商×接口格式，值＝官方 Base URL＋默认模型名称＋备选模型候选），作为创建表单预填的单一数据源。登记纪律＝有据才登记（实测或厂商官方文档），无据字段 SHALL 留空，SHALL NOT 编造；登记的 Base URL SHALL 与生成调用链路同源可用——SDK 生成调用对 openai 格式 base 先经版本段归一（裸域名按 OpenAI 惯例补 `/v1`，与探测同源单判据，见「按接口格式调用大模型」），登记值仍须含版本段以显式表达实际请求地址、不依赖隐式归一（OpenAI 官方为 `https://api.openai.com/v1`，Ollama 为 `http://localhost:11434/v1`），SHALL NOT 登记缺版本段的裸域名；首批全量登记 DeepSeek，其余内置供应商按官方文档核对后登记。

登记表 SHALL 含以下四条新增登记（Gemini/OpenCode Go 三条系 2026-10-20 官方文档核对；豆包条目系 2026-10-24 方舟模型目录元数据＋真 Key 探针实测核对）：Gemini×openai——Base URL `https://generativelanguage.googleapis.com/v1beta/openai/`（官方兼容层，自带版本段），默认模型留空，备选候选按官方模型页登记；OpenCode Go · 通用×openai——Base URL `https://opencode.ai/zen/go/v1`，默认模型留空，备选候选按 OpenCode Go 官方模型清单登记（GLM、Kimi、DeepSeek、MiMo、Hy 等聊天族）；OpenCode Go · Claude 系×anthropic——Base URL `https://opencode.ai/zen/go`（Anthropic 格式链路由 SDK 拼 `/v1/messages`，与 Anthropic 官方登记同口径），默认模型留空，备选候选按官方清单登记（Claude Haiku、MiniMax、Qwen 系）；豆包×openai——Base URL `https://ark.cn-beijing.volces.com/api/v3`（方舟 OpenAI 兼容口，自带版本段 `/api/v3`），默认模型 `doubao-seed-2-1-lite-260915`（**完整版本 id**——方舟数据面裸名不可调，2026-10-24 实测：裸名 `doubao-seed-2-1-lite` 404「模型或推理接入点不存在」、版本 id 200），备选候选按方舟官方模型广场登记豆包文本家族版本 id（Seed 2.1 系 lite/pro/turbo 等）。四者的备选候选 SHALL 与后端探测候选清单同源对齐（前端登记值变更两处同步，既有纪律）。

创建模型配置时，用户选中登记表内的供应商（或切换接口格式）后，表单 SHALL 自动填入该「供应商×接口格式」登记的 Base URL 与默认模型名称，用户只需填写 API Key 即可保存；「模型」SHALL 为创建与编辑表单的一级字段（2026-10-09 拍板，修复「编辑页没有模型可选、实际测试连接又要用模型」——连接测试必须用模型做真实生成探针，已存配置恒用模型列表首项，探针模型失败后用户须能在编辑页改选），形态为**模型选择器**（自动拉取清单，见「模型清单自动拉取」）：登记的默认模型名称为清单到位前的初值（清单到位后默认选中清单首项，登记值不优先）；清单为空或拉取失败时 SHALL 退为手填输入（登记默认模型名称为初值）。保存后选中值（或手填值）SHALL 为该配置模型列表首项。预填字段 SHALL 可编辑。字段为空、或仍等于预填值（用户未手改）时，SHALL 随供应商/格式切换更新为新登记值；用户手改过的字段 SHALL NOT 被覆盖。「OpenAI 兼容」等无登记值的供应商 SHALL NOT 预填（沿用 placeholder 示例域名引导；清单自动拉回后的默认选中不算预填）。编辑已有配置 SHALL NOT 施加预填（沿用已存值）：模型选择器初值 SHALL 为该配置已存模型列表首项（＝该配置已选模型/探针优先模型），清单种子＝已存模型列表（弹层立即可改选或手填清单外 id），已存初值视同手改（SHALL NOT 被拉取/测试的「清单首项」默认选中覆盖）；编辑保存时改选值 SHALL 置模型列表首项（保留其余已存项按原序，超上限截断对齐手动路径），留空 SHALL 省略模型列表字段（沿用已存值，与「留空则保留当前密钥」同语义）。

#### Scenario: 选 DeepSeek 只填 Key 即可保存

- **WHEN** 用户在添加弹窗选择 DeepSeek 供应商
- **THEN** Base URL 与模型初值自动填为登记默认值，用户填入 API Key 后自动拉取清单并默认选中清单首项（登记值不优先），保存成功，配置的 Base URL 为登记值、模型列表首项为选中值

#### Scenario: 选 Gemini 只填 Key 即可保存

- **WHEN** 用户在添加弹窗（官方页）选择 Gemini 供应商
- **THEN** Base URL 自动填为官方兼容层登记值、接口格式锁定为 OpenAI 格式，模型初值留空；用户填入 Gemini API Key 后自动拉取清单（兼容层提供模型列表）并默认选中清单首项，保存成功；清单拉取失败时退为手填（placeholder 提示可填 gemini-2.5-pro 等 id），保存不阻塞

#### Scenario: 选豆包只填 Key 即可保存

- **WHEN** 用户在添加弹窗（官方页）选择豆包供应商
- **THEN** Base URL 自动填为 `https://ark.cn-beijing.volces.com/api/v3`、接口格式锁定为 OpenAI 格式，模型初值为登记默认 `doubao-seed-2-1-lite-260915`；用户填入方舟 API Key 后自动拉取清单（方舟提供模型列表时）并默认选中清单首项，或按备选候选手填，保存成功；生成请求命中 `POST https://ark.cn-beijing.volces.com/api/v3/chat/completions`，SHALL NOT 因裸名 id 而命中不存在的模型

#### Scenario: 选 OpenCode Go · Claude 系预填 Anthropic 地址并锁格式

- **WHEN** 用户在中转页选择 OpenCode Go · Claude 系供应商
- **THEN** Base URL 自动填为 `https://opencode.ai/zen/go`（不带 `/v1`），接口格式锁定为 Anthropic 格式且控件置灰；填入 OpenCode API Key 后自动拉取清单（`GET {归一 base}/models`）或按备选候选手填，保存后生成请求命中 `POST https://opencode.ai/zen/go/v1/messages`

#### Scenario: 预填字段可编辑且手改不被覆盖

- **WHEN** 用户把预填的 Base URL 改成自己的地址后切换供应商再切回
- **THEN** 用户改过的 Base URL 保持不变（不被预填值覆盖）；未手改的字段随所选供应商更新为对应登记值

#### Scenario: 无登记值的供应商不预填

- **WHEN** 用户选择「OpenAI 兼容」供应商
- **THEN** Base URL 与模型初值留空（placeholder 引导），不自动填入任何猜测值（清单自动拉回后的默认选中不算猜测值）

#### Scenario: 登记表无据字段留空

- **WHEN** 某供应商的默认模型 id 尚无实测或官方文档依据
- **THEN** 该供应商的模型初值留空（由自动拉取清单默认选中或用户自填），SHALL NOT 编造模型 id

#### Scenario: 登记值与生成调用同源（缺版本段的裸域名不登记）

- **WHEN** 用户选择 OpenAI（或 Ollama）供应商、按预填值只填 API Key 保存，并触发连接测试或生成
- **THEN** 请求命中官方真实路径（OpenAI `POST {base}/chat/completions` 即 `/v1/chat/completions`），SHALL NOT 因预填值缺版本段而 404

#### Scenario: 编辑弹窗改选模型并保存置首

- **WHEN** 用户编辑一条已存模型列表的配置，从选择器改选另一模型后保存
- **THEN** 保存成功且模型列表首项＝改选值（后续卡片测试连接优先用它），其余已存项按原序保留；重新打开编辑弹窗时模型字段初值＝该改选值

#### Scenario: 编辑态模型留空沿用已存值

- **WHEN** 用户清空编辑弹窗的模型名称字段后保存
- **THEN** 更新请求省略模型列表字段（沿用已存值，与「留空则保留当前密钥」同语义），已存模型列表不变

### Requirement: 供应商分组页签

添加配置弹窗的供应商选择区 SHALL 以两页页签分组：**官方厂商**与**中转 · 订阅制**（页签形态复用接口格式分段控件的同款样式）。官方厂商页 SHALL 承载现有内置厂商（OpenAI、Anthropic、DeepSeek、GLM、Kimi、Qwen、Ollama）与 Gemini、豆包（火山方舟）；中转 · 订阅制页 SHALL 承载存量「OpenAI 兼容」与 OpenCode Go 两张方块（OpenCode Go · 通用、OpenCode Go · Claude 系）。新建弹窗默认落在官方厂商页。页签切换仅改变当前可见的供应商方块集合，SHALL NOT 清除已选中的供应商，SHALL NOT 改动用户已填写的表单内容。新增方块的供应商按钮 SHALL 携带「新」静态角标；SHALL NOT 在本期呈现「待排期」类不可用方块（OpenCode Go 的 Gemini 与 GPT/Grok 系入口待后续 change）。

#### Scenario: 新建弹窗默认官方页

- **WHEN** 用户打开添加配置弹窗
- **THEN** 供应商区显示「官方厂商｜中转 · 订阅制」页签且官方厂商页生效，页内为现有 8 家厂商方块外加 Gemini 与豆包（均带「新」角标），无分组标题行

#### Scenario: 切换中转页见订阅方块

- **WHEN** 用户点「中转 · 订阅制」页签
- **THEN** 页内显示「OpenAI 兼容」「OpenCode Go · 通用」（带「新」角标）「OpenCode Go · Claude 系」（带「新」角标）三张方块；OpenCode Go 的 Gemini／GPT 系入口 SHALL NOT 出现

#### Scenario: 切页不清已选

- **WHEN** 用户已在官方页选中 Gemini 并产生预填后切换到中转页再切回
- **THEN** Gemini 仍为选中态，表单预填与用户已填内容保持不变

#### Scenario: Gemini 官方块全流程可用

- **WHEN** 用户在官方页选中 Gemini（Base URL 预填官方兼容层地址）、填入 Gemini API Key、拉取或手填模型 id 后点「测试连接」并保存
- **THEN** 连接测试与后续生成均走 openai 协议路径命中兼容层地址，行为与「Gemini 兼容层全流程可用」既有口径一致（清单拉取失败不阻塞保存，退手填）

#### Scenario: 豆包官方方块全流程可用

- **WHEN** 用户在官方页选中豆包（Base URL 预填方舟登记地址、模型预填版本 id）、填入方舟 API Key、拉取或手填模型 id 后点「测试连接」并保存
- **THEN** 连接测试与后续生成均走 openai 协议路径命中方舟 `/api/v3/chat/completions`，思考参数按既有 openai 路径形态原样下发（方舟实测接受，见 change design 探针记录；模型未在控制台开通时按既有「探针真实死因透传」口径呈现报错），清单拉取失败不阻塞保存（退手填）

### Requirement: 未列厂商兼容模版引导

对未列入供应商方块的大模型厂商（后端协议面仅 openai/anthropic 两种），系统 SHALL 以配置表单文案承接引导，SHALL NOT 为不支持的原生协议（如 Google Gemini 原生 `:generateContent`）增设供应商按钮——Gemini 经官方 OpenAI 兼容层的接入由「Gemini」方块承接（见「供应商分组页签」「供应商默认值预填」），不属于原生协议按钮。选择「OpenAI 兼容」供应商时，表单 SHALL 展示兼容模版引导文案，内容 SHALL 包含：① 手填模型 id 说明（该类地址拉取模型清单可能失败，直接填模型 id 即可）；② 国外厂商可填反代/转发服务地址接入（OpenAI/Anthropic 等按钮同样支持改 Base URL 指向反代）。引导文案 SHALL NOT 再包含 Gemini 专属句（2026-10-20 起 Gemini 由专属方块承接，文案收窄）。

#### Scenario: 选择 OpenAI 兼容可见引导文案

- **WHEN** 用户在创建（或编辑）表单选择「OpenAI 兼容」供应商
- **THEN** 表单可见兼容模版引导文案，含手填模型 id 说明与反代/转发地址说明，且不含 Gemini 官方兼容层地址示例

#### Scenario: Gemini 兼容层全流程可用

- **WHEN** 用户选「OpenAI 兼容」或「Gemini」方块、填入兼容层地址与 Gemini API Key、手填模型 id 后点「测试连接」并保存
- **THEN** 连接测试经 models 404 降级生成探针判「连接正常」，保存成功后生成正常（清单拉取失败不阻塞保存，按「模型清单自动拉取」既有口径退手填）

#### Scenario: 不增设未支持协议的按钮

- **WHEN** 用户查看两页供应商方块清单
- **THEN** 方块清单不含 Google Gemini 原生 `:generateContent` 协议按钮，也不含 OpenAI Responses 等未支持协议的可用入口（OpenCode Go 的 Gemini／GPT 系入口待后续 change，见「供应商分组页签」）

### Requirement: 订阅入口与 Gemini 的调用适配

调用层 SHALL 对特定供应商做透明的请求适配，用户 SHALL NOT 需要为此填写或配置任何额外内容：

① **OpenCode 会话标识与产品身份**——请求 Base URL 命中 OpenCode 订阅网关（主机 `opencode.ai` 或其子域）时，openai 与 anthropic 两协议路径的调用与探测请求 SHALL 自动附带请求头 `x-opencode-session`（会话标识：同一应用运行期内同一配置的多次请求 SHALL 取同一稳定值，应用重启后更换；格式为不含敏感信息的随机标识）与产品 User-Agent（`ai-novel/<应用版本>` 形态，SHALL NOT 以 SDK 或 HTTP 库默认值出现在该网关的请求上）。Base URL 未命中该网关的请求 SHALL NOT 附带该头，其余请求头行为不变。

② **Gemini 思考档位换算**——供应商为 Gemini 时，思考参数 SHALL 按 Gemini 兼容层契约下发：思考关闭时以 `reasoning_effort` 关闭语义表达，SHALL NOT 依赖兼容层未定义的参数形态承载「关闭」（Gemini 部分型号思考无法关闭，表单提示文案已告知用户）；思考开启时档位 `low`/`high` 原样下发，`max` 档 SHALL 换算为 `high`（Gemini 契约无 max 档）。连接测试探针与生成调用同口径。

#### Scenario: OpenCode 请求自动带会话标识与产品 UA

- **WHEN** 用户通过 OpenCode Go 方块保存的配置触发生成或连接测试
- **THEN** 请求头含 `x-opencode-session`（同一运行期内该配置多次请求值相同）与 `ai-novel/<版本>` 形态的 User-Agent；用户无需填写任何额外字段

#### Scenario: 非 OpenCode 地址不受影响

- **WHEN** 用户把 Base URL 改为自有中转或官方直连地址后触发调用
- **THEN** 请求 SHALL NOT 附带 `x-opencode-session` 头，其余行为不变

#### Scenario: Gemini 思考档位换算

- **WHEN** 供应商为 Gemini 的配置以思考「开启＋深 max」触发调用
- **THEN** 下发参数中思考档位为 high（SHALL NOT 出现 Gemini 未定义的 max 档原样透传）；以「关闭」触发时按 Gemini 关闭语义下发，调用可正常完成

### Requirement: 编辑态可改接口格式

编辑已有配置时供应商保持锁定，接口格式 SHALL 允许修改且不弹二次确认；修改后该配置已拉取的模型列表与最近测试结果 SHALL 立即失效，需重新测试——经保存入口保存时，保存前连通门禁以**新格式**完成的探测即为重新测试：探测通过 SHALL 将模型列表与测试状态更新为本次探测结果（SHALL NOT 清空为「未测试」）；探测判败 SHALL NOT 落库，原配置的模型列表与测试状态保持原样。

#### Scenario: 改格式后模型缓存失效
- **WHEN** 用户编辑一条已有模型列表的配置并切换接口格式后保存
- **THEN** 保存门禁以新接口格式重测：探测通过时该配置的模型列表与测试状态更新为本次探测结果；探测判败时本次更新不落库、原配置不变

### Requirement: 按接口格式调用大模型

大模型调用 SHALL 依据配置的 `api_format` 选择对应契约：`openai` 走 chat/completions 报文，`anthropic` 走 Anthropic messages 报文。显式 `api_format` SHALL 优先于任何基于 URL 字符串的格式推断；仅当配置无格式信息（旧数据回退路径）时才按「URL 含 anthropic 即 anthropic」推断。openai 格式构造调用客户端时 SHALL 对 base_url 先做版本段归一（2026-10-09 kakou 中转案）：路径无任何版本段（裸域名）时按 OpenAI 官方惯例补 `/v1`，自带版本段（`/v1`、`/v4`、`/v1beta/openai` 等，判据＝路径段以 `v+数字` 开头即算）原样保留——SDK 以 base_url 直拼请求路径、不自补版本段，裸域名直传会打到官方 404 或中转站网页壳（SPA 对非 `/v1` 路径回 200 网页）；归一与探测链路同源同判据，用户落库的 base_url 保持原样不改写；anthropic 格式 SHALL NOT 归一（惯例相反：SDK 自拼 `/v1/messages`，base 不带版本段，以 `/v1` 结尾的粘贴值由调用方自行剥除）。

#### Scenario: 显式格式压过 URL 猜测
- **WHEN** 一条 `api_format=anthropic` 的配置，其 base_url 不含 "anthropic" 字样
- **THEN** 调用走 Anthropic messages 契约且正常收到回复
- **WHEN** 一条 `api_format=openai` 的配置，其 base_url 含 "anthropic" 字样
- **THEN** 调用走 OpenAI chat/completions 契约

#### Scenario: openai 裸域名 base 归一后调用

- **WHEN** 一条 `api_format=openai` 的配置 base_url 为裸域名（如 `https://api.kakouai.com`，无任何版本段）
- **THEN** 实际生成请求命中 `{base}/v1/chat/completions`，SHALL NOT 打到裸路径（中转站网页壳对非 `/v1` 路径回 200 网页）
- **WHEN** base_url 自带版本段（如 `…/api/paas/v4`、`…/v1beta/openai`）
- **THEN** 路径原样保留，SHALL NOT 追加重复版本段

#### Scenario: 两种格式全链路可用
- **WHEN** 分别以 GLM 的 OpenAI 格式地址与 Anthropic 格式地址（`https://open.bigmodel.cn/api/anthropic`）各建一条配置并触发生成
- **THEN** 非流式与流式生成均正常返回，token 用量正常计入

### Requirement: 按接口格式探测连接

连接测试与模型列表拉取 SHALL 按配置的接口格式构造探测请求，探测目标一律为用户填写的 base_url：`openai` 格式 GET `{归一 base}/models`＋ Bearer 头——归一＝版本段归一（2026-10-09 kakou 中转案）：base 路径无任何版本段时按 OpenAI 惯例补 `/v1`，自带版本段原样保留；版本段判据＝路径段以 `v+数字` 开头即算（`/v1`、`/v4`、`/v1beta/openai`），SHALL NOT 行尾锚定（漏判中段版本段会向 Gemini 官方兼容层 `…/v1beta/openai` 误补出 `…/v1beta/openai/v1/models` 死址）；归一为探测与生成调用的同源单判据——models 探测、对话探针（主链与判废降级链）、生成调用 SHALL 命中同一归一地址，SHALL NOT 出现「清单打归一地址、对话打裸路径」的半通形态；`anthropic` 格式 GET `{base}/v1/models` + `x-api-key` 与 `anthropic-version` 头（不适用版本段归一）。探测 SHALL NOT 使用硬编码的官方域名。连接测试中 models 端点凡未能带回可用清单——返回 404、返回 200 但响应体非 API JSON（网页体/软错误信封）、或返回 400/401/403/405/429/5xx 等 HTTP 失败（2026-10-16 CloudBase 案：网关对清单路由本身回 403 并附与清单无关的误导文案，对话接口完全正常）——SHALL 自动降级为最小生成探针（见下）验证鉴权与对话路径，判定以探针为准：真坏 Key 在探针上同址同鉴权照样回「认证失败」，判定与文案不失真；anthropic 与 openai 两格式同享降级（Gemini 官方 OpenAI 兼容层等不提供模型清单端点的兼容地址、网关对未知路径回 200 网页的可用端点因此可用）；配置声明跳过模型清单接口（见「可跳过模型清单接口」）时 SHALL NOT 发起清单请求，直接按降级形态发最小生成探针；只拉清单轻探针（见「模型清单自动拉取」）SHALL NOT 发起降级生成探针（保持零生成调用语义）。

「连接正常」的最终判据 SHALL 是收到格式正确的最小生成回复（2026-10-05 拍板），SHALL NOT 仅凭 models 探测的地位码、可达性或鉴权通过：models 探测的 200 响应体 SHALL 为 API JSON——返回网页等非 JSON 体时 SHALL 先按上段降级探对话接口：降级探针探通 SHALL 报「连接正常」并按「无清单端点」口径返回空模型清单＋该 vendor 候选 id＋「端点不提供模型列表」说明（该端点确不提供清单，探针探通只证对话路径可用）；降级探针判「对话端点亦不存在/网页体」（404/405/网页体——真网页站的对话接口也 HTML/不存在）SHALL 判失败并**保留体判废原文案**（openai 格式的错误指引 SHALL 含「若地址确认无误，尝试在末尾补 /v1」补救出口，anthropic 格式 SHALL NOT 出该指引）；降级探针的其余失败形态（鉴权失败/限流/网络错误/模型被拒——只可能来自真实对话端点）SHALL 如实透传，SHALL NOT 以体判废原文案遮蔽真实死因。可达且鉴权通过后，SHALL 向对话接口发一条真实最小生成探针：用户消息「你好」、思考参数按配置下发（与生成调用同一约定：关＝禁思考；开＝`thinking:{type:enabled}`＋`reasoning_effort`，见「思考参数可配」；端点对带思考参数的请求回 400 时 SHALL 去掉思考参数重试一次，触发 SHALL NOT 依赖错误文案措辞，重试时 SHALL 放大输出预算）、短输出预算（足出一句短答复），与生成调用同址同鉴权头——`openai` 格式 `POST {归一 base}/chat/completions`，`anthropic` 格式 `POST {base}/v1/messages`。探针收到「响应体符合接口格式且含可见回复文本」的响应 SHALL 判「连接正常」；非 2xx、响应体不符合接口格式、回复文本为空 SHALL 一律判失败并给可读原因——400/422 类业务性拒绝（探针模型 id 不被接受等）SHALL NOT 视为通过（原「探针 id 是猜的不拦」口径作废），错误 SHALL 点名所试模型 id 与实际请求地址。探针模型 id 取用顺序：调用方显式覆盖（2026-10-09：已存配置连接测试 `POST /api-configs/{id}/test` 的可选请求体字段 `model`——编辑弹窗改选模型后试连用；空/缺省视同未提供）> 配置已选模型 > 模型列表首个 > 该 vendor 候选 id 首个 >（anthropic 无列表降级时）占位探测模型；models 判废（404、200 非 API 体，或 400/401/403/405/429/5xx 等清单失败）降级的探针模型 id 取用顺序：调用方显式覆盖 > 配置已选模型（含表单手填初值）> 该 vendor 候选 id 首个，两者皆无时 openai 格式 SHALL NOT 降级（无 id 的生成探针必然无意义）——404/400/405/429/5xx 等无清单形态按「提示填写模型名」判失败；401/403 无 id 时维持「认证失败」判定与文案（鉴权层语义明确，与清单无关）；200 体判废场景保留体判废原文案。无任何可用模型 id（openai 格式模型列表为空且该 vendor 无候选）时 SHALL 判失败并提示填写模型名，SHALL NOT 仅凭可达性或鉴权通过报「连接正常」（原「跳过对话探针」口径作废）。覆盖模型仅影响当次探针取 id，SHALL NOT 单独改变落库清单的保头顺序（落库保头仍按配置已选模型，见「模型清单自动拉取」）。同一请求体 SHALL 支持 `thinking_enabled`/`thinking_effort` 思考参数覆盖（编辑弹窗拨动思考后未保存即试连，表单当前值优先；None/缺省按已存配置）——该端点的探测判据与保存后的生成行为保持一致。

#### Scenario: Anthropic 格式探测用户地址

- **WHEN** 测试一条 `api_format=anthropic`、base_url 为 GLM Anthropic 地址的配置
- **THEN** 探测请求发往 `{base}/v1/models` 并携带 x-api-key 头，成功时拉取到模型列表

#### Scenario: 裸域名 base 探测与生成同归一（中转站网页壳案）

- **WHEN** openai 格式 base_url 为裸域名（如 `https://api.kakouai.com`——中转站网页壳对任意非 `/v1` 路径回 200 网页）
- **THEN** models 探测命中 `{base}/v1/models`，对话探针（含判废降级）与生成调用同命中 `{base}/v1/chat/completions`，SHALL NOT 出现「清单绿、测试红」半通形态（清单打到归一地址、对话打到裸路径网页）

#### Scenario: 中段版本段不重复补版本段

- **WHEN** openai 格式 base_url 为 Gemini 官方兼容层（`https://generativelanguage.googleapis.com/v1beta/openai`，版本段 `/v1beta` 在路径中段）
- **THEN** models 探测命中 `…/v1beta/openai/models`、对话探针命中 `…/v1beta/openai/chat/completions`，SHALL NOT 误判「无版本段」而追补出 `…/v1beta/openai/v1/…` 死址

#### Scenario: models 端点缺失时降级探活

- **WHEN** anthropic 格式探测 `{base}/v1/models` 返回 404
- **THEN** 自动改发「你好」最小生成探针（`POST {base}/v1/messages`，思考参数按配置），收到格式正确的回复即报「连接正常」且不报错误

#### Scenario: openai 格式 models 404 同享降级探活

- **WHEN** openai 格式探测 models 端点返回 404（如 Gemini 官方兼容层 `…/v1beta/openai` 不提供清单端点），且配置已选模型（含表单手填初值）或该 vendor 候选 id 可用
- **THEN** 自动改发「你好」最小生成探针（`POST {归一 base}/chat/completions`，思考参数按配置，与生成同址同鉴权头），收到格式正确的回复即报「连接正常」且不报错误

#### Scenario: openai 格式 404 降级无 id 不降级

- **WHEN** openai 格式探测 models 端点返回 404，且既无已选模型（表单模型初值也为空）也无该 vendor 候选 id
- **THEN** 判连接失败并提示填写模型名，SHALL NOT 发起无 id 的生成探针，SHALL NOT 仅凭可达性或鉴权通过报「连接正常」

#### Scenario: 清单路由 403 降级探活转绿（CloudBase 案）

- **WHEN** openai 格式探测 models 端点返回 403（响应体为 JSON 错误信封，如 CloudBase 网关附「Unsupported model in group cloudbase」误导文案），且配置已选模型（含表单手填初值）或该 vendor 候选 id 可用，对话接口实际正常
- **THEN** 自动改发「你好」最小生成探针（与 404 降级同址同头同 id 链，思考参数按配置），收到格式正确且含可见回复文本的回复即报「连接正常」，并按「无清单端点」口径返回空模型清单＋候选 id＋说明，SHALL NOT 判「认证失败」

#### Scenario: 清单 401/403 坏 Key 探针透传鉴权失败

- **WHEN** models 端点返回 401/403 触发降级，且 Key 确实无效（最小生成探针同样被 401/403 拒绝）
- **THEN** 判「认证失败」并附探针错误详情（死因来自真实对话端点，文案不失真），SHALL NOT 报连接正常

#### Scenario: 清单 400/405/5xx 降级无 id 提示填名

- **WHEN** openai 格式 models 端点返回 400/405/5xx 等清单失败（非鉴权语义），且既无已选模型（表单模型初值也为空）也无该 vendor 候选 id
- **THEN** 判连接失败并提示填写模型名，SHALL NOT 发起无 id 的生成探针

#### Scenario: 降级探针打到错误地址

- **WHEN** 任一格式的 models 探测端点判废（404、200 非 API 体或其它清单失败）触发降级，降级的最小生成探针返回 404 或 405（Base URL 指向的地址不提供对话接口）
- **THEN** 判连接失败并提示核对 Base URL 与接口格式（点名降级探针实际请求地址），SHALL NOT 报连接正常

#### Scenario: 网页地址不算通

- **WHEN** 探测地址对 models 端点返回 200 但响应体是网页（非 JSON），且降级的最小生成探针也打不通（404/405 或同为网页体——真网页站的对话接口也 HTML/不存在）
- **THEN** 判连接失败并保留体判废原文案：「该地址返回的不是 API 数据——请检查 Base URL 是否填成了网站地址（若地址确认无误，尝试在末尾补 /v1）」

#### Scenario: anthropic 格式网页体不提示补 /v1

- **WHEN** anthropic 格式探测地址返回 200 但响应体是网页（非 JSON），且降级的最小生成探针（占位探测模型）也打不通
- **THEN** 判连接失败并保留体判废原文案提示检查 Base URL，SHALL NOT 含「补 /v1」指引（该格式惯例 base 不带 /v1，探针侧会剥掉，补了是空操作）

#### Scenario: 200 网页体网关 + 对话接口正常 → 放行

- **WHEN** 配置的 base_url 是「对未知路径回 200 网页、真实生成接口正常」的网关（如 ccswitch 类中转站），连接测试的 models 探测拿到 200 网页体，且配置已选模型（含表单手填初值）或该 vendor 候选 id 可用
- **THEN** 自动改发「你好」最小生成探针（与 404 降级同址同头同 id 链，思考参数按配置），收到格式正确且含可见回复文本的回复即报「连接正常」，并按「无清单端点」口径返回空模型清单＋候选 id＋说明

#### Scenario: 200 网页体 + 无探针 id 不降级

- **WHEN** openai 格式 models 探测拿到 200 网页体，且既无已选模型（表单模型初值也为空）也无该 vendor 候选 id
- **THEN** 判连接失败并保留体判废原文案，SHALL NOT 发起无 id 的生成探针

#### Scenario: 200 网页体降级探针的真实死因透传

- **WHEN** models 探测拿到 200 网页体触发降级，对话探针被真实对话端点以鉴权失败（401/403）、限流（429）、网络错误或模型被拒（400/422）判负
- **THEN** 按探针的失败形态如实返回（如「认证失败 (HTTP 401)」并附端点错误详情、模型被拒点名所试 id），SHALL NOT 以「不是 API 数据……看起来像网页」体判废原文案顶替（死因在 Key/端点状态，不在地址形态）

#### Scenario: 轻探针体判废不发生成探针（零生成调用守恒）

- **WHEN** 只拉清单轻探针（创建表单自动拉清单）的 models 探测拿到 200 网页体
- **THEN** 按失败返回体判废文案（提示核对 Base URL），SHALL NOT 发起任何对话探针

#### Scenario: openai 格式对话探针

- **WHEN** `openai` 格式的 models 探测成功且取得探针模型 id
- **THEN** 连接测试追加一条 `POST {归一 base}/chat/completions` 最小生成探针（消息「你好」、思考参数按配置、与生成同址同鉴权头）；收到格式正确且含可见回复文本的响应判「连接正常」，非 2xx、体格式不符或空回复判失败，404/405 失败时点名实际请求地址与核对提示；强制思考模型（GLM-5.3 系）拒「关思考」的 400 SHALL 去参重试一次后按重试结果判定，SHALL NOT 将该拒法原样透传为测试失败

#### Scenario: anthropic 格式对话探针

- **WHEN** `anthropic` 格式的 models 探测成功且取得探针模型 id
- **THEN** 连接测试同样追加一条 `POST {base}/v1/messages` 最小生成探针（消息「你好」、思考参数按配置，探针模型 id 取列表首个）；收到格式正确（content 文本块）且含可见回复文本的响应判「连接正常」，格式不符或空回复判失败——判据双格式统一，SHALL NOT 仅凭 models 探测报「连接正常」

#### Scenario: 探针回复格式不正确不算通

- **WHEN** 最小生成探针返回 2xx 但响应体不符合接口格式（网页/错误信封），或可解析但回复文本为空
- **THEN** 判连接失败并提示检查 Base URL 与模型配置，SHALL NOT 报连接正常

#### Scenario: 探针模型被拒不算通并点名所试 id

- **WHEN** 最小生成探针因模型 id 不被接受（400/404 类业务性拒绝）失败——含去参重试后仍败（重试 400 与思考参数无关时回原始响应）
- **THEN** 判连接失败（不按「探针 id 是猜的」放行），错误信息点名所试模型 id 与实际请求地址

#### Scenario: 无可用模型 id 不报连接正常

- **WHEN** openai 格式 models 探测返回空列表且该 vendor 无候选 id
- **THEN** 判连接失败并提示填写模型名，SHALL NOT 仅凭可达性或鉴权通过报「连接正常」

#### Scenario: 已存配置按覆盖模型试连

- **WHEN** 用户在编辑弹窗改选模型后点「测试连接」且未重敲 API Key（走已存密钥的配置测试端点）
- **THEN** 对话探针以改选模型为探针 id（改选模型被拒时错误点名该 id）；未改选/留空时仍按已存模型列表首项

#### Scenario: 已存配置按表单思考值试连

- **WHEN** 用户在编辑弹窗拨动思考开关/强度（尚未保存）后点「测试连接」且未重敲 API Key
- **THEN** 探针按表单当前思考参数发（与保存后的生成行为同判据）；未拨动时按已存配置

### Requirement: 思考参数可配

每个 API 配置 SHALL 携带思考参数二元组并落库：思考开关 `thinking_enabled`（布尔，默认
关）与思考强度 `thinking_effort`（`low`/`high`/`max`，默认 `low`——GLM-5.3 契约三档
`reasoning_effort`，整条链按「省 token 省延迟」取向取最省一档）。生成调用与连接探针
SHALL 按该配置下发思考参数：关＝`thinking:{type:disabled}`（与既有行为等价，存量配置
零变化）；开＝`thinking:{type:enabled}`＋顶层 `reasoning_effort`（openai 格式随
extra_body，anthropic 格式 thinking 走形参、effort 随 extra_body 透传）。effort SHALL
NOT 随「关」下发。「添加/编辑 API Key」弹窗 SHALL 提供两控件：思考模式（开启/关闭）与
思考强度（低 low/高 high/深 max，关闭时灰置且保留已选值），编辑态 SHALL 回读已存值。

判定/短答复类调用（`_judge_chat` 漏斗，volume-plan-ai 口径）SHALL 恒以显式关思考传参
压过配置；调用方显式传 `thinking` 时——disabled 形态 SHALL NOT 搭车配置强度；enabled
且未自带 effort 时 SHALL 按该配置的 `thinking_effort` 下发（GLM 嵌套进 `thinking{}`，
其余 vendor 随顶层 `reasoning_effort`；Gemini/opencode-go-claude 按既有 vendor 映射），
自带 effort 时以显式为准。端点打回思考参数时
SHALL 去参（`thinking`＋`reasoning_effort`）重试一次并记住该 base 不再主动发——判据
SHALL 含中文「思考」与 `reasoning`/`effort` 字样（GLM-5.3 拒关思考的报错是纯中文，仅
匹配英文 `thinking` 会漏判）；连接探针的触发 SHALL NOT 依赖文案措辞（带思考参数的 400
一律去参重试），去参重试时 SHALL 同步放大输出预算（强制思考模型会把预算花在推理上，
短预算只够思考、正文为空）。

#### Scenario: 配置 GLM-5.3 开思考 low

- **WHEN** 配置 `thinking_enabled=true`、`thinking_effort="low"` 后发起生成或连接测试
- **THEN** 请求携带 `thinking:{type:enabled}`＋`reasoning_effort:"low"`，GLM-5.3 正常回复

#### Scenario: 默认关思考与存量行为等价

- **WHEN** 配置不传思考参数（旧前端）或保持默认
- **THEN** 请求仅携带 `thinking:{type:disabled}`、无 `reasoning_effort`，落库回读为关/low

#### Scenario: GLM-5.3 关思考被拒自动去参重试

- **WHEN** 强制思考模型（GLM-5.3 系）对携带 `thinking:{type:disabled}` 的请求回 400
  （报错为纯中文「该模型始终思考，不支持关闭思考；请使用 low、high 或 max」）
- **THEN** 探针与生成调用均自动去掉思考参数重试一次并成功，连接测试判「连接正常」；
  重试请求 SHALL NOT 携带 `thinking`/`reasoning_effort`，且输出预算放大

#### Scenario: 判定类调用恒关思考

- **WHEN** 配置开思考后触发 JSON 判定/短答复类调用（卷规划等 `_judge_chat` 路径）
- **THEN** 请求显式携带 `thinking:{type:disabled}` 且不携带 `reasoning_effort`，
  判定类延迟与预算口径不变

#### Scenario: 助手显式开思考按配置强度

- **WHEN** 助手底栏开「深度思考」（显式 `thinking:{type:enabled}`），配置 `thinking_effort="low"`
- **THEN** 请求携带 `thinking:{type:enabled}`＋`reasoning_effort:"low"`（GLM 嵌套），
  不再吃供应商默认 high；显式自带 effort 时以显式为准

#### Scenario: 表单两控件与编辑回读

- **WHEN** 在「添加 API Key」弹窗开启思考并选「深 max」后保存，再打开「编辑配置」
- **THEN** 保存的配置携带 `thinking_enabled=true`、`thinking_effort="max"`；编辑弹窗
  思考模式呈「开启」、强度呈「高/深」对应档位；关闭思考时强度控件灰置但保留已选值

#### Scenario: 备份与升级带回

- **WHEN** 导出配置备份包并在他处导入，或经版本升级迁入链带回旧库
- **THEN** 思考参数随行携带；旧包/旧库缺键时按关/low 兜底（与旧版运行行为等价）

### Requirement: 模型清单自动拉取

系统 SHALL 提供「只拉清单」轻探针：按与连接测试完全相同的端点构造（`openai` 格式 GET `{base}/models`（base 无版本段补 `/v1`）+ Bearer 头；`anthropic` 格式 GET `{base}/v1/models` + `x-api-key` 与 `anthropic-version` 头；ollama GET `/api/tags`，一律打用户填写的 base），仅请求模型清单端点，SHALL NOT 发起对话探针（不产生生成调用）。新端点 `POST /api-configs/fetch-models` 接收 raw 配置（vendor/base_url/api_key/api_format，未保存态），返回 `{ok, status, models, candidates?, note?, error?}`。200 响应体非 API JSON（网页等）SHALL 判失败并提示核对 Base URL；**anthropic 格式** 404 SHALL 返回空清单＋该 vendor 候选 id＋「端点不提供模型列表」说明（与连接测试降级同判据，但不发生成请求）；models 端点返回 400/403/405（2026-10-16 CloudBase 案：网关对清单路由本身回 403 并附误导文案）SHALL 按「该端点未提供模型清单」口径返回成功＋空清单＋该 vendor 候选 id＋说明——403 的说明 SHALL 兼容「Key 无此权限」语义，SHALL NOT 标「认证失败」（该状态无法区分路由权限与清单缺失），SHALL NOT 发起对话探针（保持零生成调用语义）；401 SHALL 维持「认证失败」判死（Key 层语义明确）；openai/ollama 格式 404 SHALL 按异常响应判失败并提示核对（SHALL NOT 误诊为「无清单端点」）；非 ollama 且 Key 为空 SHALL 判鉴权失败。

创建表单的字段顺序 SHALL 为「Base URL → API Key → 模型」（2026-10-07 拍板：Key 失焦拉到的清单直接喂给紧随其下的模型选择器；编辑表单同序）。创建表单中，API Key 失焦且非空时 SHALL 自动调用轻探针拉取清单（Ollama 免 Key：供应商或 Base URL 确定后即拉）；vendor、Base URL、接口格式变更且 Key 已填时 SHALL 重拉。编辑表单同口径（2026-10-09）：API Key 重填后失焦且非空（或 Ollama 免 Key）SHALL 自动拉取；显式「获取模型」按钮 SHALL NOT 仅因 Key 未重填而禁用（2026-11-27 翻案——旧口径「Key 未重填即禁用并提示重填」让上线后的新模型看不到，已存清单是过期快照）：表单连接参数（Base URL、接口格式）与已存值字面一致时 SHALL 走已存密钥轻探针（见下段），连接参数有未保存变更或已重填 Key 时 SHALL 走 raw 轻探针（raw 需明文 Key，无 Key 时按钮禁用并提示重填）；已存密钥轻探针失败后的「重新拉取」SHALL 与首次同一路径（SHALL NOT 退回 raw）；编辑态接口格式切换作废清单时 SHALL NOT 施加供应商预填（沿用已存值）。配置声明跳过模型清单接口（见「可跳过模型清单接口」）时，表单 SHALL NOT 触发自动拉取，显式「获取模型」入口 SHALL 禁用。在途请求管理：同参数重复触发（在途或已成功）SHALL 不再发起新请求；参数已变的在途响应 SHALL 作废（不落地）；供应商/格式切换作废清单时 SHALL 连同在途请求一并作废。清单到位后模型选择器 SHALL 默认选中**清单首项**（2026-10-07 二次拍板「默认选第一个就好，不评估价值」——登记表默认模型不优先，预填值只作清单到位前的初值；编辑态已存初值视同手改，SHALL NOT 被覆盖）；用户手动改选或手填后 SHALL NOT 被后续自动刷新覆盖（含在途响应迟到时）。选择器 SHALL 带搜索，且 SHALL 始终保留手动填写出口（清单非空时手填用于清单外 id；清单为空/拉取失败时为主入口）。拉取失败 SHALL NOT 阻塞表单（提示可重试）。「测试连接」返回的模型清单 SHALL 同步刷新选择器选项（连接失败信封携带的清单同样刷新——失败但清单真实时用户可改选正确模型；默认选中仅在成功时执行）。

已存密钥轻探针 SHALL 为 `POST /api-configs/{config_id}/refresh-models`：服务端以落库密钥（解密）与已存连接参数（vendor/base_url/api_format）执行与 `fetch-models` 同款「只拉清单」请求——仅请求模型清单端点，SHALL NOT 发起对话探针（零生成调用）。成功且清单非空 SHALL 按「已选首项保头」归一写库（与连接测试自动落库同一口径，含去空白/去重/上限截断），响应 SHALL 回显同一份落库清单；清单为空（端点不提供）或探针失败 SHALL 原样透传响应，SHALL NOT 覆盖已存清单，SHALL NOT 改动连接测试结果字段（`last_test_status`/`last_test_error`/`last_tested_at`——轻探针不证对话可用）。未知配置 SHALL 404、已禁用配置 SHALL 400。前端 SHALL NOT 在打开编辑弹窗时自动调用**该端点**（`refresh-models`，它总是真出网）；弹窗打开时的自动保鲜走「模型清单后台保鲜」的 ensure 端点（服务端 TTL 决定是否真出网）。刷新成功 SHALL 同步更新编辑目标与列表卡片的已存清单，保存时的模型列表拼装 SHALL 使用刷新后的清单（SHALL NOT 按弹窗打开时的旧快照覆盖）。

连接测试的对话探针失败时，失败信封 SHALL 携带已提取的模型清单（models 端点 GET 已成功的真实数据）——手填错 id 后重测，清单照常落库，书内选择面板立刻有正确候选可选（自恢复闭环，无需删配置重建）。服务端连接测试自动落库路径 SHALL 与手写路径执行一致的清单归一化（去空白/去重保序），清单条数超过上限 SHALL 截断保留前 N 条而非原样超限落库——**上限 SHALL 为 300**（2026-10-24 火山案拍板：方舟 `/models` 返回 137 条且最老在前排序，上限 100 时在役新模型被系统性截成「拿不到」，上限抬至 300 兼顾防无界落库与清单全量可见）；落库 SHALL **保头**——配置当前默认模型（models 首项＝用户登记/手选值）在清单内时置于结果首位（不限是否触发截断：保住「首项＝已选模型」语义，下次探针优先用它；截断时尤甚——SHALL NOT 被供应商顺序挤出截断窗）；测试响应体与落库 SHALL 为同一份归一化清单。

#### Scenario: Key 失焦自动拉清单并默认选中首项
- **WHEN** 用户在添加弹窗选择供应商、填入 API Key 后焦点离开 Key 输入框
- **THEN** 表单自动向该供应商清单端点发起轻探针拉取，成功后模型选择器弹层可选全部拉回的模型 id，默认选中清单首项（登记表默认模型在清单内也不优先）

#### Scenario: 登记默认不优先（2026-10-07 二次拍板「不评估价值」）
- **WHEN** 用户选择 DeepSeek 并填入 Key，自动拉取返回含登记默认模型 `deepseek-v4-pro` 的清单（首项为 `deepseek-flash`）
- **THEN** 默认选中清单首项 `deepseek-flash`（预填初值 `deepseek-v4-pro` 仅作清单到位前的显示值），保存后模型列表首项为选中值

#### Scenario: Ollama 免 Key 即拉
- **WHEN** 用户选择 Ollama 供应商（无需 API Key）
- **THEN** Base URL 确定后即自动拉取 `/api/tags` 本地模型清单，无需等待 Key 输入

#### Scenario: 无清单端点退手填兜底
- **WHEN** anthropic 格式端点对 `/v1/models` 返回 404（不提供模型列表）
- **THEN** 轻探针返回空清单＋候选 id＋说明，选择器内保留手填输入行与候选 chips，用户手填模型 id 后可正常保存（首项落库）

#### Scenario: openai 格式清单 403/400/405 按无清单口径返回（CloudBase 案）

- **WHEN** 轻探针对 openai 格式 models 端点拿到 403（JSON 错误信封，如 CloudBase 网关）、400 或 405
- **THEN** 返回成功＋空清单＋该 vendor 候选 id＋「该端点未提供模型清单」说明（403 说明兼容 Key 无此权限语义，SHALL NOT 标「认证失败」），选择器保留手填输入行；SHALL NOT 发起任何对话探针

#### Scenario: 拉取失败不阻塞保存
- **WHEN** 轻探针网络失败或鉴权失败
- **THEN** 模型字段呈现失败提示与「重新拉取」出口，表单其余字段可继续填写并保存（不因拉取失败锁死）

#### Scenario: 测试连接结果刷新清单
- **WHEN** 用户点「测试连接」且测试成功返回模型清单
- **THEN** 选择器选项以测试返回的清单刷新；用户此前手动改选的值在清单内时保持不变

#### Scenario: 编辑态重填 Key 自动拉取与获取模型
- **WHEN** 用户编辑配置时重填 API Key 后失焦（或 Ollama 免 Key），或点「获取模型」
- **THEN** 按当前参数发起 raw 轻探针，清单到位刷新选择器，已存初值（已选模型）不被「清单首项」默认选中覆盖

#### Scenario: 编辑态 Key 留空刷新清单（新模型上线）
- **WHEN** 用户编辑一条已有清单的配置，未重填 Key、未改 Base URL 与接口格式，点「获取模型」
- **THEN** 走已存密钥轻探针（`POST /api-configs/{id}/refresh-models`），服务端以已存密钥与已存连接参数执行清单请求；成功后选择器可选刷新后清单的全部 id（如新上线的 `glm-5.4`），已存已选模型仍为初值不被覆盖；保存时模型列表按刷新后的清单落库

#### Scenario: 已存密钥轻探针失败或端点不提供清单
- **WHEN** 已存密钥轻探针网络失败/鉴权失败，或端点不提供清单（空清单）
- **THEN** 原失败/说明提示与「重新拉取」出口照常呈现（重试仍走已存密钥路）；已存清单 SHALL NOT 被覆盖，连接测试状态字段保持不变，表单其余字段可继续填写并保存

#### Scenario: 连接参数有未保存变更时回 raw 路
- **WHEN** 用户编辑配置时改了 Base URL 或接口格式（尚未保存）且 Key 留空，点「获取模型」
- **THEN** 已存密钥轻探针不可用（按钮禁用并提示重填 Key），SHALL NOT 用旧端点清单充数；用户重填 Key 后按当前参数走 raw 轻探针，保存门禁按新参数探测

#### Scenario: 超长清单落库截断且保头
- **WHEN** 连接测试拉回的模型清单超过上限 300（如供应商返回逾 300 条），且配置当前默认模型排在供应商清单尾部；或清单在 100–300 条区间（如火山方舟 137 条、最老在前——在役新模型全在尾部）
- **THEN** 自动落库前归一化（去空白/去重）：100–300 条区间 SHALL 全量落库（在役新模型可见、可选）；超 300 条 SHALL 截断保留前 300 条，配置默认模型置于截断结果首位不被截掉，测试响应体与落库为同一份清单；后续手动 PUT 模型列表 SHALL NOT 因存量超限被拒

#### Scenario: 未超限重测同样保头
- **WHEN** 配置当前默认模型（用户手选值）排在供应商清单第二位及以后，重测拉回的清单未超上限
- **THEN** 落库清单把该默认模型置于首位（首项＝已选模型语义，下次探针优先用它），其余按供应商原序跟随

#### Scenario: 探针失败仍带回清单（自恢复闭环）
- **WHEN** 用户手填了清单外的模型 id 保存，连接测试的 models GET 成功但对话探针因该 id 被拒
- **THEN** 测试判失败并点名所试 id，但失败信封携带已提取的真实清单并照常落库，书内选择面板可直接改选正确模型，无需删除配置重建

### Requirement: 存量配置迁移等价

本地库升级 SHALL 幂等新增接口格式字段并回填存量行：base_url 含 "anthropic" 或供应商为 anthropic 的配置回填为 `anthropic`，其余为 `openai`，与升级前的运行时格式推断严格等价；重复启动 SHALL NOT 重复迁移或改变结果。

#### Scenario: 升级零行为变化
- **WHEN** 存量用户升级到新版并照常使用任一旧配置生成
- **THEN** 走的接口格式与升级前一致

### Requirement: 配置删除撤销与名称让位

删除模型配置 SHALL 为软删：行保留（`status="deleted"`），支撑前端撤销窗口内 `POST /api-configs/{id}/restore` 复活同一 id（配置名/加密 Key/Base URL 原样回来）；软删行 SHALL NOT 出现在任何配置列表与可用配置面；删除仍 SHALL 置空受影响项目的 `ai_config_id`（既有级联契约不变）。活跃（`status != "deleted"`）配置之间重名 SHALL 拒绝（409「名称已被使用」，创建与改名同判）。名字只被软删行占着时，系统 SHALL 让软删行自动改名让位（形态 `{原名}（已删除 {行id}）`，嵌行主键保证唯一；软删行不在任何列表出现，让位名用户不可见），此后新建同名与改名到该名 SHALL 放行（2026-10-08 用户拍板翻转原「tombstone 永久占名」口径：撤销窗口过期后被看不见的行堵死重建＝「没删干净」体感）。朱雀保留名 SHALL NOT 参与让位：`vendor="zhuque"` 的行（任何状态）与「朱雀 AI 检测」撞名时一律 SHALL 409（`get_zhuque_config` 按 name+vendor 单槽位查行，名字被普通配置借走＝朱雀行永久查不到）。让位改名与调用方随后的写入 SHALL 分批落库（SQLite 唯一约束逐行检查，同批自撞）；create/update 路由对唯一约束冲突 SHALL 兜底转 409（回滚，SHALL NOT 以 500 形态漏出）。改名接口的名称长度契约 SHALL 与创建一致（1–100）。

#### Scenario: 撤销窗口内删除恢复原名
- **WHEN** 用户删除配置后在撤销窗口内点撤销
- **THEN** 同一 id 复活为活跃，名称/密钥/Base URL 原样保留，列表重新可见

#### Scenario: 软删后同名重建放行
- **WHEN** 用户删除配置「X」后（撤销窗口已过期）新建同名「X」
- **THEN** 创建成功进列表；旧软删行仍在库但已让出名称（改为不可见的让位名），不再报「名称已被使用」

#### Scenario: 重建同名后撤销两配置并存
- **WHEN** 用户删除「X」→ 重建同名「X」→ 又点撤销复活旧行
- **THEN** 两份配置并存且名称互不冲突（复活行带让位名）

#### Scenario: 改名到软删占名放行
- **WHEN** 用户把配置 B 改名为已删配置 A 占用的名字
- **THEN** 改名成功，A 行让位、B 行启用新名

#### Scenario: 朱雀保留名一律 409
- **WHEN** 用户以「朱雀 AI 检测」为名创建或改名普通配置，且该名被朱雀行（含软删）占用
- **THEN** 一律 409 拒绝，朱雀行不被让位改名

#### Scenario: 极端序约束兜底不出 500
- **WHEN** 让位名与既有字面名相撞（或并发交错）触发唯一约束冲突
- **THEN** 创建/改名路由回滚并返回 409「名称已被使用」，不产生 500

### Requirement: 备份包接口格式前向兼容

配置包导出 SHALL 在每条 api_config 中包含 `api_format` 键（加键兼容契约内，不升 format_version）；导入 SHALL 接受缺失该键的旧包并默认 `openai`，接受含该键的新包并逐条还原。

#### Scenario: 新旧包互导
- **WHEN** 新版导出的配置包导入新版，或旧版导出（无 api_format 键）的配置包导入新版
- **THEN** 前者接口格式逐条一致还原，后者全部落 `openai` 且不报错

### Requirement: 配置域请求失败语义统一

模型配置域的请求（配置列表、连接探测、模型候选、用量统计、切换历史、设备激活）SHALL 经统一请求出口发起，失败时呈现与其他域一致的可读语义：认证失效回登录页、服务不可用给统一提示、会员门控给出升级出口；SHALL NOT 把原始状态码（如「HTTP 401」「HTTP 503」）直接呈现给用户。

#### Scenario: 配置列表失败不露原始状态码

- **WHEN** 配置列表请求失败（服务不可用）
- **THEN** 呈现统一的服务不可用提示与重试出口，不出现「HTTP 503」

#### Scenario: 模型就绪态失败可见

- **WHEN** 模型状态探测失败（非 ok 响应或网络错误）
- **THEN** 就绪态呈现失败/未知语义（不静默停留在旧值），并提供重试入口

#### Scenario: 会员门控出口

- **WHEN** 配置域请求收到会员门控拒绝（member_required）
- **THEN** 呈现升级引导出口，与主栈口径一致

### Requirement: Key 静态加密与钥匙同库自包含

- API Key 静态加密的 Fernet 钥匙 SHALL 存储**在数据库内**（应用级元数据 KV 表的一行）；**稳态运行** SHALL NOT 依赖数据目录中的独立钥匙文件（仅两处一次性读取：首启钥匙初始化、库间迁入的密钥转接）。库（含钥匙行）SHALL 成为自包含单元——凡库整体移动/备份/恢复之处，钥匙随行，密文保持可解。
- 钥匙生命周期 SHALL 与库绑定：不存在钥匙行时，启动期 SHALL 按以下顺序初始化——①若数据目录存在旧钥匙文件且内容**合法**（可通过 Fernet 构造校验），SHALL 将其内容**原样**迁入库（零重加密，存量密文保持可解，迁移对用户无感）；②文件不存在或内容**非法**（空/截断/非 Fernet 格式）时 SHALL 生成新钥匙入库并记 warning（非法文件原样保留不删，库内既有密文按「密文无法解密」引导重填）。迁移成功后旧文件 SHALL **保留**（退役为只读遗留，不再参与任何逻辑）——同机新旧版本混跑/回滚时旧版读文件、新版读库行，两者内容一致，密文保持可解。
- 启动期钥匙初始化 SHALL 在数据库结构就绪（建表/补列/指纹戳）之后、任何需要加解密的启动步骤（含 `config.json`→User、User→ApiConfig 迁移中的 Key 加密）与任何 AI 加解密调用之前完成；并发首启同时写入钥匙行时 SHALL 以「先落库者胜、后到者重读装载」消解（迁移来源相同则内容一致，零分叉）；初始化失败 SHALL 快速失败（明确报错），SHALL NOT 静默退化为「全部密文不可解」且无提示。
- **安全取舍 SHALL 显式化**：钥匙入库后「库文件单独流出时 Key 不可读」的保护视为放弃（db 流出即钥匙流出）。备份链路行为不变：导出包内 Key 保持明文、导入时以本地钥匙重加密，包内既无密文也无钥匙材料。
- 密文无法解密（钥匙更换/丢失致旧密文成死文） SHALL 属可恢复状态：设置页重新保存 Key 即以当前钥匙重加密，**无需删除配置或重建绑定**。
- **库间迁入链路的密钥转接**：通过库迁移端点把旧库数据迁入当前库时，系统 SHALL 做**密钥转接**——对目标库中按当前钥匙不可解、且能用「源库钥匙行」或「数据目录旧钥匙文件」解开的 `api_configs` 密文行，SHALL 按当前钥匙**重加密后原地改写**，使用户无需重填；转接 SHALL 幂等、SHALL NOT 影响目标库既有可解密文、SHALL NOT 写入源库。仅当两把源钥匙均不可得（或该行无法解开）时，SHALL 在迁入报告与结果呈现中**按条计数**提示「N 条配置的 Key 需重新粘贴」；该状态的运行期表现由「密文无法解密」的 503 引导承接。源库钥匙 SHALL 仅被只读读取，SHALL NOT 搬入目标库（`app_meta` 仍不随行）。

#### Scenario: 旧钥匙文件存在时迁移零感

- Given 库内无钥匙行，数据目录存在旧 `.fernet_key` 文件（内容合法），且库内有以该钥匙加密的 `enc:` 密文
- When 应用启动完成
- Then 钥匙行内容等于旧文件内容，存量配置的 Key 保持可解（用户无需重填）；旧文件保留且内容不变

#### Scenario: 旧钥匙文件非法时按不存在处理

- Given 库内无钥匙行，数据目录存在 `.fernet_key` 文件但内容为空或截断（Fernet 构造失败）
- When 应用启动完成
- Then 生成新钥匙入库（记 warning），非法文件原样保留；库内既有 `enc:` 密文按「密文无法解密」引导重填，SHALL NOT 因非法钥匙内容在加解密时抛未处理异常

#### Scenario: 旧钥匙文件不存在时生成新钥匙

- Given 库内无钥匙行，数据目录不存在旧钥匙文件
- When 应用启动完成
- Then 生成新钥匙入库；库内既有 `enc:` 密文解不开，相关配置按「密文无法解密」引导重填（不 500）

#### Scenario: 库整体迁移带钥匙

- Given 应用已初始化钥匙行的数据目录
- When 将该数据目录的库文件整体移动到另一环境并启动
- Then 钥匙随库行生效，库内全部密文保持可解

#### Scenario: 库间迁入完成密钥转接（正常态无感）

- Given 新库已用自身钥匙初始化；通过迁移端点迁入含 `enc:` 密文的旧库，且源库钥匙行或旧钥匙文件可读
- When 迁入完成
- Then 迁入的报告与结果呈现均**不出现**「需重新粘贴」；目标库中这些配置以当前钥匙可解密；目标库既有密文不受影响；源库字节不变

#### Scenario: 库间迁入带死文密文时报告提示

- Given 源库含 `enc:` 密文，而源库无钥匙行且旧钥匙文件缺失或内容非法
- When 迁入完成
- Then 报告给出按条计数「N 条配置的 Key 需重新粘贴」；目标库这些行保持原样；运行期按「密文无法解密」引导（503 `no_key`），SHALL NOT 500

#### Scenario: 备份包不含钥匙材料

- Given 用户导出备份包并导入另一台库（钥匙行不同）的实例
- When 导入完成
- Then 导入的配置 Key 以本地钥匙重加密后可用（既有明文导出/重加密导入行为不变），备份包内不存在钥匙材料

### Requirement: Key 判据与引导（两个 Key 世界互不顶替）

- 「已配写作大模型 Key」判据 SHALL 单源在判定层 `user_has_ai_key`（门控层不得内联重写）：候选取 active 行、按**可解密口径**（死文不算已配）、排除 `vendor="zhuque"`，并保留旧 `User.api_key` 与 config.json 的迁移期兜底。
- 会员调用**使用大模型的功能**而该判据为假时，端点 SHALL 返回 503 且文案指向写作大模型配置口（「模型配置 → 写作大模型」）；SHALL NOT 用不区分 Key 归属的含糊措辞（如「AI 服务未配置」）让用户不知道该配哪把 Key。
- 朱雀 Key 的配置状态 SHALL NOT 参与该判据：只配朱雀 SHALL NOT 影响任何大模型功能的可用性判定；对称地，写作大模型 Key SHALL NOT 顶替朱雀 Key——朱雀检测未配置时按其自身 503 引导（见 zhuque-detection）。

#### Scenario: 只配朱雀 → 大模型功能提示去配大模型

- **GIVEN** 会员只配了朱雀 Key（无任何写作大模型 Key）
- **WHEN** 调用任一需要写作大模型的功能
- **THEN** 返回 503，文案含「写作大模型」并指向「模型配置 → 写作大模型」；SHALL NOT 因朱雀行存在而放行、再在更深处失败

#### Scenario: 只配大模型 → 朱雀功能各自引导

- **GIVEN** 会员只配了写作大模型 Key（未配朱雀）
- **WHEN** 打开模型配置页朱雀页签，或发起朱雀检测
- **THEN** 页签配置动作照常可完成（配置不分套餐权益）；检测返回 503 `zhuque_not_configured` 指向朱雀配置口——写作大模型配置 SHALL NOT 顶替朱雀 Key

### Requirement: 可跳过模型清单接口

每条模型配置 SHALL 持久化布尔字段 `skip_model_list`（默认关）。创建与编辑表单 SHALL 在「模型名称」字段下方提供勾选控件「该端点不提供模型清单接口（跳过自动获取）」及一行说明；`ollama` 供应商 SHALL NOT 显示该控件（其清单来自自有 tags 端点，不存在跳过语义）。

勾选后（或已存配置该值为开时）：连接测试 SHALL NOT 发起模型清单请求，直接向对话接口发最小生成探针——探针模型 id 取用顺序同判废降级口径（调用方显式覆盖 > 配置已选模型（含表单手填初值）> 该 vendor 候选 id 首个），无可用 id 时 SHALL 判失败并提示填写模型名，SHALL NOT 发起无 id 的探针；探针探通 SHALL 报「连接正常」并按「无清单端点」口径返回空模型清单＋说明（说明注明已跳过模型清单接口）；手填模型 id 照常落库为模型列表首项。创建/编辑表单 SHALL NOT 触发自动拉取（Key 失焦、vendor/Base URL/格式变更均不拉），显式「获取模型」按钮 SHALL 禁用并以说明注明补救出口（手填模型 id 后测试连接）。已存配置的卡片「测试连接」SHALL 按已存值行事；编辑弹窗点「测试连接」SHALL 按表单当前勾选值覆盖（与模型/思考覆盖同口径，`POST /api-configs/{id}/test` 可选请求体字段 `skip_model_list`，None 按已存值）；编辑关掉该选项并保存后 SHALL 恢复清单请求。

本地库升级 SHALL 使存量配置具备该字段且默认关（重复启动 SHALL NOT 改变结果）；配置包导出 SHALL 携带该键（加键兼容契约内，不升 format_version），导入 SHALL 接受缺失该键的旧包并默认关。

#### Scenario: 勾选后测试直探对话转绿

- **WHEN** 用户勾选「跳过模型清单接口」、手填模型 id（如 `hy3`）后点「测试连接」
- **THEN** 不发起任何模型清单请求，直接向对话接口发最小生成探针（思考参数按配置），收到格式正确且含可见回复的回复即报「连接正常」，返回空模型清单＋「已跳过模型清单接口」说明

#### Scenario: 勾选但无模型名不发起探针

- **WHEN** 用户勾选该选项且模型名称为空，点「测试连接」
- **THEN** 判失败并提示填写模型名称，SHALL NOT 发起无 id 的生成探针

#### Scenario: 勾选后自动获取全关

- **WHEN** 用户勾选该选项后 API Key 失焦，或点「获取模型」
- **THEN** 不发起任何清单请求；「获取模型」按钮禁用并说明补救出口（手填模型 id 后测试连接）

#### Scenario: 已存配置按已存值测试

- **WHEN** 已保存 `skip_model_list=开` 的配置在卡片点「测试连接」
- **THEN** 直探对话接口判定；编辑关掉该选项保存后，再次测试恢复发起模型清单请求

#### Scenario: 编辑弹窗按表单 skip 值试连

- **WHEN** 用户编辑已存配置（`skip_model_list=关`）勾选该选项后未保存即点「测试连接」，且未重敲 API Key
- **THEN** 试连请求携带 `skip_model_list=true`，探针按跳过口径直探对话接口（清单请求不出网）；取消勾选后试连 SHALL 恢复清单请求

#### Scenario: ollama 不显示跳过控件

- **WHEN** 用户选择 Ollama 供应商
- **THEN** 表单不显示该勾选控件（Ollama 走自有 tags 清单端点，行为不变）

#### Scenario: 本地库升级存量默认关且启动稳定

- **WHEN** 旧版本本地库（无该列）经带回链路迁入新版本库，或新版本库重复启动
- **THEN** 存量配置 `skip_model_list` 恒为关（列交集计划对缺失列以 server_default 兜底），重复启动 SHALL NOT 改变任何配置的该值

#### Scenario: 配置包前后向兼容

- **WHEN** 导出含 `skip_model_list=开` 的配置生成配置包，再导入；另导入一条缺失该键的旧包配置
- **THEN** 前者还原为开，后者默认关（加键兼容，不升 format_version）

### Requirement: 配置步骤指南

模型配置域 SHALL 提供「配置指南」弹窗，按接口格式三类组织配置步骤说明：

① **弹窗结构与尺寸**——指南弹窗 SHALL 为固定尺寸（宽 880px、高 760px），SHALL NOT 随视口缩放、SHALL NOT 随页签切换改变尺寸；内容超出可视区时 SHALL 在弹窗内容区内部滚动，SHALL NOT 撑破弹窗或推挤底层页面。弹窗 SHALL 复用应用既有弹窗体系（遮罩、卡片、标题行、关闭钮）。

② **三类页签**——弹窗顶部 SHALL 提供三页签：**OpenAI 格式｜Anthropic 格式｜Google 系**，文案与排序同添加配置弹窗的「接口格式」切换器口径。三页签切换 SHALL 仅切换内容面板，SHALL NOT 关闭弹窗、SHALL NOT 重置其他页签的展开状态。

③ **页签内容骨架**——每个页签 SHALL 包含同构三段：适用范围（该格式覆盖的供应商名称，与供应商方块命名逐字一致）＋编号四步步骤（**领 API Key → 选方块贴 Key → 选模型 → 测试连接**；OpenAI 格式页签的领 Key 步骤 SHALL 附各服务商领 Key 入口速查表）＋可折叠「常见问题」（每类至少 2 条，按「现象→用户动作」表述）。全文 SHALL 使用作家可读语汇，SHALL NOT 出现实现词汇（协议、SDK、端点、探针等）。

④ **入口**——模型配置列表页页头 SHALL 在「添加 API Key」旁提供「配置指南」副按钮；添加配置弹窗的供应商方块区下方 SHALL 提供指南引导链接。两处入口点击均打开指南弹窗；弹窗内入口打开时 SHALL 按当前已选供应商定位页签（Anthropic 与 OpenCode Go·Claude 系→Anthropic 格式；Gemini→Google 系；其余→OpenAI 格式）。指南弹窗 SHALL 可独立关闭，SHALL NOT 影响添加配置弹窗中用户已填写的内容。

#### Scenario: 列表页打开指南

- **WHEN** 用户在模型配置列表页点「配置指南」
- **THEN** 打开固定尺寸指南弹窗，默认落在「OpenAI 格式」页签，可见完整四步与常见问题入口

#### Scenario: 三页签切换不关弹窗

- **WHEN** 用户在指南弹窗内依次切换三个页签
- **THEN** 内容面板随之切换，弹窗尺寸保持不变，弹窗不关闭

#### Scenario: 弹窗内入口按供应商定位

- **WHEN** 用户在添加配置弹窗选中「Gemini」方块后点供应商区下方的指南链接
- **THEN** 指南弹窗打开且定位在「Google 系」页签；关闭指南后添加弹窗已填内容保持不变

#### Scenario: 指南文案无实现词汇

- **WHEN** 审阅指南弹窗全部页签的可见文案
- **THEN** 无「协议」「SDK」「端点」「探针」「兼容层」等实现词汇，步骤与常见问题均以现象与用户动作表述

### Requirement: 模型清单后台保鲜

系统 SHALL 提供 `POST /api-configs/ensure-models-fresh`（body：`config_ids?`、`force?`）作为清单保鲜入口：对当前用户的活跃写作配置（排除已删除与朱雀），按 `models_updated_at` 判断新鲜度——距上次成功超过 TTL（SHALL 默认 10 分钟，可配置）才用已存密钥执行「只拉清单」轻探针（与 `fetch-models` 同一实现，零生成调用；单次出网超时 SHALL 不超过 5 秒）；未过期 SHALL 直接返回已存快照。成功且清单非空 SHALL 按「已选首项保头」归一写库并回显同一份清单与 `models_updated_at`；清单为空或探针失败 SHALL 原样透传，SHALL NOT 覆盖已存清单、SHALL NOT 改动连接测试结果字段（`last_test_*`——轻探针不证对话可用）。失败后 SHALL 进入退避（默认 5 分钟），退避期内 SHALL NOT 自动重试；端点不提供清单（空清单）SHALL 视为「已检查」——同一 TTL 内 SHALL NOT 重复出网，响应保持 `ok=true`（SHALL NOT 标失败），`force=true` 可强制重试；`force=true` SHALL 绕过 TTL 与退避（用户显式动作）。`config_ids` 缺省 SHALL 表示全部活跃配置，空数组 SHALL 表示不刷新任何配置。同一配置的并发 ensure SHALL 单飞；跨配置出网并发 SHALL 有上限（默认 3）。响应 SHALL 为 `{configs: [{id, models, models_updated_at, refreshed, ok, error}]}`。

前端 SHALL 维护模型清单的全局单一数据源（配置与清单一份、选择器共享）：任何一次保鲜成功的清单 SHALL 推送给所有选择器，SHALL NOT 由各页面各持一份快照。前端 SHALL 在应用启动（登录后）、前台定时（SHALL 默认 5 分钟）、窗口回焦/可见、进入含模型选择的页面/面板（模型配置页、本书模型、写作助手、拆书创建/详情）、以及任何模型选择器打开时触发保鲜；客户端 SHALL 有触发节流（SHALL 默认 30 秒），未登录 SHALL NOT 触网。选择器打开 SHALL NOT 阻塞等待保鲜结果：先展示缓存清单，在途时显示更新提示，返回后就地合并（SHALL NOT 重置搜索词、光标或已选值）。

保鲜失败 SHALL NOT 弹全局错误或阻塞选择，SHALL 在选择器/模型面板以一行轻提示告知「清单可能不是最新」；清单更新后当前选中模型不在新清单时 SHALL 保留选择并标注「已不在最新清单」，SHALL NOT 自动改选或改本书绑定（书内就绪度沿用 `ai_model ∈ config.models` 的既有判据）。后台保鲜成功后，正在编辑的配置弹窗与列表卡片 SHALL 同步新清单；保存时的模型列表拼装 SHALL 使用刷新后的清单（SHALL NOT 用打开弹窗时的旧快照覆盖）。

#### Scenario: 冷启动后打开选择器已是新清单

- **WHEN** 用户启动应用并进入工作台/模型配置页，在上一次清单之后供应商上线了新模型（如 `glm-5.4`）
- **THEN** 启动与进页面的后台保鲜已把新清单写进配置；用户打开本书模型/助手底栏/编辑弹窗时，列表里已有新模型，且选择器打开没有等待网络的停顿

#### Scenario: TTL 内不重复出网

- **WHEN** 同一配置在 10 分钟内被多次触发保鲜（启动、定时、选择器打开）
- **THEN** 只有第一次真正请求供应商清单端点，其余直接回已存快照（`refreshed=false, ok=true`）

#### Scenario: 过期刷新保头且不动测试状态

- **WHEN** 配置的 `models_updated_at` 超过 TTL 且供应商返回的清单含当前已选模型
- **THEN** 清单归一后把当前已选模型置于首位落库，响应与落库同一份；`last_test_status`/`last_test_error`/`last_tested_at` 保持不变

#### Scenario: 失败退避与轻提示

- **WHEN** 保鲜请求超时或供应商报错
- **THEN** 已存清单保持不动，该配置进入 5 分钟退避；选择器/模型面板显示一行「清单可能不是最新」，不弹全局错误、不阻塞选择；退避期内不自动重试，手动 `force` 可立即重试

#### Scenario: 空清单不覆盖已存清单

- **WHEN** 保鲜时端点不提供模型清单（空清单）
- **THEN** 响应 `ok=true, refreshed=false` 并回已存清单，SHALL NOT 把配置清单清空

#### Scenario: 空清单不重复出网

- **WHEN** 端点不提供清单（空清单）后，TTL 内再次触发保鲜（启动/定时/选择器打开/进页面）
- **THEN** 不再请求供应商清单端点（视同已检查），响应保持 `ok=true, refreshed=false`；用户点「获取模型」等 force 动作仍可立即重试

#### Scenario: 显式空 config_ids 不刷新

- **WHEN** 调用 ensure 时显式传 `config_ids: []`
- **THEN** 不刷新任何配置、不出网，响应 `configs: []`（与缺省 `config_ids`＝全部配置区分）

#### Scenario: 失效选中保留并标记

- **WHEN** 保鲜后的新清单不再包含用户当前选中的模型
- **THEN** 选中值保持不变，选择器/模型面板标「已不在最新清单」；书内就绪度按既有判据显示失效并引导重选，不静默改选或改绑定

#### Scenario: 未登录不触网

- **WHEN** 用户在登录页/落地页（无会话）
- **THEN** 保鲜与调度 SHALL NOT 发起 ensure 请求

#### Scenario: 后台更新不吞保存

- **WHEN** 编辑配置弹窗打开期间后台保鲜更新了该配置的清单，用户随后直接保存（未改模型）
- **THEN** 弹窗内清单已同步新模型，保存提交的模型列表为刷新后的清单，SHALL NOT 按打开弹窗时的旧快照覆盖

### Requirement: 保存前连通门禁

创建或编辑模型配置 SHALL 在落库前执行连接探测——与「测试连接」同一探测实现、同一判据（判据单源见「按接口格式探测连接」需求，此处不复述；含思考参数与探针模型优先序）；探测判败 SHALL NOT 落库或改动任何已存配置，并 SHALL 在保存入口（弹窗）原位展示探测错误、保持编辑态不关闭。判败＝探测结果非 ok 的**一切**形态（endpoint_mismatch、auth_error、timeout、network_error、rate_limited、unknown 等，枚举不封闭，实现 SHALL 按「非 ok 即拦」而非白名单）。

门禁适用面＝经 `POST/PUT /api-configs` 保存入口的创建与编辑；备份包导入、库迁移回填、朱雀配置 upsert 等非保存入口的建行路径 SHALL 豁免（旧数据恢复/固定端点，不因离线或上游抖动不可用）。创建 SHALL 恒触发；编辑更新 SHALL 仅在连接相关字段（`base_url`、`api_format`、`api_key`、`thinking_enabled`、`thinking_effort`）**值与已存值不同**时触发（`api_key` 以非空为变更；仅更新名称或模型列表等非连接字段 SHALL NOT 触发探测）；编辑态 Key 留空（保留当前密钥）时探测 SHALL 使用已存密钥，SHALL NOT 报「API Key 为空」。

落库成功时系统 SHALL 将本次探测结果持久化到该配置的测试结果字段（`last_test_status`/`last_test_error`/`last_tested_at`/`models`，与连接测试同源写库），保存响应 SHALL 携带嵌套探测结果 `probe`（`ok`/`status`/`models`/`error`），SHALL NOT 与配置对象顶层既有字段（`status`/`models`）撞名；前端据此呈现卡片状态（刷新后经库列回读保持一致），SHALL NOT 在保存成功后再发第二次探测。

#### Scenario: 创建时坏 URL 当场拦下
- **WHEN** 用户在添加弹窗填入网站地址（如 `https://platform.deepseek.com/api_keys`）作为 Base URL 并点「保存并测试连接」
- **THEN** 配置不落库，弹窗保持打开，保存错误位原位显示探测错误（说明该地址返回的不是 API 数据/请检查 Base URL），用户修正后可重新保存

#### Scenario: 创建判过才落库
- **WHEN** 用户填入真实 API 端点与有效 Key 并保存
- **THEN** 配置落库且探测结果（状态与模型列表）已持久化到测试结果字段，卡片状态直接呈现「连接正常」且刷新后不回退，且不再发起第二次连接探测

#### Scenario: 编辑改坏 URL 同样被拦
- **WHEN** 用户编辑一条已有配置，把 Base URL 改成错误地址后保存
- **THEN** 本次更新不落库（原配置保持不变），弹窗保持打开并原位显示探测错误

#### Scenario: 编辑仅改名不触发探测
- **WHEN** 编辑保存时连接相关字段值与已存值均相同（如只改名称）
- **THEN** 不执行连接探测，更新正常落库

#### Scenario: 判败即拦全集
- **WHEN** 保存前探测判败为鉴权失败、超时、网络错误、频率限制、unknown 等任一非 ok 形态
- **THEN** 一律不落库，错误文案与「测试连接」同一判据同一文案（不另造第二套说法）

#### Scenario: 编辑 Key 留空用已存密钥
- **WHEN** 用户编辑配置只改 Base URL、API Key 留空（保留当前密钥）后保存
- **THEN** 门禁探测使用已存密钥执行（不报「API Key 为空」），判败不落库、判过照常持久化

#### Scenario: 改思考参数触发重测
- **WHEN** 用户编辑配置只改思考开关或思考强度后保存（其余连接字段未变）
- **THEN** 门禁以新思考参数执行探测（与「测试连接」同判据），判败不落库、判过照常持久化
