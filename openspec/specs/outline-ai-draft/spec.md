# outline-ai-draft Specification

## Purpose

为章纲阶段提供 AI 缺项补全能力（fill-gaps）：按缺口清单以设定全量、主线/卷纲、前情与既有章纲为素材补齐章纲格子，回填表单由作者修改后走既有保存链路。原「AI 起草」端点随 c-og-ai-draft-retire 退役（起草职责由拆章排上＋缺项补全承接）。

## Requirements

### Requirement: 章纲缺项补全端点（fill-gaps）

- 章纲 AI 族 SHALL 提供缺项补全端点：请求携带缺口字段清单，产出仅含缺失字段的补全值（`fills`）。
- 请求清单 SHALL 按白名单过滤（白名单＝前端章纲表单留存的可写格：章纲概要/出场角色/必须完成的变化/禁止事项/主情绪），超出白名单的键 SHALL 被丢弃；过滤后清单为空 SHALL 返回 400。
- 剧情条目（`plot_items`）SHALL NOT 属于白名单：缺项补全 SHALL NOT 产出、回填或注入剧情条目（剧情由 `chapter-plot-items` 的专属 AI 帮写承接）；请求清单携带该键 SHALL 被丢弃。
- **已退役字段**（关键事件/地点/时间/叙事视角/视角指导/预期策略/预期细节/段落规划/场景卡/本章行动）SHALL NOT 属于白名单：请求携带一律丢弃、SHALL NOT 进入提示词与回填。
- 补全结果 SHALL 按同一白名单收口：行列表键逐行去空、空值丢弃；结果为空或结构不完整 SHALL 返回 502 并可重试。
- 产物 SHALL NOT 落库：由章纲表单承接后走既有保存链（自动保存/手动保存）。
- 端点 SHALL 受 AI 访问与本书模型双门控；用量按 `outline_fill_gaps` 记账（调用完成即留痕），失败留 `_fail` 记录。

#### Scenario: 按缺口清单补全

- **WHEN** PRO 作者在章纲页签点击「补全缺失字段」（存在必填缺口）
- **THEN** 以缺口清单发起补全，返回的字段回填章纲表单（不落库），作者确认后由既有保存链落库

#### Scenario: 越界字段被收口

- **WHEN** 模型返回白名单之外的键或空值
- **THEN** 这些键被丢弃，不进入表单；提示词中的缺口清单同样只含白名单键

#### Scenario: 剧情条目不进补缺

- **WHEN** 缺口清单携带剧情条目（plot_items）发起补缺
- **THEN** 该键被丢弃（不进提示词、不进回填）；其余白名单键照常补全

#### Scenario: 退役键不进补缺

- **WHEN** 缺口清单携带段落规划/预期策略/关键事件等已退役键
- **THEN** 这些键被丢弃，不发请求也不回填

#### Scenario: 段落规划为结构化补全

- **WHEN** 缺口清单携带段落规划（该字段已随 c-og-slim-v2 退役）
- **THEN** 该键被丢弃，SHALL NOT 产出段落数组、SHALL NOT 回填；其余白名单键照常补全

#### Scenario: 无缺口不发请求

- **WHEN** 章纲必填项无缺口
- **THEN** 「补全缺失字段」动作呈禁用，不发起请求

#### Scenario: 补全失败可重试

- **WHEN** 补全调用失败或返回无法解析的结构
- **THEN** 返回错误（502）且表单内容保持不变，作者可重试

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
