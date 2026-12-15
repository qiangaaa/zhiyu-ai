import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { modelApi } from "@/lib/api";
import type { AiModel, ModelProvider } from "@/types";

export function ModelSettings() {
  const toast = useToast();
  const qc = useQueryClient();
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("http://127.0.0.1:10086/v1");
  const [apiKey, setApiKey] = useState("");

  const { data: providers = [] } = useQuery({ queryKey: ["providers"], queryFn: modelApi.providers });
  const { data: models = [] } = useQuery({ queryKey: ["models"], queryFn: () => modelApi.models() });

  const refresh = () => { void qc.invalidateQueries({ queryKey: ["providers"] }); void qc.invalidateQueries({ queryKey: ["models"] }); };

  const create = useMutation({
    mutationFn: () => modelApi.createProvider({ name: name.trim(), base_url: baseUrl.trim(), api_key: apiKey.trim() || undefined }),
    onSuccess: () => { toast("供应商已添加"); setAdding(false); setName(""); setApiKey(""); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "添加失败"),
  });
  const discover = useMutation({
    mutationFn: (id: string) => modelApi.discover(id),
    onSuccess: (r) => { toast(`拉取完成：发现 ${r.found} 个，新增 ${r.created} 个`); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "拉取失败"),
  });
  const health = useMutation({
    mutationFn: (id: string) => modelApi.health(id),
    onSuccess: (r) => toast(r.healthy ? "连接正常" : `连接失败：${r.error ?? "未知原因"}`),
    onError: (e) => toast(e instanceof Error ? e.message : "检查失败"),
  });
  const toggleProvider = useMutation({
    mutationFn: (p: ModelProvider) => modelApi.patchProvider(p.id, { enabled: !p.enabled }),
    onSuccess: () => { toast("已更新"); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "操作失败"),
  });
  const deleteProvider = useMutation({
    mutationFn: (id: string) => modelApi.deleteProvider(id),
    onSuccess: () => { toast("供应商已删除"); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "删除失败"),
  });
  const toggleModel = useMutation({
    mutationFn: (m: AiModel) => modelApi.patchModel(m.id, { enabled: !m.enabled }),
    onSuccess: () => { toast("已更新"); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "操作失败"),
  });
  // R2：管理员纠正"是否支持深度思考"。建模型时按名称猜测，这里可人工改。
  const toggleThinking = useMutation({
    mutationFn: (m: AiModel) => modelApi.patchModel(m.id, { supports_thinking: !m.supports_thinking }),
    onSuccess: () => { toast("已更新"); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "操作失败"),
  });
  const deleteModel = useMutation({
    mutationFn: (id: string) => modelApi.deleteModel(id),
    onSuccess: () => { toast("模型已删除"); refresh(); },
    onError: (e) => toast(e instanceof Error ? e.message : "删除失败"),
  });

  const providerName = (id: string) => providers.find((p) => p.id === id)?.name ?? "未知供应商";

  return <>
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
      <p className="sec-desc">管理本地模型供应商与模型；「获取模型」从 OpenAI 兼容接口自动拉取。嵌入与语音模型由后端统一配置。{!isAdmin && "（仅管理员可修改）"}</p>
      <Button variant="soft" size="sm" disabled={!isAdmin} onClick={() => setAdding(true)}><Icon name="plus" size="sm" />添加供应商</Button>
    </div>

    {providers.length === 0 ? <p className="sec-desc">暂无供应商，先添加一个（如本机 vLLM）。</p> : providers.map((p) => <div className="provider-card" key={p.id}>
      <div className="provider-head"><div className="provider-logo"><Icon name="bot" size="sm" /></div><b>{p.name}</b>
        <span className={`badge ${p.enabled ? "green" : ""}`}>{p.enabled ? "已启用" : "已停用"}</span></div>
      <div className="provider-tags"><span>{p.base_url}</span></div>
      <div className="provider-foot"><span className="left">{models.filter((m) => m.provider_id === p.id).length} 个模型</span>
        <div className="right">
          <Button variant="ghost" size="sm" disabled={!isAdmin} onClick={() => health.mutate(p.id)}>检查连接</Button>
          <Button variant="soft" size="sm" disabled={!isAdmin || discover.isPending} onClick={() => discover.mutate(p.id)}>获取模型</Button>
          <Button variant="ghost" size="sm" disabled={!isAdmin} onClick={() => toggleProvider.mutate(p)}>{p.enabled ? "停用" : "启用"}</Button>
          <Button variant="ghost" size="sm" disabled={!isAdmin} onClick={() => { if (confirm(`删除供应商「${p.name}」及其模型？`)) deleteProvider.mutate(p.id); }}>删除</Button>
        </div></div>
    </div>)}

    {models.length > 0 && <div style={{ marginTop: 18 }}>
      <h4>已注册模型</h4>
      {models.map((m) => <div className="setting-row" key={m.id}>
        <div><div className="sr-t">{m.display_name} <span className="badge">{m.capability}</span></div>
          <div className="sr-d">{providerName(m.provider_id)} · {m.model_name}</div></div>
        <div style={{ display: "flex", gap: 8 }}>
          {m.capability === "LLM" && <Button variant="ghost" size="sm" disabled={!isAdmin || toggleThinking.isPending}
            title="开启后，深度思考开关对该模型可用；关闭后开关会返回「当前模型不支持深度思考」"
            onClick={() => toggleThinking.mutate(m)}>深度思考：{m.supports_thinking ? "开" : "关"}</Button>}
          <Button variant="ghost" size="sm" disabled={!isAdmin} onClick={() => toggleModel.mutate(m)}>{m.enabled ? "停用" : "启用"}</Button>
          <Button variant="ghost" size="sm" disabled={!isAdmin} onClick={() => deleteModel.mutate(m.id)}>删除</Button>
        </div>
      </div>)}
    </div>}

    {adding && <div className="modal-backdrop" onClick={() => setAdding(false)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h3 style={{ marginTop: 0 }}>添加模型供应商</h3>
        <div className="field"><label>名称</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：本机 vLLM" autoFocus /></div>
        <div className="field"><label>API 地址</label><input className="input" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://127.0.0.1:10086/v1" /></div>
        <div className="field"><label>API Key（选填）</label><input className="input" type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} /></div>
        <div className="modal-actions"><Button variant="ghost" onClick={() => setAdding(false)}>取消</Button>
          <Button disabled={!name.trim() || !baseUrl.trim() || create.isPending} onClick={() => create.mutate()}>{create.isPending ? "添加中…" : "添加"}</Button></div>
      </div>
    </div>}
  </>;
}
