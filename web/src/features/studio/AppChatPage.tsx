import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { MarkdownText } from "@/components/common/MarkdownText";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { assistantApi, sessionApi } from "@/lib/api";
import type { Assistant, ChatMessage, ChatSession, MessageReferenceItem, SseEvent } from "@/types";

/** 应用会话页：顶部「查看历史记录」可切换旧会话，恢复记忆。 */
export function AppChatPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const toast = useToast();
  const { start, abort, streaming } = useSSE();
  const endRef = useRef<HTMLDivElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  // B3 配套：只在用户已接近底部时自动贴底，否则上翻查看历史会被不断拉回。
  const stickRef = useRef(true);

  const [assistant, setAssistant] = useState<Assistant | null>(null);
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [current, setCurrent] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [streamText, setStreamText] = useState("");
  const [streamRefs, setStreamRefs] = useState<MessageReferenceItem[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  // 失败后保留刚才的问题，供「重试」按钮重发（docs/12 §D8）。
  const [failed, setFailed] = useState<string | null>(null);
  // ref 累积，避免 onEvent 闭包拿到旧 state（stale closure）导致回答丢失。
  const textRef = useRef("");
  const refsRef = useRef<MessageReferenceItem[]>([]);

  const loadSessions = useCallback(async () => {
    if (!id) return;
    try { setSessions(await sessionApi.list(id)); }
    catch (error) { toast(error instanceof Error ? error.message : "加载历史失败"); }
  }, [id, toast]);

  useEffect(() => {
    if (!id) return;
    assistantApi.get(id)
      .then(setAssistant)
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载应用失败"));
    void loadSessions();
  }, [id, toast, loadSessions]);

  useEffect(() => {
    if (stickRef.current) endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streamText]);

  // 用户手动滚动时更新「是否贴底」：距底 80px 内算在底部。
  const onThreadScroll = () => {
    const el = threadRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  const openSession = async (session: ChatSession) => {
    setCurrent(session);
    setShowHistory(false);
    try { setMessages(await sessionApi.messages(session.id)); }
    catch (error) { toast(error instanceof Error ? error.message : "加载消息失败"); }
  };

  const newSession = async (): Promise<ChatSession | null> => {
    if (!id) return null;
    if (assistant?.status !== "published") { toast("应用尚未发布"); return null; }
    try {
      const session = await sessionApi.create(id);
      setMessages([]);
      setCurrent(session);
      setShowHistory(false);
      await loadSessions();
      return session;
    } catch (error) { toast(error instanceof Error ? error.message : "创建会话失败"); return null; }
  };

  const send = async (raw?: string) => {
    const content = (raw ?? draft).trim();
    if (!content || streaming) return;
    // B1：无会话时先建会话再发送——Enter 与发送按钮语义对齐，
    // 避免「按了没反应」的静默失败。
    let target = current;
    if (!target) {
      target = await newSession();
      if (!target) return;
    }
    const sessionId = target.id;
    setDraft("");
    setFailed(null);
    textRef.current = "";
    refsRef.current = [];
    setStreamText("");
    setStreamRefs([]);
    setMessages((prev) => [...prev, {
      id: `temp-${Date.now()}`, role: "user", content, reasoning_content: null,
      token_usage: null, is_compacted: false, params_snapshot: null,
      created_at: new Date().toISOString(), references: [],
    }]);
    await start(
      (signal) => sessionApi.chat(sessionId, content, signal),
      {
        onEvent: async (event: SseEvent) => {
          if (event.type === "delta") {
            textRef.current += event.data.content;
            setStreamText(textRef.current);
          } else if (event.type === "reference") {
            refsRef.current = [...refsRef.current, event.data];
            setStreamRefs(refsRef.current);
          } else if (event.type === "error") {
            toast(event.data.message);
            setFailed(content);
          } else if (event.type === "done") {
            // 以服务端落库结果为准回读，避免本地闭包丢内容/引用。
            try {
              setMessages(await sessionApi.messages(sessionId));
            } catch {
              // 回读失败时退化为本地追加，保住已显示内容。
              if (textRef.current) {
                setMessages((prev) => [...prev, {
                  id: event.data.message_id ?? `local-${Date.now()}`,
                  role: "assistant", content: textRef.current,
                  reasoning_content: null, token_usage: event.data.token_usage ?? null,
                  is_compacted: false, params_snapshot: null,
                  created_at: new Date().toISOString(), references: refsRef.current,
                }]);
              }
            }
            setStreamText(""); setStreamRefs([]);
            void loadSessions();
          }
        },
        onError: (message) => { toast(message); setFailed(content); },
      },
    );
  };

  // C4：重试前先移除失败时留下的临时用户消息，避免 UI 短暂出现两条相同问题。
  const retry = () => {
    if (!failed) return;
    setMessages((prev) => prev.filter((m) => !(m.id.startsWith("temp-") && m.content === failed)));
    void send(failed);
  };

  return <main className="chat-main">
    <div className="chat-thread" ref={threadRef} onScroll={onThreadScroll}>
      <div className="chat-welcome">
        <div className="wm-ico"><Icon name="bot" size="lg" logo /></div>
        <h1>{assistant?.name ?? "应用对话"}</h1>
        <p>{current ? current.title : "选择历史会话，或开启一段新对话"}</p>
        <div style={{ display: "flex", gap: 8, justifyContent: "center", marginTop: 12 }}>
          <Button variant="soft" onClick={() => void newSession()}><Icon name="plus" size="sm" />新对话</Button>
          <Button variant="ghost" onClick={() => setShowHistory(true)}><Icon name="book" size="sm" />查看历史记录</Button>
          <Button variant="ghost" onClick={() => navigate("/studio/workspace")}>返回工作室</Button>
        </div>
      </div>
      <div className="chat-conversation">
        {messages.map((m) => <div className={`chat-msg ${m.role === "user" ? "user" : ""}`} key={m.id}>
          <div className="cav">{m.role === "user" ? "知" : <Icon name="bot" size="sm" />}</div>
          <div className="cb">
            {m.role === "user"
              ? <p>{m.content}</p>
              : <MarkdownText text={m.content} />}
            {m.is_compacted && <span className="badge">已压缩</span>}
            {m.references.length > 0 && <div className="source-row">
              {m.references.map((r) => <span className="source-chip" key={r.id}>
                <Icon name="file" size="sm" />{r.filename}{r.page_no ? ` · 第 ${r.page_no} 页` : ""}
              </span>)}
            </div>}
          </div>
        </div>)}
        {(streamText || streamRefs.length > 0) && <div className="chat-msg">
          <div className="cav"><Icon name="bot" size="sm" /></div>
          <div className="cb"><MarkdownText text={streamText} />
            {streamRefs.length > 0 && <div className="source-row">{streamRefs.map((r, i) => (
              <span className="source-chip" key={i}><Icon name="file" size="sm" />{r.filename}{r.page_no ? ` · 第 ${r.page_no} 页` : ""}</span>
            ))}</div>}
          </div>
        </div>}
        {failed && !streaming && <div className="chat-msg">
          <div className="cav"><Icon name="bot" size="sm" /></div>
          <div className="cb">
            <p>刚才的问题没有回答成功。</p>
            <Button variant="soft" size="sm" onClick={retry}><Icon name="spark" size="sm" />重试刚才的问题</Button>
          </div>
        </div>}
        <div ref={endRef} />
      </div>
    </div>
    <div className="composer-area">
      <div className="general-composer">
        <textarea placeholder="给应用发送消息，Shift + Enter 换行" value={draft} onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            // B2：输入法选词中的 Enter 是「上屏」不是发送，必须放行给输入法。
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); }
          }} />
        <div className="gc-tools">
          <button className="send-btn" disabled={streaming || !draft.trim()} onClick={() => void send()}><Icon name="send" size="sm" /></button>
          {streaming && <button className="link" onClick={abort}>停止</button>}
        </div>
      </div>
      <div className="footnote">内容由本地模型生成，重要信息请核对。</div>
    </div>

    {showHistory && <div className="modal-backdrop" onClick={() => setShowHistory(false)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>历史记录</h3>
        <p className="sec-desc">选择一段旧会话继续对话，系统会保留此前的记忆。</p>
        <div style={{ maxHeight: 360, overflowY: "auto" }}>
          {sessions.length === 0 ? <p className="sec-desc">暂无历史会话</p> : sessions.map((s) => (
            <div className="info-item" key={s.id}>
              <span className="k"><b>{s.title}</b><br /><span className="text-sm faint">
                {new Date(s.last_active_at).toLocaleString("zh-CN")} · {s.message_count} 条消息{s.summary ? " · 已压缩" : ""}
              </span></span>
              <span className="v"><button className="link" onClick={() => void openSession(s)}>打开</button></span>
            </div>
          ))}
        </div>
        <div className="modal-actions"><Button onClick={() => setShowHistory(false)}>关闭</Button></div>
      </div>
    </div>}
  </main>;
}
