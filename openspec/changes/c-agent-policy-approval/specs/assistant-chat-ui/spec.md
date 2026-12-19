## REMOVED Requirements

### Requirement: 授权模式在对话框常显可切

**Reason**：授权档位改为书级状态、两层固定语义、运行快照与统一 PolicyEngine；session grants 的切换/持久化不再作为 UI 的唯一事实源。

**Migration**：输入框保留档位选择器，但读写书级授权、显示服务端状态；两档、硬地板、运行中切换语义见 `assistant-policy`。

## ADDED Requirements

### Requirement: 书级授权档位选择器

对话输入区 SHALL 常显当前书级授权档位选择器，提供两档（每写必确认、自动执行·本书内）；切换 SHALL 经作者命令/服务端确认后在本书内跨线程生效，SHALL NOT 需要重开会话。界面 SHALL 显示服务端快照中的真实档位与更新结果，失败时回滚显示并给出可点击重试。agent SHALL 没有可修改档位的工具；`/auth` 查询/切换命令保留但作用于书级状态。历史 `allow_all` 显示为自动档兼容态。

#### Scenario: 切档跨线程生效

- **WHEN** 作者在卷纲线程把选择器切到「自动执行·本书内」
- **THEN** 服务端确认后，正文线程/新会话读到同一档位；界面显示服务端结果

#### Scenario: 切换失败

- **WHEN** 服务端因无权限/网络失败拒绝档位切换
- **THEN** 选择器恢复服务端真实档位并提示重试；不显示本地假切换

#### Scenario: 历史档位兼容

- **WHEN** 旧数据中存有 `allow_all`
- **THEN** 界面显示自动档，语义等同 `allow_book`，变更时写回书级合法值
