import type { ChatAttachment } from "@/types";

/** 右侧附件栏的一个文件条目：pending 表示当前输入框里的待发送附件。 */
export interface ConversationAttachmentFile {
  attachment: ChatAttachment;
  pending: boolean;
}

/** 同一文件在历史消息/草稿中可能有不同克隆 ID；用稳定文件指纹聚合为一个图标。 */
export function attachmentRailIdentity(attachment: ChatAttachment): string {
  // P3-1：优先使用后端共享存储路径派生的稳定 content_key；旧接口无此字段时才退回元数据指纹。
  return attachment.content_key
    ? `key:${attachment.content_key}`
    : `meta:${[attachment.kind, attachment.filename, attachment.mime_type, attachment.size].join("|")}`;
}
