## 1. 卷纲域纪律文案（卷拆分引导）

- [x] 1.1 定稿「卷纲」键文案（备料三样→入口分人→总主线对齐→最后一幕定终点→卷边界→逐卷冲突主线子集→三向核对→add_volume＋write_volume_fields 落库→接 draft_volume_expand；类型 B 只第一卷后卷待定；结构提案兜底；一次一问/引材料/差不多追问）
- [x] 1.2 prompts 仓 `prompts/assistant_discipline.prompt`「卷纲」键替换（companion PR，分支 off prompts main）
- [x] 1.3 desktop 仓 `client/backend/assistant/scopes.py` PAGE_DISCIPLINE「卷纲」兜底稿同步为逐字相同文案

## 2. 章纲域纪律文案（备料与底座校准）

- [x] 2.1 定稿「章纲」键文案（五项口径保留＋备料四样→底座校准→差不多追问→分工铁律→一次一问引用底座→两三轮自判→假设前提兜底→作者友好展示＋「哪部分要调整？」收尾）
- [x] 2.2 prompts 仓同文件「章纲」键替换（随 1.2 同 PR）
- [x] 2.3 desktop 兜底稿「章纲」键同步（随 1.3 同 PR）

## 3. chips 随规划状态收窄（前端）

- [x] 3.1 `chatRegistry.ts` workbench.volume 注册：chips 函数按 `s.emptyBook` 过滤——0 卷只留「铺这一卷」，隐藏「拆下一章」「卷纲体检」；greeting 空书文案按 awesome-novel 三段式复核（报状态→唯一下一步→触发方式）
- [x] 3.2 `chatRegistry.test.ts`（及 stylePanel.dockChips 相关测试）补断言：emptyBook=true 时卷纲页签 chips 仅「铺这一卷」；有卷时三颗齐全；validateRegistrations 对收窄后的 chips 白名单校验保持通过

## 4. 测试与一致性

- [x] 4.1 `scopes.py` 相关测试更新：域纪律断言（「六段口径」「五项口径」字样的存量断言按新文案改写）；新增断言——卷纲纪律含「最后一幕」「三向核对」特征串、章纲纪律含「底座」「假设前提」特征串
- [x] 4.2 兜底稿↔包文案逐字一致性对拍：从 prompts 仓 assistant_discipline 剥纳管注释头后取「卷纲」「章纲」两键值，与 scopes.py PAGE_DISCIPLINE 对拍（脚本或测试内 assert）——已对拍：卷纲 727 字／章纲 596 字逐字一致 PASS
- [x] 4.3 全量回归：后端 pytest 全量＋前端 vitest 全量＋tsc --noEmit＋openspec validate --specs

## 5. 回归与收尾

- [ ] 5.1 门禁实际结论：`npm run design:check`（C端；纯后端文案＋chips 显隐，不触共享段——引用 proposal Design Impact 判定）、tsc --noEmit、pytest/vitest 全绿结论记录
- [ ] 5.2 prompts 包随批发布：包版本递增，min_client=当版（0.49.21）——闸住旧客户端（read_book_structure 等工具面缺口）
- [ ] 5.3 真机走查清单：①0 卷空书进卷纲页签→开场引导出现＋chips 只有一颗；②说「帮我拆卷」→观察到入口分人一问＋备料工具调用；③「差不多」→观察到追问；④章纲页签拆章→观察到底座校准陈述先于方向卡；⑤铺出第一卷后三颗 chips 齐全
