# assistant-panel-consolidate Delta

## MODIFIED Requirements

### Requirement: chips 覆盖补缺

settings 域 chips SHALL 补齐世界观各要素格、角色出稿（定向与发散）、命名入口（自然语言 command），使收编面板的每项能力在 dock 侧都有对等 chip；chips key SHALL 过既有启动校验白名单。卷纲页签 chips SHALL 随规划状态收窄：0 卷（emptyBook）时 SHALL 只呈现「铺这一卷」，SHALL NOT 呈现「拆下一章」「卷纲体检」（0 卷下调用必失败的死路入口）；存在任一卷后 SHALL 恢复完整 chips。

#### Scenario: 世界观 chip 可用
- **WHEN** 作家在设定·世界观页签看 dock 芯片
- **THEN** 出现各要素格起草入口，点击即发对应自然语言指令

#### Scenario: 0卷时卷纲页签死路 chips 收窄
- **WHEN** 作家在 0 卷 0 章的空书进入写作台卷纲页签
- **THEN** dock chips 只出现「铺这一卷」，SHALL NOT 出现「拆下一章」「卷纲体检」；作家铺出第一卷后三颗 chips 齐全
