## ADDED Requirements

### Requirement: catalog 覆盖静态注册表（展示层）

- 当 catalog 可用时，`tierLabel`/档位角标/`upgradeHintOf`/`FeatureGate`/`TierField` 的锁定文案与最低档 SHALL 优先取 catalog 的 tiers/features 元数据；`features.ts` 的 `minTier` 仅作 catalog 缺失时的兜底。
- `useFeature(key)` 的功能判定 SHALL NOT 被 catalog 改变：快照存在时仍以快照 features 为唯一权威；快照缺失时仍按档位目录/静态注册表兜底。
- catalog 与静态注册表冲突时，展示层以 catalog 为准；功能判定以快照为准；两者不一致 SHALL 记录一次非阻断日志供漂移监控。
- catalog 不可用/旧版本时，回退静态注册表文案，行为与上线前一致。

#### Scenario: 展示跟 catalog

- **WHEN** catalog 把某 key 的 min_tier 标为 MAX
- **THEN** 标准/PRO 锁定文案显示「MAX 专属」；`useFeature` 仍按各自快照判定

#### Scenario: 冲突时快照优先

- **WHEN** catalog 说某 key 属于 PRO，但用户快照不含该 key
- **THEN** 功能仍锁定；catalog 只改文案，不改判定

#### Scenario: catalog 缺失回退

- **WHEN** catalog 不可用且无缓存
- **THEN** 使用 `features.ts` 静态 minTier/文案，行为与上线前一致
