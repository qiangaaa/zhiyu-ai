import { useCallback, useRef, useState } from "react";
import { useToast } from "@/components/ui/Toast";
import { attachmentApi } from "@/lib/api";
import type { ChatAttachment } from "@/types";

const MAX_ATTACHMENTS = 5;

/** 对话附件草稿：负责上传、失败提示、移除与发送后清空。 */
export function useChatAttachmentDraft() {
  const toast = useToast();
  const [items, setItems] = useState<ChatAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const uploadingRef = useRef(false);

  /** 选择/粘贴/拖入的文件逐个上传，成功后按选择顺序追加到草稿。 */
  const addFiles = useCallback(async (incoming: FileList | File[]) => {
    const files = Array.from(incoming);
    if (files.length === 0) return;
    if (uploadingRef.current) {
      toast("附件正在上传，请稍候");
      return;
    }
    const remaining = MAX_ATTACHMENTS - items.length;
    if (remaining <= 0) {
      toast(`每条消息最多上传 ${MAX_ATTACHMENTS} 个附件`);
      return;
    }
    if (files.length > remaining) {
      toast(`每条消息最多上传 ${MAX_ATTACHMENTS} 个附件，已保留前 ${remaining} 个`);
    }
    const accepted = files.slice(0, remaining);
    uploadingRef.current = true;
    setUploading(true);
    const uploaded: ChatAttachment[] = [];
    try {
      for (const file of accepted) {
        try {
          uploaded.push(await attachmentApi.upload(file));
        } catch (error) {
          toast(error instanceof Error ? error.message : `附件上传失败：${file.name}`);
        }
      }
    } finally {
      uploadingRef.current = false;
      setUploading(false);
      if (uploaded.length > 0) setItems((previous) => [...previous, ...uploaded]);
    }
  }, [items.length, toast]);

  /** 从草稿移除一个附件，并尽力撤销服务端待发送记录。 */
  const remove = useCallback((id: string) => {
    setItems((previous) => previous.filter((item) => item.id !== id));
    void attachmentApi.remove(id).catch(() => undefined);
  }, []);

  /** 发送成功后清空草稿（附件已在后端绑定到用户消息，不需要删除）。 */
  const clear = useCallback(() => setItems([]), []);

  /** 把已发送消息中的附件重新加入草稿：用于在旧文档上手动选片后继续追问。 */
  const addExisting = useCallback((attachment: ChatAttachment) => {
    if (items.some((item) => item.id === attachment.id)) return;
    if (items.length >= MAX_ATTACHMENTS) {
      toast(`每条消息最多上传 ${MAX_ATTACHMENTS} 个附件`);
      return;
    }
    setItems((previous) => [...previous, attachment]);
  }, [items, toast]);

  return { items, uploading, addFiles, addExisting, remove, clear };
}
