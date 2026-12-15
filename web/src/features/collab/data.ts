/**
 * 协作页前端类型。
 * 好友/申请/屏蔽数据来自 `/api/v1/collab`；好友对话仍为后续 M2/M3 范围。
 * 好友对话与 AI 会话是两套数据，不共用 session/message 结构。
 */
export type CollabTone = "blue" | "green" | "amber" | "purple" | "rose";

export interface CollabFriend {
  id: string;
  name: string;
  dept: string;
  employeeNo: string;
  online: boolean;
  seen?: string;
  initials: string;
  tone: CollabTone;
}

export interface CollabMessageFile {
  name: string;
  meta: string;
}

export interface CollabMessage {
  id: string;
  sender: "me" | "them";
  time: string;
  text?: string;
  file?: CollabMessageFile;
  read?: boolean;
}

export interface CollabConversation {
  id: string;
  friendId: string;
  unread: number;
  messages: CollabMessage[];
}

export interface CollabFriendRequest {
  id: string;
  name: string;
  dept: string;
  note: string;
  initials: string;
  tone: CollabTone;
}
