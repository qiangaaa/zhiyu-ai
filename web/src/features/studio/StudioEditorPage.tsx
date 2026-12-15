import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/common/PageHeader";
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

/** 应用编辑器：左侧编排，右侧 SSE 调试预览。 */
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
  const [preview, setPreview] = useState("");
  const [reasoning, setReasoning] = useState("");
  const [question, setQuestion] = useState("");
  const [saving, setSaving] = useState(false);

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
      })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载应用失败"));
  }, [id, toast]);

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
    if (!question.trim()) { toast("请输入测试问题"); return; }
    setPreview(""); setReasoning("");
    await start(
      (signal) => assistantApi.preview(assistant.id, question, signal),
      {
        onEvent: (event: SseEvent) => {
          if (event.type === "delta") setPreview((prev) => prev + event.data.content);
          else if (event.type === "reasoning") setReasoning((prev) => prev + event.data.content);
          else if (event.type === "error") toast(event.data.message);
        },
        onError: (message) => toast(message),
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

  const renderParamField = (key: ModelParamKey) => {
    const rule = MODEL_PARAM_RULES[key];
    return (
      <div className="field" key={key}>
        <label>{rule.label}</label>
        <input
          className={`input${paramErrors[key] ? " input-error" : ""}`}
          type="number"
          step={rule.step}
          min={rule.min}
          max={rule.max}
          value={params[key] ?? ""}
          onChange={(e) => setParams({ ...params, [key]: e.target.value })}
          onBlur={(e) => setParamErrors((prev) => ({ ...prev, [key]: validateParam(key, e.target.value) }))}
        />
        {paramErrors[key] && <span className="field-error">{paramErrors[key]}</span>}
      </div>
    );
  };

  return <main className="main-scroll">
    <PageHeader title={id ? "编辑应用" : "创建工作室"} description="左侧编排提示词与知识库，右侧即时调试。">
      <Button variant="ghost" onClick={() => navigate("/studio/workspace")}>返回</Button>
      <Button variant="soft" disabled={saving} onClick={() => void save(false)}>保存</Button>
      <Button disabled={saving || !assistant || assistant.status === "published"} onClick={() => void save(true)}>发布</Button>
      {assistant?.status === "published" && <Button variant="ghost" onClick={() => void unpublish()}>撤回</Button>}
      {assistant && <Button variant="ghost" onClick={() => void remove()}>删除</Button>}
    </PageHeader>
    <div className="editor-layout">
      <div className="editor-pane">
        <div className="ep-title"><h3>提示词编排</h3></div>
        <div className="field"><label>应用名称</label><input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
        <div className="field"><label>描述</label><input className="input" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></div>
        <div className="field"><label>系统提示词</label><textarea className="prompt-textarea" value={form.system_prompt} onChange={(e) => setForm({ ...form, system_prompt: e.target.value })} /></div>
        <div className="editor-subtitle">模型</div>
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
        <div className="editor-subtitle">参数（默认显示当前生效值，修改后即为应用自定义）</div>
        <button className="link" onClick={() => {
          const defaults = paramsFromModel(models.find((m) => m.id === form.model_id)?.params);
          setParams(defaults);
          setParamBaseline(defaults);
          setParamErrors({});
          setResetParamsToDefault(true);
          toast("已恢复模型默认，保存后生效");
        }}>恢复模型默认</button>
        <div className="form-grid">
          {renderParamField("temperature")}
          {renderParamField("top_p")}
          {renderParamField("max_tokens")}
        </div>
        {assistant && <p className="sec-desc">当前参数来源：{assistant.params_source === "assistant" ? "应用自定义" : assistant.params_source === "model_default" ? "模型默认" : "系统兜底"}</p>}
        <div className="editor-subtitle">工具与知识库</div>
        {kbs.length === 0 ? <p className="sec-desc">暂无知识库</p> : kbs.map((kb) => (
          <div className="compact-kb" key={kb.id} onClick={() => toggleKb(kb.id)}>
            <Icon name="book" size="sm" />{kb.name}
            <span className={`checkbox ${form.kb_ids.includes(kb.id) ? "on" : ""}`}>{form.kb_ids.includes(kb.id) && <Icon name="check" />}</span>
          </div>
        ))}
      </div>
      <div className="preview-pane">
        <div className="preview-head"><div><b>调试与预览</b><br />
          <span>{assistant ? "基于已保存配置调试，修改请先保存" : "保存应用后可调试"}</span>
        </div></div>
        <div className="preview-msgs">
          {reasoning && <div className="msg-row"><div className="msg-avatar"><Icon name="spark" size="sm" /></div><div><div className="bubble"><p>{reasoning}</p></div></div></div>}
          {preview && <div className="msg-row"><div className="msg-avatar"><Icon name="bot" size="sm" /></div><div><div className="bubble"><p>{preview}</p></div></div></div>}
          {!preview && !reasoning && <div className="sec-desc">输入问题开始调试</div>}
        </div>
        <div className="composer">
          <div className="composer-box">
            <textarea placeholder="输入问题，测试助手的回答效果…（Enter 换行，点击发送按钮）" value={question} onChange={(e) => setQuestion(e.target.value)} />
            <div className="composer-tools">
              <button className="send-btn" disabled={streaming || !question.trim()} onClick={() => void runPreview()}><Icon name="send" size="sm" /></button>
              {streaming && <button className="link" onClick={abort}>停止</button>}
            </div>
          </div>
        </div>
      </div>
    </div>
  </main>;
}
