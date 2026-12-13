# Tasks: c-agent-card-protocol-unify

## 1. 设计影响判定

- [x] 1.1 双端影响判定（替代原型先行）：按 proposal「Design Impact」自查确认——本变更无视觉 delta（仅既有 `GateCard.expired` 卡面复活）、不触 base.css/pill/notice 共享段、对话 dock 无原型基线文件；结论「免原型」登记于本任务勾选证据中。若实施中发现需给已失效态加新视觉标记，停下补 prototypes 与 ADJUSTMENTS.md 登记再继续。

## 2. 后端落库形状单一化

- [x] 2.1 消费方清点：`grep -rn "pending_gate" client/` 全仓列出读写方，确认 approve 端点只走内存 `write_gate.PARKING`、无落库行消费方（自愈逻辑对 `event` 行 streaming 态的处理一并列出）；结论追加在勾选证据。
- [x] 2.2 删 `router.py` gate_fn 停车前的 `pending_gate` 审计行（role=event + status=streaming）；`_consume` 的 `permission_required` 分支落库行为唯一规范形状（`card_kind=gate + authorization_card{gateId,preview,humanOnly,reason}`，不动）。验证：跑既有 assistant router pytest 全绿。
- [x] 2.3 后端形状契约钉：pytest 新增——构造 session 假循环跑到停车，读 jsonl 断言新落库行与 `tests/fixtures/assistant_gate_session.jsonl` 的 canonical 行形状全等（role/card_kind/payload 键集），且停车落库行数=1。验证：该测试红绿反转检查（故意改 card_kind 必红）。

## 3. 契约 fixture

- [x] 3.1 从真机样本脱敏落 `client/backend/tests/fixtures/assistant_gate_session.jsonl`：canonical 授权卡行（event+gate+authorization_card）、legacy pending_gate 行（event+无 card_kind）、tool/assistant 行各至少一条，字节级保留真实形状（改书名/人名）。验证：文件存在且行数≥4。

## 4. 前端 mapper 抽出（commit ①：平移＋修齐）

- [x] 4.1 新建 `chat/protocol.ts`：`mapLiveCardEvent(e, ctx)`——onEvent 链中产出 cards 的分支（permission_required/gate/artifact/plan/run_end.plan/clear）纯函数平移；`gateCardData(payload, {expired})` 共享构造器。验证：vitest 对构造器单测（live 停车 expired=false）。
- [x] 4.2 `mapReplayMessage(m, ctx)`——回放分支平移＋按 design D1 认三种 gate 形状（canonical/legacy pending_gate/legacy assistant 假设形状）统一渲染已失效授权卡。验证：vitest 对三种 fixture 行断言均产出 `code=gate, expired=true` 卡面。
- [x] 4.3 `Aui2Dock.tsx` onEvent 与回放循环改调 mapper，删除组件内形状判断分支。验证：`grep -c "authorization_card\|pending_gate" Aui2Dock.tsx` 归零；`npx tsc --noEmit` 绿。

## 5. 到达性兜底：收口拉平（commit ②）

- [x] 5.1 `chatApi` onDone/onError 收口后调 `loadAssistantSession(thread)`，与 mirrorRef 按 id diff 只补缺失条目（走 `mapReplayMessage`，已存在 id 不覆盖）；失败静默跳过（.catch）。验证：vitest 模拟「实况丢 permission_required 事件＋正常 run_end」→ 收口后对话流补出已失效授权卡（Aui2Dock.test.tsx「收口拉平」两钉：丢卡补齐 ✓＋同 gateId 去重不重复补 ✓，2312 全量绿）。

## 6. 测试与门禁回归

- [x] 6.1 前端契约 round-trip 钉：vitest 逐行喂 fixture 给 `mapReplayMessage`，断言 gate→expired 卡/tool→trace 聚合/assistant→正文；红绿反转检查（改 fixture 的 payload 键必红）。
- [x] 6.2 既有 `Aui2Dock.test.tsx` 同步：gate 回放相关断言改指新形状；跑全文件绿。
- [x] 6.3 全量门禁：`npm run design:lint`（C端）＋`npm run design:check`（C端，像素差 <0.2%——本变更预期零 delta）＋`npx tsc --noEmit`＋vitest 全量＋受影响 e2e（Aui2Dock/chat 相关 spec）通过。
- [x] 6.4 回归小节结论（勾选时填实测输出）：design:lint / design:check 各场景像素差 / tsc / vitest / e2e 实际结论；不触共享段，design-cross 免（依据 proposal Design Impact 判定）。
- [x] 6.5 真机走查 ✔（12-13 本地构建 v0.49.25-3-gab4b7a4c 提前收，不用等灰度）：五条全过——①《锁仓》授权卡已失效态出现（ch-prose 回放 GET 留痕 10:07:55，canonical+legacy 双形状都渲染）；② live 停车→批准（approve 200 10:08:38）→add_chapter 落章（seq 36）→navigate 翻章→收口 9.5s（对比事发当天 315s 卡死）；③④⑤ 走查窗 Traceback/exception 计数 0。顺带验得：db 版本迁移新库名 11 书完整＋本地构建补 release.json 后登录回真端点。

## 7. 回归结论（6.4 实测）

- **C端 design:lint**：exit 0；严格范围违规仅 `docs/design-c/prototypes/style-settings.html`（存量原型文件、非本变更、不阻断）。
- **C端 design:check**（DESIGN_PARITY=1 像素对拍，独立 vite 5199）：8/8 passed（书架 7 场景＋预览 1），像素差全部 <0.2%——本变更零视觉 delta 实证。
- **tsc --noEmit**：0 error。
- **vitest 全量**：2310 passed / 1 skipped（含新增 protocol.test.ts 10 用例＝fixture round-trip 双侧钉＋Aui2Dock 新增 2 条回放回归钉；fixture 变异检验：改 payload 键→2 红，还原→10 绿）。
- **后端 pytest 全量**：3747 passed / 321 skipped；assistant+gate 组合 591 全绿（含新契约钉 `test_assistant_gate_parking_persists_single_canonical_row`；变异检验：fixture 加漂移键→红，还原→绿）。
- **chat-dock e2e**（独立 anproto docker 栈：容器名/端口 19610/8610/5670/数据目录全独立；前后端镜像自 worktree 构建，sha256 与本地 dist 对拍全等）：15/17 passed；2 红经 pristine A/B 定责为**基线红**（stash 后同栈同红），不归本变更。
- **design-cross**：免（proposal Design Impact 判定不触共享段）。
- **挂账（存量病灶，非本变更域）**：① `test_api_key_config.py::TestSaveGate` 的 `app.dependency_overrides[get_current_user]` teardown 不清理——组合跑泄漏致 stop_requires_auth/本契约钉互染红（本测试已加自愈 pop；根治待单独变更）；② `test_deconstruct_import_async.py::test_cancel_during_write_cleans_partial_book` 全量组合下 flaky（单跑绿）；③ chat-dock e2e ①空书开场白/⑩停止 两例在 e2e 独立栈基线红（pristine 同红，疑与 S端 复用镜像版本相关）。
