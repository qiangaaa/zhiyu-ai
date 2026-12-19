"""对话附件兼容门面。

历史调用方继续 `from app.services import attachment_service` 或 `attachment_service.xxx` 即可；
实际实现按职责拆分在 attachment_storage（上传/文件/绑定/清理）、attachment_context（上下文与目录）、
attachment_full_read（通读批次/usage）。公共常量的可配置入口在 app.core.config.settings。
"""
from app.services.attachment_limits import (
    ATTACHMENT_CONTEXT_BUDGET_TOKENS,
    CHUNK_CHARS,
    CHUNK_OVERLAP,
    FULL_READ_BATCH_TOKENS,
    FULL_READ_MAX_BATCHES,
    HISTORY_SUMMARY_CHARS,
    IMAGE_MODEL_MAX_SIDE,
    IMAGE_MODEL_TARGET_BYTES,
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENT_CHUNKS,
    MAX_ATTACHMENT_INDEXED_CHUNKS,
    MAX_CONTEXT_CHARS,
    MAX_EXTRACTED_CHARS,
    MAX_FILES_PER_MESSAGE,
    MAX_INDEXED_CHARS,
    PENDING_TTL,
)
from app.services.attachment_storage import (
    ALLOWED_EXTS,
    DOCUMENT_EXTS,
    IMAGE_EXTS,
    IMAGE_MIMES,
    TEXT_CODE_EXTS,
    _upload_root,
    bind_to_message,
    cleanup_unused_paths,
    clone_attachment_chunks,
    delete_conversation_attachments,
    delete_pending,
    delete_user_attachments,
    load_for_chat,
    purge_stale_pending,
    resolve_storage_path,
    save_upload,
    update_file_summary,
    logger,
)
from app.services.attachment_context import (
    AttachmentContextResult,
    build_current_context,
    build_current_context_result,
    chunks_by_attachments,
    compose_prompt_text,
    compose_user_content,
    history_text,
    outline,
    record_reply_summary,
    remap_attachment_context,
    rows_by_messages,
    serialize,
    validate_turn_options,
    validate_turn_request,
)
from app.services.attachment_full_read import (
    full_read_batches,
    full_read_usage,
    wants_full_read,
)

__all__ = [
    "_upload_root", "ALLOWED_EXTS", "ATTACHMENT_CONTEXT_BUDGET_TOKENS", "AttachmentContextResult",
    "CHUNK_CHARS", "CHUNK_OVERLAP", "FULL_READ_BATCH_TOKENS", "FULL_READ_MAX_BATCHES",
    "HISTORY_SUMMARY_CHARS", "IMAGE_MODEL_MAX_SIDE", "IMAGE_MODEL_TARGET_BYTES",
    "DOCUMENT_EXTS", "IMAGE_EXTS", "IMAGE_MIMES", "TEXT_CODE_EXTS",
    "MAX_ATTACHMENT_BYTES", "MAX_ATTACHMENT_CHUNKS", "MAX_ATTACHMENT_INDEXED_CHUNKS", "MAX_CONTEXT_CHARS",
    "MAX_EXTRACTED_CHARS", "MAX_FILES_PER_MESSAGE", "MAX_INDEXED_CHARS", "PENDING_TTL",
    "bind_to_message", "build_current_context", "build_current_context_result",
    "chunks_by_attachments", "cleanup_unused_paths", "clone_attachment_chunks",
    "compose_prompt_text", "compose_user_content", "delete_conversation_attachments",
    "delete_pending", "delete_user_attachments", "full_read_batches", "full_read_usage",
    "history_text", "load_for_chat", "outline", "purge_stale_pending",
    "record_reply_summary", "remap_attachment_context", "resolve_storage_path",
    "rows_by_messages", "save_upload", "serialize", "update_file_summary",
    "validate_turn_options", "validate_turn_request", "wants_full_read",
    "logger",
]
