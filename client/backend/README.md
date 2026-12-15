# C端 后端 — Awesome Novel 本地后端服务

FastAPI 应用，作为单用户桌面应用的本地后端，提供 AI 写作、项目管理、Token 计费等核心功能。

## 技术栈

| 项 | 选型 |
|----|------|
| 框架 | FastAPI (Python) |
| 数据库 | SQLite (SQLAlchemy) |
| 认证 | JWT |
| 客户端 | httpx (AI API 调用) |
| 测试 | pytest |

## 开发

```bash
cd client/backend

# 安装依赖
pip install -r requirements.txt

# 启动（必须先启动 S端 本地模拟器）
python local_server.py          # 终端 1: S端 模拟器 (端口 19000)
DATA_ROOT=./data uvicorn main:app --reload --port 8000  # 终端 2: C端 后端
```

### 库文件与升级（c-db-per-version）

库文件名 = **C端 版本派生**（`novel-v{版本}.db`）：每个版本首启新建自己的库，
旧库只读留存、靠「带回」把作品搬过来（不再对既有库执行任何 DDL）。开发时注意：

- **不设 `CLIENT_VERSION` 用哨兵名** `novel-dev.db`（PR/手动构建同此）；要按版本名跑就
  `CLIENT_VERSION=0.24 uvicorn main:app ...`。
- **改 schema 会被分流**：同名库指纹不符 → 可读时改名为 `novel-v{X}.db.mismatch-<stamp>`
  （仍可作候选带回）、不可读时 `.corrupt-<stamp>` 隔离。想保住本地开发数据，把
  `DATA_ROOT` 指到独立目录（e2e/docker 栈本来就这么做）。
- **新增列/表**：不需要登记任何补列清单（旧的 `ADDITIVE_COLUMNS` 机制已退役）——
  新库由 `create_all` 全量建出，老库经「带回」按列交集搬运。

## 测试

```bash
# 运行全部测试
python -m pytest tests/ -v

# 运行单个测试
python -m pytest tests/ -k "test_name"
```

## 与知识库内容仓的衔接

基线条目（手法/文风/文笔）的批量生产与打包发布不在本仓：用
`awesome-novel-knowledge` 的 `tools/deconstruct_batch.py` 批量拆书出源条目，
再走它的 `validate → build → publish`。本仓负责消费侧——启动时 `kb/baseline.py`
从 CDN 下载、验签、整层导入。

拆书产物 → 账号知识库（`kb_entries`）的单任务入口是
`POST /api/deconstruct/tasks/{id}/collect-to-kb`，实现在
`kb/deconstruct_import.collect_task_to_kb`。

## 目录结构

```
client/backend/
├── main.py              FastAPI 入口
├── config.py            配置
├── db.py                SQLAlchemy + SQLite
├── ai_client.py         AI API 客户端
├── models/              ORM 模型
├── auth_local/          License 验证模块
├── projects/            项目 CRUD
├── settings/            设定管理
├── chapters/            卷章 CRUD
├── workflow/            阶段门控机
├── prompt/              提示词组装
├── write/               SSE 流式写作
├── archive/             归档
├── filesystem/          设定存储门面：KV 键位路由（paths.py）＋ DatabaseFileBackend（无文件读写）
├── genres/              全局题材库（预置 seed + CRUD + 写作链路注入）
├── story/               剧情推演
├── api_configs/         API Key 多配置管理
├── billing/             Token 计费
└── tests/               测试
```

## 助手同步读侧 API（c-agent-client-sync 2.1/2.2/2.5）

新独立路由前缀 `/api/assistant/v2`（`assistant/agent_sync_router.py`），沿用现有
`get_current_user` Bearer 鉴权；**不改**旧 `/api/novels/{project_id}/assistant`
对话路由。全部是只读端点（无命令/清理写入口），契约纯函数在
`assistant/agent_sync_contract.py`，读 service 在 `assistant/agent_sync_service.py`。

- `GET /books/{novel_id}/threads/{thread_key}/snapshot`：`get_thread_snapshot`
  原样返回包在 `kind=thread_snapshot`（顶层另带 `cursor`/`scope_cursors`）。
  `session_id` 省略=current；`limit`（或 `message_limit`）、
  `messages_before_seq`、`messages_after_seq` 做历史分页；
  `known_session_cursor` / `known_scope_versions`（JSON 查询参数）或扁平
  `known_session_seq`/`known_session_id`/`known_*_seq` 触发 `snapshot_required`。
- `GET /books/{novel_id}/threads/{thread_key}/follow`：SSE 会话 durable 事件。
  `after_seq` 为已消费游标；`scope_cursors` JSON
  （`{"user":n,"book":n,"thread":n}`，缺省键 0）时同一流附带三个 scope 事件。
  SSE 的 `event:` 名与 JSON `kind` 一致：`session_event` / `scope_event` /
  `heartbeat` / `snapshot_required`。heartbeat 含 `cursor`（客户端会话游标）、
  `latest_seq`、`run`/`run_id`/`run_status`、`queue_state`/`queue_reason` 与
  `scope_cursors`。`snapshot_required` 后流结束（客户端重取 snapshot/overview
  再重连）。**客户端断开只结束只读轮询，绝不改 run/queue/终态**。
- `GET /sessions/{session_id}/events?after_seq&limit&include_transient`：
  durable 会话事件增量（`kind=session_events`，`events/next_after_seq/has_more/
  latest_seq/snapshot_required/reason/cursor`）。
- `GET /scopes/user/events`、`GET /books/{novel_id}/scopes/book/events`、
  `GET /books/{novel_id}/scopes/thread/{thread_key}/events`：单 scope 增量。
- `GET /books/{novel_id}/scopes/events?cursors=...`：2.5 书级多路复用数据集
  （`kind=book_scope_dataset`，`cursors={"user":n,"book":n,"threads":{"thread_key":n}}`），
  一次给 user/book/全部 thread scope 的版本（`scope_versions`）与事件页。
- `GET /books/{novel_id}/overview`：书级 overview（各线程活跃 run、队列摘要、
  当前会话、scope 版本；`thread_limit`、`known_scope_versions`、
  `known_thread_versions` JSON 查询参数）。

事件 envelope（snake_case，稳定）：会话事件带 `kind=session_event`、
`session_id`、`session_seq`、`global_id`、`run_id`、`type`、`payload`、
`created_at`、`durable`、`cursor={"session_id","session_seq"}`；scope 事件带
`kind=scope_event`、`scope_type`、`scope_id`、`scope_seq`、`global_id`、
`type`、`payload`、`created_at`、`durable`、`cursor`，thread scope 另带
`thread_key`（非 thread scope 为 null）。`global_id` 只是物理主键，不能当游标。

**durable / transient 过滤规则**：`assistant.thinking` 与
`assistant.text_delta` 是暂态流帧（`TRANSIENT_SESSION_EVENT_TYPES`），会话事件
接口默认过滤、SSE 不送；它们**不推进 durable 游标**——`next_after_seq` 恒为页内
最后一条 durable 事件的 `session_seq`（页内无 durable 时保持 `after_seq`），
所以重连/刷新不会因暂态 seq 出现 gap 或重复回放；尾部只有暂态帧时下次读取会
重扫这些槽位。除这两个类型外一切类型（含未知、`tool.*`、
`assistant.attempt_settled`/`assistant.message`、`run.terminal`、`write.effect`）
默认 durable，**不能丢**。`include_transient=true` 仅供诊断，按原始 seq 分页。
游标过期/断号/清空返回 `snapshot_required`（reason：`session_cursor_stale` /
`scope_cursor_stale` / `session_cleared` / `session_unavailable` /
`thread_cursor_stale`），不返回断片事件。

## 关键设计

- **六阶段工作流**：init → settings → outline → prompt → write → archive
- **全局题材库**：题材定义存 SQLite `genres` 表（24 预置只读 + 自定义增删改，全局共享），写作时注入分段/整章两条路径。与 `GENRE_CORPUS_NAMES`（`novels/router.py` 死代码）、`project_settings` KV `story` 键的 `genre` 字段（每书题材目录标签）、KV `style` 键的 `genre_profile`（旧独立体系：建书写入、无消费方）不混用。
- **存储总口径**（ADR-001/002/003）：创作内容**全部在 SQLite**（每版本一库 `novel-v{版本}.db`）。
  - 设定走 `project_settings` KV（`story`＝简介/题材标签/主线，`world`、`style`、`character:*`、`threads`、
    `style-quant`、`book-prefs` 等键；键位路由见 `filesystem/paths.py`）。路径形 `.yaml` 字符串是文件时代
    遗留的**路由键名、永不落盘**——判定「某设定存在哪」看 paths.py 映射，勿信调用点字面量。
  - 卷章/正文/版本快照为真表（`volumes` / `chapters` / `chapter_contents` / `chapter_versions`）；
    题材五格（`novel_genre` 系）、伏笔（`novel_hooks`）、卷纲（`volumes`）亦为真表。
  - 盘上只余：数据库文件与日志、`config.json`（C端 OAuth 会话）、每本书目录（建书即建空壳，
    内容仅 `novel-samples/` 文风蒸馏样本原件）、版本升级期的 `migration-staging/` 整库副本，
    以及用户主动产物（`manuscript/` 成稿导出、`backup/` 备份包——写用户所选目录，禁止落 DATA_ROOT）。
- **SSE 流式传输**：写作阶段每段一个 SSE 连接，支持并行流
- **Token 计费**：每次 AI 调用记录到 token_log，按模型单价扣除
