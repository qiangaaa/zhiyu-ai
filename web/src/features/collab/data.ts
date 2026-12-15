/**
 * 协作页前端 mock 数据。
 * 后端 `/api/v1/collab` 接入后，用真实接口替换这一层即可；
 * 注意好友对话与 AI 会话完全独立，不能复用 session/message 数据结构。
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

export interface CollabSharedKb {
  id: string;
  name: string;
  owner: string;
  docs: number;
  permission: string;
  permissionTone: "blue" | "plain" | "green";
}

export const initialFriends: CollabFriend[] = [
  { id: "chen", name: "陈晓", dept: "财务部", employeeNo: "10086", online: true, initials: "陈", tone: "blue" },
  { id: "wang", name: "王敏", dept: "客服部", employeeNo: "10092", online: false, seen: "1 小时前", initials: "王", tone: "green" },
  { id: "li", name: "李然", dept: "产品部", employeeNo: "10105", online: true, initials: "李", tone: "amber" },
  { id: "zhao", name: "赵宁", dept: "运维部", employeeNo: "10211", online: false, seen: "昨天", initials: "赵", tone: "purple" },
  { id: "zhou", name: "周岚", dept: "法务部", employeeNo: "10230", online: true, initials: "周", tone: "rose" },
];

export const initialRequests: CollabFriendRequest[] = [
  { id: "req-sun", name: "孙悦", dept: "客服部", note: "想添加你为好友", initials: "孙", tone: "blue" },
  { id: "req-wu", name: "吴桐", dept: "产品部", note: "想添加你为好友", initials: "吴", tone: "purple" },
];

export const initialSharedKbs: CollabSharedKb[] = [
  { id: "kb-aftersale", name: "售后制度库", owner: "陈晓 授权给你", docs: 24, permission: "可检索与引用", permissionTone: "blue" },
  { id: "kb-travel", name: "差旅与报销制度", owner: "你授权给陈晓", docs: 18, permission: "只读", permissionTone: "plain" },
];

export const initialConversations: CollabConversation[] = [
  {
    id: "c-chen",
    friendId: "chen",
    unread: 0,
    messages: [
      { id: "m1", sender: "them", time: "20:28", text: "10 月报销表的第三行，住宿标准好像超标了。" },
      { id: "m2", sender: "me", time: "20:29", text: "我看了，2 晚超了 200。按《差旅与报销制度》核一下，我给你标出来。", read: true },
      { id: "m3", sender: "them", time: "20:30", file: { name: "10月差旅报销.xlsx", meta: "xlsx · 42 KB" } },
      { id: "m4", sender: "them", time: "20:31", text: "报销表我看过了，第三行有问题。" },
    ],
  },
  {
    id: "c-wang",
    friendId: "wang",
    unread: 2,
    messages: [
      { id: "m11", sender: "me", time: "19:50", text: "客服话术库我更新了两条，你看看。", read: true },
      { id: "m12", sender: "them", time: "19:58", text: "好的，我这边补一下说明" },
    ],
  },
  {
    id: "c-li",
    friendId: "li",
    unread: 0,
    messages: [{ id: "m21", sender: "them", time: "昨天", text: "文档已发你，记得查收" }],
  },
  {
    id: "c-zhao",
    friendId: "zhao",
    unread: 0,
    messages: [{ id: "m31", sender: "them", time: "昨天", text: "服务器时间已校准" }],
  },
  {
    id: "c-zhou",
    friendId: "zhou",
    unread: 0,
    messages: [{ id: "m41", sender: "them", time: "周一", text: "合同条款已确认" }],
  },
];
