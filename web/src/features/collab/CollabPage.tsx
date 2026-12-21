import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { collabApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { CollabBlockItem, CollabFriendRelation, CollabFriendRequestItem, CollabUserBrief } from "@/types";
import type { CollabFriend, CollabFriendRequest, CollabTone } from "./data";
import "./collab.css";

/** 联系人页的左栏页签：主列表与右上角待办卡共用同一套切换语义。 */
type ContactTab = "friends" | "requests" | "outgoing" | "blocked" | "shared";

/** 把协作页头像色值映射为 CSS 类名后缀。 */
function toneClass(tone: CollabTone) {
  return `collab-tone-${tone}`;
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

/** 联系人页空态/加载态的通用展示；child 用于放“去添加”等恢复操作。 */
function EmptyState({ icon, text, children }: { icon: string; text: string; children?: React.ReactNode }) {
  return (
    <div className="collab-empty-state">
      <span className="collab-empty-icon"><Icon name={icon} /></span>
      <p>{text}</p>
      {children}
    </div>
  );
}

/**
 * 协作：好友、好友申请、屏蔽关系与后续好友对话入口。
 * 好友对话和 AI 会话是两套数据；当前后端只开放好友/申请/屏蔽，因此消息页保留明确占位。
 */
export function CollabPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const contactsView = location.pathname.startsWith("/collab/contacts");

  const [friends, setFriends] = useState<CollabFriend[]>([]);
  const [requests, setRequests] = useState<CollabFriendRequest[]>([]);
  const [outgoingRequests, setOutgoingRequests] = useState<CollabFriendRequestItem[]>([]);
  const [blocks, setBlocks] = useState<CollabBlockItem[]>([]);
  const [contactQuery, setContactQuery] = useState("");
  const [addQuery, setAddQuery] = useState("");
  const [searchResults, setSearchResults] = useState<CollabUserBrief[]>([]);
  const [searching, setSearching] = useState(false);
  const [searched, setSearched] = useState(false);
  const [loading, setLoading] = useState(true);
  const [contactTab, setContactTab] = useState<ContactTab>("friends");
  const [moreOpenId, setMoreOpenId] = useState<string | null>(null);
  const addInputRef = useRef<HTMLInputElement>(null);
  const moreMenuRef = useRef<HTMLDivElement>(null);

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
      // 侧栏“协作”角标使用独立的 incoming 汇总查询；接受/拒绝/撤回/发送申请后同步刷新，避免角标停留在旧数量。
      void queryClient.invalidateQueries({ queryKey: ["collab-incoming-requests"] });
    } catch (error: unknown) {
      toast(error instanceof Error ? error.message : "加载好友信息失败");
    } finally {
      setLoading(false);
    }
  }, [queryClient, toast]);

  useEffect(() => { void load(); }, [load]);

  /** 点击 … 外部或按 Esc 时关闭好友操作菜单，保证菜单不会残留遮挡列表。 */
  useEffect(() => {
    if (!moreOpenId) return;
    const closeOnPointerDown = (event: PointerEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(event.target as Node)) {
        setMoreOpenId(null);
      }
    };
    const closeOnKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreOpenId(null);
    };
    document.addEventListener("pointerdown", closeOnPointerDown);
    document.addEventListener("keydown", closeOnKeyDown);
    return () => {
      document.removeEventListener("pointerdown", closeOnPointerDown);
      document.removeEventListener("keydown", closeOnKeyDown);
    };
  }, [moreOpenId]);

  const visibleFriends = useMemo(() => {
    const q = contactQuery.trim().toLowerCase();
    if (!q) return friends;
    return friends.filter((item) => `${item.name} ${item.dept} ${item.employeeNo}`.toLowerCase().includes(q));
  }, [contactQuery, friends]);
  const blockedIds = useMemo(() => new Set(blocks.map((item) => item.user.id)), [blocks]);

  /** 好友行被点击时保持现有诚实行为：后端对话尚未接入，仅提示而不造会话。 */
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

  /** 向搜索结果中的同事发送好友申请，并在成功后刷新待办计数。 */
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

  /** 切换联系人页签并导航到联系人页面；操作菜单随页签切换关闭。 */
  const goContacts = useCallback((tab?: ContactTab) => {
    if (tab) setContactTab(tab);
    setMoreOpenId(null);
    navigate("/collab/contacts");
  }, [navigate]);

  /** 从任一位置进入“添加好友”搜索框，复用联系人页的现有搜索逻辑。 */
  const focusAddFriend = () => {
    goContacts("friends");
    setMoreOpenId(null);
    setTimeout(() => addInputRef.current?.focus(), 0);
  };

  /** 关闭好友操作菜单后执行具体动作，避免确认框取消时菜单还悬在列表上。 */
  const runFriendAction = (friend: CollabFriend, action: "block" | "unblock" | "remove") => {
    setMoreOpenId(null);
    if (action === "block") void blockFriend(friend);
    else if (action === "unblock") void unblockFriend({ id: friend.id, display_name: friend.name });
    else void removeFriend(friend);
  };

  /** 左侧关系导航：与联系人群组联动，不把用户自己的头像放进协作栏。 */
  const renderNav = (active: "messages" | ContactTab) => (
    <aside className="collab-card collab-nav-card">
      <div className="collab-nav-kicker"><span className="collab-nav-ring"><Icon name="users" size="sm" /></span>关系导航</div>
      <p className="collab-nav-sub">把同事变成可以安心协作的伙伴，从一个请求开始。</p>
      <button type="button" className={cn("collab-nav-btn", active === "messages" && "is-on")} onClick={() => navigate("/collab/chats")}>
        <Icon name="message" size="sm" />消息中心<span className="collab-nav-n">0</span>
      </button>
      <button type="button" className={cn("collab-nav-btn", active === "friends" && "is-on")} onClick={() => goContacts("friends")}>
        <Icon name="users" size="sm" />我的联系人<span className="collab-nav-n">{friends.length}</span>
      </button>
      <button type="button" className={cn("collab-nav-btn", active === "requests" && "is-on")} onClick={() => goContacts("requests")}>
        <Icon name="user" size="sm" />好友请求
        {requests.length > 0 ? <span className="collab-nav-n is-alert">{requests.length}</span> : <span className="collab-nav-n">0</span>}
      </button>
      <div className="collab-nav-rule" />
      <div className="collab-nav-label">我的关系</div>
      <button type="button" className={cn("collab-nav-btn", active === "outgoing" && "is-on")} onClick={() => goContacts("outgoing")}>
        <Icon name="send" size="sm" />我发出的<span className="collab-nav-n">{outgoingRequests.length}</span>
      </button>
      <button type="button" className={cn("collab-nav-btn", active === "blocked" && "is-on")} onClick={() => goContacts("blocked")}>
        <Icon name="shield" size="sm" />已屏蔽<span className="collab-nav-n">{blocks.length}</span>
      </button>
      <button type="button" className={cn("collab-nav-btn is-soon", active === "shared" && "is-on")} onClick={() => goContacts("shared")}>
        <Icon name="book" size="sm" />共享给我<span className="collab-nav-n">即将开放</span>
      </button>
      <div className="collab-nav-foot">
        <div><Icon name="lock" size="sm" />内网私密协作</div>
        <p>好友关系不等于知识库权限；共享需要单独授权，可随时收回。</p>
      </div>
    </aside>
  );

  /** 页头：协作页与消息占位页共用外壳，保持返回联系人和添加好友入口。 */
  const renderHero = (chat: boolean) => (
    <header className="collab-hero">
      <div>
        <div className="collab-eyebrow"><span className="collab-eyebrow-line" /><span>{chat ? "MESSAGE CENTER" : "COLLABORATION SPACE"}</span></div>
        <h1>{chat ? "消息" : "协作"}<span className="collab-hero-soft">{chat ? "好友对话，即将开放" : "让对的人，更容易遇见"}</span></h1>
        <p>{chat ? "好友对话将在后续版本开放；当前可在联系人页管理好友和好友申请。" : "找到同事、建立连接，在信任的基础上分享知识。"}</p>
      </div>
      <div className="collab-hero-actions">
        <button type="button" className="collab-btn is-glass" onClick={() => navigate(chat ? "/collab/contacts" : "/collab/chats")}>
          <Icon name={chat ? "users" : "message"} size="sm" />{chat ? "联系人" : "消息"}<span className="collab-btn-mini">0</span>
        </button>
        <button type="button" className="collab-btn is-primary" onClick={focusAddFriend}><Icon name="plus" size="sm" />添加好友</button>
      </div>
    </header>
  );

  /** 消息页的视觉占位：不把尚未接入的后端伪装成可发送的会话。 */
  if (!contactsView) {
    return (
      <main className="collab-page collab-page-chat">
        {renderHero(true)}
        <div className="collab-workspace collab-workspace-chat">
          {renderNav("messages")}
          <section className="collab-card collab-chat-coming">
            <span className="collab-chat-coming-icon"><Icon name="message" /></span>
            <h2>好友对话将在后续版本开放</h2>
            <p>现在可以先在联系人页搜索同事、发送好友申请并管理好友关系；对话功能上线后，这里会展示你和好友的消息。</p>
            <button type="button" className="collab-btn is-primary" onClick={() => goContacts("friends")}><Icon name="users" size="sm" />去联系人</button>
          </section>
        </div>
      </main>
    );
  }

  const mainTitle = contactTab === "friends" ? "我的联系人"
    : contactTab === "requests" ? "好友请求"
      : contactTab === "outgoing" ? "我发出的申请"
        : contactTab === "blocked" ? "已屏蔽" : "共享给我";
  const mainDesc = contactTab === "friends" ? "你们已经是好友；点击条目即可查看好友对话入口。"
    : contactTab === "requests" ? "对方发来的好友申请，可在这里接受或拒绝。"
      : contactTab === "outgoing" ? "已发出、仍在等待对方处理的好友申请。"
        : contactTab === "blocked" ? "被屏蔽的人无法向你发送好友申请或消息，可随时解除屏蔽。"
          : "共享知识库功能将在后续接入；可先进入知识库共享管理。";

  return (
    <main className="collab-page">
      {renderHero(false)}
      <div className="collab-workspace">
        {renderNav(contactTab)}
        <section className="collab-content">
          <div className="collab-stats">
            <button type="button" className="collab-stat" onClick={() => goContacts("friends")}>
              <span className="collab-stat-icon"><Icon name="users" size="sm" /></span>
              <span><strong>{friends.length}</strong><small>位好友</small></span>
              <em>已经连接</em>
            </button>
            <button type="button" className="collab-stat" onClick={() => goContacts("requests")}>
              <span className="collab-stat-icon"><Icon name="message" size="sm" /></span>
              <span><strong>{requests.length}</strong><small>条待处理请求</small></span>
              <em>{requests.length ? "等你回应" : "全部处理完毕"}</em>
            </button>
            <button type="button" className="collab-stat" onClick={() => goContacts("outgoing")}>
              <span className="collab-stat-icon"><Icon name="send" size="sm" /></span>
              <span><strong>{outgoingRequests.length}</strong><small>条已发出申请</small></span>
              <em>{outgoingRequests.length ? "等待回应" : "暂无待回应"}</em>
            </button>
          </div>

          <div className="collab-grid">
            <article className="collab-card collab-list-card">
              <div className="collab-card-head">
                <span className="collab-card-ico"><Icon name={contactTab === "friends" ? "users" : contactTab === "requests" ? "message" : contactTab === "outgoing" ? "send" : contactTab === "blocked" ? "shield" : "book"} size="sm" /></span>
                <div className="collab-card-title">
                  <h2>{mainTitle} <span className="collab-chip">{contactTab === "friends" ? `${friends.length} 位好友` : contactTab === "requests" ? `${requests.length} 条待处理` : contactTab === "outgoing" ? `${outgoingRequests.length} 条等待中` : contactTab === "blocked" ? `${blocks.length} 人` : "即将开放"}</span></h2>
                  <p>{mainDesc}</p>
                </div>
              </div>

              {contactTab === "friends" && (
                <>
                  <label className="collab-search-box"><Icon name="search" size="sm" /><input value={contactQuery} onChange={(event) => setContactQuery(event.target.value)} placeholder="搜索姓名、部门、工号" aria-label="搜索好友" /><span className="collab-kbd">⌘ K</span></label>
                  <div className="collab-friend-list">
                    {loading && <EmptyState icon="users" text="正在同步好友…" />}
                    {!loading && visibleFriends.length === 0 && (
                      <EmptyState icon="users" text={contactQuery.trim() ? "没有匹配的联系人" : "还没有好友，搜索同事开始添加"}>
                        {!contactQuery.trim() && <button type="button" className="collab-link-btn" onClick={focusAddFriend}>去搜索同事 <Icon name="arrow" size="sm" /></button>}
                      </EmptyState>
                    )}
                    {!loading && visibleFriends.map((friend) => {
                      const blocked = blockedIds.has(friend.id);
                      const menuOpen = moreOpenId === friend.id;
                      return (
                        <div className={cn("collab-friend-row", blocked && "is-blocked", menuOpen && "is-menu-open")} key={friend.id}>
                          <button type="button" className="collab-friend-open" onClick={() => startChat(friend.id)} title={blocked ? "该好友已被屏蔽" : "点击查看好友对话入口"}>
                            <span className={cn("collab-avatar", toneClass(friend.tone))}>{friend.initials}</span>
                            <span className="collab-friend-main">
                              <span className="collab-friend-name"><strong>{friend.name}</strong><em>{friend.dept}</em></span>
                              <span className="collab-friend-preview">
                                {blocked ? "已屏蔽 · 解除屏蔽后可恢复联系" : `${friend.employeeNo ? `工号 ${friend.employeeNo}` : "工号待同步"} · ${friend.online ? "在线" : "点击条目查看对话入口"}`}
                              </span>
                            </span>
                          </button>
                          <div className="collab-friend-side" ref={menuOpen ? moreMenuRef : undefined}>
                            <time>{blocked ? "已屏蔽" : friend.online ? "在线" : friend.seen || "好友"}</time>
                            <button
                              type="button"
                              className="collab-more-btn"
                              aria-label={`更多操作：${friend.name}`}
                              aria-haspopup="menu"
                              aria-expanded={menuOpen}
                              onClick={() => setMoreOpenId((prev) => (prev === friend.id ? null : friend.id))}
                            >
                              <Icon name="more" size="sm" />
                            </button>
                            {menuOpen && (
                              <div className="collab-friend-menu" role="menu" aria-label={`${friend.name} 的好友操作`}>
                                {blocked ? (
                                  <button type="button" role="menuitem" onClick={() => runFriendAction(friend, "unblock")}><Icon name="shield" size="sm" />解除屏蔽</button>
                                ) : (
                                  <button type="button" role="menuitem" onClick={() => runFriendAction(friend, "block")}><Icon name="shield" size="sm" />屏蔽</button>
                                )}
                                <span className="collab-menu-rule" />
                                <button type="button" role="menuitem" className="is-danger" onClick={() => runFriendAction(friend, "remove")}><Icon name="trash" size="sm" />删除好友</button>
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })}
                    {!loading && visibleFriends.length > 0 && (
                      <button type="button" className="collab-add-more" onClick={focusAddFriend}>
                        <span className="collab-add-more-plus"><Icon name="plus" size="sm" /></span>
                        <span><strong>认识更多同事</strong><small>在右侧搜索姓名、工号或用户名，发送一个好友请求。</small></span>
                      </button>
                    )}
                  </div>
                  <div className="collab-list-foot"><Icon name="lock" size="sm" />只有好友才能发起对话；被屏蔽后不能继续发送请求或消息。</div>
                </>
              )}

              {contactTab === "requests" && (
                <div className="collab-tab-list">
                  {loading && <EmptyState icon="message" text="正在同步好友请求…" />}
                  {!loading && requests.length === 0 && <EmptyState icon="message" text="没有待处理的好友请求" />}
                  {!loading && requests.map((request) => (
                    <div className="collab-person-row" key={request.id}>
                      <span className={cn("collab-avatar collab-avatar-sm", toneClass(request.tone))}>{request.initials}</span>
                      <div className="collab-person-main"><strong>{request.name}</strong><span>{request.dept} · {request.note}</span></div>
                      <div className="collab-row-actions">
                        <button type="button" className="collab-mini-btn is-primary" onClick={() => void acceptRequest(request)}>接受</button>
                        <button type="button" className="collab-mini-btn" onClick={() => void ignoreRequest(request)}>忽略</button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {contactTab === "outgoing" && (
                <div className="collab-tab-list">
                  {loading && <EmptyState icon="send" text="正在同步已发出的申请…" />}
                  {!loading && outgoingRequests.length === 0 && <EmptyState icon="send" text="没有已发出、等待处理的好友申请" />}
                  {!loading && outgoingRequests.map((item) => (
                    <div className="collab-person-row" key={item.id}>
                      <span className={cn("collab-avatar collab-avatar-sm", toneClass(toneFor(item.to_user.id)))}>{initialsOf(item.to_user.display_name)}</span>
                      <div className="collab-person-main"><strong>{item.to_user.display_name}</strong><span>{item.to_user.department || "未填写部门"} · 已发送，等待对方处理</span></div>
                      <div className="collab-row-actions"><button type="button" className="collab-mini-btn" onClick={() => void cancelRequest(item)}>撤回</button></div>
                    </div>
                  ))}
                </div>
              )}

              {contactTab === "blocked" && (
                <div className="collab-tab-list">
                  {loading && <EmptyState icon="shield" text="正在同步屏蔽列表…" />}
                  {!loading && blocks.length === 0 && <EmptyState icon="shield" text="还没有屏蔽任何用户" />}
                  {!loading && blocks.map((item) => (
                    <div className="collab-person-row" key={item.id}>
                      <span className={cn("collab-avatar collab-avatar-sm", toneClass(toneFor(item.user.id)))}>{initialsOf(item.user.display_name)}</span>
                      <div className="collab-person-main"><strong>{item.user.display_name}</strong><span>{item.user.department || "未填写部门"} · 已屏蔽</span></div>
                      <div className="collab-row-actions"><button type="button" className="collab-mini-btn" onClick={() => void unblockFriend(item.user)}>解除屏蔽</button></div>
                    </div>
                  ))}
                </div>
              )}

              {contactTab === "shared" && (
                <div className="collab-tab-list">
                  <EmptyState icon="book" text="共享知识库功能将在后续接入">
                    <button type="button" className="collab-link-btn" onClick={() => navigate("/studio/kb")}>进入知识库共享管理 <Icon name="arrow" size="sm" /></button>
                  </EmptyState>
                </div>
              )}
            </article>

            <div className="collab-side-stack">
              <article className="collab-card collab-add-card">
                <div className="collab-card-head">
                  <span className="collab-card-ico"><Icon name="user" size="sm" /></span>
                  <div className="collab-card-title"><h2>添加好友 <span className="collab-chip">发现同事</span></h2><p>输入对方姓名、工号或用户名发送申请，同意后就能直接对话。</p></div>
                </div>
                <div className="collab-addbox">
                  <input ref={addInputRef} value={addQuery} onChange={(event) => setAddQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.nativeEvent.isComposing) void searchUsers(); }} placeholder="姓名 / 工号 / 用户名…" aria-label="搜索要添加的同事" />
                  <button type="button" className="collab-mini-btn is-primary" onClick={() => void searchUsers()} disabled={searching}>{searching ? "搜索中…" : "搜索"}</button>
                </div>
                {searching && <div className="collab-inline-note">正在查找同事…</div>}
                {!searching && searched && searchResults.length === 0 && <div className="collab-inline-note">没有找到匹配的同事，请尝试更精确的工号或姓名前缀。</div>}
                {searchResults.length > 0 && (
                  <div className="collab-search-results">
                    {searchResults.map((result) => (
                      <div className="collab-person-row" key={result.id}>
                        <span className="collab-avatar collab-avatar-sm">{initialsOf(result.display_name)}</span>
                        <div className="collab-person-main"><strong>{result.display_name}</strong><span>{result.department || "未填写部门"}{result.employee_no ? ` · ${result.employee_no}` : ""}</span></div>
                        <button type="button" className="collab-mini-btn is-primary" onClick={() => void addFriend(result)}>申请</button>
                      </div>
                    ))}
                  </div>
                )}
                <div className="collab-fineprint"><Icon name="search" size="sm" />按工号精确、用户名精确或姓名前缀匹配，不会列出全部员工。</div>
              </article>

              <article className="collab-card collab-requests-card">
                <div className="collab-card-head">
                  <span className="collab-card-ico"><Icon name="message" size="sm" /></span>
                  <div className="collab-card-title"><h2>好友请求 <span className="collab-chip">{requests.length} 条待处理</span></h2><p>收到的请求会在这里等你回应。</p></div>
                </div>
                {requests.length === 0 ? <div className="collab-empty-line"><span><Icon name="check" size="sm" /></span>眼下没有需要处理的请求</div> : (
                  <div className="collab-side-requests">
                    {requests.map((request) => (
                      <div className="collab-side-person" key={request.id}>
                        <span className={cn("collab-avatar collab-avatar-sm", toneClass(request.tone))}>{request.initials}</span>
                        <div className="collab-person-main"><strong>{request.name}</strong><span>{request.dept} · {request.note}</span></div>
                        <div className="collab-row-actions">
                          <button type="button" className="collab-mini-btn is-primary" onClick={() => void acceptRequest(request)}>接受</button>
                          <button type="button" className="collab-mini-btn" onClick={() => void ignoreRequest(request)}>忽略</button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                {outgoingRequests.length > 0 && (
                  <>
                    <div className="collab-out-title">我发出的申请 · {outgoingRequests.length}</div>
                    {outgoingRequests.slice(0, 2).map((item) => (
                      <div className="collab-outgoing-row" key={item.id}>
                        <span className="collab-avatar collab-avatar-sm">{initialsOf(item.to_user.display_name)}</span>
                        <div className="collab-person-main"><strong>{item.to_user.display_name}</strong><span>已发送 · 等待对方处理</span></div>
                        <button type="button" className="collab-mini-btn" onClick={() => void cancelRequest(item)}>撤回</button>
                      </div>
                    ))}
                  </>
                )}
              </article>

              <article className="collab-card collab-share-card">
                <span className="collab-card-ico"><Icon name="book" size="sm" /></span>
                <div className="collab-card-title">
                  <h2>共享知识库 <span className="collab-chip">独立授权</span></h2>
                  <p>分享好的资料，让协作更高效。好友关系不等于知识库权限，共享可随时收回。</p>
                  <button type="button" className="collab-text-link" onClick={() => navigate("/studio/kb")}>进入知识库共享管理 <Icon name="arrow" size="sm" /></button>
                </div>
              </article>
            </div>
          </div>

          <div className="collab-privacy">
            <span className="collab-privacy-icon"><Icon name="shield" size="sm" /></span>
            <div><strong>隐私说明</strong><p>好友之间才能发消息；管理员不会通过后台读取私聊内容，好友变更（添加 / 删除 / 屏蔽）会写入审计日志。</p></div>
            <span className="collab-privacy-state">仅保存在本地内网</span>
          </div>
        </section>
      </div>
    </main>
  );
}
