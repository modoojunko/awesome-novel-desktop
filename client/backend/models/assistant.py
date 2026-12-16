"""Assistant 表模型（c-writing-agent 批A；c-agent-chat-memory 增书记忆两表）。

c-agent-runtime-sqlite 3.3 起：退役旧助手语义表 ``assistant_sessions`` /
``assistant_messages`` 只保留在独立 ``LegacyAssistantBase.metadata``（旧库
只读 importer/fixture 兼容），**不再注册进新版本 ``Base.metadata``**，
``create_all`` 不会在新版本库里创建它们；db-generation 也把这两张表显式
排除出搬运 plan / tables_skipped / 完整性 / 清理门禁。

新版本助手表统一 ``agent_*``（见 models/agent_runtime.py）。

- writer_profile       作家画像（作家级跨书一份；sections_json 分区：命名口味/雷点/节奏/文风）
- writer_profile_events 画像行为事件源（采纳/拒绝/修改/对话收集），定期总结的数据源
- book_agent_memory    书级 agent 记忆（AI 自身写作规矩按书一份；随书应用层级联删）
- book_decisions       书级项目决策（方向性结论按时间留痕；随书应用层级联删）
- writer_profile       作家画像（作家级跨书一份；sections_json 分区：命名口味/雷点/节奏/文风）
- writer_profile_events 画像行为事件源（采纳/拒绝/修改/对话收集），定期总结的数据源
- book_agent_memory    书级 agent 记忆（AI 自身写作规矩按书一份；随书应用层级联删）
- book_decisions       书级项目决策（方向性结论按时间留痕；随书应用层级联删）
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from db import Base


class LegacyAssistantBase(DeclarativeBase):
    """退役旧助手表的独立 metadata（不参与新版本 create_all / 通用搬运）。"""


class AssistantSession(LegacyAssistantBase):
    __tablename__ = "assistant_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 会话线程键（c-writing-agent：每页签一个会话——章纲/正文等章内页签、
    # 设定面板、预览各自独立对话；空串＝书级兜底线程。boss 拍板 2026-11-15）
    thread_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 最近所在页面（跨页面续聊定位；「——切换到卷纲——」分隔标记依据）
    page_cursor: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 授权梯度 grants：{"tier": "confirm_each"|"allow_book"|"allow_all"}（c-writing-agent 设计）
    grants_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # compact 状态（openwriter sessions.compaction 同款防御性解析；CompactionState.as_dict）
    compaction_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")

    __table_args__ = (
        UniqueConstraint("user_id", "novel_id", "thread_key", name="uq_assistant_session_thread"),
    )


class AssistantMessage(LegacyAssistantBase):
    __tablename__ = "assistant_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(nullable=False)
    # user | assistant | event | tool
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # 消息产生时所在页面（「——切换到卷纲——」分隔标记依据）
    page: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 气泡纯文本（叙述/回复/工具结果摘要）
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 结构化载荷：intent / 产物卡 / 思考轨迹 / 工具调用记录
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # struct | text | report | pick | gate；空＝普通消息
    card_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    # streaming | done | error | adopted
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="done")
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    tokens_in: Mapped[int] = mapped_column(nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")


class WriterProfile(Base):
    __tablename__ = "writer_profiles"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 分区 JSON：{"naming":…, "pet_peeves":…, "pacing":…, "style":…, "freeform":…}
    sections_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 「暂停画像学习」开关（true＝后台总结停更；已有内容保留可手动编辑）
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 画像清空水位（NULL＝未清空）；旧库缺列搬入后为 NULL，旧画像仍可读
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")


class WriterProfileEvent(Base):
    __tablename__ = "writer_profile_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    # adopted | rejected | revised | chat_collect | summary | …（行为事件源）
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")

class WritingContextSnapshot(Base):
    """正文生成时写作规矩注入的受限渲染快照（c-agent-kb-memory 3.4）。

    与助手请求的 agent_context_sources 同一口径：来源/版本/内容 hash/受限
    加密渲染片段；但正文生成没有 agent request/session 行，故单独书级表。
    owner 通过 Novel.user_id + novel_id 校验；随书清理时需删除。
    """

    __tablename__ = "writing_context_snapshots"
    __table_args__ = (
        Index("ix_writing_context_snapshots_novel", "novel_id"),
        Index("ix_writing_context_snapshots_chapter", "chapter_ref"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False)
    chapter_ref: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source: Mapped[str] = mapped_column(
        String(64), nullable=False, default="writing_rules"
    )
    revision: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    text_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    content_ref_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    rendered_text_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    rendered_text_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    omitted_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    budget: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class WriterProfileSummaryJob(Base):
    """画像后台总结的持久 job（c-agent-kb-memory 3.3）。

    一条 job 对应一批未总结的 WriterProfileEvent id 快照；status 六态简化：
    pending / running / done / failed(可重试限制后) / cancelled(清空作废)。
    lease_owner + lease_until 用于过期的 running 重启重领；attempts 与
    next_attempt_at 支持失败退避重试；清空水位/暂停在 claim/完成前复核，旧结果
    不复活。事件本身仍是审计事实，summary 成功后只打标不删除。
    """

    __tablename__ = "writer_profile_summary_jobs"
    __table_args__ = (
        Index("ix_writer_profile_summary_jobs_user_status", "user_id", "status"),
        Index(
            "ix_writer_profile_summary_jobs_status_next",
            "status", "next_attempt_at",
        ),
        # 同一 user 同时只允许一条 active job（pending/running）——并发 enqueue
        # 的数据库级去重闸；done/failed/cancelled 终态可再建下一批。
        Index(
            "uq_writer_profile_summary_jobs_active_user", "user_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    event_ids_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    event_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AssistantPersona(Base):
    """助手人格的用户覆盖（c-writing-agent：顶栏控制中心可查看/编辑/恢复默认）。

    None＝无覆盖（走 C 端 identity.py 内置默认）；有值＝四字段
    结构化人格（name/persona/voice_rules/fence_rules，fail-loud 校验后落库）。
    """

    __tablename__ = "assistant_personas"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    identity_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")


class BookAgentMemory(Base):
    """书级 agent 记忆（c-agent-chat-memory：四层记忆 scope 的「按书」新增层）。

    AI 助手自身对一本书积累的写作规矩与特化知识（叙事视角/禁忌/结尾手法等
    项目级约定）——等价 agent.md 按书一份。助手经记忆工具自主增改删；注入
    L1 系统提示词（身份→人格→书记忆→围栏→协议→域纪律）。生命周期随书：
    删书时应用层级联清理（novels/router.py delete → memory.delete_book_memory，
    image_assets 先例同款；表无 DB 级 FK——本模块惯例 novel_id 裸列＋索引）。
    """

    __tablename__ = "book_agent_memory"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    # 用途分类：writing_rule | decision | note。旧库缺列默认 note——历史记忆
    # 不得自动成为 writing_rule（不进入正文），须作者逐条确认后才提升。
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="note", server_default="note"
    )
    # 软清除水位（NULL＝未清空）；旧库缺列搬入后为 NULL
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 单条停用（NULL＝有效）；停用/已清除的条目都不再注入，不删除审计
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 来源/证据：作者消息明确“记住/记下”直写，或 UI 确认交互终态 approved。
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_interaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    consent_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")


class BookDecision(Base):
    """书级项目决策（c-agent-chat-memory：协作方向性结论按书按时间留痕）。

    作家否决的方向/拍板的调子/关键修改理由——助手经 remember_decision 追加，
    按时间倒序注入（超容量从最旧截断）。生命周期同 book_agent_memory（随书
    删；应用层级联）。
    """

    __tablename__ = "book_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    novel_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    decision: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    # 单条停用（NULL＝有效）；停用不删除审计，旧库缺列搬入/补列后为 NULL
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
