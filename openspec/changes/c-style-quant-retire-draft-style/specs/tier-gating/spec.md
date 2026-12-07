# tier-gating Delta

## MODIFIED Requirements

### Requirement: Feature capability registry

- The system SHALL provide `lib/features.ts` defining a `FeatureKey` union type, a `FEATURES: Record<FeatureKey, { minTier: "free" | "standard" | "pro" | "max" }>` map, and helper `minTierOf(key)`；`isMemberFeature(key)`（=minTier !== "free"）SHALL 保留为兼容派生。
- `minTierOf` SHALL return `"free"` for free capabilities regardless of tier；`"standard"`/`"pro"`/`"max"` 为该功能所需的最低档（入口一律可见；**使用**由后端按 feature key 门禁统一拦截，前端弹对应档位的升级引导）。
- Free-enabled keys SHALL be exactly: `tree-crud`, `prose-edit`, `version-history`, `archive`, `volume-chapter-config`, `advanced-config-entry`, `settings-7-items`, **`ai-model`**。
  - `ai-model`（本书模型配置）SHALL 为**免费可用**——模型配置是人工路径能力，免费版也能配置本书模型（配好开通档位后直接可用）。
- 会员功能 key 及其最低档 SHALL be exactly:
  - `ai-plan`（**新**，标准起）：流程 AI 全家——卷规划三套走法/铺空缺、拆章三方向、帮写剧情三选一、章纲起草/补缺、人物盘点（含抽卡）、卷体检、建书元信息建议；
  - `chapter-review`（**新**，标准起）：章自检 AI 短评；
  - `settings-ai-fields`（标准起）：设定域右栏 AI 全家（含文风起草）；
  - `outline-advanced-fields`（标准起）：章纲高级字段；
  - `ai-generate`（PRO 起）：正文 AI 全家（生成/润色/提示词润色）＋workbench 六类案头检查（ai-check 族，2026-10-05 终拍）；
  - `prompt-panel`（PRO 起）：提示词页签；
  - `ai-plot`（MAX）：剧情推演＋story 推演会话（六类冲突检测不在其内——留 ai-check 族挂 ai-generate 门）；
  - `ai-detect`（**留 PRO**，2026-10-05 拍板撤销「上收 MAX」草案）：朱雀 AI 检测，PRO 起发放、trial 同权。
  - `image-generate`（PRO 起）：封面/角色头像 AI 生成、试画与批量头像；图像 Key 作者自持、独立于写作大模型，standard 不发放、trial 同权。
  - `deconstruct`（**新**，PRO 起，2026-10-23 拍板）：AI 拆书（新建任务/续拆/重试上传）＋产物查看＋导出 markdown；正文导入免费、trial 同权。
  - `deconstruct-import`（**新**，MAX 起，2026-10-23 拍板）：拆书产物一键建书（设定/文风等灌成新书）；trial 不含。
  - `style-suggest` 与 `style-quant` 自本 change 起退役（文风建议与文风蒸馏随端点下线）：registry、前端常量、档位显示名单与后端 tier map SHALL NOT 再包含二者，引用处随退役清理；未知 key 按既有快照缺失兜底口径处理不报错。
- The module SHALL have no DOM dependency (pure TS).

#### Scenario: Free disabled AI features

- Given a tier of "none"
- When `minTierOf("ai-generate")` is evaluated
- Then it is "pro"（会员功能，入口可见、使用被后端拦截）

#### Scenario: 免费版可配置本书模型

- Given 免费版用户进入设定视图
- When 查看「本书模型」面板
- Then 可选模型、可确认落库（无会员拦截），而右侧 AI 助手仍为锁定态

#### Scenario: ai-detect 对非 MAX 锁定

- Given 快照存在且 features 不含 "ai-detect"（免费/标准用户——PRO 起发放、trial 同权）
- When useFeature("ai-detect") 被调用
- Then 返回 false（工作台检测行呈锁定态，入口可见、点击走 PRO 升级出口——ai-detect 留 PRO，2026-10-05 拍板）

#### Scenario: 新 key 进词汇表同批挂门

- When 一个新功能 key 被加入 FEATURES 注册表
- Then 该功能的端点 SHALL 在同一变更批次声明所需 key（端点 key ∈ 词汇表有对拍测试守卫），且 entitlement-defaults.json 同批升版

#### Scenario: 退役 key 全链消失

- When 前端读取能力清单、后端解析端点门禁
- Then `style-quant`/`style-suggest` 不出现在任何能力 key、档位映射或升级面文案中；引用两 key 的旧代码路径已随端点退役删除
