# design-system Delta

## MODIFIED Requirements

### Requirement: 设定页内页签与文风量化词表

- 设定面板内层级 SHALL 允许页签（`.settings-v .ptabs/.ptab`），并在 ADJUSTMENTS 登记页签回归例外（仅面板内层级，面板间导航仍走左树）；页签激活态沿 modnav 口径（accent 下划线）。
- 文风面板自本 change 起为单表单（面板内页签退役，页签例外登记随改）：锚定块 `.fblock/.fb-head/.fb-no/.hint` 与锚定链 `.anchor-chain/.ac-node/.ac-arrow/.ac-note` 词表保留（settings-v 作用域，book.css 本地段，随 ADJUSTMENTS 登记映射）；基线族 `.dims/.dims-meta/.bx-row/.bx-head/.bx-name/.bx-dims/.bx-vals/.bx-note/.lock-btn/.five-bar/.fb-legend/.det-row` 与蒸馏族 `.sample-box/.sample-row/.s-name/.s-cnt/.s-check/.sample-total/.dist-step/.ds-no/.ds-b/.ds-ok/.portrait/.pz-head/.pz-note/.pz-ask/.pz-act` 随量化参数退役**整段移出词表与 book.css**（ADJUSTMENTS 登记移除映射），相关类名 SHALL NOT 在新界面复用发明。
- `Cfg` 折叠组件 SHALL 加可选 `sum` 摘要位（组头一行灰字，收起态也传达信息）；`ListEditor` SHALL 加可选上移与 `x/y` 计数（`maxItems` 到量隐藏添加钮已有）；均 SHALL 以可选 prop 扩展，SHALL NOT 新造平行词表。
- `.hk-sec-label/.hk-sl-tag` SHALL 提升为 `.settings-v .sec-label/.sl-tag` 共享类（hk-* 保留别名或机械改名，映射表随 ADJUSTMENTS 登记），SHALL NOT 长期两套。
- 已撤并入口的遗留词表（src-card 家族、genre-grid/g-chip、badge.done）SHALL NOT 入库。
- 基线锁定按钮与五层占比条随基线族退役（aria-pressed/aria-hidden 口径随类一并移出）。

#### Scenario: 页签例外已登记

- **WHEN** design:lint 检查 settings-v 作用域新类
- **THEN** ptabs/ptab 在 ADJUSTMENTS 例外清单内放行；面板间导航未出现第二套页签

#### Scenario: 退役词表不再存在

- **WHEN** design:lint 检查 book.css 本地段与组件类
- **THEN** 基线族与蒸馏族类名已不在册；锚定块/锚定链词表照常在册

#### Scenario: 锁定状态可被辅助技术读出

- **WHEN** 审查文风面板存留的交互控件
- **THEN** 基线锁定按钮与五层占比条已随基线族退役不再存在；存留控件（如禁用词/句式行操作钮）的可访问名与状态语义照常可被辅助技术读出
