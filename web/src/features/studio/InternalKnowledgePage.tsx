import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { cn } from "@/lib/utils";
import { generalAdminApi } from "@/lib/api";
import type { GeneralKbCategory, KbDocument } from "@/types";
import "./internal-kb.css";

/** 文档状态中文名；与旧 GeneralKbAdminPage 保持一致，覆盖后端全部处理阶段。 */
const STATUS_LABEL: Record<string, string> = {
  uploading: "上传中",
  parsing: "解析中",
  chunking: "切片中",
  embedding: "向量化",
  ready: "就绪",
  failed: "失败",
  pending: "等待中",
  running: "处理中",
  success: "完成",
};

/** 仍会继续推进的文档状态：用于轮询与操作禁用判断。 */
const PROCESSING_STATUSES = new Set(["uploading", "parsing", "chunking", "embedding", "pending", "running"]);

/** 内部资料上传允许的扩展名，与旧页面文件选择器保持一致。 */
const UPLOAD_EXTENSIONS = [".pdf", ".docx", ".md", ".txt", ".xlsx", ".xls", ".csv", ".pptx", ".html", ".htm", ".wps", ".et", ".dps"];
const UPLOAD_ACCEPT = UPLOAD_EXTENSIONS.join(",");
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
const MAX_CATEGORY_NAME_BYTES = 60;
const MAX_CATEGORY_DESC_BYTES = 500;
const MAX_KB_NAME_BYTES = 120;
const DEFAULT_KB_CHUNK_SIZE = "500";
const DEFAULT_KB_CHUNK_OVERLAP = "50";

/** 校验内部知识库切片参数（与个人知识库高级设置一致）；失败返回中文提示，成功返回数值。 */
function parseChunkSettings(sizeText: string, overlapText: string): { size: number; overlap: number } | string {
  const size = Number(sizeText);
  const overlap = Number(overlapText);
  if (!Number.isInteger(size) || size < 100 || size > 2000) return "切片长度需为 100–2000 的整数";
  if (!Number.isInteger(overlap) || overlap < 0 || overlap > 500) return "重叠长度需为 0–500 的整数";
  if (overlap > Math.floor(size / 2)) return "重叠长度不能超过切片长度的一半";
  return { size, overlap };
}

type DocStatusFilter = "all" | "processing" | "ready" | "failed";
type CategoryModalMode = "create" | "edit";

interface CategoryModalState {
  mode: CategoryModalMode;
  id: string | null;
}

interface CategoryFormState {
  name: string;
  description: string;
  rules: string;
  priority: string;
  enabled: boolean;
}

type ConfirmState =
  | { kind: "category"; category: GeneralKbCategory }
  | { kind: "document"; doc: KbDocument }
  | { kind: "orphans"; items: OrphanKb[] };

/** 删除分类后保留、但已没有分类入口的内部知识库。 */
interface OrphanKb {
  id: string;
  name: string;
  doc_count: number;
  size_bytes: number;
  created_at: string | null;
}

const EMPTY_FORM: CategoryFormState = { name: "", description: "", rules: "", priority: "0", enabled: true };

/** 计算 UTF-8 字节数，用于与后端达梦字节上限校验保持一致。 */
function byteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}

/** 提取接口错误文案；非 Error 对象时回退到调用方给定的默认提示。 */
function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

/** 文档大小格式化：B/KB/MB，保留一位小数，避免列表列宽抖动。 */
function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "—";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** 文档上传时间：今天/昨天显示时刻，更早显示日期；非法时间返回空串。 */
function formatDocTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfThatDay = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const dayDiff = Math.round((startOfToday - startOfThatDay) / (24 * 60 * 60 * 1000));
  const time = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  if (dayDiff === 0) return `今天 ${time}`;
  if (dayDiff === 1) return `昨天 ${time}`;
  if (date.getFullYear() === now.getFullYear()) return `${date.getMonth() + 1}月${date.getDate()}日`;
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`;
}

/** 归类文档状态：处理中/就绪/失败/其他，供筛选与计数共用。 */
function docStatusBucket(status: string): "processing" | "ready" | "failed" | "other" {
  if (PROCESSING_STATUSES.has(status)) return "processing";
  if (status === "ready" || status === "success") return "ready";
  if (status === "failed") return "failed";
  return "other";
}

/** 判断文件是否在允许上传的扩展名白名单内。 */
function isAcceptedUpload(filename: string): boolean {
  const lower = filename.toLowerCase();
  return UPLOAD_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

/** 新分类对应的默认内部知识库名称；仅作为空态输入框的初始建议。 */
function defaultKbName(category: GeneralKbCategory): string {
  return `${category.name}库`;
}

/**
 * 内部知识库管理页（/studio/kb/internal，仅管理员）：
 * 左侧分类路由，右侧当前分类的内部资料；支持分类新建/编辑/启停/删除、创建内部知识库、
 * 文档上传/搜索/筛选/重建索引/删除与解析中轮询；全部复用现有 generalAdminApi。
 */
export function InternalKnowledgePage() {
  const navigate = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const moreRef = useRef<HTMLDivElement>(null);

  const [activeId, setActiveId] = useState<string | null>(null);
  const [categoryQuery, setCategoryQuery] = useState("");
  const [docQuery, setDocQuery] = useState("");
  const [docFilter, setDocFilter] = useState<DocStatusFilter>("all");
  const [moreOpen, setMoreOpen] = useState(false);

  const [modal, setModal] = useState<CategoryModalState | null>(null);
  const [form, setForm] = useState<CategoryFormState>({ ...EMPTY_FORM });
  const [formError, setFormError] = useState("");
  const [savingCategory, setSavingCategory] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  const [confirm, setConfirm] = useState<ConfirmState | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);

  const [kbName, setKbName] = useState("");
  const [creatingKb, setCreatingKb] = useState(false);
  const [kbChunkSize, setKbChunkSize] = useState(DEFAULT_KB_CHUNK_SIZE);
  const [kbChunkOverlap, setKbChunkOverlap] = useState(DEFAULT_KB_CHUNK_OVERLAP);
  const [kbAdvancedOpen, setKbAdvancedOpen] = useState(false);
  const [editingKbParams, setEditingKbParams] = useState(false);
  const [editKbSize, setEditKbSize] = useState("");
  const [editKbOverlap, setEditKbOverlap] = useState("");
  const [savingKbParams, setSavingKbParams] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [reindexingId, setReindexingId] = useState<string | null>(null);

  const categoriesQuery = useQuery({
    queryKey: ["general-kb-categories"],
    queryFn: generalAdminApi.categories,
  });
  const orphansQuery = useQuery({
    queryKey: ["general-kb-orphans"],
    queryFn: generalAdminApi.orphanKbs,
  });
  const orphanKbs = useMemo(() => orphansQuery.data ?? [], [orphansQuery.data]);
  /** 保持空数组引用稳定，避免 useMemo/useEffect 依赖在每次渲染时变化。 */
  const categories = useMemo(() => categoriesQuery.data ?? [], [categoriesQuery.data]);

  // 仅在尚未选中分类时自动选中首项；新建分类后 activeId 会指向新 ID，不能在列表刷新前被回退覆盖。
  useEffect(() => {
    if (categories.length === 0) {
      if (activeId !== null) setActiveId(null);
      return;
    }
    if (!activeId) setActiveId(categories[0].id);
  }, [categories, activeId]);

  const active = useMemo(
    () => categories.find((category) => category.id === activeId) ?? categories[0] ?? null,
    [categories, activeId],
  );
  const hasKb = Boolean(active?.kb_id);

  // 当前分类文档；KB 存在才加载，仍有处理中的文档时每 2 秒刷新。
  const docsQuery = useQuery({
    queryKey: ["general-kb-docs", active?.id],
    queryFn: () => generalAdminApi.documents(active!.id),
    enabled: hasKb,
    refetchInterval: (query) => {
      const rows = (query.state.data ?? []) as KbDocument[];
      return rows.some((doc) => PROCESSING_STATUSES.has(doc.status)) ? 2000 : false;
    },
  });
  /** 保持空数组引用稳定，供筛选与统计的 useMemo 使用。 */
  const docs = useMemo(() => docsQuery.data ?? [], [docsQuery.data]);
  const docsLoading = hasKb && docsQuery.isLoading;
  const docsError = hasKb && docsQuery.isError;

  // 当前分类内部知识库的切片参数与嵌入模型快照（只读展示，可在面板内编辑切片参数）。
  const kbInfoQuery = useQuery({
    queryKey: ["general-kb-info", active?.id],
    queryFn: () => generalAdminApi.knowledgeBase(active!.id),
    enabled: hasKb,
  });
  const kbInfo = kbInfoQuery.data;

  // 切换分类时清空资料搜索与筛选，避免把上一个分类的条件带过来。
  useEffect(() => {
    setDocQuery("");
    setDocFilter("all");
    setMoreOpen(false);
    setEditingKbParams(false);
    setKbAdvancedOpen(false);
    setKbChunkSize(DEFAULT_KB_CHUNK_SIZE);
    setKbChunkOverlap(DEFAULT_KB_CHUNK_OVERLAP);
  }, [active?.id]);

  const filteredCategories = useMemo(() => {
    const keyword = categoryQuery.trim().toLowerCase();
    if (!keyword) return categories;
    return categories.filter((category) =>
      category.name.toLowerCase().includes(keyword)
      || (category.description ?? "").toLowerCase().includes(keyword)
      || category.route_rules.some((rule) => rule.toLowerCase().includes(keyword)));
  }, [categories, categoryQuery]);

  const docCounts = useMemo(() => {
    const counts = { processing: 0, ready: 0, failed: 0 };
    for (const doc of docs) {
      const bucket = docStatusBucket(doc.status);
      if (bucket === "processing") counts.processing += 1;
      else if (bucket === "ready") counts.ready += 1;
      else if (bucket === "failed") counts.failed += 1;
    }
    return counts;
  }, [docs]);

  const totalSize = useMemo(() => docs.reduce((sum, doc) => sum + (Number(doc.size) || 0), 0), [docs]);
  const totalChunks = useMemo(() => docs.reduce((sum, doc) => sum + (Number(doc.chunk_count) || 0), 0), [docs]);

  const filteredDocs = useMemo(() => {
    const keyword = docQuery.trim().toLowerCase();
    return docs.filter((doc) => {
      const bucket = docStatusBucket(doc.status);
      if (docFilter !== "all" && bucket !== docFilter) return false;
      if (!keyword) return true;
      return doc.filename.toLowerCase().includes(keyword)
        || (doc.error_msg ?? "").toLowerCase().includes(keyword);
    });
  }, [docs, docFilter, docQuery]);

  // 弹窗打开时禁止背景滚动，并支持 Esc 关闭（保存/删除中不关闭）。
  useEffect(() => {
    if (!modal && !confirm) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirm) {
        if (!confirmBusy) setConfirm(null);
      } else if (modal && !savingCategory) {
        setModal(null);
        setFormError("");
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [modal, confirm, savingCategory, confirmBusy]);

  // 点击“更多”菜单外部时收起菜单。
  useEffect(() => {
    if (!moreOpen) return;
    const onMouseDown = (event: MouseEvent) => {
      if (!moreRef.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    document.addEventListener("mousedown", onMouseDown);
    return () => document.removeEventListener("mousedown", onMouseDown);
  }, [moreOpen]);

  const selectCategory = useCallback((category: GeneralKbCategory) => {
    setActiveId(category.id);
    setKbName("");
    setMoreOpen(false);
    setEditingKbParams(false);
    setKbAdvancedOpen(false);
    setKbChunkSize(DEFAULT_KB_CHUNK_SIZE);
    setKbChunkOverlap(DEFAULT_KB_CHUNK_OVERLAP);
  }, []);

  const openCreateModal = useCallback(() => {
    setMoreOpen(false);
    setForm({ ...EMPTY_FORM });
    setFormError("");
    setModal({ mode: "create", id: null });
  }, []);

  const openEditModal = useCallback((category: GeneralKbCategory) => {
    setMoreOpen(false);
    setForm({
      name: category.name,
      description: category.description ?? "",
      rules: category.route_rules.join("\n"),
      priority: String(category.priority),
      enabled: category.enabled,
    });
    setFormError("");
    setModal({ mode: "edit", id: category.id });
  }, []);

  /** 关闭分类弹窗；保存中忽略关闭，避免请求未完成时丢失表单。 */
  const closeCategoryModal = useCallback(() => {
    if (savingCategory) return;
    setModal(null);
    setFormError("");
  }, [savingCategory]);

  /** 表单内路由规则实时预览：最多展示前三条，空行忽略。 */
  const rulePreview = useMemo(
    () => form.rules.split(/\r?\n/).map((rule) => rule.trim()).filter(Boolean).slice(0, 3),
    [form.rules],
  );

  /** 校验并提交分类表单：新建调用 createCategory，编辑调用 updateCategory。 */
  const handleSaveCategory = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (savingCategory || !modal) return;
    const name = form.name.trim();
    const description = form.description.trim();
    const routeRules = form.rules.split(/\r?\n/).map((rule) => rule.trim()).filter(Boolean);
    const priority = Number(form.priority);

    if (!name) {
      setFormError("请填写分类名称");
      return;
    }
    if (byteLength(name) > MAX_CATEGORY_NAME_BYTES) {
      setFormError("分类名称最多 60 字节（约 20 个汉字）");
      return;
    }
    if (byteLength(description) > MAX_CATEGORY_DESC_BYTES) {
      setFormError("语义描述最多 500 字节（约 166 个汉字）");
      return;
    }
    if (form.priority.trim() === "" || !Number.isInteger(priority)) {
      setFormError("优先级需要填写整数");
      return;
    }

    setSavingCategory(true);
    setFormError("");
    try {
      const body = { name, description, route_rules: routeRules, priority, enabled: form.enabled };
      if (modal.mode === "edit" && modal.id) {
        await generalAdminApi.updateCategory(modal.id, body);
        toast("分类已保存，下一次提问立即生效");
        setActiveId(modal.id);
      } else {
        const created = await generalAdminApi.createCategory(body);
        toast("分类已创建，下一次提问立即生效");
        setActiveId(created.id);
        setKbName("");
      }
      setModal(null);
      await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
    } catch (error) {
      setFormError(errorText(error, "保存分类失败，请稍后重试"));
    } finally {
      setSavingCategory(false);
    }
  };

  /** 启用/停用当前分类；成功后刷新分类列表。 */
  const handleToggleEnabled = async () => {
    if (!active || togglingId) return;
    setTogglingId(active.id);
    try {
      const updated = await generalAdminApi.updateCategory(active.id, { enabled: !active.enabled });
      toast(updated.enabled ? "已启用分类" : "已停用分类，通用对话不再路由到本分类");
      await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
    } catch (error) {
      toast(errorText(error, "更新分类状态失败"));
    } finally {
      setTogglingId(null);
    }
  };

  /** 执行删除确认：分类删除保留知识库与文档；文档删除移除原文、切片与索引。 */
  const handleConfirmDelete = async () => {
    if (!confirm || confirmBusy) return;
    setConfirmBusy(true);
    try {
      if (confirm.kind === "orphans") {
        for (const kb of confirm.items) await generalAdminApi.deleteOrphanKb(kb.id);
        toast(`已清理 ${confirm.items.length} 个未关联内部知识库`);
        setConfirm(null);
        await qc.invalidateQueries({ queryKey: ["general-kb-orphans"] });
      } else if (confirm.kind === "category") {
        const currentIndex = categories.findIndex((category) => category.id === confirm.category.id);
        const remaining = categories.filter((category) => category.id !== confirm.category.id);
        const next = remaining[Math.min(Math.max(currentIndex, 0), remaining.length - 1)] ?? null;
        await generalAdminApi.deleteCategory(confirm.category.id);
        toast(`分类「${confirm.category.name}」已删除，内部知识库与文档仍保留`);
        setConfirm(null);
        setActiveId(next?.id ?? null);
        setKbName("");
        await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
        await qc.invalidateQueries({ queryKey: ["general-kb-orphans"] });
      } else {
        await generalAdminApi.deleteDocument(confirm.doc.id);
        toast(`已删除文档「${confirm.doc.filename}」`);
        setConfirm(null);
        await qc.invalidateQueries({ queryKey: ["general-kb-docs", active?.id] });
        await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
      }
    } catch (error) {
      toast(errorText(
        error,
        confirm.kind === "category" ? "删除分类失败" : confirm.kind === "document" ? "删除文档失败" : "清理未关联知识库失败",
      ));
    } finally {
      setConfirmBusy(false);
    }
  };

  /** 为当前分类创建内部知识库；成功后分类刷新，资料区自动切到可上传状态。 */
  const handleCreateKb = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!active || creatingKb) return;
    const name = (kbName || defaultKbName(active)).trim();
    if (!name) {
      toast("请输入内部知识库名称");
      return;
    }
    if (byteLength(name) > MAX_KB_NAME_BYTES) {
      toast("知识库名称过长，请控制在 120 字节以内");
      return;
    }
    const chunkSettings = parseChunkSettings(kbChunkSize, kbChunkOverlap);
    if (typeof chunkSettings === "string") {
      toast(chunkSettings);
      return;
    }
    setCreatingKb(true);
    try {
      await generalAdminApi.createKb(active.id, {
        name,
        chunk_size: chunkSettings.size,
        chunk_overlap: chunkSettings.overlap,
      });
      toast("内部知识库已创建");
      setKbName("");
      setKbAdvancedOpen(false);
      setKbChunkSize(DEFAULT_KB_CHUNK_SIZE);
      setKbChunkOverlap(DEFAULT_KB_CHUNK_OVERLAP);
      await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
      await qc.invalidateQueries({ queryKey: ["general-kb-docs", active.id] });
    } catch (error) {
      toast(errorText(error, "创建内部知识库失败，请稍后重试"));
    } finally {
      setCreatingKb(false);
    }
  };

  /** 保存内部知识库切片参数；嵌入模型快照只读，不随此请求修改。 */
  const handleSaveKbParams = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!active?.kb_id || savingKbParams) return;
    const chunkSettings = parseChunkSettings(editKbSize, editKbOverlap);
    if (typeof chunkSettings === "string") {
      toast(chunkSettings);
      return;
    }
    setSavingKbParams(true);
    try {
      await generalAdminApi.updateKnowledgeBase(active.kb_id, {
        chunk_size: chunkSettings.size,
        chunk_overlap: chunkSettings.overlap,
      });
      toast("切片参数已保存，仅对之后上传或重建索引的文档生效");
      setEditingKbParams(false);
      await qc.invalidateQueries({ queryKey: ["general-kb-info", active.id] });
    } catch (error) {
      toast(errorText(error, "保存切片参数失败，请稍后重试"));
    } finally {
      setSavingKbParams(false);
    }
  };

  /** 上传一批文档：前端先按扩展名、空文件与 20MB 上限过滤，再调用现有上传接口。 */
  const handleFiles = async (files: File[]) => {
    if (!active?.kb_id || uploading || files.length === 0) return;
    const candidates = files.filter((file) => file.size > 0);
    if (candidates.length === 0) {
      toast("没有可上传的文件");
      return;
    }
    const accepted = candidates.filter((file) => isAcceptedUpload(file.name));
    const rejected = candidates.filter((file) => !isAcceptedUpload(file.name));
    if (rejected.length > 0) {
      toast(`已跳过不支持的文件：${rejected.map((file) => file.name).join("、")}`);
    }
    const withinSize = accepted.filter((file) => file.size <= MAX_UPLOAD_BYTES);
    const oversized = accepted.filter((file) => file.size > MAX_UPLOAD_BYTES);
    if (oversized.length > 0) {
      toast(`文件过大：${oversized.map((file) => file.name).join("、")}（单文件上限 20MB）`);
    }
    if (withinSize.length === 0) return;

    setUploading(true);
    try {
      const result = await generalAdminApi.upload(active.kb_id, withinSize);
      toast(`已提交 ${result.length} 个文档的处理任务`);
      await qc.invalidateQueries({ queryKey: ["general-kb-docs", active.id] });
      await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
    } catch (error) {
      toast(errorText(error, "上传文档失败，请稍后重试"));
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  /** 文件选择器变更：取出文件后立即清空 input，允许重复选择同一文件。 */
  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files ? Array.from(event.target.files) : [];
    event.target.value = "";
    if (files.length > 0) void handleFiles(files);
  };

  /** 拖拽进入上传区：阻止浏览器默认打开文件。 */
  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    if (!uploading) setDragActive(true);
  };

  /** 拖拽离开上传区：恢复默认边框。 */
  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragActive(false);
  };

  /** 拖拽放下：收集文件并走与点击上传相同的校验与提交逻辑。 */
  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragActive(false);
    if (uploading) return;
    void handleFiles(Array.from(event.dataTransfer.files));
  };

  /** 重建单个文档索引；处理中文档不可操作。 */
  const handleReindex = async (doc: KbDocument) => {
    if (!active?.kb_id || reindexingId || PROCESSING_STATUSES.has(doc.status)) return;
    setReindexingId(doc.id);
    try {
      await generalAdminApi.reindexDocument(doc.id);
      toast("已提交重建索引，请查看文档状态");
      await qc.invalidateQueries({ queryKey: ["general-kb-docs", active.id] });
      await qc.invalidateQueries({ queryKey: ["general-kb-categories"] });
    } catch (error) {
      toast(errorText(error, "重建索引失败，请稍后重试"));
    } finally {
      setReindexingId(null);
    }
  };

  /** 清空文档搜索与状态筛选，恢复全部内部资料。 */
  const resetDocFilters = () => {
    setDocQuery("");
    setDocFilter("all");
  };

  const kbNameValue = kbName || (active && !active.kb_id ? defaultKbName(active) : "");
  const categoryError = categoriesQuery.error;
  const categoryErrorMessage = errorText(categoryError, "加载分类失败，请稍后重试");
  const docsErrorMessage = errorText(docsQuery.error, "加载内部资料失败，请稍后重试");
  const activeDocsStatusText = docsLoading ? "…" : String(docs.length);
  const docFilterOptions: { value: DocStatusFilter; label: string; count: number }[] = [
    { value: "all", label: "全部", count: docs.length },
    { value: "processing", label: "处理中", count: docCounts.processing },
    { value: "ready", label: "就绪", count: docCounts.ready },
    { value: "failed", label: "失败", count: docCounts.failed },
  ];

  // 分类首次加载/失败/为空时占用主区；之后显示主从工作台。
  if (categoriesQuery.isLoading) {
    return (
      <main className="ik-page">
        <div className="ik-inner">
          <div className="ik-state-panel">
            <div className="ik-state-card">
              <span className="ik-state-ico"><span className="ik-spin" /></span>
              <h3>正在加载内部知识库…</h3>
              <p>分类、路由规则与内部资料仅管理员可见。</p>
            </div>
          </div>
        </div>
      </main>
    );
  }

  if (categoriesQuery.isError) {
    return (
      <main className="ik-page">
        <div className="ik-inner">
          <div className="ik-state-panel">
            <div className="ik-state-card">
              <span className="ik-state-ico error"><Icon name="alert-triangle" /></span>
              <h3>分类加载失败</h3>
              <p>{categoryErrorMessage}</p>
              <div className="ik-state-actions">
                <button type="button" className="ik-btn ghost" onClick={() => navigate("/studio/kb")}>
                  <Icon name="book" size="sm" />返回知识库
                </button>
                <button type="button" className="ik-btn primary" onClick={() => void categoriesQuery.refetch()}>
                  重新加载
                </button>
              </div>
            </div>
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className="ik-page">
      <div className="ik-inner">
        {/* 页头：星夜背景上的白色标题与操作；返回知识库与新建分类为真实入口。 */}
        <header className="ik-head">
          <div className="ik-page-title">
            <div className="ik-kicker">INTERNAL KNOWLEDGE</div>
            <div className="ik-title-line">
              <h1>内部知识库</h1>
              <span className="ik-admin-tag"><Icon name="lock" size="sm" />仅管理员</span>
            </div>
            <p>通用对话使用的单位内部资料；按分类路由与优先级命中，保存后下一次提问立即生效。</p>
          </div>
          <div className="ik-head-actions">
            <button type="button" className="ik-head-btn ghost" onClick={() => navigate("/studio/kb")}>
              <Icon name="book" size="sm" />返回知识库
            </button>
            {orphanKbs.length > 0 ? (
              <button
                type="button"
                className="ik-head-btn ghost"
                title="删除分类时按设计保留、现已无分类入口的内部知识库"
                onClick={() => setConfirm({ kind: "orphans", items: orphanKbs })}
              >
                <Icon name="trash" size="sm" />清理未关联知识库（{orphanKbs.length}）
              </button>
            ) : null}
            <button type="button" className="ik-head-btn primary" onClick={openCreateModal}>
              <Icon name="plus" size="sm" />新建分类
            </button>
          </div>
        </header>

        {categories.length === 0 ? (
          <div className="ik-state-panel">
            <div className="ik-state-card">
              <span className="ik-state-ico"><Icon name="layers" /></span>
              <h3>还没有分类</h3>
              <p>先创建一个分类并配置路由规则，再为它创建内部知识库、上传资料；通用对话命中分类后会优先检索对应资料。</p>
              <div className="ik-state-actions">
                <button type="button" className="ik-btn ghost" onClick={() => navigate("/studio/kb")}>
                  <Icon name="book" size="sm" />返回知识库
                </button>
                <button type="button" className="ik-btn primary" onClick={openCreateModal}>
                  <Icon name="plus" size="sm" />新建分类
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="ik-workspace">
            {/* 左：分类列表 */}
            <aside className="ik-panel ik-cats" aria-label="内部知识库分类">
              <div className="ik-cats-head">
                <h2>分类</h2>
                <span className="ik-count">{categories.length}</span>
              </div>
              <label className="ik-search">
                <span className="icon"><Icon name="search" size="sm" /></span>
                <input
                  value={categoryQuery}
                  onChange={(event) => setCategoryQuery(event.target.value)}
                  placeholder="搜索分类名称或规则"
                  aria-label="搜索分类名称或规则"
                />
              </label>
              <div className="ik-cat-list">
                {filteredCategories.length === 0 ? (
                  <div className="ik-cat-empty">没有匹配「{categoryQuery.trim()}」的分类，换个关键词试试。</div>
                ) : filteredCategories.map((category) => (
                  <button
                    type="button"
                    key={category.id}
                    className={cn(
                      "ik-cat",
                      active?.id === category.id && "active",
                      !category.enabled && "off",
                    )}
                    aria-current={active?.id === category.id ? "true" : undefined}
                    onClick={() => selectCategory(category)}
                  >
                    <span className="ik-cat-ico"><Icon name="layers" size="sm" /></span>
                    <span className="ik-cat-copy">
                      <span className="ik-cat-name-row">
                        <span className="ik-cat-name" title={category.name}>{category.name}</span>
                        <span className={cn("ik-mini-tag", category.enabled ? "on" : "off")}>
                          <span className="dot" />{category.enabled ? "启用" : "停用"}
                        </span>
                      </span>
                      <span className="ik-cat-meta">
                        优先级 {category.priority}<span className="sep">·</span>{category.route_rules.length} 条路由规则
                      </span>
                      <span className="ik-cat-rules" title={category.route_rules.join(" · ")}>
                        {category.route_rules.length > 0 ? category.route_rules.map((rule, index) => (
                          <span key={`${category.id}-rule-${index}`}>
                            {index > 0 ? " · " : ""}{rule}
                          </span>
                        )) : "未配置路由规则"}
                      </span>
                    </span>
                  </button>
                ))}
              </div>
              <div className="ik-cats-foot">
                <div className="ik-route-note">
                  <span className="icon"><Icon name="help" size="sm" /></span>
                  <span>通用对话按<b>优先级从高到低</b>匹配启用分类；未命中时走普通回答。</span>
                </div>
              </div>
            </aside>

            {/* 右：当前分类详情 */}
            <section className="ik-panel ik-detail" aria-label="当前分类">
              {active ? (
                <>
                  <div className="ik-detail-head">
                    <span className="ik-detail-ico"><Icon name="layers" size="lg" /></span>
                    <div className="ik-detail-copy">
                      <div className="ik-title-row">
                        <h2 className="ik-title" title={active.name}>{active.name}</h2>
                        <span className={cn("ik-tag", active.enabled ? "green" : "muted")}>
                          {active.enabled ? "启用" : "已停用"}
                        </span>
                        <span className="ik-tag blue">通用对话</span>
                      </div>
                      <p className="ik-detail-desc" title={active.description || undefined}>
                        {active.description || "暂无描述，可点击「编辑分类」补充这个分类的用途。"}
                      </p>
                    </div>
                    <div className="ik-detail-actions">
                      <button type="button" className="ik-btn ghost" onClick={() => openEditModal(active)}>
                        <Icon name="edit" size="sm" /><span>编辑分类</span>
                      </button>
                      <button
                        type="button"
                        className="ik-btn ghost"
                        disabled={togglingId === active.id}
                        onClick={() => void handleToggleEnabled()}
                      >
                        {togglingId === active.id ? "处理中…" : active.enabled ? "停用" : "启用"}
                      </button>
                      <div className={cn("ik-more-wrap", moreOpen && "open")} ref={moreRef}>
                        <button
                          type="button"
                          className="ik-btn ghost"
                          aria-label="更多操作"
                          aria-haspopup="menu"
                          aria-expanded={moreOpen}
                          title="更多操作"
                          onClick={() => setMoreOpen((open) => !open)}
                        >
                          <Icon name="more" />
                        </button>
                        {moreOpen ? (
                          <div className="ik-more-menu" role="menu" aria-label="分类更多操作">
                            <button
                              type="button"
                              role="menuitem"
                              className="ik-more-item danger"
                              onClick={() => {
                                setMoreOpen(false);
                                setConfirm({ kind: "category", category: active });
                              }}
                            >
                              <Icon name="trash" size="sm" />删除分类
                            </button>
                          </div>
                        ) : null}
                      </div>
                    </div>
                  </div>

                  <div className="ik-rule-bar">
                    <span className="ik-rule-label"><Icon name="sliders" size="sm" />路由规则</span>
                    {active.route_rules.length > 0 ? active.route_rules.map((rule, index) => (
                      <span className="ik-rule-chip" key={`${active.id}-chip-${index}`}>{rule}</span>
                    )) : <span className="ik-rule-empty">未配置路由规则，仅靠语义描述兜底匹配</span>}
                    <span className="ik-rule-note">每行一条 · 支持 * 与 ?</span>
                  </div>

                  <div className="ik-chips">
                    {hasKb ? (
                      <span className="ik-chip green"><Icon name="book" size="sm" />内部知识库已创建</span>
                    ) : (
                      <span className="ik-chip amber"><Icon name="alert-triangle" size="sm" />尚未创建内部知识库</span>
                    )}
                    {hasKb ? (
                      <>
                        <span className="ik-chip ik-chip-doc"><Icon name="file" size="sm" />{activeDocsStatusText} 篇文档</span>
                        <span className="ik-chip ik-chip-doc"><Icon name="layers" size="sm" />{docsLoading ? "…" : formatSize(totalSize)}</span>
                        <span className="ik-chip ik-chip-doc"><Icon name="sparkles" size="sm" />{docsLoading ? "…" : `${totalChunks} 个切片`}</span>
                      </>
                    ) : null}
                    <span className="ik-chip blue"><Icon name="layers" size="sm" />优先级 {active.priority}</span>
                  </div>

                  {hasKb && kbInfo ? (
                    <div className="ik-kb-adv">
                      <div className="ik-kb-adv-row">
                        <span className="ik-kb-adv-label"><Icon name="sparkles" size="sm" />嵌入模型快照（只读）</span>
                        <span className="ik-kb-adv-value">{kbInfo.embedding_model} · {kbInfo.embedding_dim} 维</span>
                        <span className="ik-kb-adv-note">创建后不可修改，更换嵌入模型需要新建知识库</span>
                      </div>
                      {editingKbParams ? (
                        <form className="ik-kb-adv-form" onSubmit={handleSaveKbParams}>
                          <label className="ik-kb-adv-field">
                            <span>切片长度 chunk_size</span>
                            <input
                              type="number" min={100} max={2000} step={1}
                              value={editKbSize} onChange={(event) => setEditKbSize(event.target.value)}
                              aria-label="切片长度 chunk_size" disabled={savingKbParams}
                            />
                            <em>100 – 2000，按字符数切片。</em>
                          </label>
                          <label className="ik-kb-adv-field">
                            <span>重叠长度 chunk_overlap</span>
                            <input
                              type="number" min={0} max={500} step={1}
                              value={editKbOverlap} onChange={(event) => setEditKbOverlap(event.target.value)}
                              aria-label="重叠长度 chunk_overlap" disabled={savingKbParams}
                            />
                            <em>0 – 500，且不超过切片长度的一半。</em>
                          </label>
                          <div className="ik-kb-adv-actions">
                            <button type="button" className="ik-btn ghost" disabled={savingKbParams} onClick={() => setEditingKbParams(false)}>取消</button>
                            <button type="submit" className="ik-btn primary" disabled={savingKbParams}>
                              {savingKbParams ? "保存中…" : "保存参数"}
                            </button>
                          </div>
                          <p className="ik-kb-adv-hint">修改切片参数后，仅对之后上传或重新索引的文档生效，已有切片不会自动重切。</p>
                        </form>
                      ) : (
                        <div className="ik-kb-adv-row">
                          <span className="ik-kb-adv-label"><Icon name="sliders" size="sm" />切片参数</span>
                          <span className="ik-kb-adv-value">chunk {kbInfo.chunk_size} / overlap {kbInfo.chunk_overlap}</span>
                          <button
                            type="button"
                            className="ik-kb-adv-edit"
                            onClick={() => {
                              setEditKbSize(String(kbInfo.chunk_size));
                              setEditKbOverlap(String(kbInfo.chunk_overlap));
                              setEditingKbParams(true);
                            }}
                          >编辑切片参数</button>
                        </div>
                      )}
                    </div>
                  ) : null}

                  {hasKb ? (
                    <div className="ik-section-head">
                      <div className="ik-section-title">内部资料 <span className="count">{activeDocsStatusText}</span></div>
                      <span className="ik-section-note"><span className="icon"><Icon name="lock" size="sm" /></span>仅管理员可见 · 通用对话检索使用</span>
                    </div>
                  ) : null}

                  <div className="ik-body">
                    {!hasKb ? (
                      <div className="ik-empty-kb">
                        <span className="ik-empty-kb-ico"><Icon name="book" /></span>
                        <h3>该分类还没有内部知识库</h3>
                        <p>创建后即可上传内部资料；通用对话命中本分类时，会优先检索这里的内容。</p>
                        <form className="ik-empty-kb-form" onSubmit={handleCreateKb}>
                          <input
                            className="ik-empty-kb-input"
                            value={kbNameValue}
                            onChange={(event) => setKbName(event.target.value)}
                            placeholder="知识库名称，例如：售后制度库"
                            aria-label="内部知识库名称"
                            disabled={creatingKb}
                          />
                          <button type="submit" className="ik-empty-kb-btn" disabled={creatingKb}>
                            <Icon name="plus" size="sm" />{creatingKb ? "创建中…" : "创建内部知识库"}
                          </button>
                        </form>
                        <div className="ik-kb-adv ik-kb-adv-create">
                          <button
                            type="button"
                            className="ik-kb-adv-toggle"
                            aria-expanded={kbAdvancedOpen}
                            onClick={() => setKbAdvancedOpen((open) => !open)}
                          >
                            <span><Icon name="sliders" size="sm" />高级设置（切片参数）</span>
                            <em>默认 chunk 500 / overlap 50</em>
                          </button>
                          {kbAdvancedOpen ? (
                            <div className="ik-kb-adv-body">
                              <div className="ik-kb-adv-row">
                                <span className="ik-kb-adv-label"><Icon name="sparkles" size="sm" />嵌入模型快照（只读）</span>
                                <span className="ik-kb-adv-note">创建时按系统当前嵌入模型记录，创建后不可修改</span>
                              </div>
                              <div className="ik-kb-adv-form">
                                <label className="ik-kb-adv-field">
                                  <span>切片长度 chunk_size</span>
                                  <input
                                    type="number" min={100} max={2000} step={1}
                                    value={kbChunkSize} onChange={(event) => setKbChunkSize(event.target.value)}
                                    aria-label="新知识库切片长度 chunk_size" disabled={creatingKb}
                                  />
                                  <em>100 – 2000，按字符数切片。</em>
                                </label>
                                <label className="ik-kb-adv-field">
                                  <span>重叠长度 chunk_overlap</span>
                                  <input
                                    type="number" min={0} max={500} step={1}
                                    value={kbChunkOverlap} onChange={(event) => setKbChunkOverlap(event.target.value)}
                                    aria-label="新知识库重叠长度 chunk_overlap" disabled={creatingKb}
                                  />
                                  <em>0 – 500，且不超过切片长度的一半。</em>
                                </label>
                              </div>
                              <p className="ik-kb-adv-hint">修改切片参数后，仅对之后上传或重新索引的文档生效，已有切片不会自动重切。</p>
                            </div>
                          ) : null}
                        </div>
                        <div className="ik-empty-kb-hint">创建后可在本页上传文档并管理索引；<b>分类删除不会删除知识库与文档</b>。</div>
                      </div>
                    ) : (
                      <>
                        <div
                          className={cn("ik-upload-zone", dragActive && "dragging", uploading && "busy")}
                          onDragOver={handleDragOver}
                          onDragLeave={handleDragLeave}
                          onDrop={handleDrop}
                          onClick={(event) => {
                            // 点击空白区/文案也打开文件选择；区域内的“选择文件”按钮自行处理，避免重复弹框。
                            if ((event.target as HTMLElement).closest("button") || uploading) return;
                            fileRef.current?.click();
                          }}
                        >
                          <span className="ik-upload-ico"><Icon name="upload" size="sm" /></span>
                          <div className="ik-upload-copy">
                            <div className="ik-upload-title">拖拽文件到此处，或点击上传</div>
                            <div className="ik-upload-sub">支持 PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS，单文件不超过 20MB，可一次上传多个</div>
                          </div>
                          <input
                            ref={fileRef}
                            type="file"
                            multiple
                            accept={UPLOAD_ACCEPT}
                            className="ik-sr-only"
                            onChange={handleFileChange}
                            aria-label="选择要上传的内部资料"
                          />
                          <button
                            type="button"
                            className="ik-upload-btn"
                            disabled={uploading}
                            onClick={() => fileRef.current?.click()}
                          >
                            {uploading ? "上传中…" : "选择文件"}
                          </button>
                        </div>

                        <div className="ik-doc-toolbar">
                          <label className="ik-doc-search">
                            <span className="icon"><Icon name="search" size="sm" /></span>
                            <input
                              value={docQuery}
                              onChange={(event) => setDocQuery(event.target.value)}
                              placeholder="搜索文档"
                              aria-label="搜索文档"
                            />
                          </label>
                          <div className="ik-status-filter" role="group" aria-label="按文档状态筛选">
                            {docFilterOptions.map((option) => (
                              <button
                                type="button"
                                key={option.value}
                                className={cn(docFilter === option.value && "active")}
                                aria-pressed={docFilter === option.value}
                                onClick={() => setDocFilter(option.value)}
                              >
                                {option.label} {option.count}
                              </button>
                            ))}
                          </div>
                          <div className="ik-doc-count">共 {docs.length} 篇内部资料</div>
                        </div>

                        {docsError ? (
                          <div className="ik-inline-error" role="alert">
                            <Icon name="alert-triangle" size="sm" />
                            <span>{docsErrorMessage}</span>
                            <button type="button" className="ik-doc-link" onClick={() => void docsQuery.refetch()}>重试</button>
                          </div>
                        ) : null}

                        {docsLoading ? (
                          <div className="ik-docs-empty">
                            <span className="ik-docs-empty-ico"><span className="ik-spin" /></span>
                            <h3>正在加载内部资料…</h3>
                            <p>文档状态与索引数量来自当前分类的内部知识库。</p>
                          </div>
                        ) : filteredDocs.length === 0 ? (
                          <div className="ik-docs-empty">
                            <span className="ik-docs-empty-ico"><Icon name="file" /></span>
                            <h3>{docs.length === 0 ? "还没有内部资料" : "没有匹配的内部资料"}</h3>
                            <p>
                              {docs.length === 0
                                ? "上传第一份文档；通用对话命中本分类时会优先检索这里的资料。"
                                : "换一个关键词或状态筛选，或清空筛选查看全部文档。"}
                            </p>
                            {docs.length === 0 ? (
                              <div className="ik-state-actions">
                                <button type="button" className="ik-btn primary" onClick={() => fileRef.current?.click()}>
                                  <Icon name="upload" size="sm" />选择文件
                                </button>
                              </div>
                            ) : (
                              <div className="ik-state-actions">
                                <button type="button" className="ik-btn ghost" onClick={resetDocFilters}>清空筛选</button>
                              </div>
                            )}
                          </div>
                        ) : (
                          <>
                            <div className="ik-doc-head-row">
                              <span>文档</span><span>大小</span><span>切片</span><span>状态</span><span style={{ textAlign: "right" }}>操作</span>
                            </div>
                            {filteredDocs.map((doc) => {
                              const processing = PROCESSING_STATUSES.has(doc.status);
                              return (
                                <div className="ik-doc-row" key={doc.id}>
                                  <div className="ik-doc-file">
                                    <span className={cn("ik-doc-ico", doc.filename.toLowerCase().endsWith(".pdf") ? "pdf" : doc.filename.toLowerCase().endsWith(".docx") || doc.filename.toLowerCase().endsWith(".doc") ? "doc" : "")}>
                                      <Icon name="file" size="sm" />
                                    </span>
                                    <div className="ik-doc-file-copy">
                                      <div className="ik-doc-name" title={doc.filename}>{doc.filename}</div>
                                      <div className="ik-doc-sub" title={doc.error_msg ?? undefined}>
                                        {doc.status === "failed" && doc.error_msg
                                          ? `解析失败：${doc.error_msg}`
                                          : `上传于 ${formatDocTime(doc.created_at) || "—"}${doc.page_count ? ` · ${doc.page_count} 页` : ""}`}
                                      </div>
                                    </div>
                                  </div>
                                  <span className="ik-doc-cell">{formatSize(Number(doc.size))}</span>
                                  <span className="ik-doc-cell">{processing ? "—" : `${doc.chunk_count ?? 0} 块`}</span>
                                  <span>
                                    <span className={cn(
                                      "ik-doc-status",
                                      docStatusBucket(doc.status) === "ready" ? "ready" : docStatusBucket(doc.status) === "failed" ? "failed" : "parsing",
                                    )}>
                                      <span className="dot" />{STATUS_LABEL[doc.status] ?? doc.status}
                                    </span>
                                  </span>
                                  <div className="ik-doc-actions">
                                    <button
                                      type="button"
                                      className="ik-doc-link"
                                      disabled={processing || reindexingId === doc.id}
                                      title={processing ? "文档处理中，暂不能重建索引" : "按当前配置重建索引"}
                                      onClick={() => void handleReindex(doc)}
                                    >
                                      {reindexingId === doc.id ? "提交中…" : "重建索引"}
                                    </button>
                                    <button
                                      type="button"
                                      className="ik-doc-link danger"
                                      onClick={() => setConfirm({ kind: "document", doc })}
                                    >
                                      删除
                                    </button>
                                  </div>
                                </div>
                              );
                            })}
                          </>
                        )}
                      </>
                    )}
                  </div>

                  {hasKb ? (
                    <div className="ik-foot">
                      <span className="left"><span className="icon"><Icon name="refresh" size="sm" /></span>处理中的文档会自动刷新状态</span>
                      <span>分类删除后，内部知识库与文档仍保留</span>
                    </div>
                  ) : null}
                </>
              ) : null}
            </section>
          </div>
        )}
      </div>

      {/* 新建/编辑分类弹窗 */}
      {modal ? (
        <div
          className="ik-modal-backdrop open"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeCategoryModal();
          }}
        >
          <div className="ik-modal" role="dialog" aria-modal="true" aria-labelledby="ik-category-modal-title" onMouseDown={(event) => event.stopPropagation()}>
            <div className="ik-modal-head">
              <span className="ik-modal-ico"><Icon name="layers" size="sm" /></span>
              <div className="ik-modal-copy">
                <h2 className="ik-modal-title" id="ik-category-modal-title">{modal.mode === "create" ? "新建分类" : "编辑分类"}</h2>
                <p className="ik-modal-desc">分类用于把通用对话问题路由到对应的内部资料；保存后下一次提问立即生效。</p>
              </div>
              <button type="button" className="ik-modal-close" title="关闭" aria-label="关闭" onClick={closeCategoryModal}>
                <Icon name="x" size="sm" />
              </button>
            </div>
            <form id="ik-category-form" className="ik-modal-body" onSubmit={(event) => void handleSaveCategory(event)} noValidate>
              {formError ? (
                <div className="ik-form-error" role="alert">
                  <Icon name="alert-triangle" size="sm" /><span>{formError}</span>
                </div>
              ) : null}
              <div className="ik-field">
                <label className="ik-label" htmlFor="ik-category-name">
                  <span>分类名称 <em>*</em></span><span className="opt">必填</span>
                </label>
                <input
                  id="ik-category-name"
                  className="ik-input"
                  value={form.name}
                  onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))}
                  placeholder="例如：售后制度"
                  disabled={savingCategory}
                  autoFocus
                />
                <span className="ik-hint">最多 60 字节，约 20 个汉字。</span>
              </div>
              <div className="ik-field">
                <label className="ik-label" htmlFor="ik-category-desc">
                  <span>语义描述</span><span className="opt">向量兜底匹配</span>
                </label>
                <textarea
                  id="ik-category-desc"
                  className="ik-textarea"
                  style={{ height: 64 }}
                  value={form.description}
                  onChange={(event) => setForm((prev) => ({ ...prev, description: event.target.value }))}
                  placeholder="这个分类覆盖哪些问题"
                  disabled={savingCategory}
                />
                <span className="ik-hint">最多 500 字节；当关键词没有命中时，用语义相似度判断是否归入本分类。</span>
              </div>
              <div className="ik-field">
                <label className="ik-label" htmlFor="ik-category-rules">
                  <span>路由关键词</span><span className="opt">每行一条</span>
                </label>
                <textarea
                  id="ik-category-rules"
                  className="ik-textarea rules"
                  value={form.rules}
                  onChange={(event) => setForm((prev) => ({ ...prev, rules: event.target.value }))}
                  placeholder={"售后*\n退换货\n维修"}
                  disabled={savingCategory}
                />
                {rulePreview.length > 0 ? (
                  <div className="ik-rule-preview">
                    <span className="lbl">示例</span>
                    {rulePreview.map((rule, index) => (
                      <span className="ik-rule-sample" key={`${rule}-${index}`}>{rule}</span>
                    ))}
                  </div>
                ) : null}
                <span className="ik-hint">支持 <b>*</b> 和 <b>?</b>；命中任意一条即归入本分类，匹配后优先检索该分类内部资料。</span>
              </div>
              <div className="ik-field-row">
                <div className="ik-field" style={{ flex: "0 0 126px" }}>
                  <label className="ik-label" htmlFor="ik-category-priority">
                    <span>优先级</span><span className="opt">越大越先</span>
                  </label>
                  <div className="ik-prio-box">
                    <input
                      id="ik-category-priority"
                      className="ik-input"
                      type="number"
                      step={1}
                      value={form.priority}
                      onChange={(event) => setForm((prev) => ({ ...prev, priority: event.target.value }))}
                      disabled={savingCategory}
                    />
                  </div>
                  <span className="ik-hint">同优先级按创建顺序。</span>
                </div>
                <div className="ik-field" style={{ flex: 1 }}>
                  <label className="ik-label"><span>分类状态</span><span className="opt">保存后立即生效</span></label>
                  <div className="ik-switch-field">
                    <div className="ik-switch-copy">
                      <div className="ik-switch-title">启用该分类</div>
                      <div className="ik-switch-sub">停用后，通用对话不再路由到本分类。</div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={form.enabled}
                      aria-label="启用该分类"
                      className={cn("ik-switch", !form.enabled && "off")}
                      disabled={savingCategory}
                      onClick={() => setForm((prev) => ({ ...prev, enabled: !prev.enabled }))}
                    />
                  </div>
                </div>
              </div>
            </form>
            <div className="ik-modal-foot">
              <span className="ik-modal-foot-note"><Icon name="sparkles" size="sm" />保存后下一次提问立即生效</span>
              <div className="ik-modal-btns">
                <button type="button" className="ik-btn ghost" disabled={savingCategory} onClick={closeCategoryModal}>取消</button>
                <button type="submit" form="ik-category-form" className="ik-btn primary" disabled={savingCategory}>
                  {savingCategory ? <span className="ik-spin" /> : <Icon name="check" size="sm" />}
                  {savingCategory ? "保存中…" : "保存分类"}
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* 删除确认弹窗：分类删除保留知识库与文档；文档删除移除原文/切片/索引。 */}
      {confirm ? (
        <div
          className="ik-modal-backdrop open"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !confirmBusy) setConfirm(null);
          }}
        >
          <div
            className="ik-modal ik-confirm"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="ik-confirm-title"
            onMouseDown={(event) => event.stopPropagation()}
          >
            <div className="ik-modal-head">
              <span className="ik-modal-ico danger"><Icon name="alert-triangle" size="sm" /></span>
              <div className="ik-modal-copy">
                <h2 className="ik-modal-title" id="ik-confirm-title">
                  {confirm.kind === "category" ? "删除分类" : confirm.kind === "document" ? "删除文档" : "清理未关联知识库"}
                </h2>
                <p className="ik-modal-desc">
                  {confirm.kind === "category"
                    ? "分类删除后，通用对话将不再路由到本分类。"
                    : confirm.kind === "document"
                      ? "删除后原文、切片与向量索引都会移除，且不可恢复。"
                      : "以下内部知识库已没有分类入口；清理会移除文档、切片、向量索引与磁盘文件。"}
                </p>
              </div>
              <button type="button" className="ik-modal-close" title="关闭" aria-label="关闭" disabled={confirmBusy} onClick={() => setConfirm(null)}>
                <Icon name="x" size="sm" />
              </button>
            </div>
            <div className="ik-confirm-body">
              <span className="ik-confirm-ico"><Icon name="trash" /></span>
              <div>
                <p className="ik-confirm-title">
                  {confirm.kind === "category"
                    ? `确定删除分类「${confirm.category.name}」吗？`
                    : confirm.kind === "document"
                      ? `确定删除《${confirm.doc.filename}》吗？`
                      : `确定清理 ${confirm.items.length} 个未关联内部知识库吗？`}
                </p>
                <p className="ik-confirm-text">
                  {confirm.kind === "category"
                    ? "内部知识库与文档仍会保留，但分类、路由规则与优先级配置将被移除；该分类不再出现在通用对话路由中。"
                    : confirm.kind === "document"
                      ? "当前分类的内部资料、切片与索引将被清理；其他分类与内部知识库不受影响。"
                      : "这些知识库是删除分类时按设计保留的数据；清理后原文、切片、向量索引与磁盘文件都会移除，且不可恢复。"}
                </p>
                {confirm.kind === "category" && confirm.category.kb_id ? (
                  <p className="ik-confirm-warn">该分类已绑定内部知识库；删除分类后知识库与文档仍保留，但本页不再展示。</p>
                ) : null}
                {confirm.kind === "orphans" ? (
                  <p className="ik-confirm-warn">将清理：{confirm.items.map((kb) => kb.name).join("、")}</p>
                ) : null}
              </div>
            </div>
            <div className="ik-modal-foot">
              <span className="ik-modal-foot-note">
                <Icon name="shield" size="sm" />{confirm.kind === "category" ? "知识库与文档保留" : "删除后不可恢复"}
              </span>
              <div className="ik-modal-btns">
                <button type="button" className="ik-btn ghost" disabled={confirmBusy} onClick={() => setConfirm(null)}>取消</button>
                <button type="button" className="ik-btn danger" disabled={confirmBusy} onClick={() => void handleConfirmDelete()}>
                  {confirmBusy ? <span className="ik-spin" /> : <Icon name="trash" size="sm" />}
                  {confirmBusy
                    ? "删除中…"
                    : confirm.kind === "category"
                      ? "删除分类"
                      : confirm.kind === "document"
                        ? "删除文档"
                        : "确认清理"}
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </main>
  );
}
