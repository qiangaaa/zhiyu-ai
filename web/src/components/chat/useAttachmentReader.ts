import { useCallback, useState } from "react";
import type { ChatAttachment } from "@/types";

/**
 * 附件阅读范围状态：按附件 ID 保存手动勾选的片段索引，并保存当前打开的目录附件。
 * 未出现在 selections 中的附件保持“按问题自动检索”模式。
 */
export function useAttachmentReader() {
  const [selections, setSelections] = useState<Record<string, number[]>>({});
  const [browserAttachment, setBrowserAttachment] = useState<ChatAttachment | null>(null);

  /** 打开文档阅读/片段选择对话框。 */
  const openDocument = useCallback((attachment: ChatAttachment) => {
    setBrowserAttachment(attachment);
  }, []);

  /** 关闭文档阅读对话框，不改变已经应用的选择。 */
  const closeDocument = useCallback(() => setBrowserAttachment(null), []);

  /** 应用手动选片；传入空数组/null 恢复自动按问题检索。 */
  const setSelection = useCallback((attachmentId: string, indices: number[] | null) => {
    setSelections((previous) => {
      const next = { ...previous };
      if (indices && indices.length > 0) next[attachmentId] = [...new Set(indices)].sort((a, b) => a - b);
      else delete next[attachmentId];
      return next;
    });
  }, []);

  /** 移除单个附件的手动阅读范围（移除附件草稿时使用）。 */
  const forgetSelection = useCallback((attachmentId: string) => {
    setSelections((previous) => {
      if (!(attachmentId in previous)) return previous;
      const next = { ...previous };
      delete next[attachmentId];
      return next;
    });
  }, []);

  /** 清空所有手动阅读范围。 */
  const clearSelections = useCallback(() => setSelections({}), []);

  /** S6：后端克隆附件记录后，把旧附件 ID 的选片范围迁移到新 ID。 */
  const remapSelections = useCallback((mapping: Record<string, string>) => {
    const entries = Object.entries(mapping).filter(([oldId, newId]) => oldId !== newId);
    if (entries.length === 0) return;
    setSelections((previous) => {
      let changed = false;
      const next = { ...previous };
      for (const [oldId, newId] of entries) {
        if (!(oldId in next)) continue;
        const merged = new Set([...(next[newId] ?? []), ...next[oldId]]);
        next[newId] = [...merged].sort((a, b) => a - b);
        delete next[oldId];
        changed = true;
      }
      return changed ? next : previous;
    });
  }, []);

  return {
    selections, setSelection, forgetSelection, clearSelections, remapSelections,
    browserAttachment, openDocument, closeDocument,
  };
}
