## ADDED Requirements

### Requirement: 章纲补全与助手直写的可见填入

章纲缺项补全（fill-gaps）与助手直接写章纲字段（write_chapter_fields）SHALL 在章纲页签、当前章、非归档且表单已加载时，把字段可见地填入表单（文本流式、列表逐项、数值滑动、字段高亮），填完自动保存；保存 SHALL 走 `saveChapterPatch` 只提交本次写入字段，SHALL NOT 复用 `useOutline.saveChapter` 的 `{...existing}` 整表合并，SHALL NOT 用旧表单快照覆盖助手写入或作家其它未保存字段。非当前章/归档章/非章纲页签/加载中 SHALL 回退后台写 + 刷新。

#### Scenario: 缺项补全
- **WHEN** 作家点「补缺失」并获得章节变化/主情绪候选
- **THEN** 对应控件可见填入，填完 partial 保存，回执可撤销

#### Scenario: 助手直写当前章概要
- **WHEN** 助手调 write_chapter_fields 写当前章 summary
- **THEN** 概要输入框可见填入并 partial 保存，其它章纲字段不变；随后自动保存不回退 summary

#### Scenario: 同族字段
- **WHEN** 助手一次写 summary 与 characters（同属 outline）
- **THEN** 两个字段都落库、都显示

#### Scenario: 旧表单不再覆盖
- **WHEN** 助手写入后作家继续编辑同页其它字段并触发自动保存
- **THEN** 助手写入的字段保持新值，不被旧快照覆盖

#### Scenario: 写别的章
- **WHEN** 助手写别的章或当前章已归档
- **THEN** 当前表单不动；后台写入目标章，切过去可见新值
