import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/common/PageHeader";
import { MarkdownText } from "@/components/common/MarkdownText";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { assistantApi, kbApi, modelApi } from "@/lib/api";
import {
  DEFAULT_PARAM_VALUES, MODEL_PARAM_RULES, paramsFromModel,
  validateAllParams, validateParam, type ModelParamKey,
} from "@/lib/modelParams";
import type { AiModel, Assistant, KnowledgeBase, SseEvent } from "@/types";
import { cn } from "@/lib/utils";
import "./studio-editor.css";

interface PreviewMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  reasoning?: string;
}

const PROMPT_TOKENS = ["{当前时间}", "{用户输入}", "{知识库检索结果}"];
const PREVIEW_SAMPLES = [
  "帮我总结这份文档的核心要点",
  "请用表格对比关键信息",
  "如果用户问题超出资料范围，应该怎么回答？",
];

/** 应用编辑器：左侧编排配置，右侧连续调试预览。 */
export function StudioEditorPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const toast = useToast();
  const { start, abort, streaming } = useSSE();

  const [form, setForm] = useState({ name: "", description: "", system_prompt: "", model_id: "", kb_ids: [] as string[] });
  // 显示默认值；baseline 记录"进入页面/切换模型时"的值，只有改动过的字段才写进 config，
  // 这样"留空使用模型默认"的分层语义不会被默认值显示破坏。
  const [params, setParams] = useState<Record<string, string>>({ ...DEFAULT_PARAM_VALUES });
  const [paramBaseline, setParamBaseline] = useState<Record<string, string>>({ ...DEFAULT_PARAM_VALUES });
  const [paramErrors, setParamErrors] = useState<Partial<Record<ModelParamKey, string | null>>>({});
  // C2：「恢复默认」标志——保存时清空 config.model_params 回到模型默认层。
  const [resetParamsToDefault, setResetParamsToDefault] = useState(false);
  const [assistant, setAssistant] = useState<Assistant | null>(null);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [models, setModels] = useState<AiModel[]>([]);
  const [previewMessages, setPreviewMessages] = useState<PreviewMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [saving, setSaving] = useState(false);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const previewScrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    Promise.all([kbApi.list(), modelApi.models("LLM")])
      .then(([kbList, modelList]) => { setKbs(kbList); setModels(modelList); })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载失败"));
  }, [toast]);

  useEffect(() => {
    if (!id) return;
    assistantApi.get(id)
      .then((data) => {
        setAssistant(data);
        setForm({
          name: data.name, description: data.description ?? "", system_prompt: data.system_prompt,
          model_id: data.model_id ?? "", kb_ids: data.kb_ids,
        });
        const loaded = paramsFromModel(
          data.config?.model_params as Record<string, unknown> | undefined,
        );
        setParams(loaded);
        setParamBaseline(loaded);
        setParamErrors({});
        setPreviewMessages([]);
        setQuestion("");
      })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载应用失败"));
  }, [id, toast]);

  useEffect(() => {
    const scroller = previewScrollRef.current;
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }, [previewMessages]);

  const buildPayload = () => {
    const config: Record<string, unknown> = { ...(assistant?.config ?? {}) };
    const changed: Record<string, number> = {};
    for (const key of Object.keys(MODEL_PARAM_RULES) as ModelParamKey[]) {
      const value = params[key];
      // 只提交相对基准改动过的字段；未改动的沿用原有配置/模型默认/系统兜底。
      if (value !== undefined && value !== "" && value !== paramBaseline[key]) {
        changed[key] = Number(value);
      }
    }
    // C2：恢复默认时丢弃所有应用覆盖，让 params_source 回到 model_default/fallback。
    const merged = resetParamsToDefault
      ? changed
      : {
          ...((assistant?.config?.model_params ?? {}) as Record<string, number>),
          ...changed,
        };
    if (Object.keys(merged).length) config.model_params = merged;
    else delete config.model_params;
    return { ...form, model_id: form.model_id || null, config };
  };

  const save = async (publish = false) => {
    if (!form.name.trim()) { toast("应用名称必填"); return; }
    const paramError = validateAllParams(params);
    if (paramError) { toast(paramError); return; }
    setSaving(true);
    try {
      let target = assistant;
      if (!target) {
        target = await assistantApi.create(buildPayload());
        setAssistant(target);
        navigate(`/studio/app/${target.id}/edit`, { replace: true });
      } else {
        target = await assistantApi.patch(target.id, buildPayload());
        setAssistant(target);
      }
      if (publish) {
        const published = await assistantApi.publish(target.id);
        setAssistant(published);
        toast("已发布，可以开始对话");
      } else {
        toast("已保存");
      }
      if (resetParamsToDefault) {
        setResetParamsToDefault(false);
        const defaults = paramsFromModel(target.model_id ? models.find((m) => m.id === target.model_id)?.params : undefined);
        setParams(defaults);
        setParamBaseline(defaults);
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const runPreview = async () => {
    if (!assistant) { toast("请先保存应用"); return; }
    const input = question.trim();
    if (!input) { toast("请输入测试问题"); return; }
    setQuestion("");
    const userId = `u-${Date.now()}`;
    const assistantId = `a-${Date.now()}`;
    setPreviewMessages((prev) => [
      ...prev,
      { id: userId, role: "user", content: input },
      { id: assistantId, role: "assistant", content: "" },
    ]);
    let answer = "";
    let thinking = "";
    const updateAssistant = () => {
      setPreviewMessages((prev) => prev.map((message) => (
        message.id === assistantId
          ? { ...message, content: answer, reasoning: thinking }
          : message
      )));
    };
    const fail = (message: string) => {
      toast(message);
      setPreviewMessages((prev) => prev.map((item) => (
        item.id === assistantId && !item.content
          ? { ...item, content: "调试请求失败，请稍后重试。" }
          : item
      )));
    };
    await start(
      (signal) => assistantApi.preview(assistant.id, input, signal),
      {
        onEvent: (event: SseEvent) => {
          if (event.type === "delta") {
            answer += event.data.content;
            updateAssistant();
          } else if (event.type === "reasoning") {
            thinking += event.data.content;
            updateAssistant();
          } else if (event.type === "error") {
            fail(event.data.message);
          }
        },
        onError: (message) => fail(message),
      },
    );
  };

  const unpublish = async () => {
    if (!assistant) return;
    try {
      const updated = await assistantApi.unpublish(assistant.id);
      setAssistant(updated);
      toast("已撤回为草稿");
    } catch (error) { toast(error instanceof Error ? error.message : "撤回失败"); }
  };

  const remove = async () => {
    if (!assistant || !window.confirm(`确认删除应用「${assistant.name}」？历史会话会保留但无法继续。`)) return;
    try {
      await assistantApi.remove(assistant.id);
      toast("已删除");
      navigate("/studio/workspace");
    } catch (error) { toast(error instanceof Error ? error.message : "删除失败"); }
  };

  const toggleKb = (kbId: string) => {
    setForm((prev) => ({
      ...prev,
      kb_ids: prev.kb_ids.includes(kbId) ? prev.kb_ids.filter((x) => x !== kbId) : [...prev.kb_ids, kbId],
    }));
  };

  const insertToken = (token: string) => {
    const el = promptRef.current;
    const startAt = el?.selectionStart ?? form.system_prompt.length;
    const endAt = el?.selectionEnd ?? startAt;
    const next = form.system_prompt.slice(0, startAt) + token + form.system_prompt.slice(endAt);
    setForm((prev) => ({ ...prev, system_prompt: next }));
    requestAnimationFrame(() => {
      el?.focus();
      const cursor = startAt + token.length;
      el?.setSelectionRange(cursor, cursor);
    });
  };

  const renderParamField = (key: ModelParamKey) => {
    const rule = MODEL_PARAM_RULES[key];
    return (
      <div className="se-param" key={key}>
        <div className="se-param-head">
          <label>{rule.label}</label>
          <span>{rule.min}–{rule.max}</span>
        </div>
        <input
          className={cn("input se-input", paramErrors[key] && "se-input-error")}
          type="number"
          step={rule.step}
          min={rule.min}
          max={rule.max}
          value={params[key] ?? ""}
          aria-label={rule.label}
          onChange={(e) => setParams({ ...params, [key]: e.target.value })}
          onBlur={(e) => setParamErrors((prev) => ({ ...prev, [key]: validateParam(key, e.target.value) }))}
        />
        {paramErrors[key] && <span className="field-error">{paramErrors[key]}</span>}
      </div>
    );
  };

  const statusLabel = !assistant ? "新应用" : assistant.status === "published" ? "已发布" : "草稿";
  const previewEmpty = previewMessages.length === 0;

  return <main className="main-scroll">
    <PageHeader title={id ? "编辑应用" : "创建工作室"} description="在这里打磨提示词、模型与知识库，右侧实时验证回答效果。">
      <span className={cn("se-status", assistant?.status === "published" && "published")}>{statusLabel}</span>
      <Button variant="ghost" onClick={() => navigate("/studio/workspace")}>返回</Button>
      <Button variant="soft" disabled={saving} onClick={() => void save(false)}>保存</Button>
      <Button disabled={saving || !assistant || assistant.status === "published"} onClick={() => void save(true)}>发布</Button>
      {assistant?.status === "published" && <Button variant="ghost" onClick={() => void unpublish()}>撤回</Button>}
      {assistant && <Button variant="ghost" onClick={() => void remove()}>删除</Button>}
    </PageHeader>

    <div className="se-layout">
      <section className="se-config-pane">
        <div className="se-panel-head">
          <div>
            <h2>应用配置</h2>
            <p>保存后才会影响正式对话；右侧调试使用已保存的版本。</p>
          </div>
          <span className="se-panel-badge"><Icon name="settings" size="sm" />配置</span>
        </div>
        <div className="se-config-scroll">
          <section className="se-card">
            <div className="se-card-head">
              <div>
                <h3>基础信息</h3>
                <p>让使用者一眼知道这个应用能做什么。</p>
              </div>
            </div>
            <div className="se-field">
              <label htmlFor="se-app-name">应用名称 <span className="se-required">*</span></label>
              <input
                id="se-app-name"
                className="input se-input"
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="例如：售后咨询助手"
              />
            </div>
            <div className="se-field">
              <label htmlFor="se-app-description">描述</label>
              <input
                id="se-app-description"
                className="input se-input"
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder="一句话描述应用的使用场景与边界"
              />
            </div>
          </section>

          <section className="se-card">
            <div className="se-card-head">
              <div>
                <h3>系统提示词</h3>
                <p>定义角色、回答风格和安全边界；可以使用下方变量。</p>
              </div>
              <span className="se-count">{form.system_prompt.length} 字</span>
            </div>
            <textarea
              ref={promptRef}
              className="se-prompt"
              value={form.system_prompt}
              onChange={(e) => setForm({ ...form, system_prompt: e.target.value })}
              placeholder="例如：你是一名耐心的售后顾问，只根据给定资料回答……"
              spellCheck={false}
            />
            <div className="se-tokens">
              <span className="se-tokens-label"><Icon name="spark" size="sm" />可用变量</span>
              {PROMPT_TOKENS.map((token) => (
                <button type="button" className="se-token" key={token} onClick={() => insertToken(token)} title="点击插入到提示词光标位置">
                  {token}
                </button>
              ))}
            </div>
          </section>

          <section className="se-card">
            <div className="se-card-head">
              <div>
                <h3>模型与参数</h3>
                <p>未修改的参数会沿用模型默认值。</p>
              </div>
              <button type="button" className="se-text-btn" onClick={() => {
                const defaults = paramsFromModel(models.find((m) => m.id === form.model_id)?.params);
                setParams(defaults);
                setParamBaseline(defaults);
                setParamErrors({});
                setResetParamsToDefault(true);
                toast("已恢复模型默认，保存后生效");
              }}>恢复模型默认</button>
            </div>
            <div className="se-field">
              <label>模型</label>
              <Select
                value={form.model_id}
                ariaLabel="选择模型"
                placeholder="请选择模型"
                options={[
                  { value: "", label: "请选择模型" },
                  ...models.map((m) => ({ value: m.id, label: m.display_name || m.model_name })),
                ]}
                onChange={(modelId) => {
                  setForm({ ...form, model_id: modelId });
                  const selected = models.find((m) => m.id === modelId);
                  if (selected) {
                    const defaults = paramsFromModel(selected.params);
                    setParams(defaults);
                    setParamBaseline(defaults);
                    setParamErrors({});
                  }
                }}
              />
            </div>
            <div className="se-param-grid">
              {renderParamField("temperature")}
              {renderParamField("top_p")}
              {renderParamField("max_tokens")}
            </div>
            {assistant && <p className="se-note">当前参数来源：{assistant.params_source === "assistant" ? "应用自定义" : assistant.params_source === "model_default" ? "模型默认" : "系统兜底"}</p>}
          </section>

          <section className="se-card">
            <div className="se-card-head">
              <div>
                <h3>知识与工具</h3>
                <p>绑定后，回答会优先参考知识库中检索到的内容。</p>
              </div>
              <span className="se-count">{form.kb_ids.length}/{kbs.length} 已绑定</span>
            </div>
            {kbs.length === 0
              ? <div className="se-kb-empty"><Icon name="book" size="sm" />暂无知识库，可先到「知识库」页创建。</div>
              : <div className="se-kb-grid">
                  {kbs.map((kb) => {
                    const selected = form.kb_ids.includes(kb.id);
                    return (
                      <button
                        type="button"
                        className={cn("se-kb-card", selected && "selected")}
                        key={kb.id}
                        onClick={() => toggleKb(kb.id)}
                        aria-pressed={selected}
                      >
                        <span className="se-kb-icon"><Icon name="book" size="sm" /></span>
                        <span className="se-kb-main">
                          <b>{kb.name}</b>
                          <span>{kb.doc_count} 篇文档</span>
                        </span>
                        <span className={cn("se-kb-check", selected && "on")}>{selected && <Icon name="check" size="sm" />}</span>
                      </button>
                    );
                  })}
                </div>}
          </section>
        </div>
      </section>

      <section className="se-preview-pane">
        <div className="se-preview-head">
          <div>
            <h2><span className="se-live-dot" />调试与预览</h2>
            <p>{assistant ? "基于已保存配置调试；修改配置请先保存" : "保存应用后可开始调试"}</p>
          </div>
          {previewMessages.length > 0 && (
            <button type="button" className="se-text-btn" disabled={streaming} onClick={() => setPreviewMessages([])}>
              <Icon name="refresh" size="sm" />清空调试
            </button>
          )}
        </div>
        <div className="se-preview-body" ref={previewScrollRef}>
          {previewEmpty ? <div className="se-preview-empty">
            <div className="se-empty-icon"><Icon name="spark" size="lg" /></div>
            <h3>{assistant ? "开始调试你的应用" : "保存应用后开始调试"}</h3>
            <p>{assistant ? "输入一个真实问题，看看提示词和知识库的效果。调试内容不会进入正式对话记录。" : "先填写左侧配置并保存应用，右侧就可以测试回答效果。"}</p>
            {assistant && <div className="se-samples">
              {PREVIEW_SAMPLES.map((sample) => (
                <button type="button" className="se-sample" key={sample} onClick={() => setQuestion(sample)}>{sample}</button>
              ))}
            </div>}
          </div> : previewMessages.map((message) => (
            <div className={cn("se-msg", message.role)} key={message.id}>
              <div className="se-avatar">{message.role === "user" ? "我" : <Icon name="bot" size="sm" />}</div>
              <div className="se-bubble">
                {message.role === "assistant" && message.reasoning && (
                  <details className="se-reasoning">
                    <summary>思考过程</summary>
                    <p>{message.reasoning}</p>
                  </details>
                )}
                {message.role === "assistant"
                  ? (message.content ? <MarkdownText text={message.content} /> : (streaming ? <span className="se-typing">正在生成…</span> : null))
                  : <p>{message.content}</p>}
              </div>
            </div>
          ))}
        </div>
        <div className="se-composer">
          <div className="se-composer-box">
            <textarea
              placeholder="输入测试问题…（Enter 换行，点击发送按钮）"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <div className="se-composer-tools">
              <span className="se-composer-hint">调试预览 · 不写入正式会话</span>
              {streaming && <button type="button" className="se-text-btn" onClick={abort}>停止生成</button>}
              <button type="button" className="send-btn se-send-btn" disabled={streaming || !question.trim()} onClick={() => void runPreview()}>
                <Icon name="send" size="sm" />发送
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  </main>;
}
