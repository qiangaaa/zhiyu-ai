import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { collabApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { CollabBlockItem, CollabFriendRelation, CollabFriendRequestItem, CollabUserBrief } from "@/types";
import {
  type CollabConversation,
  type CollabFriend,
  type CollabFriendRequest,
  type CollabMessage,
  type CollabTone,
} from "./data";
import "./collab.css";

/** 把协作页头像色值映射为 CSS 类名后缀。 */
function toneClass(tone: CollabTone) {
  return `collab-tone-${tone}`;
}

/** 提取会话最后一条消息的摘要文本。 */
function lastPreview(conversation: CollabConversation) {
  const last = conversation.messages[conversation.messages.length - 1];
  if (!last) return "还没有消息，打个招呼吧";
  return last.file ? `[文件] ${last.file.name}` : last.text ?? "";
}

/** 提取会话最后一条消息的时间。 */
function lastTime(conversation: CollabConversation) {
  return conversation.messages[conversation.messages.length - 1]?.time ?? "";
}

/** 返回本地当前时间，格式 HH:mm。 */
function nowTime() {
  const now = new Date();
  return `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
}

const TONES: CollabTone[] = ["blue", "green", "amber", "purple", "rose"];

/** 根据用户 ID 稳定分配一个头像色。 */
function toneFor(seed: string): CollabTone {
  let total = 0;
  for (const char of seed) total += char.charCodeAt(0);
  return TONES[total % TONES.length];
}

/** 取姓名第一个字符作为头像文字。 */
function initialsOf(name: string) {
  return name.trim().slice(0, 1) || "?";
}

/** 把 API 好友关系转换为联系人页展示模型。 */
function toCollabFriend(relation: CollabFriendRelation): CollabFriend {
  const name = relation.user.display_name;
  return {
    id: relation.user.id,
    name,
    dept: relation.user.department || "未填写部门",
    employeeNo: relation.user.employee_no || "",
    online: false,
    seen: "好友",
    initials: initialsOf(name),
    tone: toneFor(relation.user.id),
  };
}

/** 把 API 好友申请转换为好友请求页展示模型。 */
function toCollabRequest(item: CollabFriendRequestItem): CollabFriendRequest {
  const name = item.from_user.display_name;
  return {
    id: item.id,
    name,
    dept: item.from_user.department || "未填写部门",
    note: item.message || "想添加你为好友",
    initials: initialsOf(name),
    tone: toneFor(item.from_user.id),
  };
}

/**
 * 协作：好友、好友申请、1:1 好友对话。
 * 好友对话和 AI 会话是两套数据，不共用 session/message。
 */
export function CollabPage() {
  const { conversationId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const toast = useToast();
  const { user } = useAuth();
  const contactsView = location.pathname.startsWith("/collab/contacts");

  const [friends, setFriends] = useState<CollabFriend[]>([]);
  const [requests, setRequests] = useState<CollabFriendRequest[]>([]);
  const [outgoingRequests, setOutgoingRequests] = useState<CollabFriendRequestItem[]>([]);
  const [blocks, setBlocks] = useState<CollabBlockItem[]>([]);
  const [conversations, setConversations] = useState<CollabConversation[]>([]);
  const [activeId, setActiveId] = useState(conversationId || "");
  const [chatQuery, setChatQuery] = useState("");
  const [contactQuery, setContactQuery] = useState("");
  const [addQuery, setAddQuery] = useState("");
  const [searchResults, setSearchResults] = useState<CollabUserBrief[]>([]);
  const [searching, setSearching] = useState(false);
  const [searched, setSearched] = useState(false);
  const [loading, setLoading] = useState(true);
  const [contactTab, setContactTab] = useState<"friends" | "requests" | "blocked" | "shared">("friends");
  const [showInfo, setShowInfo] = useState(true);
  const [draft, setDraft] = useState("");
  const [composing, setComposing] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const addInputRef = useRef<HTMLInputElement>(null);

  const me = user?.display_name?.slice(0, 1) || "我";

  /** 加载好友、收到/发出申请与屏蔽列表，并刷新页面状态。 */
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [friendRows, incoming, outgoing, blockRows] = await Promise.all([
        collabApi.friends(),
        collabApi.listFriendRequests("incoming"),
        collabApi.listFriendRequests("outgoing"),
        collabApi.blocks(),
      ]);
      setFriends(friendRows.map(toCollabFriend));
      setRequests(incoming.map(toCollabRequest));
      setOutgoingRequests(outgoing);
      setBlocks(blockRows);
    } catch (error: unknown) {
      toast(error instanceof Error ? error.message : "加载好友信息失败");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    if (!conversationId) return;
    setActiveId(conversationId);
    setConversations((prev) => prev.map((item) => (
      item.id === conversationId && item.unread ? { ...item, unread: 0 } : item
    )));
  }, [conversationId]);

  const activeConversation = conversations.find((item) => item.id === activeId) ?? conversations[0];
  const activeFriend = friends.find((item) => item.id === activeConversation?.friendId);

  const activeMessageCount = activeConversation?.messages.length ?? 0;
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [activeId, activeMessageCount]);

  const visibleConversations = useMemo(() => {
    const q = chatQuery.trim().toLowerCase();
    if (!q) return conversations;
    return conversations.filter((item) => {
      const friend = friends.find((f) => f.id === item.friendId);
      return [friend?.name, friend?.dept, lastPreview(item)].some((text) => (text ?? "").toLowerCase().includes(q));
    });
  }, [chatQuery, conversations, friends]);

  const visibleFriends = useMemo(() => {
    const q = contactQuery.trim().toLowerCase();
    if (!q) return friends;
    return friends.filter((item) => `${item.name} ${item.dept} ${item.employeeNo}`.toLowerCase().includes(q));
  }, [contactQuery, friends]);
  const blockedIds = useMemo(() => new Set(blocks.map((item) => item.user.id)), [blocks]);

  /** 切换当前会话并清除未读（好友对话后端接入后使用）。 */
  const openConversation = (id: string) => {
    setActiveId(id);
    setConversations((prev) => prev.map((item) => (item.id === id ? { ...item, unread: 0 } : item)));
    navigate(`/collab/chats/${id}`);
  };

  /** 好友对话暂未接入时提示用户，不创建假的会话数据。 */
  const startChat = (friendId: string) => {
    void friendId;
    toast("好友对话将在后续版本开放");
  };

  /** 接受好友申请并刷新好友/申请列表。 */
  const acceptRequest = async (request: CollabFriendRequest) => {
    try {
      await collabApi.acceptFriendRequest(request.id);
      toast(`已添加 ${request.name} 为好友`);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "接受好友申请失败");
    }
  };

  /** 拒绝好友申请并刷新好友/申请列表。 */
  const ignoreRequest = async (request: CollabFriendRequest) => {
    try {
      await collabApi.rejectFriendRequest(request.id);
      toast("已拒绝好友申请");
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "拒绝好友申请失败");
    }
  };

  /** 撤回自己发出的好友申请并刷新列表。 */
  const cancelRequest = async (request: CollabFriendRequestItem) => {
    try {
      await collabApi.cancelFriendRequest(request.id);
      toast("已撤回好友申请");
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "撤回好友申请失败");
    }
  };

  /** 按输入关键词搜索可添加的同事。 */
  const searchUsers = async () => {
    const q = addQuery.trim();
    if (!q) {
      addInputRef.current?.focus();
      return;
    }
    setSearching(true);
    setSearched(true);
    try {
      setSearchResults(await collabApi.searchUsers(q));
    } catch (error) {
      setSearchResults([]);
      toast(error instanceof Error ? error.message : "搜索用户失败");
    } finally {
      setSearching(false);
    }
  };

  /** 向搜索结果中的同事发送好友申请。 */
  const addFriend = async (target: CollabUserBrief) => {
    try {
      await collabApi.sendFriendRequest(target.id);
      toast(`已向 ${target.display_name} 发送好友申请`);
      setSearchResults((prev) => prev.filter((item) => item.id !== target.id));
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "发送好友申请失败");
    }
  };

  /** 确认后屏蔽好友，并刷新好友与屏蔽列表。 */
  const blockFriend = async (friend: CollabFriend) => {
    if (!window.confirm(`屏蔽 ${friend.name} 后，对方不能再向你发送好友申请或消息，确定屏蔽吗？`)) return;
    try {
      await collabApi.blockUser(friend.id);
      toast(`已屏蔽 ${friend.name}`);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "屏蔽好友失败");
    }
  };

  /** 解除对指定用户的屏蔽并刷新列表。 */
  const unblockFriend = async (user: Pick<CollabUserBrief, "id" | "display_name">) => {
    try {
      await collabApi.unblockUser(user.id);
      toast(`已解除对 ${user.display_name} 的屏蔽`);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "解除屏蔽失败");
    }
  };

  /** 确认后删除好友关系并刷新好友列表。 */
  const removeFriend = async (friend: CollabFriend) => {
    if (!window.confirm(`确定删除好友 ${friend.name} 吗？`)) return;
    try {
      await collabApi.deleteFriend(friend.id);
      toast(`已删除好友 ${friend.name}`);
      await load();
    } catch (error) {
      toast(error instanceof Error ? error.message : "删除好友失败");
    }
  };

  /** 向当前会话追加本地消息（好友对话后端接入后的临时兼容路径）。 */
  const sendMessage = () => {
    const text = draft.trim();
    if (!text || !activeConversation) return;
    const message: CollabMessage = {
      id: `local-${Date.now()}`,
      sender: "me",
      time: nowTime(),
      text,
      read: false,
    };
    const targetId = activeConversation.id;
    setConversations((prev) => prev.map((item) => (
      item.id === targetId
        ? { ...item, unread: 0, messages: [...item.messages, message] }
        : item
    )));
    setDraft("");
  };

  /** 输入法组合态不发送，Enter 发送、Shift+Enter 换行。 */
  const onComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !composing && !event.nativeEvent.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  };

  /** 切换联系人页签并导航到联系人页面。 */
  const goContacts = (tab?: "friends" | "requests" | "shared") => {
    if (tab) setContactTab(tab);
    navigate("/collab/contacts");
  };

  return (
    <main className="collab-page">
      <PageHeader
        title="协作"
        description={contactsView ? "搜索同事、发送好友申请，并处理收到或发出的好友请求。" : "好友对话将在后续版本开放；当前可以管理好友和好友申请。"}
      >
        <Button
          variant="ghost"
          onClick={() => navigate(contactsView ? "/collab/chats" : "/collab/contacts")}
        >
          <Icon name={contactsView ? "message" : "users"} size="sm" />
          {contactsView ? "消息" : "联系人"}
        </Button>
        <Button
          onClick={() => {
            if (!contactsView) navigate("/collab/contacts");
            setContactTab("friends");
            setTimeout(() => addInputRef.current?.focus(), 0);
          }}
        >
          <Icon name="plus" size="sm" />添加好友
        </Button>
      </PageHeader>

      <div className={cn(
        "collab-im",
        contactsView ? "contacts" : "chat",
        !contactsView && !showInfo && "hide-info",
      )}>
        <aside className="collab-rail">
          <button
            type="button"
            title="消息"
            className={cn("collab-rail-btn", !contactsView && "active")}
            onClick={() => navigate("/collab/chats")}
          >
            <Icon name="message" />
          </button>
          <button
            type="button"
            title="联系人"
            className={cn("collab-rail-btn", contactsView && contactTab === "friends" && "active")}
            onClick={() => goContacts("friends")}
          >
            <Icon name="users" />
          </button>
          <button
            type="button"
            title="好友请求"
            className={cn("collab-rail-btn", contactsView && contactTab === "requests" && "active")}
            onClick={() => goContacts("requests")}
          >
            <Icon name="user" />
            {requests.length > 0 && <span className="collab-rail-badge">{requests.length}</span>}
          </button>
          <span className="collab-rail-line" />
          <button
            type="button"
            title="共享知识库"
            className={cn("collab-rail-btn", contactsView && contactTab === "shared" && "active")}
            onClick={() => goContacts("shared")}
          >
            <Icon name="book" />
          </button>
          <span className="collab-me">{me}</span>
        </aside>

        {contactsView ? (
          <section className="collab-col">
            <div className="collab-col-head">
              <div className="collab-col-title"><h2>联系人</h2><span>{friends.length} 位好友</span></div>
              <div className="collab-search">
                <Icon name="search" size="sm" />
                <input
                  value={contactQuery}
                  onChange={(event) => setContactQuery(event.target.value)}
                  placeholder="搜索姓名、部门、工号"
                />
              </div>
              <div className="collab-tabs">
                <button type="button" className={cn(contactTab === "friends" && "on")} onClick={() => setContactTab("friends")}>
                  好友
                </button>
                <button type="button" className={cn(contactTab === "requests" && "on")} onClick={() => setContactTab("requests")}>
                  好友请求{requests.length > 0 && <b>{requests.length}</b>}
                </button>
                <button type="button" className={cn(contactTab === "blocked" && "on")} onClick={() => setContactTab("blocked")}>
                  已屏蔽{blocks.length > 0 && <b>{blocks.length}</b>}
                </button>
                <button type="button" className={cn(contactTab === "shared" && "on")} onClick={() => setContactTab("shared")}>
                  共享给我
                </button>
              </div>
            </div>
            <div className="collab-scroll">
              {loading && <div className="collab-empty">加载好友信息…</div>}
              {contactTab === "friends" && visibleFriends.map((friend) => {
                const blocked = blockedIds.has(friend.id);
                return (
                  <div className="collab-friend-row" key={friend.id}>
                    <button type="button" className="collab-list-item" onClick={() => startChat(friend.id)}>
                      <span className={cn("collab-avatar", toneClass(friend.tone))}>{friend.initials}</span>
                      <span className="collab-li-main">
                        <span className="collab-li-top">
                          <strong>{friend.name}</strong>
                          {friend.online ? <span className="collab-online-dot" /> : null}
                          <time>{blocked ? "已屏蔽" : friend.online ? "在线" : friend.seen}</time>
                        </span>
                        <span className="collab-li-bottom">
                          <span>{friend.dept} · {friend.employeeNo || "工号待同步"}</span>
                        </span>
                      </span>
                    </button>
                    <div className="collab-list-actions">
                      {blocked
                        ? <button type="button" className="collab-mini-btn" onClick={() => void unblockFriend({ id: friend.id, display_name: friend.name })}>解除屏蔽</button>
                        : <button type="button" className="collab-mini-btn" onClick={() => void blockFriend(friend)}>屏蔽</button>}
                      <button type="button" className="collab-mini-btn danger" onClick={() => void removeFriend(friend)}>删除</button>
                    </div>
                  </div>
                );
              })}
              {contactTab === "friends" && visibleFriends.length === 0 && (
                <div className="collab-empty">
                  {contactQuery.trim() ? "没有匹配的联系人" : "还没有好友，搜索同事开始添加"}
                </div>
              )}
              {contactTab === "requests" && requests.map((request) => (
                <div className="collab-request-row" key={request.id}>
                  <span className={cn("collab-avatar", toneClass(request.tone))}>{request.initials}</span>
                  <div className="collab-req-main">
                    <strong>{request.name}</strong>
                    <span>{request.dept} · {request.note}</span>
                  </div>
                  <div className="collab-req-actions">
                    <Button size="sm" variant="soft" onClick={() => acceptRequest(request)}>接受</Button>
                    <Button size="sm" variant="ghost" onClick={() => ignoreRequest(request)}>忽略</Button>
                  </div>
                </div>
              ))}
              {contactTab === "requests" && outgoingRequests.length > 0 && <div className="collab-section-title">我发出的申请</div>}
              {contactTab === "requests" && outgoingRequests.map((item) => (
                <div className="collab-request-row" key={item.id}>
                  <span className={cn("collab-avatar", toneClass(toneFor(item.to_user.id)))}>{initialsOf(item.to_user.display_name)}</span>
                  <div className="collab-req-main">
                    <strong>{item.to_user.display_name}</strong>
                    <span>{item.to_user.department || "未填写部门"} · 已发送，等待对方处理</span>
                  </div>
                  <div className="collab-req-actions">
                    <Button size="sm" variant="ghost" onClick={() => void cancelRequest(item)}>撤回</Button>
                  </div>
                </div>
              ))}
              {contactTab === "requests" && requests.length === 0 && outgoingRequests.length === 0 && <div className="collab-empty">没有待处理的好友请求</div>}
              {contactTab === "blocked" && blocks.map((item) => (
                <div className="collab-request-row" key={item.id}>
                  <span className={cn("collab-avatar", toneClass(toneFor(item.user.id)))}>{initialsOf(item.user.display_name)}</span>
                  <div className="collab-req-main">
                    <strong>{item.user.display_name}</strong>
                    <span>{item.user.department || "未填写部门"} · 已屏蔽</span>
                  </div>
                  <div className="collab-req-actions">
                    <Button size="sm" variant="ghost" onClick={() => void unblockFriend(item.user)}>解除屏蔽</Button>
                  </div>
                </div>
              ))}
              {contactTab === "blocked" && blocks.length === 0 && <div className="collab-empty">还没有屏蔽任何用户</div>}
              {contactTab === "shared" && <div className="collab-empty">共享知识库功能将在后续接入</div>}
            </div>
          </section>
        ) : (
          <section className="collab-col">
            <div className="collab-col-head">
              <div className="collab-col-title"><h2>消息</h2><span>{friends.length} 位好友</span></div>
              <div className="collab-search">
                <Icon name="search" size="sm" />
                <input
                  value={chatQuery}
                  onChange={(event) => setChatQuery(event.target.value)}
                  placeholder="搜索联系人或聊天内容"
                />
              </div>
              <div className="collab-tabs">
                <button type="button" className="on">消息</button>
                <button type="button" onClick={() => goContacts("friends")}>联系人</button>
                <button type="button" onClick={() => goContacts("requests")}>
                  好友请求{requests.length > 0 && <b>{requests.length}</b>}
                </button>
              </div>
            </div>
            <div className="collab-scroll">
              {visibleConversations.map((item) => {
                const friend = friends.find((f) => f.id === item.friendId);
                if (!friend) return null;
                return (
                  <button
                    type="button"
                    key={item.id}
                    className={cn("collab-list-item", item.id === activeConversation?.id && "active")}
                    onClick={() => openConversation(item.id)}
                  >
                    <span className={cn("collab-avatar", toneClass(friend.tone))}>{friend.initials}</span>
                    <span className="collab-li-main">
                      <span className="collab-li-top">
                        <strong>{friend.name}</strong>
                        {friend.online ? <span className="collab-online-dot" /> : null}
                        <time>{lastTime(item)}</time>
                      </span>
                      <span className="collab-li-bottom">
                        <span>{lastPreview(item)}</span>
                        {item.unread > 0 && <span className="collab-unread">{item.unread}</span>}
                      </span>
                    </span>
                  </button>
                );
              })}
              {visibleConversations.length === 0 && <div className="collab-empty">好友对话将在后续版本开放</div>}
            </div>
          </section>
        )}

        {contactsView ? (
          <section className="collab-contact-body">
            <div className="collab-contact-card">
              <h3>添加好友</h3>
              <p>输入对方姓名、工号或用户名，发送好友申请；对方同意后就能直接对话。</p>
              <div className="collab-addbox">
                <input
                  ref={addInputRef}
                  className="collab-input"
                  value={addQuery}
                  onChange={(event) => setAddQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.nativeEvent.isComposing) void searchUsers();
                  }}
                  placeholder="姓名 / 工号 / 用户名…"
                />
                <Button size="sm" disabled={searching} onClick={() => void searchUsers()}>搜索</Button>
              </div>
              {searching && <div className="collab-empty" style={{ padding: "12px 0" }}>搜索中…</div>}
              {!searching && searched && searchResults.length === 0 && (
                <div className="collab-empty" style={{ padding: "12px 0" }}>没有找到匹配的同事</div>
              )}
              {searchResults.length > 0 && (
                <div className="collab-search-results">
                  {searchResults.map((result) => (
                    <div className="collab-search-row" key={result.id}>
                      <span className={cn("collab-avatar", toneClass(toneFor(result.id)))}>{initialsOf(result.display_name)}</span>
                      <div className="collab-req-main">
                        <strong>{result.display_name}</strong>
                        <span>{result.department || "未填写部门"}{result.employee_no ? ` · ${result.employee_no}` : ""}</span>
                      </div>
                      <Button size="sm" variant="soft" onClick={() => void addFriend(result)}>申请</Button>
                    </div>
                  ))}
                </div>
              )}
              <div className="collab-fineprint">按工号精确、用户名精确或姓名前缀匹配，不会列出全部员工。</div>
            </div>

            <div className="collab-contact-card">
              <h3>好友请求 {requests.length > 0 && <span className="collab-chip amber">{requests.length} 条待处理</span>}</h3>
              {requests.length === 0 && <div className="collab-empty" style={{ padding: "14px 0" }}>没有待处理的好友请求</div>}
              {requests.map((request) => (
                <div className="collab-request-row" key={request.id}>
                  <span className={cn("collab-avatar", toneClass(request.tone))}>{request.initials}</span>
                  <div className="collab-req-main">
                    <strong>{request.name}</strong>
                    <span>{request.dept} · {request.note}</span>
                  </div>
                  <div className="collab-req-actions">
                    <Button size="sm" variant="soft" onClick={() => acceptRequest(request)}>接受</Button>
                    <Button size="sm" variant="ghost" onClick={() => ignoreRequest(request)}>忽略</Button>
                  </div>
                </div>
              ))}
              {outgoingRequests.length > 0 && <div className="collab-section-title">我发出的申请</div>}
              {outgoingRequests.map((item) => (
                <div className="collab-request-row" key={item.id}>
                  <span className={cn("collab-avatar", toneClass(toneFor(item.to_user.id)))}>{initialsOf(item.to_user.display_name)}</span>
                  <div className="collab-req-main">
                    <strong>{item.to_user.display_name}</strong>
                    <span>{item.to_user.department || "未填写部门"} · 已发送，等待对方处理</span>
                  </div>
                  <div className="collab-req-actions">
                    <Button size="sm" variant="ghost" onClick={() => void cancelRequest(item)}>撤回</Button>
                  </div>
                </div>
              ))}
            </div>

            <div className="collab-contact-card">
              <h3>共享知识库</h3>
              <p style={{ marginBottom: 4 }}>好友关系不等于知识库权限；共享需要单独授权，可随时收回。</p>
              <div className="collab-empty" style={{ padding: "12px 0" }}>共享知识库功能将在后续接入</div>
              <button type="button" className="collab-text-link" onClick={() => navigate("/studio/kb")}>进入知识库共享管理 →</button>
            </div>

            <div className="collab-note">
              <b>隐私说明</b><br />
              好友之间才能发消息；被屏蔽后无法发起请求或发送消息。管理员不会通过后台读取私聊内容，好友变更（添加/删除/屏蔽）会写入审计日志。
            </div>
          </section>
        ) : activeConversation && activeFriend ? (
          <>
            <section className="collab-chat">
              <div className="collab-chat-head">
                <span className={cn("collab-avatar", toneClass(activeFriend.tone))}>{activeFriend.initials}</span>
                <div>
                  <div className="collab-chat-name">
                    {activeFriend.name}
                    {activeFriend.online && <span className="collab-chip green"><span className="collab-dot" />在线</span>}
                  </div>
                  <div className="collab-chat-sub">{activeFriend.dept} · 好友</div>
                </div>
                <div className="collab-chat-actions">
                  <Button size="sm" variant="soft" onClick={() => navigate("/studio/kb")}>
                    <Icon name="book" size="sm" />共享知识库
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setShowInfo((value) => !value)}>
                    {showInfo ? "收起资料" : "资料"}
                  </Button>
                </div>
              </div>

              <div className="collab-chat-body">
                <div className="collab-day">今天</div>
                <div className="collab-sys-note">你和{activeFriend.name}已成为好友，现在可以开始聊天了</div>
                {activeConversation.messages.length === 0 && (
                  <div className="collab-empty">还没有消息，给{activeFriend.name}打个招呼吧</div>
                )}
                {activeConversation.messages.map((message) => (
                  <div className={cn("collab-msg", message.sender === "me" && "me")} key={message.id}>
                    <span className={cn("collab-avatar", "collab-msg-avatar", message.sender === "me" ? "collab-tone-self" : toneClass(activeFriend.tone))}>
                      {message.sender === "me" ? me : activeFriend.initials}
                    </span>
                    <div className="collab-msg-wrap">
                      <div className="collab-msg-meta">{message.time}</div>
                      {message.file ? (
                        <div className="collab-file-msg">
                          <span className="collab-file-ico"><Icon name="file" size="sm" /></span>
                          <div>
                            <strong>{message.file.name}</strong>
                            <span>{message.file.meta}</span>
                          </div>
                        </div>
                      ) : (
                        <div className="collab-bubble">{message.text}</div>
                      )}
                      {message.sender === "me" && message.read && <div className="collab-read">已读</div>}
                    </div>
                  </div>
                ))}
                <div ref={endRef} />
              </div>

              <div className="collab-composer">
                <div className="collab-composer-box">
                  <textarea
                    value={draft}
                    onChange={(event) => setDraft(event.target.value)}
                    onKeyDown={onComposerKeyDown}
                    onCompositionStart={() => setComposing(true)}
                    onCompositionEnd={() => setComposing(false)}
                    placeholder={`给${activeFriend.name}发消息，Enter 发送，Shift+Enter 换行…`}
                    rows={2}
                  />
                  <div className="collab-composer-tools">
                    <button type="button" className="collab-tool-btn" title="发送文件" onClick={() => toast("文件消息将在后端接入后开放（演示）")}>
                      <Icon name="file" size="sm" />
                    </button>
                    <button type="button" className="collab-tool-btn" title="分享知识库" onClick={() => navigate("/studio/kb")}>
                      <Icon name="book" size="sm" />
                    </button>
                    <span className="collab-composer-spacer" />
                    <button type="button" className="collab-send-btn" disabled={!draft.trim()} onClick={sendMessage} title="发送">
                      <Icon name="send" size="sm" />
                    </button>
                  </div>
                </div>
                <div className="collab-hint">消息仅保存在本地内网；好友对话不会进入知识库，也不会用于模型训练。</div>
              </div>
            </section>

            {showInfo && (
              <aside className="collab-info">
                <div className="collab-info-head">
                  <span className={cn("collab-avatar", "collab-bigav", toneClass(activeFriend.tone))}>{activeFriend.initials}</span>
                  <strong>{activeFriend.name}</strong>
                  <div className="collab-info-dept">{activeFriend.dept} · 工号 {activeFriend.employeeNo || "待同步"}</div>
                  <div className="collab-info-chips">
                    {activeFriend.online ? <span className="collab-chip green"><span className="collab-dot" />在线</span> : <span className="collab-chip">离线</span>}
                    <span className="collab-chip">好友</span>
                  </div>
                </div>
                <div className="collab-info-sec">
                  <h4>你与{activeFriend.name}共享的知识库</h4>
                  <div className="collab-empty" style={{ padding: "10px 0" }}>共享知识库功能将在后续接入</div>
                  <button type="button" className="collab-text-link" onClick={() => navigate("/studio/kb")}>管理共享授权 →</button>
                </div>
                <div className="collab-info-sec">
                  <h4>共同好友</h4>
                  <div className="collab-common">
                    {friends.filter((item) => item.id !== activeFriend.id).slice(0, 3).map((item) => (
                      <span className={cn("collab-mini-av", toneClass(item.tone))} key={item.id}>{item.initials}</span>
                    ))}
                    <span className="collab-common-count">{Math.max(friends.length - 1, 0)} 人</span>
                  </div>
                </div>
                <div className="collab-info-sec">
                  <h4>更多</h4>
                  <button type="button" className="collab-text-link">查看历史文件</button>
                  <button
                    type="button"
                    className="collab-text-link collab-danger"
                    onClick={() => blockedIds.has(activeFriend.id) ? void unblockFriend({ id: activeFriend.id, display_name: activeFriend.name }) : void blockFriend(activeFriend)}
                  >
                    {blockedIds.has(activeFriend.id) ? "解除屏蔽" : "屏蔽对方"}
                  </button>
                  <button type="button" className="collab-text-link collab-danger" onClick={() => void removeFriend(activeFriend)}>删除好友</button>
                </div>
              </aside>
            )}
          </>
        ) : (
          <section className="collab-chat">
            <div className="collab-empty" style={{ paddingTop: 80 }}>好友对话将在后续版本开放</div>
          </section>
        )}
      </div>
    </main>
  );
}
