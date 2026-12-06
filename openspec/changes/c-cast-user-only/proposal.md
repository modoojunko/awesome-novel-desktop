## Why

正文 system 恒定层目前仍保留主角/反派两张人物档案锚（含认知六层），这是角色类信息在 system 层的最后残留（前作 c-cast-split-user-layer 已把配角挪出）。用户拍板：system 层不应出现全量角色信息，角色类信息全部进 user 层，且只出现本章剧情涉及的角色。

## What Changes

- **BREAKING（提示词模板契约）**：`write_chapter.prompt` system 段删除「## 人物档案」节与 `{cast_anchors}` 占位符；提示词包 metadata 同步移除该占位符。
- system 恒定层不再注入任何人物档案（主角/反派/配角/未设角色，含认知层）；`cast_anchors` 改传空串保持旧包渲染安全（空正文→整节跳过，不出字面占位符）。
- user 层素材新增「## 本章视点角色」：主角完整卡（人设＋档案八格＋认知六层）无条件注入、位置靠前，杜绝视点角色信息逐章闪烁。
- user 层「## 本章出场配角」升级为「## 本章出场角色」：反派并入出场命中判定（卡名/别名逐字命中本章素材语料才注入完整卡）；主角由视点块单独承载、出场块继续排除防重复。
- 删除 `prompt/context.cast_anchors_block()`（唯一消费者是 system 锚）；`cast_profile_block()` 保留供 user 卡渲染。
- 章级「## 角色状态」块不变，仍为叙事口径权威。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `prose-writing`: 「system 恒定层组装」requirement 去除人物档案锚，改为角色档案 SHALL NOT 进 system、主角卡无条件进 user、反派/配角按出场命中进 user；「新角色插入后出场承接」场景同步改写（新增角色前后 system 逐字节不变，两层都不再恒定携带任何角色卡）。

## Impact

- `client/backend/write/chapter_writer.py`：`build_system_prompt`（cast_anchors 空串）、`to_user_material`（视点角色块＋出场角色块）、`_onstage_supporting_cast`（纳入反派）。
- `client/backend/prompt/context.py`：删 `cast_anchors_block`。
- `client/backend/tests/test_chapter_writer.py`：改写主角/反派锚相关断言。
- 提示词仓 awesome-novel-prompts：`prompts/write_chapter.prompt`、`sync.py` CURATED、manifest/README 重生成。
- 前端零改动；无用户可见界面变化，不涉设计系统。
