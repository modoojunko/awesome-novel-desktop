## 1. Catalog 客户端

- [ ] 1.1 新增 `lib/planCatalog.ts`：fetch `GET /pay/plan-catalog`（ETag/304）、schema_version 校验、last-known-good 写本地、bundled fallback、版本/checksum 暴露（验证：单测覆盖 200/304/失败/坏 JSON/高 schema）
- [ ] 1.2 启动 + 路由刷新（复用 60 秒去抖）触发拉取；不轮询；失败不阻塞进入书架/工作台（验证：集成测试/手测断网）
- [ ] 1.3 bundled fallback 生成：构建时从 S 首版 catalog 生成，随包发布；版本可追溯（验证：构建产物 + 版本断言）
- [ ] 1.4 版本上报：仅 catalog_version/checksum/client_version；不含书稿/Key（验证：上报 payload 断言）

## 2. 展示层数据化

- [ ] 2.1 `lib/tier.ts`/`hooks/useTier.ts`：`tierLabel`/档位角标/`upgradeHintOf` 优先 catalog，`features.ts` 静态兜底（验证：`vitest run src/__tests__/tier.test.ts src/__tests__/features.test.ts`）
- [ ] 2.2 `UpgradeModal.tsx`：删除硬编码 `PRO_BENEFITS`/`STANDARD_BENEFITS`/`MAX_BENEFITS`；按 catalog `upgrade_modal` 渲染标准→PRO、PRO→MAX；缺失回退静态（验证：`vitest run src/__tests__/UpgradeModal.test.tsx`）
- [ ] 2.3 `AiWriterAssistant.tsx`/`AiAssistPanel.tsx`/`Aui2Dock.tsx`：锁定文案/档位徽标从 catalog；功能判定仍 `useFeature`（验证：相关 vitest）
- [ ] 2.4 我的套餐/书架配额提示：档位名/限额文案从 catalog；价格仍走 S 目录（验证：相关 vitest + 截图）

## 3. 兼容与安全

- [ ] 3.1 未知 feature key/未知档位：忽略/通用渲染，不崩；快照判定不变（验证：单测 fixture）
- [ ] 3.2 catalog 与快照冲突：展示 catalog、判定快照，记一次非阻断日志（验证：单测）
- [ ] 3.3 旧 S 端无接口/断网：last-known-good/bundled fallback；功能按快照照常（验证：断网/旧接口 e2e）
- [ ] 3.4 首版零可见差异：三档页面/升级弹窗/角标与当前版本一致（验证：截图 diff）

## 4. 回归

- [ ] 4.1 `cd client/frontend && npx tsc --noEmit && vitest run src/__tests__/planCatalog* src/__tests__/tier.test.ts src/__tests__/UpgradeModal.test.tsx src/__tests__/Aui2Dock.test.tsx src/__tests__/AiWriterAssistant.test.tsx`（apply 时附实际输出）
- [ ] 4.2 `npm run design:lint`；未触共享段，design-cross 不跑（引用 proposal Design Impact 判定）（apply 时附实际输出）
- [ ] 4.3 e2e：断网/旧 S 端/ catalog 更新后文案变化 三场景（apply 时附实际输出）
