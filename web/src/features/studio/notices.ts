import type { SystemNoticeCategory } from "@/types";

export const NOTICE_CATEGORY_LABEL: Record<SystemNoticeCategory, string> = {
  update: "版本更新",
  maintenance: "维护通知",
  info: "系统提示",
};

export const NOTICE_CATEGORY_BADGE: Record<SystemNoticeCategory, string> = {
  update: "",
  maintenance: "amber",
  info: "green",
};

export const NOTICE_CATEGORIES: { value: SystemNoticeCategory; label: string }[] = [
  { value: "update", label: "版本更新" },
  { value: "maintenance", label: "维护通知" },
  { value: "info", label: "系统提示" },
];
