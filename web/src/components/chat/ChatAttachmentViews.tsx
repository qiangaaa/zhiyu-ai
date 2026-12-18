import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { attachmentApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { AttachmentUsage, ChatAttachment } from "@/types";
import { AttachmentUsagePanel } from "./AttachmentReader";
import "./chat-attachments.css";

/** 与服务端/知识库对齐的附件选择器过滤项；后端仍会再做扩展名与魔数校验。 */
const CHAT_ATTACHMENT_ACCEPT = [
  "image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp",
  ".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv", ".txt", ".md", ".html", ".htm",
  ".wps", ".et", ".dps", ".json", ".xml", ".yaml", ".yml", ".log", ".ini", ".conf",
  ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".sql", ".css", ".sh",
].join(",");

/** 将字节数格式化为紧凑的附件大小文本。 */
function formatBytes(size: number): string {
  if (!Number.isFinite(size) || size <= 0) return "0 B";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(size < 10240 ? 1 : 0)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

/** 加载受保护附件为 Blob URL，并在卸载/切换附件时释放，避免内存泄漏。 */
function useAttachmentUrl(id: string): { url: string | null; failed: boolean } {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    setFailed(false);
    attachmentApi.content(id).then((blob) => {
      if (!active) return;
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
    }).catch(() => {
      if (active) setFailed(true);
    });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [id]);
  return { url, failed };
}

/** 图片附件预览：未加载时占位，加载失败时可看到文件名。 */
function AttachmentImage({
  attachment, className, onOpen,
}: {
  attachment: ChatAttachment;
  className?: string;
  onOpen?: (url: string) => void;
}) {
  const { url, failed } = useAttachmentUrl(attachment.id);
  if (failed) {
    return <span className={cn("chat-attach-image-failed", className)} title={attachment.filename}>图片读取失败</span>;
  }
  if (!url) {
    return <span className={cn("chat-attach-image-placeholder", className)} aria-label={`正在加载图片 ${attachment.filename}`}>图片</span>;
  }
  return (
    <button
      type="button"
      className={cn("chat-attach-image-button", className)}
      title={`查看图片：${attachment.filename}`}
      aria-label={`查看图片：${attachment.filename}`}
      onClick={() => onOpen?.(url)}
    >
      <img src={url} alt={attachment.filename} />
    </button>
  );
}

/** 下载非图片附件；使用鉴权 Blob 获取，不暴露带令牌的固定 URL。 */
async function downloadAttachment(attachment: ChatAttachment, toast: (message: string) => void) {
  try {
    const blob = await attachmentApi.content(attachment.id);
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = attachment.filename;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    toast(error instanceof Error ? error.message : "附件下载失败");
  }
}

/** 输入区上方待发送附件：图片缩略图、文件卡片、上传中状态和移除按钮。 */
export function ChatAttachmentDraftList({
  items, uploading, onRemove, disabled = false, selectionCounts, onOpenDocument,
}: {
  items: ChatAttachment[];
  uploading: boolean;
  onRemove: (id: string) => void;
  disabled?: boolean;
  /** 每个附件已手动勾选的片段数量；未列出的附件保持自动检索。 */
  selectionCounts?: Record<string, number>;
  /** 打开文档目录与阅读范围选择对话框。 */
  onOpenDocument?: (attachment: ChatAttachment) => void;
}) {
  if (items.length === 0 && !uploading) return null;
  return (
    <div className="chat-attach-draft" aria-label="待发送附件">
      {items.map((item) => (
        <div className={cn("chat-attach-chip", item.kind === "image" && "chat-attach-chip-image")} key={item.id}>
          {item.kind === "image" ? (
            <AttachmentImage
              attachment={item}
              className="chat-attach-image-button chat-attach-thumb-sm"
              onOpen={(url) => window.open(url, "_blank", "noopener,noreferrer")}
            />
          ) : (
            <span className="chat-attach-file-icon" aria-hidden="true"><Icon name="file" /></span>
          )}
          <span className="chat-attach-copy">
            <span className="chat-attach-name" title={item.summary ? `${item.filename}\n${item.summary}` : item.filename}>{item.filename}</span>
            <span className="chat-attach-meta">
              {formatBytes(item.size)}{item.kind === "image" ? " · 图片" : item.text_ready ? ` · 已读取文本${item.chunk_count ? ` · ${item.chunk_count} 段` : ""}` : ""}
              {item.kind === "file" && selectionCounts?.[item.id] ? ` · 只读所选 ${selectionCounts[item.id]} 段` : ""}
            </span>
          </span>
          {item.kind === "file" && item.text_ready && !!item.chunk_count && onOpenDocument ? (
            <button
              type="button"
              className="chat-attach-browse"
              title="查看目录、页码与片段，选择阅读范围"
              disabled={disabled}
              onClick={() => onOpenDocument(item)}
            >
              目录
            </button>
          ) : null}
          <button
            type="button"
            className="chat-attach-remove"
            aria-label={`移除附件：${item.filename}`}
            title="移除附件"
            disabled={disabled}
            onClick={() => onRemove(item.id)}
          >
            <Icon name="x" />
          </button>
        </div>
      ))}
      {uploading ? (
        <span className="chat-attach-uploading" role="status" aria-live="polite">
          <span className="chat-attach-spinner" aria-hidden="true" />正在上传…
        </span>
      ) : null}
    </div>
  );
}

/** 输入区附件选择按钮：点击打开文件选择器，支持一次选择多个文件/图片。 */
export function ChatAttachmentUploadButton({
  uploading, disabled = false, onFiles,
}: {
  uploading: boolean;
  disabled?: boolean;
  onFiles: (files: FileList | File[]) => void | Promise<void>;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        className="chat-attach-upload-btn"
        disabled={disabled || uploading}
        aria-label="上传文件或图片"
        title="上传文件或图片（最多 5 个，单个不超过 20MB）"
        onClick={() => inputRef.current?.click()}
      >
        {uploading ? <span className="chat-attach-spinner" aria-hidden="true" /> : (
          <svg className="chat-attach-paperclip" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M21.44 11.05l-9.19 9.19a6 6 0 01-8.49-8.49l9.2-9.19a4 4 0 015.66 5.66l-9.2 9.19a2 2 0 01-2.83-2.83l8.49-8.48" />
          </svg>
        )}
        <span>{uploading ? "上传中" : "附件"}</span>
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={CHAT_ATTACHMENT_ACCEPT}
        className="chat-attach-file-input"
        aria-hidden="true"
        tabIndex={-1}
        onChange={(event) => {
          if (event.target.files?.length) void onFiles(event.target.files);
          event.target.value = "";
        }}
      />
    </>
  );
}

/** 已发送用户消息内的附件列表：图片可查看大图，文件可点击下载，并展示阅读进度。 */
export function MessageAttachments({
  attachments, attachmentContext, onOpenDocument, onContinue, busy = false,
}: {
  attachments?: ChatAttachment[];
  attachmentContext?: AttachmentUsage | null;
  onOpenDocument?: (attachment: ChatAttachment) => void;
  onContinue?: (attachment: ChatAttachment) => void;
  busy?: boolean;
}) {
  const toast = useToast();
  if (!attachments || attachments.length === 0) return null;
  return (
    <div className="chat-attach-message">
      {attachments.map((item) => (
        item.kind === "image" ? (
          <div className="chat-attach-sent-image" key={item.id}>
            <AttachmentImage
              attachment={item}
              className="chat-attach-image-button chat-attach-sent-thumb"
              onOpen={(url) => window.open(url, "_blank", "noopener,noreferrer")}
            />
            <span className="chat-attach-image-name" title={item.filename}>{item.filename}</span>
          </div>
        ) : (
          <button
            type="button"
            className="chat-attach-chip chat-attach-chip-sent"
            key={item.id}
            title={`下载附件：${item.filename}`}
            onClick={() => void downloadAttachment(item, toast)}
          >
            <span className="chat-attach-file-icon" aria-hidden="true"><Icon name="file" /></span>
            <span className="chat-attach-copy">
              <span className="chat-attach-name">{item.filename}</span>
              <span className="chat-attach-meta">{formatBytes(item.size)} · 点击下载</span>
            </span>
          </button>
        )
      ))}
      <AttachmentUsagePanel
        attachments={attachments}
        context={attachmentContext}
        onOpenDocument={onOpenDocument}
        onContinue={onContinue}
        busy={busy}
      />
    </div>
  );
}
