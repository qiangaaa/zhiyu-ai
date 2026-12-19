import { useCallback, useEffect, useRef, useState } from "react";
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
  /** 草稿生命周期代号：clear（切应用/新建/发送）后，在途上传结果必须丢弃。 */
  const generationRef = useRef(0);
  /** 供 clear/unmount 清理时读取最新草稿，避免回调闭包拿到旧 items。 */
  const itemsRef = useRef<ChatAttachment[]>(items);
  useEffect(() => {
    itemsRef.current = items;
  }, [items]);

  /** 尽力删除已经上传但不再留在草稿中的待发送附件；已绑定附件后端会拒绝，忽略即可。 */
  const discardPending = useCallback((stale: ChatAttachment[]) => {
    for (const item of stale) void attachmentApi.remove(item.id).catch(() => undefined);
  }, []);

  /** Y12：卸载时作废在途上传并回收当前待发送附件，避免长期占用服务端文件。 */
  useEffect(() => () => {
    generationRef.current += 1;
    const stale = itemsRef.current;
    itemsRef.current = [];
    discardPending(stale);
  }, [discardPending]);

  /** 选择/粘贴的文件逐个上传，成功后按选择顺序追加到草稿；聊天页未绑定拖放入口。 */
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
    const generation = generationRef.current;
    uploadingRef.current = true;
    setUploading(true);
    const uploaded: ChatAttachment[] = [];
    try {
      for (const file of accepted) {
        try {
          const item = await attachmentApi.upload(file);
          if (generationRef.current !== generation) {
            // 上传期间草稿已被清空/切换应用：丢弃结果并尽力回收已经上传的待发送附件。
            void attachmentApi.remove(item.id).catch(() => undefined);
            break;
          }
          uploaded.push(item);
        } catch (error) {
          toast(error instanceof Error ? error.message : `附件上传失败：${file.name}`);
        }
      }
    } finally {
      uploadingRef.current = false;
      setUploading(false);
      if (generationRef.current === generation) {
        if (uploaded.length > 0) setItems((previous) => [...previous, ...uploaded]);
      } else {
        for (const item of uploaded) void attachmentApi.remove(item.id).catch(() => undefined);
      }
    }
  }, [items.length, toast]);

  /** 从草稿移除一个附件，并尽力撤销服务端待发送记录。 */
  const remove = useCallback((id: string) => {
    setItems((previous) => previous.filter((item) => item.id !== id));
    void attachmentApi.remove(id).catch(() => undefined);
  }, []);

  /** N1：发送成功只清本地草稿，不 DELETE 服务端附件（它们即将/已经绑定到消息）。 */
  const clear = useCallback(() => {
    generationRef.current += 1;
    itemsRef.current = [];
    setItems([]);
  }, []);

  /** 真正丢弃草稿（切应用/离开/放弃）时才回收尚未发送的服务端附件。 */
  const discard = useCallback(() => {
    generationRef.current += 1;
    const stale = itemsRef.current;
    itemsRef.current = [];
    setItems([]);
    discardPending(stale);
  }, [discardPending]);

  /** 把已发送消息中的附件重新加入草稿：用于在旧文档上手动选片后继续追问。 */
  const addExisting = useCallback((attachment: ChatAttachment) => {
    if (items.some((item) => item.id === attachment.id)) return;
    if (items.length >= MAX_ATTACHMENTS) {
      toast(`每条消息最多上传 ${MAX_ATTACHMENTS} 个附件`);
      return;
    }
    setItems((previous) => [...previous, attachment]);
  }, [items, toast]);

  return { items, uploading, addFiles, addExisting, remove, clear, discard };
}
