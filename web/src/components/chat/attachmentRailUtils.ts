import type { ChatAttachment } from "@/types";

/** 右侧附件栏的一个文件条目：pending 表示当前输入框里的待发送附件。 */
export interface ConversationAttachmentFile {
  attachment: ChatAttachment;
  pending: boolean;
}

/** 同一文件在历史消息/草稿中可能有不同克隆 ID；用稳定文件指纹聚合为一个图标。 */
export function attachmentRailIdentity(attachment: ChatAttachment): string {
  return [attachment.kind, attachment.filename, attachment.mime_type, attachment.size].join("|");
}
