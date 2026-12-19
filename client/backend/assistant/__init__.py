"""assistant 包——对话式写作 agent（c-writing-agent）。

模块：router（保留的非对话端点）/agent_sync_router（v2 SQLite 对话端点）/loop
（动作循环）/actions（协议解析）/tools（封闭工具注册表）/write_gate（审批卡兜底
预览）/context（三层上下文）/compact（摘要与 token 估算，移植自 OpenWorker MIT）
/profile（作家画像，批C）/identity（助手身份，批D）。
"""
