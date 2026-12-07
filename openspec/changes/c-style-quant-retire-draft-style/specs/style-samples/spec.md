# style-samples Delta

## MODIFIED Requirements

### Requirement: 示范段落文风 KV 与写边界

- writing-style KV SHALL 保留白名单写键 `style_samples`（字符串列表，≤6 条、单条 ≤500 字），GET/PUT `/settings/style` 对其做与既有键同款的归一边界处理（去空白、保序去重、上限截断、单条截长）。示范段 SHALL 为文风 KV 中唯一的成段 few-shot 素材：例句键 `few_shot_examples` 自本 change 起退役——写边界白名单去该键（PUT 携带被忽略不报错），存量值留存不注入，示范段不再与例句并存。
- 拆书写入「写作文风」维度时，系统 SHALL 把产物例句（成段原文摘录）经清洗截长（单条 ≤400 字）后写入 `style_samples`（取前 6 条），SHALL NOT 再写入 `few_shot_examples`。
- 书籍备份导出/导入 SHALL 整文件透传 writing-style KV，`style_samples` 随文件原样迁移，SHALL NOT 需要专项迁移逻辑。
- 存量书无该键时一切链路 SHALL 视为空，SHALL NOT 产生空节、报错或迁移动作。

#### Scenario: 读写回路
- **WHEN** PUT /settings/style 带 `style_samples` 3 条成段原文后再 GET
- **THEN** 3 条原样返回（顺序保持、无重复）；与三区、禁用词等既有键共存于同一文档

#### Scenario: 上限截断
- **WHEN** PUT 带 9 条、其中 1 条超 500 字
- **THEN** 只保留前 6 条且超长条目截到 500 字，不报错

#### Scenario: 存量书零感知
- **WHEN** 存量书 writing-style KV 无 `style_samples` 键
- **THEN** GET 响应无该键或为空，正文提示词不含示范段块，文风页不出现示范段折叠组

#### Scenario: 例句键退役

- **WHEN** 旧书文风 KV 仍存有 `few_shot_examples` 值，组装正文提示词并保存文风
- **THEN** 例句内容不出现在提示词中；PUT 带 `few_shot_examples` 键被忽略不报错
