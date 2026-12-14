## ADDED Requirements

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
