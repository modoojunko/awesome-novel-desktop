# assistant-panel-consolidate Specification

## Purpose
设定/规划收编面板的 AI 触发统一为「让助手办」：面板按钮聚焦右侧助手 dock 自动发指令，产物一律对话内产物卡过目采纳、按卡种写回并同步面板；autoAsk 与手动发送同链路同闸，chips 与面板能力一一对等。

## Requirements

### Requirement: 面板 AI 入口「让助手办」

收编面板（题材四格/主线/伏笔/角色出稿/世界观/命名）的 AI 触发按钮 SHALL 改为「让助手办」：点击后 SHALL 聚焦右侧助手 dock 并自动发出对应指令（指令含面板上下文：格名/底稿摘要），作家无需再手动输入。原内嵌 AiCardModal 弹窗路径 SHALL 退役（组件保留供文风三区使用）。文风三区起草、AI 生成正文、简介 AI 起草 SHALL 保留既有弹窗/内联流。

#### Scenario: 世界观格让助手办
- **WHEN** 作家在世界观面板某要素格点「让助手办」
- **THEN** dock 聚焦并自动发出起草指令（含格名；页面底稿作 current 上下文），agent 产卡回对话，作家在卡上过目采纳

#### Scenario: 保留项不受影响
- **WHEN** 作家在文风面板点「AI 起草·三区」或在写作页点「生成正文」
- **THEN** 仍走既有弹窗/内联流，行为不变

### Requirement: dock autoAsk 通道

Aui2Dock SHALL 提供 autoAsk 命令式信号（seq 计数＋message）：宿主变更 seq 时 dock SHALL 自动提交该消息（走既有 chat SSE 链，与手动发送同路）。autoAsk SHALL NOT 绕过任何既有闸（键校验/域校验/授权梯度照走）。

#### Scenario: 自动提交与手动同路
- **WHEN** 面板触发 autoAsk
- **THEN** dock 中出现与手输等效的用户气泡与 run 生命周期（run_start→…→run_end），闸链一致

### Requirement: chips 覆盖补缺

settings 域 chips SHALL 补齐世界观各要素格、角色出稿（定向与发散）、命名入口（自然语言 command），使收编面板的每项能力在 dock 侧都有对等 chip；chips key SHALL 过既有启动校验白名单。卷纲页签 chips SHALL 随规划状态收窄：0 卷（emptyBook）时 SHALL 只呈现「铺这一卷」，SHALL NOT 呈现「拆下一章」「卷纲体检」（0 卷下调用必失败的死路入口）；存在任一卷后 SHALL 恢复完整 chips。

#### Scenario: 世界观 chip 可用
- **WHEN** 作家在设定·世界观页签看 dock 芯片
- **THEN** 出现各要素格起草入口，点击即发对应自然语言指令

#### Scenario: 0卷时卷纲页签死路 chips 收窄
- **WHEN** 作家在 0 卷 0 章的空书进入写作台卷纲页签
- **THEN** dock chips 只出现「铺这一卷」，SHALL NOT 出现「拆下一章」「卷纲体检」；作家铺出第一卷后三颗 chips 齐全

### Requirement: 收编后采纳按卡种写回

收编能力的产物 SHALL 一律以对话内产物卡呈现，卡 SHALL 按卡种携带写回定位信息（settings 字段卡携 stype+field，世界卡携 topic，角色草案卡携 character_draft 全字段）。dock「采纳·写入」SHALL 按卡种走对应既有写链（settings GET+merge+PUT／角色建卡 API／卷纲 PUT），SHALL NOT 退回弹窗确认。

目标字段在当前页面可见且页面已加载时，采纳 SHALL 先在该页控件里可见地填入（文本流式、列表逐项、数值滑动、控件高亮；折叠区先展开、视口外先滚入），填完立即对**本次写入字段**做字段级保存（读-改-写/partial，不带走同页其它未保存编辑），并落一条可撤销回执；面板有未保存修改 SHALL NOT 阻止这次可见填入（作家已显式采纳该字段），撤销 SHALL 恢复服务端 before 并保存。目标页不可见、页面未加载或字段不支持时 SHALL 回退既有写回 + 刷新信号：面板无未保存修改时重载显示新内容，有未保存修改时 SHALL NOT 重载（对话内提示作家手动刷新）。

失败语义：可见填入后的字段级保存失败 SHALL NOT 把卡片标记为已采纳；卡片/回执 SHALL 显示可点击的失败出口（重试/重新载入），SHALL NOT 提示"再保存一次"覆盖。

实施实勘补记（2026-11-18）：dock 采纳写回原只有卷纲草案一条，本 Requirement 的按卡种写回为新增批次。

#### Scenario: 采纳后表单同步

- **WHEN** 作家在对话卡上采纳世界观草稿
- **THEN** 书数据写入走既有采纳链，世界观面板重渲染显示新内容

#### Scenario: 可见字段先填入再保存

- **WHEN** 作家在对话卡上采纳简介候选，设定·简介面板正开着且已加载
- **THEN** 简介框逐字出现所选候选，填完字段级保存，卡片翻已采纳，对话落回执；不回退成后台写+刷新

#### Scenario: 目标页不可见回退

- **WHEN** 作家在别的设定面板采纳世界观卡
- **THEN** 走既有写回并标记已采纳；之后切到世界面板显示新内容

#### Scenario: 面板有未保存修改时采纳

- **WHEN** 设定·题材面板有作家未保存的编辑，作家采纳题材字段卡
- **THEN** 被采纳的字段可见填入并字段级保存；其它字段保持作家当前内容且仍为 dirty；回执可撤销这次填入

#### Scenario: 可见保存失败

- **WHEN** 卡片采纳后的可见保存失败
- **THEN** 卡片不翻已采纳，显示「写入失败 · 重试/重新载入」，不得提示覆盖式保存
