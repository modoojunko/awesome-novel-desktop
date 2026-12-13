## Purpose

C 端消费 S 端版本化 Plan Catalog：套餐标签、锁定文案、升级弹窗、套餐页文案从配置来；功能判定仍以 entitlement 快照为权威；断网/旧服务端用本地 last-known-good 与包内 fallback。

## ADDED Requirements

### Requirement: Plan Catalog 拉取、缓存与离线 fallback

- C 端 SHALL 在启动与路由刷新（60 秒去抖）请求 `GET /pay/plan-catalog`，带上次 ETag；304 不重复解析。
- 成功响应 SHALL 写入本地 last-known-good（版本/checksum/payload/抓取时间）；登出/换号 SHALL 清除用户相关缓存（catalog 为公共配置可保留，但版本归属需重取）。
- 请求失败/旧服务端无接口/JSON 坏/schema 不支持时，SHALL 使用 last-known-good；仍无则用包内 bundled fallback；SHALL NOT 阻塞进入书架/工作台。
- bundled fallback SHALL 在构建时从当前 catalog 生成，随包发布；版本号与 checksum 可追溯。
- catalog 拉取 SHALL NOT 影响 entitlement 快照判定；无 catalog 时功能按快照照常可用。

#### Scenario: 正常拉取与 304

- **WHEN** 启动/路由刷新请求 catalog，版本未变
- **THEN** 304，继续用本地 last-known-good；不触发重渲染风暴

#### Scenario: 断网/旧服务端

- **WHEN** 请求失败或旧 S 端无 `/pay/plan-catalog`
- **THEN** 使用 last-known-good 或 bundled fallback；书架/工作台正常进入

#### Scenario: schema 不支持

- **WHEN** catalog `schema_version` 高于客户端支持
- **THEN** 不解析，回退 bundled fallback，并记录一次非阻断日志

### Requirement: 套餐标签、锁定文案与升级弹窗由 catalog 驱动

- `tierLabel`/档位角标/`upgradeHintOf`/`FeatureGate`/`TierField` 锁定文案 SHALL 优先从 catalog 的 tiers/features 取；`features.ts` 静态 minTier 仅作兜底。
- `UpgradeModal` SHALL 从 catalog 的 `upgrade_modal` 渲染目标档位的标题/权益列表；SHALL NOT 使用硬编码 `PRO_BENEFITS`/`STANDARD_BENEFITS`/`MAX_BENEFITS`。
- 套餐页/我的套餐/书架配额提示的档位名称、限额文案 SHALL 从 catalog 取；价格仍以 S `skus` 目录为准。
- catalog 缺失/旧版本时，UI SHALL 回退到现有静态文案，不出现空白/崩溃。

#### Scenario: 改卖点不发版

- **WHEN** S 发布新 catalog 改 PRO 卡卖点/升级弹窗权益
- **THEN** C 端下次刷新后显示新文案；无需发 C 端版本

#### Scenario: 升级弹窗两跳

- **WHEN** 标准（免费）用户点 PRO 功能
- **THEN** 弹窗渲染 catalog 的「标准→PRO」权益；PRO 用户点 MAX 功能渲染「PRO→MAX」

#### Scenario: catalog 缺失回退

- **WHEN** catalog 不可用且无 last-known-good
- **THEN** 使用 bundled fallback/静态兜底，弹窗与锁定文案正常，不空白

### Requirement: 快照权威与未知 key/档位兼容

- `useFeature(key: string)` SHALL 继续只认 entitlement 快照（快照存在时）；catalog/静态注册表 SHALL NOT 改变快照判定。
- 快照缺失时 SHALL 按档位目录/静态注册表兜底（现有口径）；catalog 只提供展示文案，不参与判定。
- catalog 中出现客户端未知的 feature key：SHALL 忽略其展示（无 UI 槽位时不渲染），SHALL NOT 崩溃；已知 key 的锁定/解锁文案正常。
- catalog 中出现未知档位 key：SHALL 用通用标签渲染；涉及特殊档位语义的组件（如 isPro 专用）SHALL 不误用，必要时走通用分支。
- catalog 版本/checksum SHALL 可上报（仅版本/checksum/客户端版本），用于漂移监控；SHALL NOT 上报用户书稿/Key。

#### Scenario: 快照仍是权威

- **WHEN** catalog 说某 key 属于 PRO，但用户快照不含该 key
- **THEN** `useFeature` 仍 false，UI 锁定；catalog 只决定锁定文案

#### Scenario: 未知 key 不崩

- **WHEN** catalog 含客户端未注册的 feature key
- **THEN** 该行不渲染/忽略，其他档位/文案正常

#### Scenario: 版本上报

- **WHEN** catalog 更新后
- **THEN** 客户端上报 catalog_version/checksum/客户端版本；不含书稿/Key
