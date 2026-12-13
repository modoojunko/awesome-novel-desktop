## 1. 原型先行与设计登记

- [x] 1.1 更新 `docs/design-c/prototypes/genre-signup.html`（简介/题材视觉参考；建书流程本身不在本 change 范围）与 `book.html`（章纲/卷纲），画进「AI 填充过程态」：逐字、逐项、数值滑动、控件高亮、折叠/视口外先展开滚入；核对 `style-settings.html`、`character-settings.html`、`foreshadow-settings.html`；验收＝原型可打开且状态可见
- [x] 1.2 在 `docs/design-c/prototypes/ADJUSTMENTS.md` 登记「AI 填充过程态」条目（受影响屏、动效口径、reduced-motion 降级、共享段零改动）；验收＝条目存在且与实现口径一致
- [x] 1.3 在 `docs/ux/design-language.html` §5 状态语言总表登记「AI 填充中」瞬态（info 语气、退出条件：完成/失败/取消）与动效时长档；验收＝§5 可查到该状态，未新增语气词/胶囊
- [x] 1.4 共享段判定：只新增 C端 业务层 `.ai-fill-flash` 与业务组件改动，不触碰 `base.css` 令牌/基础类；验收＝proposal Design Impact 与 design.md 判定一致，无需双端同改与 design-cross
- [x] 1.5 文案表：写入中/回执/撤销/保存失败/不可见提示/折叠展开提示逐条定稿（动词、人话、失败带出口，按 design-language §13）；验收＝每条都有用户可见文案与出口，不出现「回执/填充/SSE」等内部词

## 2. P0 后端写入核（前置）

- [x] 2.1 `client/backend/assistant/caps/chapter.py`：`outline`/`memo` 同族字段深合并，preview/write_log 与实际落库一致；验收＝单测：summary+characters、required_changes+prohibitions 两组都落库
- [x] 2.2 `client/backend/assistant/caps/settings.py`：世界条目走 `normalize_world` + 结构化合并/去重/上限；`no_power` 布尔；非法形状零写入；验收＝单测：条目往返可见、no_power 关得掉、非法形状报错且零写入
- [x] 2.3 `client/backend/assistant/tools.py`：`write_volume_fields` 加 `effect_domain="volumes"`；验收＝单测 run_end 出现 domain=volumes
- [x] 2.4 后端回归：`python -m pytest` 相关 assistant/chapters/settings 用例全绿；验收＝记录实际通过数

## 3. 共享可见填充核心

- [x] 3.1 新增 `client/frontend/src/lib/assistantFill.ts`：`streamText`/`revealList`/`revealRows`/`animateNumber`/`flashField`/`ensureVisible`/`announce`，token 取消 + reduced-motion；验收＝单测覆盖逐字/逐项/数值/取消/折叠展开/无布局位移
- [x] 3.2 新增 `client/frontend/src/hooks/useAssistantFieldFill.ts`：字段 spec、read/write/saveField/record、多字段顺序、字段级保存、快照用保存 payload、回执撤销、并发 token 结算；验收＝单测覆盖单/多字段/撤销/替换/失败/保存期间输入
- [x] 3.3 `NovelWorkspace` 可见写回注册表：键含 projectId、loaded 门禁、run/页面绑定、cleanup identity 检查；验收＝单测：注册/注销/未加载不命中/跨书不命中/StrictMode 双挂
- [ ] 3.4 字段级保存基础设施：`saveChapterPatch`（useOutline）、`saveVolumePatch`（不关闭编辑器）、各面板 `saveField` 适配（读-改-写/partial + 串行 latest-wins）；验收＝单测：旧请求返回不覆盖新值、409 可重载
- [ ] 3.5 样式与 a11y：`.ai-fill-flash`（只用 accent/accent-soft）、`data-ai-field` 约定、readOnly/aria-live/IME 组合；验收＝`npm run design:lint` 通过 + 单测覆盖类名与 aria-live

## 4. P1 设定四页（简介/题材/主线/世界）

- [x] 4.1 简介：`streamSynopsis` 迁共享 hook，字段级保存 + 回执撤销；面板起草/补缺失/润色采纳改可见填入+自动保存；注册 `settings:<pid>:story:synopsis`；验收＝`introPanel.stream` 与新增单测全绿
- [x] 4.2 题材：五字段 spec（promise_note 文本、core_promise+note、forbidden/battlefield 逐项、cost_ratio 滑动、catalog theme/sub_genre 落值高亮）+ `saveField` 读-改-写；面板 AI 采纳改走可见+字段级保存；验收＝单测覆盖五字段/撤销/其它字段保持 dirty
- [x] 4.3 主线：`useStoryArc.saveField`（GET+merge+PUT）；起草/校准/基调采纳逐字/落值+高亮+自动保存；注册 `settings:<pid>:story:arc`；验收＝单测覆盖起草/校准/撤销/不洗其它字段
- [x] 4.4 世界：文本流、条目逐行（合并/去重/上限）、no_power 高亮；面板 AI 采纳改可见+自动保存；注册 `settings:<pid>:world:*`；验收＝单测覆盖文本/合并/开关/撤销
- [ ] 4.5 dock 卡路由：settings/world/arc/catalog/intro 卡命中注册表→可见填入+字段级保存并跳过 writeBack/refresh；未命中回退；失败卡片不翻已采纳；验收＝Aui2Dock 单测命中/未命中/失败三态
- [ ] 4.6 直接写工具重放：`step_end.ok===true && writeLog.entity` 匹配才排入 per-run 可见写；onDone 先清 UI、await 本 run 写入、再派发 effects；失败/不可见不做客户端写；验收＝集成测试：ok=false 不填、可见写先填后 effects、混写不丢刷新
- [x] 4.7 生命周期：切书/切页/切章/停止/断网/unmount 取消并结算；自动授权写不抢聚焦/脏字段（后台写+查看/应用）；验收＝单测覆盖跨书不写、停止不悬挂、聚焦不覆盖

## 5. P2 章纲

- [x] 5.1 `chapterForm.ts` 增加后端 10 字段 ↔ OgForm 映射与 partial 构造；验收＝单测逐字段对拍、未知字段拒绝
- [x] 5.2 `ChapterWorkspace` 增加 `applyAssistantChapterFields`：可见填入、进入编辑态、`saveChapterPatch` 只提交本次字段、ogForm/ogSnapRef 只合并本次键；注册 `chapter:<pid>:<ref>:*`（章纲页签+当前章+非归档+已加载）；验收＝单测覆盖概要与目标字数、其它字段不变
- [x] 5.3 `write_chapter_fields` step_end 重放接入；「补缺失」改可见填入+自动保存；验收＝单测当前章写入后 3s 自动保存不回退、写别的章/归档回退后台
- [x] 5.4 回归钉：助手写入后作家编辑其它字段并触发自动保存，助手字段保持新值；同族双字段都显示；验收＝新增回归单测明确断言旧快照不覆盖

## 6. P3 其余页面（文风/伏笔/角色/卷纲）

- [x] 6.1 文风：AI 采纳可见填入（role 文本流、rules/craft/fewShots/banned/samples 逐项、tics 逐行）+ 字段级保存；验收＝单测覆盖三类采纳/撤销/其它区保持 dirty
- [x] 6.2 伏笔：AI 候选逐条出现 + 高亮；收束补丁落值高亮（沿用自动保存）；验收＝单测逐条插入/补丁
- [x] 6.3 角色：草案卡可见建卡、选中、persona 逐字（走既有 setField 队列）、409 重载重试；不可见回退后台；验收＝单测可见/不可见/冲突
- [x] 6.4 卷纲：草案卡/`write_volume_fields` 当前卷可见填入 + `saveVolumePatch`（不关编辑器）；别的卷回退 + volumes 刷新；验收＝单测当前卷/别的卷/保存失败不关编辑器

## 7. 回归与发布前验证

- [x] 7.1 运行 `cd client/frontend && npm run design:lint`，记录实际输出结论（通过；无新增裸 hex/emoji/未登记字号）
- [ ] 7.2 运行 `cd client/frontend && npm run design:check`，记录像素差实际结论（全绿，差 <0.2%）
  - 实测（2026-12-02）：`design:lint` 通过；`design:check` 7/8 通过；`preview · 三栏阅读器` 像素差 4.5962%（dev server 与生产构建结果一致）。该屏本 change 只改了一行注释、未动布局，判为存量视觉漂移，另案处理
- [x] 7.3 运行 `cd client/frontend && npx tsc --noEmit`，记录零错结论
- [x] 7.4 运行 `cd client/frontend && npx vitest run`，记录全量通过结论（含本 change 新增/更新用例）
- [ ] 7.5 运行相关 e2e（设定/章纲/助手采纳涉及用例），记录通过结论；不触共享段，`node scripts/design-cross.mjs` 免跑，引用 proposal Design Impact 判定
  - 实测（2026-12-02，独立栈 wt21：5674/8600/19600）：`chat-dock.spec.ts` 17/17 通过（本 change 直接覆盖采纳写回链；顺手把 ⑫ 的锚点断言收窄到 `chat-card-struct` 卡内——#1143 摘要人话化后过程泡泡 header 也含同句，全局 getByText 撞 strict mode）；`settings-forms.spec.ts` 12/17 通过，5 条存量红：①「按题材填文风」`ai-style-kb`、②「角色体检」`data-aiact="check"`、③「一键立卡」`data-aiact="cardDraft"`——三处面板右栏 AI 行已随 c-agent-panel-consolidate 收编进 dock，选择器在 main 源码即不存在；④「分组列表新建」undo 后角色 chip 等不到（非本 change 改动面）；⑤「认知区提示」1280 视口下角色卷宗表单被右栏挤窄，格位 hint 不可见（存量布局）。②③④⑤ 与可见写回改动无交集，另案处理
- [x] 7.5b 对照 review-agent 七条修复并回归（2026-12-02）：章纲查看态先 `flushSync` 进编辑态再解析控件（原 setState 后立即解析永远不可见）＋ `isFieldDirty` 接 `ogFormToAssistantFlat`（原先只防聚焦）；后台写回后章纲页干净则回读；`useAssistantFieldFill` 排队项按 resetKey 代次作废（防旧章补丁写进新章）；世界 `no_power` 与后端同口径认「是/开」；`useOutline.saveChapterPatch` 对 outline/memo/emotional_design 一层深合并；卷纲重放归一裸数字 ref；中断错误改中文人话；填入期间目标输入锁 readOnly＋IME 组合等待。验收＝tsc 零错；全量 vitest 196 文件 2451 passed/1 skipped（新增 8 例回归：查看态可见填、队列作废、只读锁、缓存深合并、中文布尔、IME、中断文案、卷 ref 归一）
- [x] 7.5c 二轮 review 补修（2026-12-02）：自动授权写改为**按字段让位**——聚焦/脏字段跳过、同批其余字段照常可见落入并保存，回执点名跳过格（原先一格忙即整批放弃，其余字段的落库结果会被作家下一次保存静默改回）；全跳过时提示改为「你正在改的地方没有覆盖，按你的版本保留」；删掉本 change 引入的死代码 `ogEditingRef`。验收＝tsc 零错；全量 vitest 196 文件 2452 passed/1 skipped（新增「一脏一净」回归）
- [ ] 7.6 真机走查（需用户批准装包后进行）：简介/题材/主线/世界/章纲/文风/伏笔/角色/卷纲各来一次「卡采纳 + 对话直接写」，确认逐字/逐项/滑动可见、折叠/视口外先展开、自动保存、刷新不回退、撤销可用、失败有出口；记录走查结果
- [ ] 7.7 `openspec validate c-agent-visible-page-fill --strict` 通过；归档前补齐实际门禁输出与真机结论
  - 已通过：`openspec validate c-agent-visible-page-fill --strict` → valid；真机结论待装包
- [x] 7.8 发版说明与回滚：release note 写明「AI 采纳会直接在页面上写入并自动保存，可一步撤销」；按 P0/P1/P2/P3 批次可独立回滚；验收＝说明与批次边界一致
  - release note 草稿：「AI 帮你写设定、章纲、卷纲时，文字会一格一格填进页面，填完自动保存；不满意一步撤销就能退回。」
  - 回滚边界：后端写核（P0：章纲/世界深合并与结构化条目）与前端批次无耦合，可单独先发/撤回；P1（简介/题材/主线/世界）、P2（章纲）、P3（文风/伏笔/角色/卷纲）各面板接线相互独立，可单页回滚；公共底座（`assistantFill` / `useAssistantFieldFill` / `visibleFieldRegistry` + dock 路由）为 P1–P3 共用，撤回底座需连同全部页面接线同批回滚
