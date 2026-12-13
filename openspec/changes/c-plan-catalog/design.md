## Context

C 端是编译态桌面应用：`features.ts` 有 `FeatureKey` union/`minTier`/`tierLabel`/`upgradeHintOf`，`UpgradeModal` 有硬编码权益组，右栏 AI 卡/角标/我的套餐文案也写死。S 端将提供 `GET /pay/plan-catalog`（`s-plan-catalog`）；本 design 解决 C 端如何消费、缓存、离线兜底，同时保持 entitlement 快照为权限唯一权威。

## Goals / Non-Goals

**Goals:**

- catalog 拉取/ETag/本地 last-known-good/包内 fallback。
- 档位标签、锁定文案、升级弹窗、套餐页文案从 catalog 取；改内容不发 C 版。
- `useFeature` 判定不变（快照权威）；未知 key/档位/版本安全降级。
- 首版与当前三档 UI 零可见差异。

**Non-Goals:**

- 不改 entitlement 快照计算/刷新主链。
- 不新增 feature key/门禁点/新 UI 布局。
- 不做 C 端套餐编辑/运营面。
- 不把价格数字放进 catalog（价格仍从 S `skus`/`/pay/skus` 取）。

## Decisions

### 1. catalog 客户端与缓存

- 新 `lib/planCatalog.ts`：`fetchPlanCatalog()` 带 ETag；成功写 localConfig（版本/checksum/payload/时间）；失败/304 用 last-known-good；无则 bundled fallback。
- 启动 + 路由刷新（复用 60 秒去抖）触发；不轮询。
- schema_version 高于客户端支持 -> 不解析，用 fallback；记录一次非阻断日志。
- 理由：桌面离线优先；catalog 是展示配置，不应阻塞进入工作台。

### 2. 展示层优先级

- 展示优先级：**entitlement 快照（功能判定） > catalog（标签/锁定文案/升级弹窗） > features.ts 静态兜底**。
- `useFeature(key: string)` 保持快照权威；`tierLabel`/`upgradeHintOf`/`FeatureGate`/`TierField` 读 catalog 元数据。
- `FEATURES` 保留为已知 key 词汇表/兜底；不删，避免旧 S/离线时无文案。
- 理由：catalog 是营销/展示配置，不能让“改文案”变成“改权限”。

### 3. UpgradeModal 数据化

- 删除 `PRO_BENEFITS`/`STANDARD_BENEFITS`/`MAX_BENEFITS`；按 catalog `upgrade_modal` 的目标档位渲染标题/权益组。
- 两跳：标准（免费）→ PRO，PRO → MAX；catalog 未定义时回退静态兜底。
- 理由：升级弹窗是套餐改版最常改的文案之一；数据化收益最大。

### 4. 未知 key/档位

- catalog 含未知 feature key：无 UI 槽位则忽略；有通用槽位则按 label 渲染但 `useFeature` 仍 false（无快照 key）。
- 未知 tier key：通用标签渲染；不复用 `isPro` 特殊分支，避免误判。
- 理由：S 可能先发新 key，C 旧版本不能崩；新功能 UI 仍需 C 发版（边界）。

### 5. 版本上报与漂移

- 客户端上报 catalog_version/checksum/client_version（仅此三项）；S 汇总告警旧版本。
- 不上报书稿/Key/用户内容。
- 理由：配置化后需要知道“谁还在旧 catalog”；但隐私红线不变。

## Risks / Trade-offs

- [缓存旧 catalog 导致文案滞后] → 启动/路由刷新 + ETag；版本上报；关键价格仍走 `/pay/skus` 实时目录。
- [catalog 与快照矛盾] → 展示以 catalog、判定以快照；冲突日志供漂移监控；不自动改权限。
- [未知 key 渲染错位] → 只渲染有槽位的 key；未知档位走通用分支；测试覆盖。
- [包体增大] → bundled fallback 只含套餐 JSON（小），不嵌图片。
- [旧 S 端无接口] → fallback + 现有静态路径；不劣化。

## Migration Plan

1. S `s-plan-catalog` 先上线并提供首版 catalog。
2. C 端合入本 change：内置 bundled fallback（= 当前三档），启动拉取；旧 S 端走 fallback。
3. 首版 UI 与三档版本零可见差异；之后 S 发 catalog 新版本，C 端刷新即变。
4. 回滚：C 端回旧版本仍按静态兜底；S 端回滚 catalog 版本；无数据迁移。

## Open Questions

- 无阻塞项。catalog 拉取失败的重试间隔沿用现有路由刷新节流；不新增轮询。
