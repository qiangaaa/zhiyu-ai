import type { ChatAttachment } from "@/types";

/** 一轮发送的附件阅读选项快照：失败后跨会话切换重试时原样重放。 */
export type AttachmentTurnOptions = {
  selection?: Record<string, number[]>;
  continueIds?: string[];
};

/** send() 可携带的本轮附件参数（含继续读取/重试复用附件）。 */
export type SendTurnOptions = AttachmentTurnOptions & {
  attachments?: ChatAttachment[];
};

/** 解析本轮实际附件/继续读取/手动选片，统一两个聊天页的漂移点。 */
export function resolvePendingTurn(
  draftAttachments: ChatAttachment[],
  retryAttachments: ChatAttachment[] | undefined,
  turnOptions: SendTurnOptions | undefined,
  attachmentSelections: Record<string, number[]>,
): {
  usingRetryAttachments: boolean;
  pendingAttachments: ChatAttachment[];
  continueIds: string[];
  pendingSelection: Record<string, number[]>;
} {
  const usingRetryAttachments = retryAttachments !== undefined || turnOptions?.attachments !== undefined;
  const pendingAttachments = turnOptions?.attachments ?? retryAttachments ?? draftAttachments;
  const continueIds = (turnOptions?.continueIds ?? []).filter((id) => (
    pendingAttachments.some((item) => item.id === id)
  ));
  const pendingSelection = turnOptions?.selection ?? Object.fromEntries(
    Object.entries(attachmentSelections).filter(([id, indices]) => (
      indices.length > 0 && !continueIds.includes(id)
      && pendingAttachments.some((item) => item.id === id)
    )),
  );
  return { usingRetryAttachments, pendingAttachments, continueIds, pendingSelection };
}

/** 按会话保存的失败选项快照；复制数组避免后续状态修改影响重试。 */
export function failedTurnOptions(
  selection: Record<string, number[]>,
  continueIds: string[],
): AttachmentTurnOptions {
  // Y14：深拷贝每个附件索引数组，避免失败快照与后续选中状态共享浅引用。
  const selectionCopy = Object.fromEntries(
    Object.entries(selection).map(([attachmentId, indices]) => [attachmentId, [...indices]]),
  );
  return { selection: selectionCopy, continueIds: [...continueIds] };
}

/** 从失败快照恢复 send 第三参；无快照时沿用默认推导。 */
export function retryTurnOptions(options: AttachmentTurnOptions | undefined): SendTurnOptions | undefined {
  return options ? { selection: options.selection, continueIds: options.continueIds } : undefined;
}

/** S8：只移除被删除会话的失败/附件/选项记录，保留其他会话的重试气泡。 */
export function clearFailedSession(
  sessionId: string,
  failed: Record<string, string>,
  attachments: Record<string, ChatAttachment[]>,
  options: Record<string, AttachmentTurnOptions>,
): void {
  delete failed[sessionId];
  delete attachments[sessionId];
  delete options[sessionId];
}

/** S6：done 回读后按本轮待发送附件与已落库用户附件顺序映射旧 ID→克隆新 ID。 */
export function storedAttachmentRemap(
  messages: Array<{ role: string; content: string; attachments?: ChatAttachment[] }>,
  content: string,
  pending: ChatAttachment[],
): Record<string, string> {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role !== "user" || message.content !== content) continue;
    const stored = message.attachments;
    if (!stored || stored.length !== pending.length) continue;
    const mapping: Record<string, string> = {};
    for (let item = 0; item < pending.length; item += 1) {
      if (pending[item].id !== stored[item].id) mapping[pending[item].id] = stored[item].id;
    }
    return mapping;
  }
  return {};
}

/** 重试前移除末尾同内容 user 消息：兼容本地临时消息和服务端加载的真实消息。 */
export function dropTrailingFailedUserMessages<
  T extends { role: string; content: string },
>(messages: T[], failed: string): T[] {
  let end = messages.length;
  while (end > 0 && messages[end - 1].role === "user" && messages[end - 1].content === failed) {
    end -= 1;
  }
  return messages.slice(0, end);
}
