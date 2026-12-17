import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { MarkdownText } from "@/components/common/MarkdownText";
import { Icon } from "@/components/ui/Icon";
import { Select } from "@/components/ui/Select";
import { useToast } from "@/components/ui/Toast";
import { useSSE } from "@/hooks/useSSE";
import { assistantApi, kbApi, modelApi } from "@/lib/api";
import {
  DEFAULT_PARAM_VALUES,
  MODEL_PARAM_RULES,
  paramsFromModel,
  validateAllParams,
  validateParam,
  type ModelParamKey,
} from "@/lib/modelParams";
import { cn } from "@/lib/utils";
import type { AiModel, Assistant, KnowledgeBase, MessageReferenceItem, SseEvent } from "@/types";
import "./studio-pages.css";

/** 编辑器表单字段（与现有后端字段保持一致，不新增/改名）。 */
interface EditorForm {
  name: string;
  description: string;
  system_prompt: string;
  model_id: string;
  kb_ids: string[];
}

/** 三个模型参数的字符串表单值。 */
type ParamValues = Record<ModelParamKey, string>;

/** 调试预览消息：在原有正文/思考过程基础上增加引用与失败重试标记。 */
interface PreviewMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  reasoning?: string;
  references?: MessageReferenceItem[];
  error?: string;
}

/** 左侧配置分区，用于顶部锚点导航与滚动高亮。 */
type ConfigSection = "basic" | "prompt" | "model" | "kb";

/** 编辑页确认弹窗类型：放弃更改 / 撤回发布 / 删除应用。 */
type EditorDialog =
  | { kind: "leave"; target: string }
  | { kind: "leave-external" }
  | { kind: "unpublish" }
  | { kind: "delete" }
  | null;

/** 提示词可用变量（与后端模板变量一致）。 */
const PROMPT_TOKENS = ["{当前时间}", "{用户输入}", "{知识库检索结果}"];

/** 配置分区标签定义。 */
const CONFIG_TABS: { key: ConfigSection; label: string }[] = [
  { key: "basic", label: "基础信息" },
  { key: "prompt", label: "系统提示词" },
  { key: "model", label: "模型与参数" },
  { key: "kb", label: "知识库绑定" },
];

/** 空白表单初值（创建模式）。 */
const EMPTY_FORM: EditorForm = {
  name: "",
  description: "",
  system_prompt: "",
  model_id: "",
  kb_ids: [],
};

/** 参数面板初始值（系统默认，仅用于展示）。 */
const INITIAL_PARAMS: ParamValues = { ...DEFAULT_PARAM_VALUES };

/** 把未知异常转成可展示的中文提示。 */
function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/** 模型显示名解析：优先映射模型显示名，缺失时显示“默认模型”，映射失败时退化显示 model_id。 */
function resolveModelLabel(modelId: string | null | undefined, modelNameById: Map<string, string>): string {
  if (!modelId) return "默认模型";
  return modelNameById.get(modelId) ?? modelId;
}

/** 把知识库 ID 映射为名称；已被删除的知识库退化显示 ID，避免绑定信息丢失。 */
function resolveKbNames(kbIds: string[], kbNameById: Map<string, string>): string[] {
  return kbIds.map((kbId) => kbNameById.get(kbId) ?? kbId);
}

/** 判断两个知识库 ID 集合是否相同（忽略勾选顺序，避免仅顺序变化被判定为未保存）。 */
function sameIdSet(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  const set = new Set(left);
  return right.every((id) => set.has(id));
}

/**
 * 前端生成调试建议问题（无后端依赖）：优先结合应用名与第一个已绑定知识库，
 * 让空态问题与应用本身相关；知识库变化时由调用方 useMemo 重新生成。
 */
function buildPreviewSuggestions(appName: string, kbNames: string[]): string[] {
  const name = appName.trim() || "这个应用";
  const firstKb = kbNames[0];
  if (firstKb) {
    return [
      `请总结「${firstKb}」的核心要点。`,
      `根据「${firstKb}」回答：${name}能解决哪些问题？`,
      `如果「${firstKb}」里没有答案，你会怎么回答？`,
    ];
  }
  return [
    `请用三句话介绍「${name}」的用途和适用场景。`,
    `举一个「${name}」处理真实问题的例子。`,
    `当问题超出你的能力范围时，你会怎么回答？`,
  ];
}

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  confirmText: string;
  cancelText?: string;
  tone?: "danger" | "primary";
  icon?: "trash" | "alert-triangle";
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

/**
 * 自定义确认弹窗：替代 window.confirm，统一编辑页的放弃更改/撤回/删除确认。
 * 支持点击遮罩与 Esc 取消；busy 时禁止关闭和重复提交。
 */
function ConfirmDialog({
  open,
  title,
  description,
  confirmText,
  cancelText = "取消",
  tone = "primary",
  icon = "alert-triangle",
  busy = false,
  onCancel,
  onConfirm,
}: ConfirmDialogProps) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  // 打开时聚焦“取消”，关闭时把焦点还给触发按钮；Esc 仅在非 busy 时生效。
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    /** Esc 取消当前确认操作。 */
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) {
        event.preventDefault();
        onCancel();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      previous?.focus();
    };
  }, [open, busy, onCancel]);

  if (!open) return null;

  return (
    <div
      className="sp-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        className="sp-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
      >
        <div className="sp-modal-head">
          <span className={cn("sp-modal-ico", tone === "primary" && "sp-is-primary")}>
            <Icon name={icon} />
          </span>
          <div className="sp-modal-copy">
            <h2 className="sp-modal-title" id={titleId}>{title}</h2>
            <p className="sp-modal-desc" id={descriptionId}>{description}</p>
          </div>
        </div>
        <div className="sp-modal-actions">
          <button
            ref={cancelRef}
            type="button"
            className="sp-btn sp-btn-light"
            disabled={busy}
            onClick={onCancel}
          >
            {cancelText}
          </button>
          <button
            type="button"
            className={cn("sp-btn", tone === "danger" ? "sp-btn-danger" : "sp-btn-primary")}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? "处理中…" : confirmText}
          </button>
        </div>
      </div>
    </div>
  );
}

/**
 * 应用创建 / 编辑页：左侧配置（基础信息、提示词、模型与参数、知识库绑定），
 * 右侧调试预览（应用上下文、消息与引用、输入框、发送/停止/清空/重试）。
 * 保留原有字段、校验、发布/撤回/删除与 SSE 调试逻辑，仅重排信息架构与视觉。
 */
export function StudioEditorPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const { start, abort, streaming } = useSSE();
  const isEdit = Boolean(id);

  const [loading, setLoading] = useState(Boolean(id));
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadKey, setLoadKey] = useState(0);

  const [form, setForm] = useState<EditorForm>(() => ({ ...EMPTY_FORM, kb_ids: [] }));
  // 显示默认值；baseline 记录"进入页面/切换模型时"的值，只有改动过的字段才写进 config，
  // 这样"留空使用模型默认"的分层语义不会被默认值显示破坏。
  const [params, setParams] = useState<ParamValues>(() => ({ ...INITIAL_PARAMS }));
  const [paramBaseline, setParamBaseline] = useState<ParamValues>(() => ({ ...INITIAL_PARAMS }));
  const [paramErrors, setParamErrors] = useState<Partial<Record<ModelParamKey, string | null>>>({});
  // C2：「恢复默认」标志——保存时清空 config.model_params 回到模型默认层。
  const [resetParamsToDefault, setResetParamsToDefault] = useState(false);
  // 已保存快照：用于判断 dirty、离开确认与“已保存/未保存”提示；保存成功后立即同步。
  const [savedSnapshot, setSavedSnapshot] = useState<{ form: EditorForm; params: ParamValues }>(() => ({
    form: { ...EMPTY_FORM, kb_ids: [] },
    params: { ...INITIAL_PARAMS },
  }));

  const [assistant, setAssistant] = useState<Assistant | null>(null);
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [models, setModels] = useState<AiModel[]>([]);
  const [metaLoading, setMetaLoading] = useState(true);
  const [kbLoadError, setKbLoadError] = useState(false);
  const [modelLoadError, setModelLoadError] = useState(false);

  const [previewMessages, setPreviewMessages] = useState<PreviewMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [saving, setSaving] = useState(false);
  const [unpublishing, setUnpublishing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [dialog, setDialog] = useState<EditorDialog>(null);
  const [activeSection, setActiveSection] = useState<ConfigSection>("basic");

  const promptRef = useRef<HTMLTextAreaElement>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const previewScrollRef = useRef<HTMLDivElement>(null);
  const configScrollRef = useRef<HTMLDivElement>(null);
  const basicSectionRef = useRef<HTMLElement>(null);
  const promptSectionRef = useRef<HTMLElement>(null);
  const modelSectionRef = useRef<HTMLElement>(null);
  const kbSectionRef = useRef<HTMLElement>(null);
  /** 点击分区标签后的程序化滚动锁：滚动结束前不让 scroll-spy 覆盖点击目标。 */
  const configScrollLockRef = useRef<ConfigSection | null>(null);
  const configScrollTimerRef = useRef<number | null>(null);
  // 应用详情请求序号：用于丢弃过期响应（例如创建后立即发布时，旧详情请求不能覆盖已发布状态）。
  const loadRequestRef = useRef(0);
  // 当前调试请求的主动中止标记：点击“停止生成”后，若未产出内容则给出“已停止生成”提示。
  const stopRequestRef = useRef<{ aborted: boolean } | null>(null);
  // 未保存时拦截外壳侧栏/顶栏的站内跳转：记录待重放的按钮与放行标记。
  const pendingExternalTriggerRef = useRef<HTMLElement | null>(null);
  const allowExternalNavRef = useRef(false);
  const sectionRefs = {
    basic: basicSectionRef,
    prompt: promptSectionRef,
    model: modelSectionRef,
    kb: kbSectionRef,
  } as const;

  /**
   * 加载知识库与模型列表：两个接口互不阻塞；失败时保留已加载数据并提示，
   * 允许在对应卡片内单独重试，避免一个元数据接口失败拖垮整个编辑器。
   */
  const loadMeta = useCallback(async () => {
    setMetaLoading(true);
    const [kbResult, modelResult] = await Promise.allSettled([kbApi.list(), modelApi.models("LLM")]);
    setKbLoadError(kbResult.status === "rejected");
    setModelLoadError(modelResult.status === "rejected");
    if (kbResult.status === "fulfilled") setKbs(kbResult.value);
    if (modelResult.status === "fulfilled") setModels(modelResult.value);
    setMetaLoading(false);
    if (kbResult.status === "rejected" || modelResult.status === "rejected") {
      toast("部分配置数据加载失败，可稍后重试");
    }
  }, [toast]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta]);

  // 进入编辑页时读取应用；创建模式则把表单重置为空白。loadKey 用于加载失败后的重试。
  useEffect(() => {
    abort();
    if (!id) {
      setAssistant(null);
      setForm({ ...EMPTY_FORM, kb_ids: [] });
      setParams({ ...INITIAL_PARAMS });
      setParamBaseline({ ...INITIAL_PARAMS });
      setParamErrors({});
      setResetParamsToDefault(false);
      setSavedSnapshot({ form: { ...EMPTY_FORM, kb_ids: [] }, params: { ...INITIAL_PARAMS } });
      setPreviewMessages([]);
      setQuestion("");
      setActiveSection("basic");
      setMoreOpen(false);
      setDialog(null);
      setLoading(false);
      setLoadError(null);
      return;
    }
    let alive = true;
    const requestId = loadRequestRef.current + 1;
    loadRequestRef.current = requestId;
    setLoading(true);
    setLoadError(null);
    setMoreOpen(false);
    setDialog(null);
    assistantApi.get(id)
      .then((data) => {
        if (!alive || requestId !== loadRequestRef.current) return;
        const loadedForm: EditorForm = {
          name: data.name,
          description: data.description ?? "",
          system_prompt: data.system_prompt,
          model_id: data.model_id ?? "",
          kb_ids: [...data.kb_ids],
        };
        const loadedParams = paramsFromModel(data.config?.model_params as Record<string, unknown> | undefined);
        setAssistant(data);
        setForm(loadedForm);
        setParams({ ...loadedParams });
        setParamBaseline({ ...loadedParams });
        setParamErrors({});
        setResetParamsToDefault(false);
        setSavedSnapshot({ form: { ...loadedForm, kb_ids: [...loadedForm.kb_ids] }, params: { ...loadedParams } });
        setPreviewMessages([]);
        setQuestion("");
        setActiveSection("basic");
      })
      .catch((loadFailure: unknown) => {
        if (!alive || requestId !== loadRequestRef.current) return;
        setLoadError(errorMessage(loadFailure, "加载应用失败"));
      })
      .finally(() => {
        if (alive && requestId === loadRequestRef.current) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [id, loadKey, abort]);

  // 页面卸载时中止未完成的调试流，避免后台继续消耗模型调用。
  useEffect(() => () => {
    abort();
  }, [abort]);

  // 调试消息更新（含流式增量）时自动滚到底部，保证看到最新输出。
  useEffect(() => {
    const scroller = previewScrollRef.current;
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }, [previewMessages]);

  // 点击「更多」菜单之外区域或按 Esc 时关闭菜单。
  useEffect(() => {
    if (!moreOpen) return;
    /** 点击菜单外区域关闭更多操作菜单。 */
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest("[data-sp-menu]")) return;
      setMoreOpen(false);
    };
    /** Esc 关闭更多操作菜单。 */
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreOpen(false);
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [moreOpen]);

  const kbNameById = useMemo(() => new Map(kbs.map((kb) => [kb.id, kb.name])), [kbs]);
  const modelNameById = useMemo(
    () => new Map(models.map((model) => [model.id, model.display_name || model.model_name])),
    [models],
  );

  /** dirty 判定：表单字段、参数或知识库绑定（忽略顺序）相对已保存快照有变化，或点了“恢复默认”。 */
  const dirty = useMemo(() => {
    const savedForm = savedSnapshot.form;
    const formChanged =
      form.name !== savedForm.name ||
      form.description !== savedForm.description ||
      form.system_prompt !== savedForm.system_prompt ||
      form.model_id !== savedForm.model_id ||
      !sameIdSet(form.kb_ids, savedForm.kb_ids);
    const paramsChanged = (Object.keys(MODEL_PARAM_RULES) as ModelParamKey[]).some(
      (key) => (params[key] ?? "") !== (savedSnapshot.params[key] ?? ""),
    );
    return formChanged || paramsChanged || resetParamsToDefault;
  }, [form, params, resetParamsToDefault, savedSnapshot]);

  /** 仅在编辑内容已就绪后，未保存更改才需要离开确认（加载中/加载失败直接离开）。 */
  const hasUnsavedChanges = dirty && !loading && !loadError;
  const busyAction = saving || unpublishing || removing;

  // 有未保存修改时，刷新或关闭浏览器标签页触发浏览器原生离开确认。
  useEffect(() => {
    if (!hasUnsavedChanges) return;
    /** 浏览器关闭/刷新前提示未保存更改（站内路由由本页返回、面包屑与链接统一拦截）。 */
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [hasUnsavedChanges]);

  // 外壳侧栏/顶栏直接调用 navigate，页面无法用 useBlocker（项目未使用 data router）；
  // 因此在捕获阶段拦截这些站内跳转按钮，弹出确认后再重放原点击，避免未保存修改被静默丢弃。
  useEffect(() => {
    if (!hasUnsavedChanges) return;
    /** 捕获外壳导航按钮点击：未保存时阻止跳转并打开确认弹窗；确认后放行重放的点击。 */
    const handleShellClick = (event: MouseEvent) => {
      if (allowExternalNavRef.current) {
        allowExternalNavRef.current = false;
        return;
      }
      const target = event.target;
      if (!(target instanceof Element)) return;
      const trigger = target.closest<HTMLElement>(
        ".ws-module-item, .ws-recent-item, .ws-nav-item, .ws-user-settings",
      );
      if (!trigger) return;
      event.preventDefault();
      event.stopPropagation();
      pendingExternalTriggerRef.current = trigger;
      setDialog({ kind: "leave-external" });
    };
    document.addEventListener("click", handleShellClick, true);
    return () => document.removeEventListener("click", handleShellClick, true);
  }, [hasUnsavedChanges]);

  /** 关闭确认弹窗；供 ConfirmDialog 作为稳定回调，busy 状态由弹窗自身拦截。 */
  const closeDialog = useCallback(() => {
    pendingExternalTriggerRef.current = null;
    setDialog(null);
  }, []);

  /** 站内离开：有未保存更改时先弹自定义确认，否则直接跳转。 */
  const leaveTo = (target: string) => {
    if (busyAction) return;
    if (hasUnsavedChanges) {
      pendingExternalTriggerRef.current = null;
      setDialog({ kind: "leave", target });
      return;
    }
    navigate(target);
  };

  /**
   * 组装保存/发布请求体：只提交相对基准改动过的模型参数，
   * 未改动字段保持原有 config 或继续沿用模型默认，避免把默认值固化。
   */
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

  /**
   * 保存（可选同时发布）：保持原有 create/patch → publish 流程。
   * 保存成功后立即同步参数基准与已保存快照，因此即使随后发布失败，也不会误报“未保存”。
   */
  const save = async (publish = false) => {
    if (busyAction) return;
    if (!form.name.trim()) {
      toast("应用名称必填");
      return;
    }
    const paramError = validateAllParams(params);
    if (paramError) {
      toast(paramError);
      return;
    }
    setSaving(true);
    try {
      const payload = buildPayload();
      let target = assistant;
      if (!target) {
        target = await assistantApi.create(payload);
        setAssistant(target);
        navigate(`/studio/app/${target.id}/edit`, { replace: true });
      } else {
        target = await assistantApi.patch(target.id, payload);
        setAssistant(target);
      }
      // 新建/保存后刷新侧栏最近使用与知识库引用统计，不必等整页刷新。
      void qc.invalidateQueries({ queryKey: ["assistants"] });

      // 保存已成功：同步基准与快照；恢复默认时把参数重置为模型默认并清除应用级覆盖标志。
      if (resetParamsToDefault) {
        const defaults = paramsFromModel(target.model_id ? models.find((model) => model.id === target.model_id)?.params : undefined);
        setResetParamsToDefault(false);
        setParams({ ...defaults });
        setParamBaseline({ ...defaults });
        setParamErrors({});
        setSavedSnapshot({ form: { ...form, kb_ids: [...form.kb_ids] }, params: { ...defaults } });
      } else {
        setParamBaseline({ ...params });
        setParamErrors({});
        setSavedSnapshot({ form: { ...form, kb_ids: [...form.kb_ids] }, params: { ...params } });
      }

      if (publish) {
        try {
          const published = await assistantApi.publish(target.id);
          // 创建后跳转编辑页会触发一次应用详情请求；发布成功后让该请求失效，
          // 避免它携带旧草稿状态返回并覆盖刚更新的“已发布”徽标。
          loadRequestRef.current += 1;
          setLoading(false);
          setLoadError(null);
          setAssistant(published);
          toast("已发布，可以开始对话");
        } catch (publishError: unknown) {
          toast(`已保存，但发布失败：${errorMessage(publishError, "请稍后重试")}`);
        }
      } else {
        toast("已保存");
      }
    } catch (saveError: unknown) {
      toast(errorMessage(saveError, "保存失败"));
    } finally {
      setSaving(false);
    }
  };

  /**
   * 发送调试问题：流式读取 delta/reasoning/reference 事件并写入助手占位消息。
   * 失败时保留已生成内容、记录错误并支持重试；成功与否都不会写入正式会话。
   */
  const runPreview = async (preset?: string) => {
    if (!assistant) {
      toast("请先保存应用");
      return;
    }
    const input = (preset ?? question).trim();
    if (!input) {
      toast("请输入测试问题");
      return;
    }
    if (preset === undefined) setQuestion("");
    const userId = `u-${Date.now()}`;
    const assistantId = `a-${Date.now()}`;
    setPreviewMessages((previous) => [
      ...previous,
      { id: userId, role: "user", content: input },
      { id: assistantId, role: "assistant", content: "" },
    ]);
    let answer = "";
    let thinking = "";
    const references: MessageReferenceItem[] = [];
    let failed = false;
    // 每次请求独立记录“是否被用户主动停止”，避免上一次请求的停止标记影响下一次发送。
    const requestState = { aborted: false };
    stopRequestRef.current = requestState;

    /** 把当前累计的正文、思考过程与引用同步到助手占位消息。 */
    const updateAssistant = () => {
      setPreviewMessages((previous) => previous.map((message) => (
        message.id === assistantId
          ? {
              ...message,
              content: answer,
              reasoning: thinking || undefined,
              references: references.length ? [...references] : undefined,
            }
          : message
      )));
    };

    /** 记录失败状态并提示；同一次请求只处理一次，避免 error 事件与 onError 重复 toast。 */
    const fail = (errorText: string) => {
      if (failed) return;
      failed = true;
      toast(errorText);
      setPreviewMessages((previous) => previous.map((item) => (
        item.id === assistantId ? { ...item, error: errorText } : item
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
          } else if (event.type === "reference") {
            references.push(event.data);
            updateAssistant();
          } else if (event.type === "error") {
            fail(event.data.message);
          }
        },
        onError: (message) => fail(message),
      },
    );
    // 用户主动停止且尚未产出任何内容时，给占位消息一个明确结果，避免留下空气泡。
    if (!answer && !failed && requestState.aborted) {
      setPreviewMessages((previous) => previous.map((item) => (
        item.id === assistantId ? { ...item, content: "已停止生成。" } : item
      )));
    }
  };

  /** 停止当前调试生成：先标记主动中止，再中断 SSE 请求。 */
  const handleStop = () => {
    if (stopRequestRef.current) stopRequestRef.current.aborted = true;
    abort();
  };

  /** 重试失败的那条调试回答：移除失败的问答后重新发送同一问题。 */
  const retryPreview = (assistantMessageId: string) => {
    if (streaming) return;
    const index = previewMessages.findIndex((message) => message.id === assistantMessageId);
    const userMessage = index > 0 ? previewMessages[index - 1] : null;
    if (!userMessage || userMessage.role !== "user") return;
    const input = userMessage.content;
    setPreviewMessages((previous) => previous.filter(
      (message) => message.id !== assistantMessageId && message.id !== userMessage.id,
    ));
    void runPreview(input);
  };

  /** 调试输入框键盘处理：Enter 发送、Shift+Enter 换行；输入法组合输入期间不拦截。 */
  const handleComposerKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    if (streaming || !question.trim()) return;
    void runPreview();
  };

  /** 点击推荐问题：填入输入框并聚焦，由用户确认后发送，避免误触即发请求。 */
  const handleSuggestion = (sample: string) => {
    setQuestion(sample);
    questionRef.current?.focus();
  };

  /** 确认撤回发布：成功后更新为草稿状态并关闭弹窗；失败保留弹窗与表单内容，便于重试。 */
  const handleUnpublish = async () => {
    if (!assistant || unpublishing) return;
    setUnpublishing(true);
    try {
      const updated = await assistantApi.unpublish(assistant.id);
      setAssistant(updated);
      void qc.invalidateQueries({ queryKey: ["assistants"] });
      setDialog(null);
      toast("已撤回为草稿");
    } catch (unpublishError: unknown) {
      toast(errorMessage(unpublishError, "撤回失败"));
    } finally {
      setUnpublishing(false);
    }
  };

  /** 确认删除应用：成功后返回工作室列表；失败保留弹窗与当前表单，便于重试。 */
  const handleDelete = async () => {
    if (!assistant || removing) return;
    setRemoving(true);
    try {
      await assistantApi.remove(assistant.id);
      void qc.invalidateQueries({ queryKey: ["assistants"] });
      setDialog(null);
      toast("已删除应用");
      navigate("/studio/workspace");
    } catch (deleteError: unknown) {
      toast(errorMessage(deleteError, "删除失败"));
    } finally {
      setRemoving(false);
    }
  };

  /** 确认弹窗统一入口：按当前弹窗类型执行放弃更改 / 撤回 / 删除。 */
  const handleDialogConfirm = () => {
    if (!dialog) return;
    if (dialog.kind === "leave") {
      const target = dialog.target;
      setDialog(null);
      navigate(target);
      return;
    }
    if (dialog.kind === "leave-external") {
      const trigger = pendingExternalTriggerRef.current;
      pendingExternalTriggerRef.current = null;
      setDialog(null);
      if (trigger && trigger.isConnected) {
        // 重放原按钮点击，交给外壳自己的 onClick 完成跳转；放行标记只对这一次点击生效。
        allowExternalNavRef.current = true;
        trigger.click();
        allowExternalNavRef.current = false;
      } else {
        // 极少数情况下原按钮已被重渲染移除（如最近使用列表刷新），退回到工作室列表。
        navigate("/studio/workspace");
      }
      return;
    }
    if (dialog.kind === "unpublish") {
      void handleUnpublish();
      return;
    }
    void handleDelete();
  };

  /** 勾选/取消知识库绑定；不改动其他表单字段。 */
  const toggleKb = (kbId: string) => {
    setForm((previous) => ({
      ...previous,
      kb_ids: previous.kb_ids.includes(kbId)
        ? previous.kb_ids.filter((item) => item !== kbId)
        : [...previous.kb_ids, kbId],
    }));
  };

  /** 在提示词光标位置插入变量；若输入框未聚焦则追加到末尾。 */
  const insertToken = (token: string) => {
    const element = promptRef.current;
    const startAt = element?.selectionStart ?? form.system_prompt.length;
    const endAt = element?.selectionEnd ?? startAt;
    const next = form.system_prompt.slice(0, startAt) + token + form.system_prompt.slice(endAt);
    setForm((previous) => ({ ...previous, system_prompt: next }));
    requestAnimationFrame(() => {
      element?.focus();
      const cursor = startAt + token.length;
      element?.setSelectionRange(cursor, cursor);
    });
  };

  /** 恢复模型默认：把当前模型默认值填回参数面板，并在保存时清空应用级覆盖。 */
  const handleResetParams = () => {
    const defaults = paramsFromModel(models.find((model) => model.id === form.model_id)?.params);
    setParams({ ...defaults });
    setParamBaseline({ ...defaults });
    setParamErrors({});
    setResetParamsToDefault(true);
    toast("已恢复模型默认，保存后生效");
  };

  /** 切换模型：把参数面板同步为新模型默认值；改动要保存后才会生效。 */
  const handleModelChange = (modelId: string) => {
    setForm((previous) => ({ ...previous, model_id: modelId }));
    const selected = models.find((model) => model.id === modelId);
    if (selected) {
      const defaults = paramsFromModel(selected.params);
      setParams({ ...defaults });
      setParamBaseline({ ...defaults });
      setParamErrors({});
    }
  };

  /** 渲染单个模型参数输入；失焦时校验并在字段下方展示错误，不阻塞输入。 */
  const renderParamField = (key: ModelParamKey) => {
    const rule = MODEL_PARAM_RULES[key];
    return (
      <div className="sp-param" key={key}>
        <div className="sp-param-head">
          <label htmlFor={`sp-param-${key}`}>{rule.label}</label>
          <span>{rule.min}–{rule.max}</span>
        </div>
        <input
          id={`sp-param-${key}`}
          className={cn("sp-input", paramErrors[key] && "sp-is-error")}
          type="number"
          step={rule.step}
          min={rule.min}
          max={rule.max}
          value={params[key] ?? ""}
          aria-label={rule.label}
          aria-invalid={Boolean(paramErrors[key])}
          onChange={(event) => setParams({ ...params, [key]: event.target.value })}
          onBlur={(event) => setParamErrors((previous) => ({ ...previous, [key]: validateParam(key, event.target.value) }))}
        />
        {paramErrors[key] ? <span className="sp-field-error">{paramErrors[key]}</span> : null}
      </div>
    );
  };

  /** 点击配置分区标签：滚动到对应卡片并立即高亮。 */
  const jumpToSection = (key: ConfigSection) => {
    const container = configScrollRef.current;
    const target = sectionRefs[key].current;
    setActiveSection(key);
    if (!container || !target) return;
    // 锁定高亮到点击目标，避免滚动到底部时被 scroll-spy 改成“知识库绑定”。
    configScrollLockRef.current = key;
    if (configScrollTimerRef.current !== null) window.clearTimeout(configScrollTimerRef.current);
    const releaseForKey = () => {
      if (configScrollLockRef.current !== key) return;
      configScrollLockRef.current = null;
      if (configScrollTimerRef.current !== null) {
        window.clearTimeout(configScrollTimerRef.current);
        configScrollTimerRef.current = null;
      }
    };
    container.addEventListener("scrollend", releaseForKey, { once: true });
    configScrollTimerRef.current = window.setTimeout(releaseForKey, 900);
    // 窄屏堆叠布局下配置区不再内部滚动，改为滚动外层页面到目标卡片。
    if (container.scrollHeight <= container.clientHeight + 1) {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    const containerTop = container.getBoundingClientRect().top;
    const offset = target.getBoundingClientRect().top - containerTop;
    container.scrollTo({ top: Math.max(0, container.scrollTop + offset - 8), behavior: "smooth" });
  };

  /** 配置区滚动时同步高亮当前分区；滚到底部时高亮最后一项，避免最后一段无法激活。 */
  const handleConfigScroll = () => {
    const container = configScrollRef.current;
    if (!container) return;
    // 标签点击触发的平滑滚动期间保留目标高亮，滚动结束后再恢复滚动监听。
    if (configScrollLockRef.current) return;
    const containerTop = container.getBoundingClientRect().top;
    let current: ConfigSection = "basic";
    for (const tab of CONFIG_TABS) {
      const section = sectionRefs[tab.key].current;
      if (section && section.getBoundingClientRect().top - containerTop <= 36) current = tab.key;
    }
    if (container.scrollTop + container.clientHeight >= container.scrollHeight - 4) {
      current = CONFIG_TABS[CONFIG_TABS.length - 1].key;
    }
    setActiveSection((previous) => (previous === current ? previous : current));
  };

  // 模型下拉选项：模型列表失败或当前模型已停用时，保留已保存的 model_id，避免编辑时被清空。
  const modelOptions = useMemo(() => {
    const options = models.map((model) => ({
      value: model.id,
      label: model.display_name || model.model_name,
    }));
    if (form.model_id && !options.some((option) => option.value === form.model_id)) {
      options.unshift({ value: form.model_id, label: `${form.model_id}（当前配置）` });
    }
    return [{ value: "", label: "默认模型" }, ...options];
  }, [form.model_id, models]);

  // 预览上下文与建议问题均基于“已保存版本”，与右侧调试实际使用的版本保持一致。
  const previewKbNames = useMemo(
    () => resolveKbNames(assistant?.kb_ids ?? [], kbNameById),
    [assistant?.kb_ids, kbNameById],
  );
  const previewKbLabel = previewKbNames.length > 0 ? previewKbNames.join("、") : "未绑定知识库";
  const previewModelLabel = assistant ? resolveModelLabel(assistant.model_id, modelNameById) : "保存后确定";
  const suggestions = useMemo(
    () => buildPreviewSuggestions(assistant?.name ?? "", previewKbNames),
    [assistant?.name, previewKbNames],
  );

  const currentName = form.name.trim() || assistant?.name || "未命名应用";
  const displayName = form.name.trim() || assistant?.name || (isEdit ? "编辑应用" : "新建应用");
  const headerTitle = loading ? "加载应用…" : loadError ? "编辑应用" : displayName;
  const isPublished = assistant?.status === "published";
  const statusLabel = !assistant ? "新应用" : isPublished ? "已发布" : "草稿";
  const statusTone = !assistant ? "sp-tag-blue" : isPublished ? "sp-tag-green" : "sp-tag-amber";
  const showChrome = !loading && !loadError;
  const saveStateText = saving ? "保存中…" : !assistant ? "尚未保存" : dirty ? "未保存" : "已保存";
  const saveStateClass = saving || !assistant || dirty ? "sp-is-dirty" : "sp-is-clean";
  const previewEmpty = previewMessages.length === 0;
  // 预览区的“未保存”状态：新建应用尚未保存也视为未保存，避免误显示“已保存”。
  const previewHasUnsaved = !assistant || dirty;

  // 确认弹窗文案按类型切换；未打开时使用“放弃更改”默认值（不会渲染）。
  const dialogView = dialog?.kind === "delete"
    ? {
        title: `删除应用「${currentName}」？`,
        description: "删除后应用无法恢复；已有的应用对话记录会保留，但会与该应用解除关联，无法继续在该应用下对话。",
        confirmText: "删除应用",
        cancelText: "取消",
        tone: "danger" as const,
        icon: "trash" as const,
      }
    : dialog?.kind === "unpublish"
      ? {
          title: `撤回「${currentName}」的发布？`,
          description: "撤回后应用会变为草稿，用户将无法再从工作室进入该应用对话；已有对话记录不受影响。",
          confirmText: "撤回发布",
          cancelText: "取消",
          tone: "primary" as const,
          icon: "alert-triangle" as const,
        }
      : {
          title: "放弃未保存的更改？",
          description: "当前页面的修改尚未保存，离开后这些修改将丢失。",
          confirmText: "放弃并离开",
          cancelText: "继续编辑",
          tone: "danger" as const,
          icon: "alert-triangle" as const,
        };
  const dialogBusy = dialog?.kind === "delete" ? removing : dialog?.kind === "unpublish" ? unpublishing : false;

  return (
    <main className="main-scroll sp-editor">
      <div className="sp-editor-inner">
        <header className="sp-ed-head">
          <div className="sp-ed-head-copy">
            <nav className="sp-crumbs" aria-label="面包屑">
              <button type="button" className="sp-crumb-link" onClick={() => leaveTo("/studio")}>个人工坊</button>
              <Icon name="chevron-right" />
              <button type="button" className="sp-crumb-link" onClick={() => leaveTo("/studio/workspace")}>工作室</button>
              <Icon name="chevron-right" />
              <span className="sp-crumb-current">{isEdit ? "编辑应用" : "新建应用"}</span>
            </nav>
            <div className="sp-ed-title-row">
              <span className="sp-app-ico sp-tone-blue"><Icon name="bot" /></span>
              <h1>{headerTitle}</h1>
              {showChrome ? (
                <>
                  <span className={cn("sp-tag", statusTone)}>{statusLabel}</span>
                  <span className={cn("sp-saved-note", saveStateClass)}>
                    <span className="dot" />
                    {saveStateText}
                  </span>
                </>
              ) : null}
            </div>
          </div>
          <div className="sp-ed-actions">
            <button
              type="button"
              className="sp-btn sp-btn-ghost"
              disabled={busyAction}
              onClick={() => leaveTo("/studio/workspace")}
            >
              <Icon name="arrow-left" />
              <span>返回</span>
            </button>
            {showChrome ? (
              <>
                <button
                  type="button"
                  className="sp-btn sp-btn-primary"
                  disabled={busyAction}
                  onClick={() => void save(false)}
                >
                  <Icon name="check" />
                  <span>{saving ? "保存中…" : "保存"}</span>
                </button>
                {isPublished ? (
                  <button
                    type="button"
                    className="sp-btn sp-btn-ghost"
                    disabled={busyAction}
                    onClick={() => setDialog({ kind: "unpublish" })}
                  >
                    <Icon name="refresh" />
                    <span>撤回</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    className="sp-btn sp-btn-ghost"
                    disabled={busyAction}
                    title={dirty ? "发布前会先保存当前更改" : "发布应用"}
                    onClick={() => void save(true)}
                  >
                    <Icon name="arrow-up" />
                    <span>发布</span>
                  </button>
                )}
                {assistant ? (
                  <div className="sp-more-wrap" data-sp-menu>
                    <button
                      type="button"
                      className="sp-ed-icon-btn"
                      aria-label="更多操作"
                      aria-haspopup="menu"
                      aria-expanded={moreOpen}
                      disabled={busyAction}
                      onClick={() => setMoreOpen((previous) => !previous)}
                    >
                      <Icon name="more" />
                    </button>
                    {moreOpen ? (
                      <div className="sp-menu sp-more-menu" role="menu" aria-label="更多操作">
                        <button
                          type="button"
                          role="menuitem"
                          className="sp-menu-item sp-is-danger"
                          onClick={() => {
                            setMoreOpen(false);
                            setDialog({ kind: "delete" });
                          }}
                        >
                          <Icon name="trash" />
                          <span>删除应用</span>
                        </button>
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </>
            ) : null}
          </div>
        </header>

        {loading ? (
          <div className="sp-state-panel" role="status">
            <span className="sp-spinner" aria-hidden="true" />
            <h2>正在加载应用配置…</h2>
            <p>稍等片刻，正在读取提示词、模型参数与知识库绑定。</p>
          </div>
        ) : loadError ? (
          <div className="sp-state-panel" role="alert">
            <span className="sp-state-ico sp-is-error"><Icon name="alert-triangle" /></span>
            <h2>加载应用失败</h2>
            <p>{loadError}</p>
            <div className="sp-state-actions">
              <button
                type="button"
                className="sp-btn sp-btn-primary"
                onClick={() => setLoadKey((previous) => previous + 1)}
              >
                <Icon name="refresh" />
                <span>重新加载</span>
              </button>
              <button
                type="button"
                className="sp-btn sp-btn-light"
                onClick={() => leaveTo("/studio/workspace")}
              >
                <Icon name="arrow-left" />
                <span>返回工作室</span>
              </button>
            </div>
          </div>
        ) : (
          <div className="sp-editor-layout">
            {/* 左：应用配置 */}
            <section className="sp-panel sp-config-panel" aria-label="应用配置">
              <div className="sp-panel-head">
                <div className="sp-panel-title">
                  <Icon name="settings" />
                  <span>应用配置</span>
                  <span className="sp-panel-sub">保存后才会影响正式对话</span>
                </div>
                <span className="sp-panel-badge">
                  <Icon name="sliders" />
                  <span>配置</span>
                </span>
              </div>

              <div className="sp-config-tabs" role="group" aria-label="配置分区快捷定位">
                {CONFIG_TABS.map((tab) => (
                  <button
                    type="button"
                    key={tab.key}
                    className={cn("sp-config-tab", activeSection === tab.key && "sp-is-active")}
                    aria-pressed={activeSection === tab.key}
                    onClick={() => jumpToSection(tab.key)}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>

              <div className="sp-config-scroll" ref={configScrollRef} onScroll={handleConfigScroll}>
                <section className="sp-fcard" ref={basicSectionRef}>
                  <div className="sp-fcard-head">
                    <div>
                      <h3>基础信息</h3>
                      <p>让使用者一眼知道这个应用能做什么。</p>
                    </div>
                  </div>
                  <div className="sp-field">
                    <label htmlFor="sp-app-name">应用名称 <span className="sp-required">*</span></label>
                    <input
                      id="sp-app-name"
                      className="sp-input"
                      value={form.name}
                      onChange={(event) => setForm((previous) => ({ ...previous, name: event.target.value }))}
                      placeholder="例如：售后咨询助手"
                      autoComplete="off"
                    />
                  </div>
                  <div className="sp-field">
                    <label htmlFor="sp-app-description">描述</label>
                    <input
                      id="sp-app-description"
                      className="sp-input"
                      value={form.description}
                      onChange={(event) => setForm((previous) => ({ ...previous, description: event.target.value }))}
                      placeholder="一句话描述应用的使用场景与边界"
                      autoComplete="off"
                    />
                  </div>
                </section>

                <section className="sp-fcard" ref={promptSectionRef}>
                  <div className="sp-fcard-head">
                    <div>
                      <h3>系统提示词</h3>
                      <p>定义角色、回答风格和安全边界；可以使用下方变量。</p>
                    </div>
                    <span className="sp-fcount">{form.system_prompt.length} 字</span>
                  </div>
                  <textarea
                    ref={promptRef}
                    className="sp-textarea"
                    value={form.system_prompt}
                    onChange={(event) => setForm((previous) => ({ ...previous, system_prompt: event.target.value }))}
                    placeholder="例如：你是一名耐心的售后顾问，只根据给定资料回答……"
                    spellCheck={false}
                    aria-label="系统提示词"
                  />
                  <div className="sp-vars">
                    <span className="sp-vars-label"><Icon name="spark" />可用变量</span>
                    {PROMPT_TOKENS.map((token) => (
                      <button
                        type="button"
                        className="sp-var"
                        key={token}
                        title="点击插入到提示词光标位置"
                        onClick={() => insertToken(token)}
                      >
                        {token}
                      </button>
                    ))}
                  </div>
                </section>

                <section className="sp-fcard" ref={modelSectionRef}>
                  <div className="sp-fcard-head">
                    <div>
                      <h3>模型与参数</h3>
                      <p>未修改的参数会沿用模型默认值。</p>
                    </div>
                    <button
                      type="button"
                      className="sp-link-btn"
                      title="恢复为当前模型默认参数，保存后生效"
                      onClick={handleResetParams}
                    >
                      恢复模型默认
                    </button>
                  </div>
                  <div className="sp-field">
                    <label>模型</label>
                    <Select
                      value={form.model_id}
                      ariaLabel="选择模型"
                      placeholder="请选择模型"
                      options={modelOptions}
                      onChange={handleModelChange}
                    />
                  </div>
                  <div className="sp-param-grid">
                    {renderParamField("temperature")}
                    {renderParamField("top_p")}
                    {renderParamField("max_tokens")}
                  </div>
                  {assistant ? (
                    <p className="sp-note">
                      当前参数来源：{assistant.params_source === "assistant" ? "应用自定义" : assistant.params_source === "model_default" ? "模型默认" : "系统兜底"}
                    </p>
                  ) : null}
                  {modelLoadError ? (
                    <p className="sp-note sp-note-warn">
                      <Icon name="alert-triangle" />
                      <span>模型列表加载失败，已保留当前模型配置；</span>
                      <button type="button" className="sp-link-btn" onClick={() => void loadMeta()}>重新加载</button>
                    </p>
                  ) : null}
                </section>

                <section className="sp-fcard" ref={kbSectionRef}>
                  <div className="sp-fcard-head">
                    <div>
                      <h3>知识库绑定</h3>
                      <p>绑定后，回答会优先参考知识库中检索到的内容。</p>
                    </div>
                    <span className="sp-fcount">已绑定 {form.kb_ids.length} / {kbs.length}</span>
                  </div>
                  {kbLoadError ? (
                    <div className="sp-kb-empty">
                      <Icon name="alert-triangle" />
                      <span>知识库列表加载失败，暂时无法绑定。</span>
                      <button type="button" className="sp-link-btn" onClick={() => void loadMeta()}>重新加载</button>
                    </div>
                  ) : kbs.length === 0 ? (
                    <div className="sp-kb-empty">
                      <Icon name="book" />
                      <span>{metaLoading ? "正在加载知识库…" : "暂无知识库，可先创建知识库后再回来绑定。"}</span>
                      {!metaLoading ? (
                        <button type="button" className="sp-link-btn" onClick={() => leaveTo("/studio/kb")}>
                          前往知识库
                        </button>
                      ) : null}
                    </div>
                  ) : (
                    <div className="sp-kb-list">
                      {kbs.map((kb) => {
                        const selected = form.kb_ids.includes(kb.id);
                        return (
                          <button
                            type="button"
                            key={kb.id}
                            className={cn("sp-kb-item", selected && "sp-is-selected")}
                            aria-pressed={selected}
                            onClick={() => toggleKb(kb.id)}
                          >
                            <span className="sp-kb-check">{selected ? <Icon name="check" /> : null}</span>
                            <span className="sp-kb-ico"><Icon name="book" /></span>
                            <span className="sp-kb-name" title={kb.name}>{kb.name}</span>
                            <span className="sp-kb-meta">{kb.doc_count} 篇文档</span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </section>
              </div>
            </section>

            {/* 右：调试与预览 */}
            <section className="sp-panel sp-preview-panel" aria-label="调试与预览">
              <div className="sp-panel-head">
                <div className="sp-panel-title">
                  <Icon name="sparkles" />
                  <span>调试与预览</span>
                  <span className="sp-panel-sub">基于已保存版本</span>
                </div>
                <div className="sp-panel-tools">
                  <span className={cn("sp-panel-badge", previewHasUnsaved && "sp-is-dirty")}>
                    <Icon name={previewHasUnsaved ? "alert-triangle" : "check"} />
                    <span>{previewHasUnsaved ? "未保存" : "已保存"}</span>
                  </span>
                  <button
                    type="button"
                    className="sp-link-btn"
                    disabled={streaming || previewMessages.length === 0}
                    title="清空调试对话"
                    onClick={() => setPreviewMessages([])}
                  >
                    <Icon name="refresh" />
                    <span>清空对话</span>
                  </button>
                </div>
              </div>

              <div className="sp-pv-context">
                <span>模型：{previewModelLabel}</span>
                <span className="sp-sep">·</span>
                <span className="sp-pv-kb">知识库：{previewKbLabel}</span>
                <span className="sp-pv-context-right">
                  {!assistant
                    ? "保存应用后可开始调试"
                    : dirty
                      ? "有未保存更改，调试仍使用已保存版本"
                      : "调试基于已保存版本"}
                </span>
              </div>

              <div className="sp-pv-thread" ref={previewScrollRef}>
                {previewHasUnsaved ? (
                  <div className="sp-pv-notice">
                    <Icon name="alert-triangle" />
                    <span>
                      {assistant
                        ? "当前有未保存的更改，先保存再调试最新配置；预览始终不会写入正式会话。"
                        : "应用尚未保存，先保存再开始调试；调试内容不会写入正式会话。"}
                    </span>
                  </div>
                ) : null}

                {previewEmpty ? (
                  <div className="sp-pv-empty">
                    <span className="sp-pv-empty-ico"><Icon name="sparkles" /></span>
                    <h3>{assistant ? `试试「${assistant.name || "当前应用"}」` : "保存应用后开始调试"}</h3>
                    <p>
                      {assistant
                        ? "输入一个真实问题，验证提示词、模型参数与知识库绑定的效果。调试内容不会进入正式对话记录。"
                        : "先填写左侧配置并保存应用，右侧就可以测试回答效果。"}
                    </p>
                    {assistant ? (
                      <div className="sp-pv-samples">
                        {suggestions.map((sample) => (
                          <button
                            type="button"
                            className="sp-pv-sample"
                            key={sample}
                            onClick={() => handleSuggestion(sample)}
                          >
                            {sample}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : (
                  previewMessages.map((message) => (
                    <div
                      className={cn("sp-pv-msg", message.role === "user" ? "sp-pv-msg-user" : "sp-pv-msg-ai")}
                      key={message.id}
                    >
                      {message.role === "user" ? (
                        <div className="sp-pv-bubble">{message.content}</div>
                      ) : (
                        <>
                          <span className="sp-pv-ai"><Icon name="spark" /></span>
                          <div className="sp-pv-copy">
                            {message.reasoning ? (
                              <details className="sp-pv-reasoning">
                                <summary>思考过程</summary>
                                <p>{message.reasoning}</p>
                              </details>
                            ) : null}
                            {message.content
                              ? <MarkdownText text={message.content} />
                              : (streaming ? <span className="sp-pv-typing">正在生成…</span> : null)}
                            {message.references && message.references.length > 0 ? (
                              <div className="sp-pv-refs">
                                <span className="sp-pv-refs-label">参考来源</span>
                                {message.references.map((reference, index) => (
                                  <span
                                    className="sp-pv-ref"
                                    key={reference.id || `${reference.document_id ?? "ref"}-${index}`}
                                    title={reference.snippet || reference.filename}
                                  >
                                    <Icon name="file" />
                                    <span>
                                      [{reference.index ?? index + 1}] {reference.filename || "未知文档"}
                                      {reference.page_no ? ` · 第 ${reference.page_no} 页` : ""}
                                    </span>
                                  </span>
                                ))}
                              </div>
                            ) : null}
                            {message.error ? (
                              <div className="sp-pv-error" role="alert">
                                <span><Icon name="alert-triangle" />{message.error}</span>
                                {!streaming ? (
                                  <button
                                    type="button"
                                    className="sp-pv-retry"
                                    onClick={() => retryPreview(message.id)}
                                  >
                                    <Icon name="refresh" />
                                    <span>重试</span>
                                  </button>
                                ) : null}
                              </div>
                            ) : null}
                          </div>
                        </>
                      )}
                    </div>
                  ))
                )}
              </div>

              <div className="sp-pv-composer-wrap">
                <div className="sp-pv-composer">
                  <textarea
                    ref={questionRef}
                    placeholder={assistant ? "输入测试问题…" : "保存应用后可开始调试"}
                    value={question}
                    onChange={(event) => setQuestion(event.target.value)}
                    onKeyDown={handleComposerKeyDown}
                    rows={2}
                    aria-label="调试问题"
                    spellCheck={false}
                  />
                  <div className="sp-pv-tools">
                    <span className="sp-pv-hint"><Icon name="sparkles" />调试内容不写入正式会话</span>
                    {streaming ? (
                      <button type="button" className="sp-pv-stop" onClick={handleStop}>
                        <Icon name="x" />
                        <span>停止生成</span>
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="sp-pv-send"
                      disabled={streaming || !question.trim()}
                      aria-label="发送调试问题"
                      title="发送（Enter）"
                      onClick={() => void runPreview()}
                    >
                      <Icon name="arrow-up" />
                    </button>
                  </div>
                </div>
                <div className="sp-pv-foot">
                  <span>Enter 发送 · Shift + Enter 换行</span>
                  <span>内容由模型生成，重要信息请核对。</span>
                </div>
              </div>
            </section>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={dialog !== null}
        title={dialogView.title}
        description={dialogView.description}
        confirmText={dialogView.confirmText}
        cancelText={dialogView.cancelText}
        tone={dialogView.tone}
        icon={dialogView.icon}
        busy={dialogBusy}
        onCancel={closeDialog}
        onConfirm={handleDialogConfirm}
      />
    </main>
  );
}
