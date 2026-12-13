# outbound-http-client Specification

## Purpose

C 端后端全部出网 HTTP 调用（S 端 API、更新检查、设备激活、提示词包同步、朱雀检测、
连接探针、AI 供应商）对本机代理配置的韧性契约：代理可用则走代理，代理配置异常则
降级直连，代理配置问题绝不把业务端点打成 500；无代理路径行为不变。

## Requirements

### Requirement: 本机代理下的出网连通

当用户本机配置了代理（Windows/macOS 系统代理，或 HTTP(S)_PROXY/ALL_PROXY 等环境
变量，形态含 HTTP 与 SOCKS），桌面端出网调用 SHALL 能经该代理正常完成，与系统浏览器
同路径。发布产物 SHALL 内置 SOCKS 代理运行时支持，使 SOCKS 形态系统代理下出网调用
不依赖降级路径。

#### Scenario: SOCKS 系统代理下登录检测可用（人工验收——Windows 注册表路径 CI 不可复现；CI 自动化等价口径＝代理环境变量形态）

- **WHEN** 用户 VPN 客户端把 SOCKS 代理注册为系统代理，且桌面端已打开登录页轮询
- **THEN** 登录检测对 S 端的出网调用经该代理正常完成，不再出现构造期异常导致的端点 500

#### Scenario: HTTP 系统代理行为守恒

- **WHEN** 用户本机系统代理为 HTTP 形态
- **THEN** 出网调用行为与本改动前一致（走该代理，无新增分支介入）

#### Scenario: 发布产物内置 SOCKS 支持（构建验收——解包特征串，见归档 2026-10-08-c-httpx-socks-fallback tasks 3.2）

- **WHEN** 对发布产物解包做特征串检查
- **THEN** 可检出 SOCKS 代理运行时支持组件存在（自证「修了」且「带上了」）

### Requirement: 代理配置异常降级直连

代理配置导致 HTTP 客户端无法构造时（典型：SOCKS 代理已注册但运行时支持缺失），
出网调用 SHALL 降级为无代理直连并完成本次调用——返回业务结果，或在网络确实不可达时
返回既有的结构化网络错误形态；MUST NOT 以未捕获异常把业务端点打成 500。

#### Scenario: SOCKS 支持缺失时降级不 500

- **WHEN** 系统代理为 SOCKS 形态但发布产物缺失对应运行时支持（如依赖被裁剪）
- **THEN** 出网调用降级直连完成，业务端点返回业务结果或结构化网络错误，HTTP 状态
  不为 500

#### Scenario: 降级留痕可诊断

- **WHEN** 发生降级直连
- **THEN** 留痕日志含降级原因与代理形态（scheme＋host:port），可据此定位「哪个用户
  的哪种代理配置触发了降级」；日志 MUST NOT 含代理 userinfo/凭据

### Requirement: 无代理路径行为不变

用户本机未配置任何代理时，出网调用 SHALL 与直连现状行为相同：不引入代理协商、
不触发降级分支、超时与错误语义不变。

#### Scenario: 干净环境直连

- **WHEN** 无系统代理、无代理环境变量的机器发起出网调用
- **THEN** 直连完成，行为与本改动前相同（降级分支不进入、无代理相关日志）

### Requirement: fake-ip 代理环境的出站校验放行

C 端后端对 CDN/更新链路的出站校验（https＋可信域＋DNS 解析结果公网闸）SHALL 在 TUN 型
代理的 fake-ip DNS 环境下放行可信域出站：当目标为烘焙可信域且 https，且 DNS 解析结果
**全部**落在 fake-ip 保留段（198.18.0.0/15）时，校验 SHALL 判放行并照常发起连接（连接
路径由代理按域名转发）。解析结果混杂（fake-ip 段地址混任一真实非公网地址）或含其他非
公网地址时 SHALL 照旧拒绝；非可信域与 http 目标 SHALL 照旧拒绝。该策略 SHALL 由四条
出站链路（更新检测、提示词包、知识基线、知识树）共享同一实现，行为一致；校验判定结果
（公网／fake-ip／拒绝）SHALL 可被调用方取得，用于失败原因细分与诊断留痕。kb 两链既有的
开发态环回逃生口（宿主为 127.0.0.1/localhost 时跳过公网闸）语义保持不变。

#### Scenario: TUN fake-ip 下四条链路可用

- **WHEN** 用户开启 TUN 模式代理（fake-ip DNS），可信域域名解析全部返回 198.18.x.x
- **THEN** 更新检测、提示词包、知识基线、知识树的出站校验放行并正常完成获取，不再判网络不可达

#### Scenario: 混合解析仍拒绝

- **WHEN** 解析结果同时包含 fake-ip 段地址与任一真实非公网地址（内网/环回等）
- **THEN** 出站校验拒绝该目标，行为与改动前一致

#### Scenario: 干净环境行为不变

- **WHEN** 无代理机器上可信域解析为真实公网 IP
- **THEN** 校验放行且判定为「公网」，行为与改动前一致

### Requirement: RFC8305 竞速拨号

- 出网客户端 SHALL 对解析出多个 IP 地址的目标做 Happy Eyeballs 竞速连接：系统解析序首选地址立即发起 TCP，其余地址按固定交错间隔（250ms）依次并发发起，首个完成 TCP 三次握手的连接胜出，其余全部关闭；胜出地址族 SHALL NOT 受解析序偏好影响而拖延（死路径地址不得占满连接超时窗）。
- 单地址目标、无目标、解析失败、全部地址连接失败时 SHALL 保持既有语义：单地址直拨；全败抛出连接异常（超时窗内），SHALL NOT 静默换路重试整轮。
- 代理配置（http/https/socks 形态）下 SHALL 对代理主机地址同样竞速；UDS、local_address、socket_options 等既有参数 SHALL 照传不回退。
- TLS 握手 SHALL 在胜出的 TCP 流上进行；竞速层 SHALL NOT 改变 TLS/HTTP/超时/流式（SSE）语义。
- 同步与异步出网客户端 SHALL 同享竞速语义；AI SDK（OpenAI/Anthropic 兼容）出网 SHALL 经注入的竞速客户端——以 SDK 传输层接受注入为前提（传输层已迁 httpx2 的 SDK 拒收 httpx1 客户端，此时 SHALL 回落 SDK 自建并以 httpx2 竞速移植为后续覆盖路径，回落 SHALL 留痕）。

#### Scenario: 坏 v6 好约 v4 自动回退

- **WHEN** 目标解析出 [v6, v4]，v6 TCP 无响应（SYN 黑洞）、v4 正常，连接超时窗 5s
- **THEN** 连接在交错窗内由 v4 胜出完成，总耗时 SHALL NOT 打满连接超时窗

#### Scenario: 双族健康时首选族胜出

- **WHEN** 目标解析出 [v6, v4] 且两族均可达
- **THEN** 胜出为解析序首选地址（v6），SHALL NOT 无谓绕开

#### Scenario: 全败语义不变

- **WHEN** 目标所有地址 TCP 均失败
- **THEN** 抛出连接异常（与既有单地址失败同族），连接超时窗照常生效

#### Scenario: 单地址直拨不绕路

- **WHEN** 目标仅有 v4（无 AAAA，如 kimi/minimax）
- **THEN** 行为与现状一致：单地址直拨，无竞速开销

#### Scenario: AI SDK 出网按传输层接受度注入

- **WHEN** 以 AsyncOpenAI/AsyncAnthropic 发起模型调用且其传输层接受注入的 httpx 客户端，目标存在坏 v6＋好 v4
- **THEN** SDK 的底层客户端使用注入的竞速 transport，连接经 v4 胜出
- **AND** 传输层拒收（httpx2 口径 TypeError）时 SHALL 剥注入回落 SDK 自建并留痕，连接行为与既有语义一致
