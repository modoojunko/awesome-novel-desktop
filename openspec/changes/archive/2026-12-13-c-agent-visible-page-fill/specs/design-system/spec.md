## ADDED Requirements

### Requirement: AI 填充过程态

当 AI 把内容填入当前可见页面时，界面 SHALL 呈现一个短暂的"AI 填充过程态"：文本逐字出现、列表/条目逐项出现、数值从旧值滑向新值、被写入的控件短暂高亮；过程态 SHALL 复用既有 info 语气与 accent/accent-soft token，SHALL NOT 新增颜色、字号档位、胶囊形态、提示条形态或第四种语气；SHALL NOT 造成页面布局跳动。过程态 SHALL 在 `design-language.html` §5 状态语言总表登记，动效时长 SHALL 使用既有动效档（高亮沿用既有 flash 档，逐字/逐项为交互过程，不新增静态视觉档）；系统开启 prefers-reduced-motion 时 SHALL 关闭动效但保留最终值、高亮与回执。填入期间控件 SHALL readOnly，完成时用 aria-live 只播报最终值一次。

#### Scenario: 文本流式
- **WHEN** AI 往简介框写内容
- **THEN** 文字逐字出现，过程中不遮挡、不改变周围布局，结束后高亮淡出

#### Scenario: 列表逐项
- **WHEN** AI 往标签/条目格写多条内容
- **THEN** 条目逐项出现，计数随条目更新，结束后高亮淡出

#### Scenario: 动效降级
- **WHEN** 系统开启 prefers-reduced-motion
- **THEN** 不播放逐字/逐项/滑动动画，直接显示最终值并保留高亮、回执与 aria-live 终值播报

#### Scenario: 状态语言登记
- **WHEN** 设计评审查看 §5 状态语言
- **THEN** 能查到"AI 填充中"这一瞬态及其退出条件（完成/失败/取消），且语气仍为 info
