# style-quant Delta

## REMOVED Requirements

### Requirement: 量化层独立存储与写边界

**Reason:** 蒸馏退役——量化基线从未有任何回验闭环，LLM 无法执行数字约束，功能实际被忽略。`style-quant` KV 存量数据留存不读（导出备份自然带走），无迁移。

### Requirement: 样本三路与区间校验

**Reason:** 蒸馏样本选择随蒸馏退役。知识库量化条目（句长≤N 类）改为恒走写法块（全书级写法约束），不再拆当章影子。

### Requirement: 蒸馏三步端点与 draft 续跑

**Reason:** 蒸馏端点（step1/2/3/commit/samples/locks）整体下线。

### Requirement: 基线只读与作者画像确认

**Reason:** 蒸馏向导/画像确认卡/落卡链路随蒸馏退役。文字层起草能力由 `style-draft`（agent 产物卡）承接。

### Requirement: 量化基线注入写章提示词

**Reason:** 六行基线无回验闭环，注入≈无效约束；正文 system 层文风段收敛为三区＋示范段＋禁用词/句式。

### Requirement: 本章文风影子

**Reason:** 影子行的存在前提是基线（无基线影子无处渲染）；章工作台「文风」页签（影子＋AI 建议）随葬。章 `style_shadow` 列数据留存不读。

### Requirement: 文字层提取步与分段落卡

**Reason:** step4 文字层由 `style-draft`（agent 起草＋产物卡采纳）承接，不再走蒸馏向导。
