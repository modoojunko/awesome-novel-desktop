# frontend-auth-heal Specification

## Purpose

C端 登录态的维护与呈现：本地凭据自愈、认证失效清理与回登录页，以及登录身份在界面上的可视（当前账号展示）。维护侧保证本地状态与服务端会话收敛且静默；呈现侧让用户随时可辨认当前登录的是哪个账号。

## Requirements

### Requirement: 应用启动自愈本地登录态

- The system SHALL provide a `useAuthHeal` hook that on mount issues a single `GET /auth/check-auth` request.
- When the response has `code === 0` and a non-empty token that is not `"dev-token"`, the hook SHALL write the returned token and username into `localStorage` (`auth_token`, `auth_username`).
- When the response indicates not logged in, or the request fails, the hook SHALL NOT clear or modify existing `localStorage` state and SHALL NOT throw or navigate.
- The hook SHALL be invoked once from the application shell (`ClientShell`) so it covers every route, not just `/login`.

#### Scenario: valid backend session heals frontend token
- Given `localStorage` has no `auth_token`, and `GET /auth/check-auth` returns `code: 0` with a valid token and username
- When `useAuthHeal` mounts
- Then `localStorage.auth_token` equals the returned token and `localStorage.auth_username` equals the returned username

#### Scenario: backend not logged in leaves frontend untouched
- Given `localStorage` already has some `auth_token`
- When `GET /auth/check-auth` returns `code: 1` (not logged in) and the hook mounts
- Then the existing `localStorage.auth_token` is unchanged

#### Scenario: network failure is silent
- Given `GET /auth/check-auth` rejects with a network error
- When `useAuthHeal` mounts
- Then no error escapes to the app and `localStorage` is unchanged

### Requirement: 认证失效时清理本地登录态并回到登录页

C 端在收到认证失效响应（会话过期、账号已注销等导致的服务端拒绝）时，SHALL 清空本地持久化的登录凭据（config.json 中的 JWT 与用户名）并导航回登录页；本地作品数据 MUST 原样保留，且失效处理 MUST NOT 触发循环请求或静默吞掉用户当前操作上下文——回到登录页时应能重新登录并恢复使用。

踢出副作用（清凭据+导航）仅对「用户动作请求的 401」与「useAuthHeal 显式失效信号（code 1 且 session_invalid）」两条路径生效；探测类请求（`quiet` 标志：启动探测、后台刷新、静默预取）收到 401 时 MUST NOT 清凭据、MUST NOT 触发导航，仅按各自的静默降级逻辑呈现状态。

#### Scenario: 注销导致的会话失效回到登录页

- **WHEN** 用户账号已在服务端完成注销，客户端携带原 JWT 发起请求并收到认证失效响应
- **THEN** 客户端清空 config.json 中的 JWT 与用户名，导航回登录页，本地作品数据不受影响

#### Scenario: 失效后重新登录恢复正常使用

- **WHEN** 会话失效处理完成、客户端回到登录页后，用户以有效账号重新登录
- **THEN** 客户端写入新凭据并正常进入工作台，不残留失效会话导致的异常状态

#### Scenario: 探测类 401 不踢出

- **WHEN** 启动探测/后台刷新类请求（quiet）收到 HTTP 401
- **THEN** localStorage 登录凭据原样保留，页面不发生导航，无全局错误 toast

#### Scenario: 用户动作 401 仍踢出

- **WHEN** 用户主动操作触发的业务请求收到 HTTP 401（会话确已失效）
- **THEN** 清凭据并导航回登录页，行为与既有口径一致；本地作品数据保留

#### Scenario: 显式失效信号仍踢出

- **WHEN** useAuthHeal 收到 code 1 且 session_invalid 的失效信号
- **THEN** 清凭据、持久化提示并回登录页，行为与既有口径一致

#### Scenario: 失效处理不循环

- **WHEN** 上述任一路径反复返回失效响应
- **THEN** 不得形成请求循环（同一会话内踢出动作至多一次，无重挂风暴连环请求）

### Requirement: 壳层会话翻转不重挂无关组件

`ClientShell` 的登录态翻转（`isLoggedIn` 变化）SHALL 仅切换权益上下文与路由内容；更新提示条、到期提示条、状态条等壳层常驻组件 MUST NOT 因翻转被卸载重挂，MUST NOT 在无真实路由变化时重复发起各自的挂载请求（更新检测、到期检测等）。

#### Scenario: 翻转不重挂壳层组件

- **WHEN** 登录态在会话存续期间发生一次翻转（如凭据写入或清除）
- **THEN** 更新提示条/到期提示条/状态条组件实例保持挂载（各自挂载请求不重复触发），仅权益上下文与路由区域按新状态渲染

#### Scenario: 书架空闲期请求预算

- **WHEN** 书架页完成加载后进入静止 3 秒
- **THEN** 该窗口内 `/api` 请求总数 ≤ 8（e2e 守卫用例固化此口径）

### Requirement: 控制中心面板账号区头展示当前账号

已登录用户打开控制中心面板时，账号区头 SHALL 同时展示当前用户名与套餐完整档文案，格式「{用户名} · {套餐文案}」；用户名 SHALL 取自本地既有登录态字段，MUST NOT 为展示新增后端请求。用户名超长时 MUST 以省略号截断且不撑破布局，悬停 MUST 可见完整用户名。本地无用户名时 MUST NOT 硬造用户名，仅展示套餐文案且头像退化为通用人形图标。用户名 MUST NOT 脱敏。

#### Scenario: 面板账号区头用户名与套餐同屏

- **WHEN** 已登录用户（本地用户名 `writer01`）打开控制中心面板
- **THEN** 账号区头同时显示「writer01」与套餐完整档文案（如「writer01 · PRO 会员」）

#### Scenario: 长用户名截断且悬停可见全文

- **WHEN** 用户名为 40 字符时打开控制中心面板
- **THEN** 用户名以省略号截断、不撑破布局，悬停该文本可见完整用户名

#### Scenario: 防御态不硬造用户名

- **WHEN** 本地登录态无用户名（校验失败防御态）时呈现账号区头
- **THEN** 仅显示套餐文案，头像为人形图标，不出现占位或伪造的用户名

### Requirement: 认证失效处理必须经统一出口

C端 全部请求路径（中心请求栈、配置域、导入解析、AI 请求）收到认证失效时，SHALL 经同一出口执行踢出副作用（清凭据 + 写反弹熔断时间戳 + 导航回登录页），SHALL NOT 存在绕过该出口自行处理的路径；探测类请求（quiet）仍按既有口径不踢出。统一出口 SHALL 保持至多一次踢出的防循环语义。

#### Scenario: 配置域请求 401 与主栈同行为

- **WHEN** API Key 列表请求（配置域）收到 401
- **THEN** 清凭据并导航回登录页，行为与主栈用户动作请求一致；不出现「HTTP 401」原始状态码文案

#### Scenario: 导入解析 401 写熔断时间戳

- **WHEN** 导入解析请求收到 401 并触发踢出
- **THEN** 反弹熔断时间戳被写入（与主栈同口径），登录页自动登录反弹熔断按既有语义生效

#### Scenario: AI 请求 401 走统一出口

- **WHEN** AI 去AI味/扩写类请求（非流式）收到 401
- **THEN** 清凭据并回登录页，不停留在原页只报一条错误文案

#### Scenario: 探测类 401 仍不踢出

- **WHEN** 启动探测/后台刷新（quiet）收到 401
- **THEN** 凭据保留、无导航（与既有口径一致）

### Requirement: 静默自愈不得沿用过期令牌

C端 静默自愈（`check-auth` 返回 code 0 且响应不含令牌时的本地令牌沿用分支）SHALL 在沿用前解析本地 JWT payload 并校验 `exp`：已过期、**距到期不足临期刷新余量（7 天，短于登录有效期——用户拍板 10-20：写作能力取包凭据周期必须短于登录过期）**、缺失 `exp` 或不可解析的令牌 SHALL 视为需刷新会话材料，SHALL NOT 原样沿用（2026-10-20 真机实锤：无条件沿用使用户完成浏览器重授权后仍无法自愈）。本地令牌无效时 SHALL 经 pair/exchange（本机配对密钥）换新令牌——换新成功 SHALL 落盘新令牌并刷新会话字段（与既有静默刷新同口径），后续写作能力同步钩子照常触发；换得令牌仍过期（S 端未重签过渡期）SHALL 照常落盘但不得视作自愈成功——认证类失败按写作能力弹窗既有失败面诚实呈现。S 端不可达（envelope code -1 或网络错误）SHALL 静默保留现态，等待下次自愈。pair/exchange 明确判败（配对失败，非不可达）时 SHALL 清空本地登录凭据（与既有失效清理全集同口径）并返回带**独立结构化标志（`pairing_broken`，与既有 `session_invalid` 区分）**的失效信号，附用户可读提示（登录状态需要重新验证；本地作品不受影响）；前端 SHALL 为该标志提供与 `session_invalid` 同语义的对称消费分支（清凭据、持久化提示、回登录页——本场景清凭据后本地无令牌，登录页静默自动登录不满足触发条件，无弹回问题）。以上清理与导航 MUST NOT 形成请求循环（与既有失效出口防循环语义一致）。

#### Scenario: 过期令牌经配对通道换新
- **WHEN** 本地 JWT 已过期、`check-auth` 返回 code 0 且该设备配对记录有效
- **THEN** 客户端经 pair/exchange 换得新令牌并落盘，界面保持登录态；写作能力同步随后自动恢复，全程无需用户操作

#### Scenario: 有效令牌不额外换新
- **WHEN** 本地 JWT 距到期仍超出临期刷新余量且 `check-auth` 返回 code 0
- **THEN** 沿用本地令牌，不发起 pair/exchange（避免无谓轮换与 S 端压力）

#### Scenario: 临期令牌主动换新
- **WHEN** 本地 JWT 距到期不足临期刷新余量（如仅剩 6 天）且 `check-auth` 返回 code 0
- **THEN** 静默经 pair/exchange 换新并落盘，写作能力取包时刻令牌恒新鲜（用户零操作）

#### Scenario: S 端不可达静默保留
- **WHEN** 本地令牌已过期且 pair/exchange 因 S 端不可达返回 code -1
- **THEN** 本地凭据原样保留、无导航无弹扰，下次自愈按既有节奏重试

#### Scenario: 配对失败清凭据回登录页
- **WHEN** 本地令牌已过期且 pair/exchange 明确判败（配对失败）
- **THEN** 以 `pairing_broken` 标志清空本地登录凭据、回登录页并展示「登录状态需要重新验证；本地作品不受影响」类提示（与注销失效提示可分辨）；用户重新登录后一切功能恢复

#### Scenario: 重登信号不循环
- **WHEN** 配对失败信号反复到达（如停留在登录页期间自愈重跑）
- **THEN** 清理与导航行为幂等，不形成请求循环、无重挂风暴（与既有失效出口口径一致）

### Requirement: 登录页授权等待的网络失败提示

登录页等待浏览器授权的检测环节 SHALL 区分「云端服务不可达」与「尚未检测到登录」：
检测因网络层失败（连接失败/超时，未得到业务应答）结束时，提示 SHALL 指向网络处理
（检查网络；如使用代理软件建议关闭 TUN 模式后重试），并保留既有「重新检测」出口；
文案 SHALL NOT 出现内部术语。得到业务应答但浏览器侧尚未完成授权时，维持既有
「尚未检测到登录，请确认浏览器已完成后重试」提示。授权轮询进行中的中间失败 SHALL
维持静默（不逐轮报错），仅轮询结束/手动复查时呈现。

#### Scenario: 网络不可达不再误导为未登录

- **WHEN** 用户点击「重新检测」（或授权轮询超时）时云端服务不可达（如代理拦截）
- **THEN** 提示网络不可达与处理指引（检查网络／关闭代理 TUN 模式），「重新检测」按钮出口保留；不呈现「尚未检测到登录」类误导文案

#### Scenario: 未授权提示不变

- **WHEN** 检测链路可达但浏览器侧尚未完成授权，轮询超时或手动复查
- **THEN** 维持既有「请在浏览器中完成登录／尚未检测到登录」类提示与「重新检测」出口

#### Scenario: 轮询中间失败不逐轮报错

- **WHEN** 授权轮询进行中个别检测请求网络失败但轮询尚未结束
- **THEN** 不呈现任何错误提示，轮询照常继续

### Requirement: 账号删除与普通认证失效的本地数据边界

认证失效（普通 401、会话过期、配对失败）SHALL 只清本地登录凭据并回登录页，本地作品数据 MUST 原样保留。普通 401/会话过期/配对失败 SHALL NOT 推断或创建账号删除状态，SHALL NOT 清理或改写本地助手会话/历史/队列/记忆/决策/画像，SHALL NOT 取消 run 或把队列转 held；重新登录原账号后原状态仍在。只有本地后端持久化的显式账号删除状态 `deleted`（由后端启动检查、登录/会话检查等产生，不由前端从 401/无凭证推断）才允许进入清理流程并清理该账号助手数据。本地后端账号状态 SHALL 可被客户端持久查询/重放（返回账号标识、`deleted`、`cleanup_status` 为 pending/failed/done 及错误/版本），即使普通登录已失效也仍能读取。

本地后端的受控登出入口/命令 SHALL 先完成 runtime 的 fence、取消活动 run、把队列转 `held_after_logout`（原因 logout/account_switch）并保留历史/记忆/决策/画像，然后客户端才能清本地登录凭据；前端主动登出/换号 SHALL NOT 只清 localStorage 绕过该命令。账号删除的清理 SHALL 由本地后端在 SQLite 先 fence、取消活动 run、清空全部队列/快照，再按账号范围清理助手数据并保留作品；客户端 SHALL 以 `cleanup_status=done` 作为成功唯一依据并回读清理后状态，不得仅凭本地清缓存或部分表删除显示成功；失败/中断后重试仍可重入同一状态，重开应用仍显示待清理/失败与重试，直到成功；成功后旧账号队列/历史不复活。用户可见文案：清理中“正在清理本机助手数据……”、成功“账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。”、失败“清理还没有完成，助手数据可能仍有残留。请重试清理。”；成功前不得显示“已清理”。普通登录过期显示“登录已过期，请重新登录。”，不得显示账号已删除/助手已清理。主动登出/换号显示“已退出账号；助手历史仍保留，待处理消息已暂挂。”不是删除。

#### Scenario: 普通认证失效不删助手历史

- **WHEN** 客户端因会话过期、配对失败或普通 401 收到认证失效（无显式 `deleted`）
- **THEN** 清本地登录凭据并回登录页；本地作品、助手会话/记忆/队列/决策/画像原样保留，run 不取消，队列不转 held，不显示账号删除文案

#### Scenario: 明确账号删除清理助手数据

- **WHEN** 本地后端持久状态返回 `deleted=true`
- **THEN** 客户端进入固定清理状态（跨启动保留），后端先 fence/取消 run/清空队列再在 SQLite 清理助手数据并保留作品；只有 `cleanup_status=done` 才显示成功与“作品仍保留在本机”，失败保持待清理并提供重试，重开仍可回到该状态，清理后旧队列/历史不复活

#### Scenario: 登录主动登出/换号走受控出口

- **WHEN** 用户主动登出或切换账号
- **THEN** 客户端先调用本地后端受控登出/换号命令，由后端取消活动 run 并把待处理队列转 held_after_logout、保留历史；成功后才清本地凭据；不在新账号下显示或执行旧账号队列

#### Scenario: 清理失败可重试且不谎报成功

- **WHEN** 账号删除清理中断或返回失败（cleanup_status=failed）
- **THEN** 显示“清理还没有完成，助手数据可能仍有残留。请重试清理。”与重试入口；不得显示已清理；重试幂等并继续未完成部分，作品不受影响

#### Scenario: 删除状态跨启动保留

- **WHEN** 客户端收到 deleted 后在清理完成前关闭并重开应用
- **THEN** 仍进入/回到该清理状态并可重试，不退回普通登录失效流程，不丢失 deleted 信号
