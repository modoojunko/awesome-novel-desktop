# style-draft Specification

## Purpose
TBD - created by archiving change c-style-quant-retire-draft-style. Update Purpose after archive.

## Requirements

### Requirement: AI 起草全书文风卡工具

- 助手 SHALL 提供 `draft_style` 卡工具（注册进工具注册表，卡片类，挂 `settings-ai-fields` 权益门与书模型就绪门）：综合本书设定（题材/简介/世界/主线）与知识库同题材文风/文笔条目，起草文风候选。
- 起草范围 SHALL 为六组：叙事身份（一句）、硬约束（3–5 条可检查）、描写手法（≤8 条）、禁用词候选、句式规则候选、示范段候选（拆书原文摘录，标注「只学笔法、专名禁入」）；SHALL NOT 产出例句（例句字段已退役）。
- 三区已有内容时 SHALL 只补空区/按用户指令针对起草，SHALL NOT 静默覆盖作者已填内容；产物一律经产物卡过目，用户确认才写回（生成类工具只产卡）。
- 工具为原生函数调用（registry schema 即契约），MUST NOT 要求发提示词包；提示词模板复用提示词仓既有 `settings_style` 模板。

#### Scenario: 空书三区全草

- **WHEN** 作者在文风面板点「起草文风」，本书三区全空
- **THEN** 助手出一张文风草案卡（六组候选），点采纳后候选经可见写回填进表单并可继续手改，未采纳关闭即弃

#### Scenario: 有值不覆盖

- **WHEN** 叙事身份已填且本书设定未变，作者点「起草文风」
- **THEN** 卡内叙事身份呈现现值或标注保留，硬约束/手法等空区照常起草；采纳不覆盖作者已填的三区文本

### Requirement: 起草文风入口与采纳链

- 文风面板右栏 chips SHALL 为两颗：「起草文风」（发指令进对话，`settings-ai-fields` 门控）与「按题材填文风」（面板内知识库勾选卡，免费，不发指令）。
- 文风面板打开时 SHALL 向可见写回注册表注册 style 目标（role/rules/craft/banned/tics/styleSamples 六组）：面板可见逐字填入＋保存，控件未渲染回落直接落表；面板不可见（卡片回落后台写回）SHALL 以「读现值—合并单字段—整卡保存」落库，MUST NOT 整文件盲写覆盖其他键。
- 采纳成功 SHALL 在面板脚部出回执（可撤销，撤销恢复采纳前快照）；本书设定有未保存修改时后台写回 SHALL 按既有 dirty 守卫提示、不静默覆盖。

#### Scenario: 面板不可见后台写回

- **WHEN** 助手起草卡在非文风面板时被采纳（如作者切走后面卡回落）
- **THEN** 系统读文风 KV 现值、仅合并采纳字段后保存；作者在文风页有未保存编辑时收到「未覆盖」提示且其编辑保留

#### Scenario: chips 换装正确

- **WHEN** 作者进入设定·文风面板
- **THEN** 右栏 chips 恰为「起草文风」「按题材填文风」两颗，不再出现「蒸馏量化参数」或主线类默认 chips
