"""P2 ORM：应用、会话与分组、消息、摘要与引用七张表。"""
import hashlib
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import IdMixin, JSONText, TimestampMixin


class Assistant(IdMixin, TimestampMixin, Base):
    """工作室应用：owner 私有，发布后才能开正式会话。"""

    __tablename__ = "assistants"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(500))
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    variables: Mapped[list] = mapped_column(JSONText, default=list)
    model_id: Mapped[str | None] = mapped_column(ForeignKey("models.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    config: Mapped[dict] = mapped_column(JSONText, default=dict)


class AssistantKbBinding(Base):
    """应用与知识库的绑定关系，复合主键天然去重。"""

    __tablename__ = "assistant_kb_bindings"

    assistant_id: Mapped[str] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), primary_key=True
    )
    kb_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), primary_key=True
    )


class ConversationGroup(IdMixin, TimestampMixin, Base):
    """通用会话分组：用户私有，同一用户下名称唯一，供侧栏归类会话。"""

    __tablename__ = "conversation_groups"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_conversation_groups_user_name"),
    )

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(40))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class Conversation(IdMixin, TimestampMixin, Base):
    """会话容器；session_id 就是本表 id，summary 为当前生效摘要。"""

    __tablename__ = "conversations"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    assistant_id: Mapped[str | None] = mapped_column(
        ForeignKey("assistants.id", ondelete="SET NULL"), index=True
    )
    # S2：会话类型 studio/general。不能只看 assistant_id——应用删除后
    # 工作室会话的 assistant_id 也会被置空，单靠 NULL 会误伤历史。
    kind: Mapped[str] = mapped_column(
        String(16), default="studio", server_default="studio", index=True
    )
    title: Mapped[str] = mapped_column(String(100), default="新会话")
    summary: Mapped[str | None] = mapped_column(Text)
    summary_up_to: Mapped[str | None] = mapped_column(String(36))
    summary_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(), server_default=func.now(), index=True
    )
    # 通用对话工作区：置顶时间与所属分组；工作室会话恒为空。
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(), index=True)
    group_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_groups.id", ondelete="SET NULL"), index=True
    )


class Message(IdMixin, Base):
    """消息；role 预留 tool、tool_calls 预留 Agent，本期不写不读。"""

    __tablename__ = "messages"

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    reasoning_content: Mapped[str | None] = mapped_column(Text)
    token_usage: Mapped[dict | None] = mapped_column(JSONText)
    is_debug: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    is_compacted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    params_snapshot: Mapped[dict | None] = mapped_column(JSONText)
    tool_calls: Mapped[list | None] = mapped_column(JSONText)
    # 本轮附件上下文使用记录：used/unread/total/modes（按附件 id），用于继续读取与历史展示。
    attachment_context: Mapped[dict | None] = mapped_column(JSONText)
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())


class ConversationSummary(IdMixin, Base):
    """摘要版本；保留历史版本供回溯与调试。"""

    __tablename__ = "conversation_summaries"

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    summary: Mapped[str] = mapped_column(Text)
    covered_up_to: Mapped[str] = mapped_column(String(36))
    token_usage: Mapped[dict | None] = mapped_column(JSONText)
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())


class MessageReference(IdMixin, Base):
    """引用溯源；filename 与 snippet 是快照，文档删除后仍可读。"""

    __tablename__ = "message_references"

    message_id: Mapped[str] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    document_id: Mapped[str | None] = mapped_column(String(36))
    chunk_id: Mapped[str | None] = mapped_column(String(36))
    page_no: Mapped[int | None] = mapped_column(Integer)
    snippet: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(String(255))
    # S2：命中得分快照，便于回溯「当时为什么选了这条」。
    score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())


class ChatAttachment(IdMixin, Base):
    """对话附件：上传时先成为待发送记录，用户消息落库后绑定到 message_id。

    kind 为 image/file；extracted_text 仅供服务端构造模型上下文，不进入公开响应。
    storage_path 是相对 uploads 根目录的键，不能暴露给前端。
    """

    @property
    def content_key(self) -> str:
        """由共享存储路径派生的稳定文件身份；克隆记录新 ID 仍保持一致。"""
        return hashlib.sha256((self.storage_path or "").encode("utf-8")).hexdigest()[:16]

    __tablename__ = "chat_attachments"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[str | None] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(
        String(128), default="application/octet-stream", server_default="application/octet-stream"
    )
    kind: Mapped[str] = mapped_column(String(16), default="file", server_default="file")
    size: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 同一消息内附件的展示与模型上下文顺序（按用户上传顺序）。
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    storage_path: Mapped[str] = mapped_column(String(500))
    extracted_text: Mapped[str | None] = mapped_column(Text)
    # 文档/图片的简短摘要（历史上下文只带摘要，不重复注入全文或图片二进制）。
    summary: Mapped[str | None] = mapped_column(Text)
    # 分片数；旧的未分片附件为 0。
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 图片压缩后的模型输入副本（原图仍保存在 storage_path 供下载/预览）。
    model_storage_path: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())


class ChatAttachmentChunk(IdMixin, Base):
    """文档附件分片：按顺序保存，按问题匹配后仅把相关片段放入单次模型上下文。"""

    __tablename__ = "chat_attachment_chunks"

    attachment_id: Mapped[str] = mapped_column(
        ForeignKey("chat_attachments.id", ondelete="CASCADE"), index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    page_no: Mapped[int | None] = mapped_column(Integer)
    # 文档章节标题（上传时从标题行推断；无章节结构时为空）。
    section_title: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())
