## ADDED Requirements

### Requirement: 角色草案卡的可见建卡与逐字填入

`draft_character` 产物卡在角色面板可见且已加载时，采纳 SHALL 在面板内创建角色卡、选中新卡，并把 name/persona 可见地填入（persona 逐字），走既有 `setField` 自动保存队列；name/persona 控件短暂高亮。角色面板不可见/未加载时 SHALL 走既有后台建卡。自动保存/建卡遇到 409 或版本冲突 SHALL 提示重新载入/重试，不得停在「写入中…」。

#### Scenario: 可见建卡
- **WHEN** 作家在角色面板采纳角色草案卡
- **THEN** 新角色卡出现在列表并被选中，name/persona 逐字填入并自动保存，列表项高亮

#### Scenario: 面板不在当前视图
- **WHEN** 作家在别的页面采纳角色草案卡
- **THEN** 走既有后台建卡；切到角色面板后看到新卡

#### Scenario: 并发冲突
- **WHEN** 可见建卡或 persona 自动保存返回 409
- **THEN** 提示内容已被改动并提供重新载入/重试出口，不卡在写入中
