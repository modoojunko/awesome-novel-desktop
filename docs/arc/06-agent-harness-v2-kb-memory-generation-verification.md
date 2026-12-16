# c-agent-kb-memory 5.2 · 正文生成前后对照验证

> 日期：2026-12-16。工作树 `ai-novel-wt-agent-harness`，分支 `c-agent-harness-v2`。
> 只做测试与评审：**未改生产代码、未勾 openspec、未提交、未 push**。
> 新增测试：`client/backend/tests/test_writing_rules_generation_e2e.py`（新文件）；
> `client/backend/tests/test_chapter_writer_context.py` 追加 1 个隔离用例（只测试）。

## 0. 结论（给 lead 的可勾判断）

**5.2 可勾。** 五件事都有可复现的自动化证据，且本轮实际跑绿：

1. 书级写作规矩**生效**：已确认/有效的 `writing_rule` 进入正文 prompt；
2. 只用于对话的 `note` / 项目决定**不进正文**；
3. **画像不进正文**（负向）；
4. **跨书隔离**（同账号另一本书的规矩不串入本书）；
5. **跨账号隔离**（别的账号的规矩不串入;用当前账号写别人的书 → 404 且不调模型）。

既有 fixture 单测 ✅ + 本轮新增的 **API 级 e2e**（真实 `POST …/write` 路由 +
TestClient + 假流式模型，捕获真实送入模型的 `system` 与 `messages`）✅。
生成前/后对照（停用规矩后下一次 prompt 不再含它）也有一条 API 级用例。

残余（不阻塞 5.2，如实登记）：

- API 级 e2e 的模型客户端是假流（不真实调用 LLM）；它证明的是「真实路由组装并送出
  的提示词内容」，不是模型输出质量。
- 用 TestClient 而不是真实浏览器/S端；生成链路无浏览器 UI 步骤需要驱动。
- `pytest` 在「无模板源」环境会跳过 5 个既有 `test_chapter_writer_context.py`
  用例（`conftest.py` 的 `PROMPT_PACK_DEV_DIR` 跳过口径）；本轮新增用例自己
  提供最小 `write_chapter` 模板夹具，**不跳过且通过**。
- 本轮未跑整仓 pytest / 整仓 e2e；只跑本任务相关模块。

## 1. 既有 fixture 证据（本轮重新跑过）

| 用例 | 文件 | 测什么 |
|---|---|---|
| `test_build_context_writing_rules_only_confirmed_and_effective` | `tests/test_chapter_writer_context.py:589` | 正文 `to_user_material()` 只含有效 `writing_rule`；`note`/`decision`/停用/已清不进；停用后 `should_refresh_stored_prompt` 会刷新存量稿；`WRITING_RULES_HEADER` 消失 |
| `test_profile_is_not_injected_into_body_prompt` | `tests/test_chapter_writer_context.py:666` | 手动写入画像 `PROFILE_SECRET_BODY_MARKER` 不进 `to_user_material()` / `material_markdown()` / `writing_rules_section` |
| `test_writing_rules_context_snapshot_revision_and_stale_retention` | 同文件 :691 附近 | 写作规矩注入带 revision/snapshot；旧快照不被新规则篡改（版本保留） |
| `test_writing_rules_budget_keeps_order_and_reports_omitted` | 同文件 :764 附近 | 预算裁剪新→旧 + 明确 omitted 计数 |
| `test_memory_kind_injection_boundary_and_disable_clear` | `tests/test_assistant_memory_kind.py:92` | 对话记忆/正文记忆边界、停用/清空 |
| 记忆确认/敏感/证据矩阵 | `tests/test_assistant_memory_kind.py`（多个） | 无证据→pending；明确「记住」才免确认；敏感走 proposal；确认/拒绝/撤下/提升；六态与幂等 |
| 书级记忆管理 API + 跨书/跨账号 404 | `tests/test_memory_management_api.py`（`test_disable_enable_delete_single_item_and_cross_book_isolation`、`test_profile_management_surface_pause_clear_and_isolation`） | 管理面投影、逐条停用/删除、清空分组、跨书/跨账号 404、画像暂停/清空 |
| 清空不复活 / 分组边界 | `tests/test_assistant_memory_clear.py` | 清空后的软水位、总结/事件源边界 |

这些用例都在本轮 `pytest` 联合运行里通过（见 §3）；其中
`test_chapter_writer_context.py` 整个文件 **27 passed, 5 skipped**。

## 2. 本轮新增的跨书 / 跨账号 fixture 用例

`tests/test_chapter_writer_context.py::test_build_context_writing_rules_isolated_per_book_and_account`
（:811 起，只测试）

- 建三本书：同账号 A / 同账号 B / 另一账号（`user_id="cwc_other_account_user"`）C，
  各放一条 `writing_rule`（`RULE_ISOLATED_A_ONLY` / `…B_ONLY` / `…OTHER_ACCOUNT_ONLY`）。
- `build_chapter_context(A)`：A 的规矩进 `writing_rules_section` 与 prompt；B、C 的
  规矩都不进。
- `build_chapter_context(B)`：B 的进、A/C 的不进。
- C 自己的 context：只有 C 的规矩。
- 即：**写作规矩的 prompt 装配按 `novel_id` 归属取料，不按 `user_id` 全量扫**。

本轮运行结果：通过（含在 27 passed 内）。

## 3. 本轮新增的 API 级 e2e（真实生成路由 + 假模型）

文件：`tests/test_writing_rules_generation_e2e.py`（独立临时 DB / DATA_ROOT /
会员态 / ApiConfig；`TestClient(app)` + 依赖覆盖；monkeypatch
`ai_client.get_ai_client_for_novel` 返回假 `chat_stream`，记录调用入参）。
测试内用临时 `write_chapter.prompt`（最小 system 模板）并通过
`PROMPT_PACK_DEV_DIR` 指定，避免依赖 sibling 提示词仓。

| 用例 | 断言 |
|---|---|
| `test_write_prompt_contains_only_this_books_effective_writing_rules`（:285） | 真 `POST /api/novels/{pid}/chapters/{ref}/write`（200）；捕获的 `system`+`messages` 含 A 书有效写作规矩 `RULE_BODY_A…`；不含 A 书 note、画像 `PROFILE_SECRET_ONLY_FOR_DRAFTING`、同账号 B 书规矩 `RULE_BODY_B_ONLY`、别的账号书规矩 `RULE_OTHER_ACCOUNT_ONLY`；SSE 有 `done` |
| `test_generation_prompt_is_stable_across_books_and_disabled_rule_drops_out`（:332） | 首次生成含 A 规矩且不含 B；作者停用 A 的规矩后，第二次生成 prompt 不再含 A，也不含 B（前后对照） |
| `test_generation_on_another_accounts_book_is_404_and_never_calls_model`（:377） | 当前账号写别的账号的书 → 404；假模型调用记录为空（拒绝前不发起调用） |

运行：

```bash
cd client/backend
/Users/modoojunko/Desktop/coding/ai-novel/client/backend/.venv/bin/python -m pytest \
  tests/test_writing_rules_generation_e2e.py -q
# 3 passed in 1.04s
```

说明：这个 e2e 的「profile negative / note 不进正文 / 跨书 / 跨账号」断言是断言
**真实 route 送入模型的最终 prompt**，不是只测 `ChapterContext` 字段；补充了
fixture 单测只到 `build_chapter_context` 层的缺口。

## 4. 联合运行（最终一次）

```bash
cd client/backend
/Users/modoojunko/Desktop/coding/ai-novel/client/backend/.venv/bin/python -m pytest \
  tests/test_agent_policy_cross_change_contract.py tests/test_backup_agent_v10.py \
  tests/test_agent_book_cleanup_service.py tests/test_agent_migration_entry.py \
  tests/test_agent_migration_record_service.py tests/test_agent_backup_binding_service.py \
  tests/test_agent_account_service.py tests/test_assistant_memory_kind.py \
  tests/test_assistant_memory.py tests/test_assistant_memory_clear.py \
  tests/test_memory_management_api.py tests/test_chapter_writer_context.py \
  tests/test_writing_rules_generation_e2e.py -q
```

结果：**137 passed, 5 skipped in 17.28s**，exit 0。

5 个 skip 的说明（均既有、非本轮新增）：

```
tests/test_chapter_writer_context.py::test_previous_tail_block_both_paths_and_absent
tests/test_chapter_writer_context.py::test_budgets_world_hooks_characters
tests/test_chapter_writer_context.py::test_red_lines_carry_all_constraints_verbatim
tests/test_chapter_writer_context.py::test_no_placeholders_in_prompt_or_material
tests/test_chapter_writer_context.py::test_prompt_consumes_surviving_fields
  缺模板源（PROMPT_PACK_DEV_DIR/sibling 提示词仓）——conftest 既有跳过口径
```

它们触的是真实 `build_system_prompt` 模板；本轮 5.2 相关的
`test_build_context_writing_rules_only_confirmed_and_effective`、
`test_profile_is_not_injected_into_body_prompt`、新增跨书用例、新增 API e2e **都没有
被跳过**。

## 5. 没做到/没声称的

- 未做真实 LLM 生成采样（成本/网络）；「writing_rule 生效」的判据是**送入模型的
  prompt 文本**，由假流客户端捕获，不是输出文本的内容质量。
- 未在浏览器 UI 里生成正文再读回提示词（生成按钮到 SSE 的浏览器 e2e 不在本轮；
  API 级 e2e 已覆盖真实路由的真实入参）。
- 未覆盖所有工具路径；记忆写入确认/证据矩阵由既有 `test_assistant_memory_kind.py`
  等覆盖（本轮通过），不在本文件重复。
- 生产代码零改动；未提交、未 push、未改 openspec 勾选。
