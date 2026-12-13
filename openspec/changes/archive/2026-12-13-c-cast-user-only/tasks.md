## Tasks

- [ ] 1. 后端：`write/chapter_writer.py`
  - [ ] 1.1 `build_system_prompt`：`cast_anchors` 改传空串（兼容旧包空节跳过），移除 `cast_anchors_block` import
  - [ ] 1.2 `to_user_material`：素材前部新增「## 本章视点角色」＝主角完整卡（`cast_profile_block`）无条件注入；「## 本章出场配角」改名「## 本章出场角色」
  - [ ] 1.3 `_onstage_supporting_cast`：排除名单由「主角/反派」改为「主角」，反派按出场命中注入
- [ ] 2. 后端：`prompt/context.py` 删 `cast_anchors_block`（保留 `cast_profile_block`）
- [ ] 3. 测试：`tests/test_chapter_writer.py`
  - [ ] 3.1 改写 `test_cast_anchors_full_roster_not_chapter_filtered`：主角恒进 user 视点块、反派不进 system、命中才进 user
  - [ ] 3.2 全花名册下 system 无「## 人物档案」/人设/认知层（普适断言）
  - [ ] 3.3 新增：新增配角 system 逐字节不变；反派命中/未命中；别名命中；主角不在章纲 characters 也恒注入；无角色书不出空节
- [ ] 4. 提示词仓 awesome-novel-prompts（分支 c-cast-user-only）
  - [ ] 4.1 `prompts/write_chapter.prompt`：删 system 段「## 人物档案
{cast_anchors}」＋头部注释改口径
  - [ ] 4.2 `sync.py` CURATED 删 `{cast_anchors}` 条目
  - [ ] 4.3 `sync.py render / index / lint` 重生成 manifest/README
- [ ] 5. 验证
  - [ ] 5.1 targeted：`pytest tests/test_chapter_writer.py tests/test_write_routes_contract.py tests/test_dialog_prose_tools.py tests/test_dialog_prose_write.py -q`
  - [ ] 5.2 全量后端 pytest＋ruff
  - [ ] 5.3 `openspec validate c-cast-user-only --strict`＋`openspec validate --specs` 全绿
