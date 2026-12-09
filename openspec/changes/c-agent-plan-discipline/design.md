## Context

- 域纪律分节由 `assistant/scopes.py:discipline_of_thread` 拼装：文本优先读提示词包 `assistant_discipline`（改话术只发包），缺键逐键回落 `PAGE_DISCIPLINE` 兜底稿——「一处文案两处落地」是既有机制，不是本次发明。
- 工具面已勘定（`_DOMAIN_TOOLS`）：卷纲域（vol）含 draft_volume_plan/draft_volume_expand/draft_arc/write_volume_fields/check_consistency 等；共享集含 read_settings/read_book_structure/read_outline/read_chapter/read_progress/add_volume/write_volume_fields/read_page_schema——新纪律引用的每个工具都已存在于对应域工具面，**零工具改动**。
- 外部参照 awesome-novel（agent skill 项目）的引导实践经两轮深读提炼：卷纲=volume-arc（作者类型分人/问最后一幕不问几卷/逐卷冲突主线子集/三向核对）＋volume-direction（结构模板直接提案不问哪种）；章纲=chapter-reference（备料五组/角色期望模拟/校准标准「一个角色都没调＝危险信号/都说差不多＝没过」）＋两 planner 的「讨论剧情不问技法」交互原则与提问格式规范。
- 现状痛点：两域纪律各一行薄文案；0 卷空书助手无引导；卷纲页签 3 颗 chips 中 2 颗（拆下一章/卷纲体检）在 0 卷下调用必报错＝死路。

## Goals / Non-Goals

**Goals:**
- 卷纲/章纲域纪律升级为状态驱动引导纪律（文案层），awesome-novel 实践完整落入
- 兜底稿（scopes.py）与包文案逐字一致（一处文案两处落地）
- 卷纲页签 chips 随 emptyBook 收窄（0 卷只留「铺这一卷」）
- 提示词包随批发布（min_client 闸挡旧客户端工具面缺口）

**Non-Goals:**
- 不加新工具、不动既有工具模板（volume_expand/chapter_split/volume_check/chapter_plot_draw/outline_fill_gaps 全保持）
- 不做角色期望模拟五问＋知识存量追踪（工具面深度不够，硬写会逼模型编材料——二期配工具再上）
- 不做「方案标注采用知识库方法论」（ch:og 域无 kb_search_craft；是否放开二期拍板）
- 不做新卷「角色发声」引导（awesome-novel volume-direction §1，依赖归档章数据，二期）
- 不动 draft_volume_expand 等工具的 system/user 模板契约

## Decisions

1. **纯文案层实现，不加新工具**：拆卷落库走既有共享结构管理动作（add_volume＋write_volume_fields）。备选是新增 plan_volume_split 专门工具（结构化拆卷卡）——本轮否决：讨论工序由对话纪律驱动已可闭环，新工具的卡面契约是二期增量，先让话术跑通收集真机反馈。
2. **纪律文案落在包＋兜底双处，逐字一致**：包侧「改话术只发包」的既有优势保留；兜底稿不一致会让未装包客户端出现旧话术双版本，同步是硬要求。
3. **min_client 闸随批抬到当版**：新纪律引用 read_book_structure/add_volume/write_volume_fields 等工具，旧版客户端（生产 0.49.16）工具面未必齐——旧 App 继续吃旧包旧文案，避免模型调不存在的工具。
4. **「角色期望模拟」不整段搬**：awesome-novel 逐角色五问依赖角色人设文件＋knowledge_state 逐章累积，我们的章纲域读工具撑不起；搬了必然出现「有依据引用」造假。先落备料四样＋底座校准，二期给读工具补深度后再上。
5. **chips 收窄判定用既有 emptyBook**：scope 已携带 `emptyBook: volumes.length === 0`（NovelWorkspace.tsx:1603），chatRegistry workbench.volume 注册的 chips 函数按它过滤即可，零新状态。
6. **校准兜底阈值定为「追问三轮后假设前提」**：awesome-novel 原文是「连问 3 个剧情问题给不了方向」；我们的对话单轮信息密度更高，取 2-3 轮区间写死「两三轮自判」，避免模型机械数轮次。

## Risks / Trade-offs

- **纪律变长吃 token**：卷纲/章纲两键合计约 1000 字，进系统前缀（书级冻结段含域纪律）——每轮对话固定成本上升约 600 字相对现状。接受：域纪律按线程域注入（章纲线程不带卷纲段），单线程实际增量约 400-500 字；对比正文域纪律（现约 340 字）同量级。
- **模型执行纪律的服从率未知**：备料/校准是流程性纪律，模型可能跳过直接出方案。缓解：真机走查验收场景逐条对拍；不服从再考虑升级为工具编排（二期）。
- **「差不多」追问可能惹恼作者**：awesome-novel 实证该纪律提升校准质量；保留「追问无果即假设前提出方案」的出口，作者始终能一句话跳过。
- **兜底稿与包漂移**：两处落地天然有漂移风险。缓解：任务里列「逐字一致性对拍」检查项。
