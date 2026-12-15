import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { cn } from "@/lib/utils";
import {
  initialConversations,
  initialFriends,
  initialRequests,
  initialSharedKbs,
  type CollabConversation,
  type CollabFriend,
  type CollabFriendRequest,
  type CollabMessage,
  type CollabTone,
} from "./data";
import "./collab.css";

function toneClass(tone: CollabTone) {
  return `collab-tone-${tone}`;
}

function lastPreview(conversation: CollabConversation) {
  const last = conversation.messages[conversation.messages.length - 1];
  if (!last) return "还没有消息，打个招呼吧";
  return last.file ? `[文件] ${last.file.name}` : last.text ?? "";
}

function lastTime(conversation: CollabConversation) {
  return conversation.messages[conversation.messages.length - 1]?.time ?? "";
}

function nowTime() {
  const now = new Date();
  return `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
}

/**
 * 协作：好友、好友申请、1:1 好友对话。
 * 前端先行版本使用 mock 数据；后端 `/api/v1/collab` 就绪后替换数据层。
 * 好友对话和 AI 会话是两套数据，不共用 session/message。
 */
export function CollabPage() {
  const { conversationId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const toast = useToast();
  const { user } = useAuth();
  const contactsView = location.pathname.startsWith("/collab/contacts");

  const [friends, setFriends] = useState<CollabFriend[]>(initialFriends);
  const [requests, setRequests] = useState<CollabFriendRequest[]>(initialRequests);
  const [conversations, setConversations] = useState<CollabConversation[]>(initialConversations);
  const [activeId, setActiveId] = useState(conversationId || initialConversations[0]?.id || "");
  const [chatQuery, setChatQuery] = useState("");
  const [contactQuery, setContactQuery] = useState("");
  const [addQuery, setAddQuery] = useState("");
  const [contactTab, setContactTab] = useState<"friends" | "requests" | "shared">("friends");
  const [showInfo, setShowInfo] = useState(true);
  const [draft, setDraft] = useState("");
  const [composing, setComposing] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const addInputRef = useRef<HTMLInputElement>(null);

  const me = user?.display_name?.slice(0, 1) || "我";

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

  const openConversation = (id: string) => {
    setActiveId(id);
    setConversations((prev) => prev.map((item) => (item.id === id ? { ...item, unread: 0 } : item)));
    navigate(`/collab/chats/${id}`);
  };

  const startChat = (friendId: string) => {
    let target = conversations.find((item) => item.friendId === friendId);
    if (!target) {
      target = { id: `c-${friendId}`, friendId, unread: 0, messages: [] };
      setConversations((prev) => [target as CollabConversation, ...prev]);
    }
    setActiveId(target.id);
    navigate(`/collab/chats/${target.id}`);
  };

  const acceptRequest = (request: CollabFriendRequest) => {
    setRequests((prev) => prev.filter((item) => item.id !== request.id));
    if (!friends.some((item) => item.name === request.name)) {
      setFriends((prev) => [...prev, {
        id: `friend-${request.id}`,
        name: request.name,
        dept: request.dept,
        employeeNo: "",
        online: false,
        seen: "刚刚",
        initials: request.initials,
        tone: request.tone,
      }]);
    }
    toast(`已添加 ${request.name} 为好友（演示数据）`);
  };

  const ignoreRequest = (request: CollabFriendRequest) => {
    setRequests((prev) => prev.filter((item) => item.id !== request.id));
    toast("已忽略好友申请（演示数据）");
  };

  const sendFriendRequest = () => {
    const q = addQuery.trim();
    if (!q) {
      addInputRef.current?.focus();
      return;
    }
    const existing = friends.find((item) => item.name === q || item.employeeNo === q);
    if (existing) {
      toast(`你和 ${existing.name} 已经是好友`);
      return;
    }
    toast(`已向「${q}」发送好友申请（演示数据）`);
    setAddQuery("");
  };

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

  const onComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !composing && !event.nativeEvent.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  };

  const goContacts = (tab?: "friends" | "requests" | "shared") => {
    if (tab) setContactTab(tab);
    navigate("/collab/contacts");
  };

  return (
    <main className="collab-page">
      <PageHeader
        title="协作"
        description={contactsView ? "好友请求、联系人资料和共享知识库入口。" : "和同事直接聊，也可以把知识库按权限共享给对方。"}
      >
        <Button
          variant="ghost"
          onClick={() => navigate(contactsView ? `/collab/chats/${activeConversation?.id || "c-chen"}` : "/collab/contacts")}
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
            onClick={() => navigate(`/collab/chats/${activeConversation?.id || "c-chen"}`)}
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
                <button type="button" className={cn(contactTab === "shared" && "on")} onClick={() => setContactTab("shared")}>
                  共享给我
                </button>
              </div>
            </div>
            <div className="collab-scroll">
              {contactTab === "friends" && visibleFriends.map((friend) => (
                <button type="button" className="collab-list-item" key={friend.id} onClick={() => startChat(friend.id)}>
                  <span className={cn("collab-avatar", toneClass(friend.tone))}>{friend.initials}</span>
                  <span className="collab-li-main">
                    <span className="collab-li-top">
                      <strong>{friend.name}</strong>
                      {friend.online ? <span className="collab-online-dot" /> : null}
                      <time>{friend.online ? "在线" : friend.seen}</time>
                    </span>
                    <span className="collab-li-bottom">
                      <span>{friend.dept} · {friend.employeeNo || "工号待同步"}</span>
                    </span>
                  </span>
                </button>
              ))}
              {contactTab === "friends" && visibleFriends.length === 0 && <div className="collab-empty">没有匹配的联系人</div>}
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
              {contactTab === "requests" && requests.length === 0 && <div className="collab-empty">没有待处理的好友请求</div>}
              {contactTab === "shared" && initialSharedKbs.map((kb) => (
                <div className="collab-share-row" key={kb.id}>
                  <span className="collab-kb-ico"><Icon name="book" size="sm" /></span>
                  <div className="collab-li-main">
                    <strong>{kb.name}</strong>
                    <span>{kb.owner} · {kb.docs} 文档</span>
                  </div>
                  <span className={cn("collab-chip", kb.permissionTone === "blue" && "blue", kb.permissionTone === "green" && "green")}>
                    {kb.permission}
                  </span>
                </div>
              ))}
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
              {visibleConversations.length === 0 && <div className="collab-empty">没有匹配的会话</div>}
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
                    if (event.key === "Enter") sendFriendRequest();
                  }}
                  placeholder="姓名 / 工号 / 用户名…"
                />
                <Button size="sm" onClick={sendFriendRequest}>搜索</Button>
              </div>
              <div className="collab-fineprint">仅精确工号或姓名前缀匹配，不会列出全部员工（演示数据不会真的发送请求）。</div>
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
            </div>

            <div className="collab-contact-card">
              <h3>共享知识库</h3>
              <p style={{ marginBottom: 4 }}>好友关系不等于知识库权限；共享需要单独授权，可随时收回。</p>
              {initialSharedKbs.map((kb) => (
                <div className="collab-share-row" key={kb.id}>
                  <span className="collab-kb-ico"><Icon name="book" size="sm" /></span>
                  <div className="collab-li-main">
                    <strong>{kb.name}</strong>
                    <span>{kb.owner} · {kb.docs} 文档</span>
                  </div>
                  <span className={cn("collab-chip", kb.permissionTone === "blue" && "blue", kb.permissionTone === "green" && "green")}>
                    {kb.permission}
                  </span>
                </div>
              ))}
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
                  {initialSharedKbs.map((kb) => (
                    <div className="collab-mini-kb" key={kb.id}>
                      <Icon name="book" size="sm" />
                      <div>
                        <strong>{kb.name}</strong>
                        <span>{kb.owner}</span>
                      </div>
                      <span className={cn("collab-chip", kb.permissionTone === "blue" && "blue", kb.permissionTone === "green" && "green")}>
                        {kb.permission}
                      </span>
                    </div>
                  ))}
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
                  <button type="button" className="collab-text-link collab-danger" onClick={() => toast("屏蔽/删除好友将在后端接入后开放（演示）")}>屏蔽对方</button>
                  <button type="button" className="collab-text-link collab-danger" onClick={() => toast("屏蔽/删除好友将在后端接入后开放（演示）")}>删除好友</button>
                </div>
              </aside>
            )}
          </>
        ) : (
          <section className="collab-chat">
            <div className="collab-empty" style={{ paddingTop: 80 }}>选择一个好友开始对话</div>
          </section>
        )}
      </div>
    </main>
  );
}
