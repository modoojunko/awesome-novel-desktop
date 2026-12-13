# Proposal: c-plan-catalog

## Why

C 端桌面软件把套餐知识编译进代码：`features.ts` 的 `minTier`/`tierLabel`/`upgradeHintOf`、`UpgradeModal` 的档位权益文案、右栏 AI 卡锁定文案、我的套餐/角标，都写死在 TS/TSX 里。S 端 `GET /pay/skus` 只覆盖价格/卖点，所以每次改套餐内容都要发 C 端版本。本 change 让 C 端消费 S 端版本化 Plan Catalog：档位标签、锁定文案、升级弹窗、套餐页文案从 catalog 取；`useFeature` 仍以 entitlement 快照为权威；catalog 不可用时用本地 last-known-good + 包内 fallback。

## What Changes

- 新增 C 端 `planCatalog` 模块：启动/路由刷新拉 `GET /pay/plan-catalog`（ETag/304），写本地 last-known-good；包内带 bundled fallback（构建时从 S catalog 生成）。
- `tierLabel`/`upgradeHintOf`/`FeatureGate`/`TierField`/`UpgradeModal`/档位角标/套餐页文案改读 catalog；`useFeature(key)` SHALL 继续只认 entitlement 快照。
- `UpgradeModal` 删除硬编码 `PRO_BENEFITS`/`STANDARD_BENEFITS`/`MAX_BENEFITS`，改为 catalog 的 `upgrade_modal` 分组渲染；两跳（标准→PRO、PRO→MAX）由 catalog 定义。
- `features.ts` 保留为“已知 key 词汇表 + 快照缺失兜底”；`minTier`/锁定文案的权威优先级：快照 > catalog > 静态兜底。
- 未知 feature key/未知档位：安全忽略/通用渲染，不崩；catalog schema 不兼容时回退 bundled fallback。
- 首版 catalog 内容与当前三档一致，用户可见行为不变；之后改套餐内容只发 catalog 版本，不发 C 端。

## Capabilities

### New Capabilities

- `plan-catalog`: C 端 Plan Catalog 的拉取/缓存/离线 fallback、标签/锁定文案/升级弹窗渲染、未知 key/版本兼容与快照权威边界。

### Modified Capabilities

- `tier-gating`: ADDED「catalog 覆盖静态注册表」——`tierLabel`/`upgradeHintOf`/`FeatureGate` 锁定文案优先取 catalog；`features.ts` minTier 仅作兜底；`useFeature` 判定不变。

## 非目标

- 不新增 feature key/门禁点/新功能 UI。
- 不改 entitlement 快照计算/缓存刷新主链（仍由 S 下发、C 缓存）。
- 不改套餐页视觉布局（只换数据源）。
- 不做 C 端运营面（S ops 承接）。

## Design Impact

- **受影响端**：C 端（本仓）。
- **受影响屏**：升级弹窗、右栏 AI 卡锁定行、档位角标、我的套餐/书架配额提示。
- **共享段**：不触碰令牌/基础组件类；不新增 pill/notice 形态。
- **原型**：文案/数据源变化，无新增视觉形态；实现侧对照 design-language §13 核对，若新增形态再补原型。
- **设计工件**：实现侧自查。

## Impact

- `client/frontend/src/lib/features.ts`、`lib/tier.ts`、`hooks/useTier.ts`、`components/novel/UpgradeModal.tsx`、`AiWriterAssistant.tsx`、`AiAssistPanel.tsx`、`Aui2Dock.tsx`、`components/novel/license/*`。
- 新增 `lib/planCatalog.ts`（fetch/cache/fallback/version）、bundled fallback 文件、相关测试/e2e。
- 依赖 S `s-plan-catalog` 的 `GET /pay/plan-catalog`；旧 S 端无接口时走 bundled fallback + 现有快照路径，不劣化。
- 无后端改动、无 DDL、无支付契约变化。
