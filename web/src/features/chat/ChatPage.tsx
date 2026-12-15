import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { MarkdownText } from "@/components/common/MarkdownText";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { useAuth } from "@/hooks/useAuth";
import { useUiStore } from "@/stores/uiStore";
import { generalApi, modelApi } from "@/lib/api";
import type { AiModel, ChatMessage, ChatSession, SseEvent } from "@/types";

const STARTERS = [
  ["写一份产品发布方案", "从目标到渠道，给出完整框架", "spark"],
  ["整理会议纪要", "提炼重点、结论与待办", "file"],
  ["生成周报模板", "结构清晰，可直接填写", "grid"],
  ["解释一个概念", "把复杂概念讲明白", "help"],
] as const;

/** 通用对话页：无应用也能提问，可切换模型与深度思考（P3 W4）。 */
export function ChatPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const { user } = useAuth();
  const { start, abort, streaming } = useSSE();
  const endRef = useRef<HTMLDivElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  // B3 配套：只在用户已接近底部时自动贴底，否则上翻查看历史会被不断拉回。
  const stickRef = useRef(true);

  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [current, setCurrent] = useState<ChatSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [modelId, setModelId] = useState("");
  const [thinking, setThinking] = useState(false);
  const [streamText, setStreamText] = useState("");
  const [streamReasoning, setStreamReasoning] = useState("");
  const [routeCategory, setRouteCategory] = useState<string | null>(null);
  // F2：历史弹窗状态放 uiStore，顶部导航与页内按钮共用。
  const showHistory = useUiStore((s) => s.generalHistoryOpen);
  const setShowHistory = useUiStore((s) => s.setGeneralHistoryOpen);
  const [failed, setFailed] = useState<string | null>(null);
  const textRef = useRef("");
  const reasoningRef = useRef("");

  const { data: models } = useQuery({
    queryKey: ["models", "LLM"],
    queryFn: () => modelApi.models("LLM"),
  });
  // 决策：用户模型列表里所有已启用的 LLM 模型都可切换。
  const selectable = useMemo(
    () => (models ?? []).filter((m: AiModel) => m.enabled),
    [models],
  );
  const activeModel = selectable.find((m) => m.id === modelId) ?? null;

  useEffect(() => {
    if (!modelId && selectable.length > 0) setModelId(selectable[0].id);
  }, [modelId, selectable]);
  useEffect(() => {
    if (activeModel && !activeModel.supports_thinking && thinking) setThinking(false);
  }, [activeModel, thinking]);

  const loadSessions = useCallback(async () => {
    try { setSessions(await generalApi.listSessions()); }
    catch (error) { toast(error instanceof Error ? error.message : "加载历史失败"); }
  }, [toast]);

  useEffect(() => { void loadSessions(); }, [loadSessions]);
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
    setFailed(null);
    try { setMessages(await generalApi.messages(session.id)); }
    catch (error) { toast(error instanceof Error ? error.message : "加载消息失败"); }
  };

  const newSession = async () => {
    try {
      const session = await generalApi.createSession();
      setMessages([]);
      setCurrent(session);
      setShowHistory(false);
      setFailed(null);
      await loadSessions();
    } catch (error) { toast(error instanceof Error ? error.message : "创建会话失败"); }
  };

  const removeSession = async (session: ChatSession) => {
    try {
      await generalApi.remove(session.id);
      if (current?.id === session.id) { setCurrent(null); setMessages([]); }
      await loadSessions();
    } catch (error) { toast(error instanceof Error ? error.message : "删除失败"); }
  };

  const send = async (raw?: string) => {
    const content = (raw ?? draft).trim();
    if (!content || streaming) return;
    if (!modelId) { toast("请先在设置中启用至少一个对话模型"); return; }
    setDraft("");
    setFailed(null);
    textRef.current = "";
    reasoningRef.current = "";
    setStreamText("");
    setStreamReasoning("");
    setRouteCategory(null);

    let session = current;
    if (!session) {
      try { session = await generalApi.createSession(); setCurrent(session); }
      catch (error) { toast(error instanceof Error ? error.message : "创建会话失败"); return; }
    }
    const sessionId = session.id;
    setMessages((prev) => [...prev, {
      id: `temp-${Date.now()}`, role: "user", content, reasoning_content: null,
      token_usage: null, is_compacted: false, params_snapshot: null,
      created_at: new Date().toISOString(), references: [],
    }]);

    await start(
      (signal) => generalApi.chat(sessionId, {
        content, model_id: modelId, enable_thinking: thinking,
      }, signal),
      {
        onEvent: async (event: SseEvent) => {
          if (event.type === "route") {
            setRouteCategory(event.data.category);
          } else if (event.type === "delta") {
            textRef.current += event.data.content;
            setStreamText(textRef.current);
          } else if (event.type === "reasoning") {
            reasoningRef.current += event.data.content;
            setStreamReasoning(reasoningRef.current);
          } else if (event.type === "error") {
            toast(event.data.message);
            setFailed(content);
          } else if (event.type === "done") {
            try {
              setMessages(await generalApi.messages(sessionId));
            } catch {
              if (textRef.current) {
                setMessages((prev) => [...prev, {
                  id: event.data.message_id ?? `local-${Date.now()}`,
                  role: "assistant", content: textRef.current,
                  reasoning_content: reasoningRef.current || null,
                  token_usage: event.data.token_usage ?? null,
                  is_compacted: false, params_snapshot: null,
                  created_at: new Date().toISOString(), references: [],
                }]);
              }
            }
            setStreamText(""); setStreamReasoning("");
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
        <div className="wm-ico"><Icon name="logo" size="lg" logo /></div>
        <h1>有什么可以帮你？</h1>
        <p>写作、总结、分析、编程，直接开始对话即可；涉及单位内部事项时会参考内部资料，并在回答下方列出引用文献。</p>
        <div style={{ display: "flex", gap: 8, justifyContent: "center", marginTop: 12, flexWrap: "wrap" }}>
          <Button variant="soft" onClick={() => void newSession()}><Icon name="plus" size="sm" />新对话</Button>
          <Button variant="ghost" onClick={() => setShowHistory(true)}><Icon name="book" size="sm" />查看历史记录</Button>
          {user?.role === "admin" && (
            <Button variant="ghost" onClick={() => navigate("/chat/knowledge")}>
              <Icon name="grid" size="sm" />知识库管理
            </Button>
          )}
        </div>
      </div>

      {messages.length === 0 && !streaming && <div className="prompt-grid">
        {STARTERS.map(([title, desc, icon]) => <button className="prompt-chip" key={title} onClick={() => void send(title)}>
          <div className="pc-t"><Icon name={icon} size="sm" />{title}</div>
          <div className="pc-d">{desc}</div>
        </button>)}
      </div>}

      <div className="chat-conversation">
        {messages.map((m) => <div className={`chat-msg ${m.role === "user" ? "user" : ""}`} key={m.id}>
          <div className="cav">{m.role === "user" ? "知" : <Icon name="logo" size="sm" logo />}</div>
          <div className="cb">
            {m.reasoning_content && m.params_snapshot?.enable_thinking !== false && <details className="reasoning"><summary>深度思考过程</summary><p>{m.reasoning_content}</p></details>}
            {m.role === "user"
              ? <p>{m.content}</p>
              : <MarkdownText text={m.content} />}
            {m.role !== "user" && m.references && m.references.length > 0 && (
              <div className="answer-references">
                <div className="ar-title">参考来源</div>
                {m.references.map((ref) => <div className="ar-item" key={ref.id}>
                  [{ref.index ?? 1}] 《{ref.filename || "内部资料"}》{ref.page_no ? ` · 第${ref.page_no}页` : ""}
                </div>)}
              </div>
            )}
            {m.is_compacted && <span className="badge">已压缩</span>}
          </div>
        </div>)}
        {(streamText || streamReasoning) && <div className="chat-msg">
          <div className="cav"><Icon name="logo" size="sm" logo /></div>
          <div className="cb">
            {streamReasoning && <details className="reasoning" open><summary>深度思考过程</summary><p>{streamReasoning}</p></details>}
            {routeCategory && <div className="route-badge">参考分类：{routeCategory}</div>}
            <MarkdownText text={streamText} />
          </div>
        </div>}
        {failed && !streaming && <div className="chat-msg">
          <div className="cav"><Icon name="logo" size="sm" logo /></div>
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
        <textarea placeholder="给翊鸣发送消息，Shift + Enter 换行" value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            // B2：输入法选词中的 Enter 是「上屏」不是发送，必须放行给输入法。
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); }
          }} />
        <div className="gc-tools">
          <Select
            className="chat-model-select"
            value={modelId}
            onChange={setModelId}
            placeholder="暂无可用模型"
            ariaLabel="选择对话模型"
            options={selectable.map((m) => ({ value: m.id, label: m.display_name || m.model_name }))}
          />
          <button className={`tool-pill ${thinking ? "on" : ""}`} onClick={() => setThinking((prev) => !prev)}
            disabled={!activeModel?.supports_thinking}
            aria-pressed={thinking} title={activeModel?.supports_thinking ? "开启后模型会先输出思考过程" : "当前模型不支持深度思考"}>
            <Icon name="lightning" size="sm" />深度思考
          </button>
          <span className="text-sm faint">
            {activeModel && !activeModel.supports_thinking ? "当前模型不支持深度思考" : ""}
          </span>
          {streaming && <button className="link" onClick={abort}>停止</button>}
          <button className="send-btn" disabled={streaming || !draft.trim()} onClick={() => void send()}><Icon name="send" size="sm" /></button>
        </div>
      </div>
      <div className="footnote">内容由本地模型生成，重要信息请核对。</div>
    </div>

    {showHistory && <div className="modal-backdrop" onClick={() => setShowHistory(false)}>
      <div className="modal history-modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>历史记录</h3>
        <p className="sec-desc">选择一段旧会话继续对话，系统会保留此前的记忆。</p>
        <div className="history-list">
          {sessions.length === 0 ? <p className="sec-desc">暂无历史会话</p> : sessions.map((s) => (
            <div className="history-item" key={s.id}>
              <div className="history-main">
                <b className="history-title" title={s.title || "新对话"}>{s.title || "新对话"}</b>
                <span className="history-meta">
                  {new Date(s.last_active_at).toLocaleString("zh-CN")} · {s.message_count} 条消息{s.summary ? " · 已压缩" : ""}
                </span>
              </div>
              <div className="history-actions">
                <button className="link" onClick={() => void openSession(s)}>打开</button>
                <button className="link danger" onClick={() => void removeSession(s)}>删除</button>
              </div>
            </div>
          ))}
        </div>
        <div className="modal-actions"><Button onClick={() => setShowHistory(false)}>关闭</Button></div>
      </div>
    </div>}
  </main>;
}
