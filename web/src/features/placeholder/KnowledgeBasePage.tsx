import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent as ReactDragEvent,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { useAuth } from "@/hooks/useAuth";
import { assistantApi, kbApi } from "@/lib/api";
import type { KbDocument, KnowledgeBase, RetrievalHit } from "@/types";
import "./kb-page.css";

/** 新建/编辑知识库表单的初始值（chunk 用字符串保存，便于表示“留空走默认值”）。 */
interface KbFormInitial {
  name: string;
  description: string;
  chunkSize: string;
  chunkOverlap: string;
}

/** 表单校验通过后的值：chunk 已解析为数字；创建时留空则为 undefined。 */
interface KbFormValues {
  name: string;
  description: string;
  chunkSize?: number;
  chunkOverlap?: number;
}

/** 创建知识库请求体：直接复用 kbApi.create 的参数类型，避免与接口漂移。 */
type KbCreatePayload = Parameters<typeof kbApi.create>[0];
/** 编辑知识库请求体：直接复用 kbApi.patch 的参数类型。 */
type KbPatchPayload = Parameters<typeof kbApi.patch>[1];

/** 与后端 ALLOWED_EXT 对齐的上传白名单（扩展名不含点）。 */
const ALLOWED_EXTENSIONS = new Set([
  "pdf", "docx", "md", "txt",
  "xlsx", "xls", "csv",
  "pptx", "html", "htm",
  "wps", "et", "dps",
]);
/** file input 的 accept 属性；与后端白名单保持一致。 */
const KB_ACCEPT = ".pdf,.docx,.md,.txt,.xlsx,.xls,.csv,.pptx,.html,.htm,.wps,.et,.dps";
/** 单文件上限：与后端 MAX_FILE_BYTES、kbApi.upload 内的 assertUploadSize 保持一致。 */
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;
/** 名称/描述按数据库字节数上限校验，与后端 check_db_bytes 对齐。 */
const MAX_NAME_BYTES = 120;
const MAX_DESCRIPTION_BYTES = 500;
/** 创建时留空 chunk 参数会回落到后端默认值；校验 overlap 时也按默认值代入。 */
const DEFAULT_CHUNK_SIZE = 500;
const DEFAULT_CHUNK_OVERLAP = 50;
/** 文档轮询间隔：仅当存在未终态文档时启用，约 2.5 秒。 */
const DOC_POLL_INTERVAL_MS = 2500;
/** 检索测试可选的 top_k。 */
const TOP_K_OPTIONS = [3, 5, 8] as const;
type TopKOption = (typeof TOP_K_OPTIONS)[number];
/** 知识库详情页签。 */
type KbTab = "docs" | "retrieval";
/** 文档状态筛选值。 */
type DocStatusFilter = "all" | "processing" | "ready" | "failed";
/** 文档状态筛选按钮配置。 */
const DOC_STATUS_FILTERS: { value: DocStatusFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "processing", label: "处理中" },
  { value: "ready", label: "就绪" },
  { value: "failed", label: "失败" },
];
/** 文档状态中文映射，沿用旧知识库页的现有映射。 */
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
/** score_kind 中文说明；未知值回退显示原值。 */
const SCORE_KIND_LABEL: Record<string, string> = {
  cosine: "余弦相似度",
  bm25: "BM25",
  rrf: "RRF 融合",
  rerank: "重排",
  exact: "精确匹配",
};
/** 文件扩展名 -> 展示用文件类型。 */
const EXT_LABELS: Record<string, string> = {
  pdf: "PDF",
  docx: "Word",
  doc: "Word",
  md: "Markdown",
  markdown: "Markdown",
  txt: "文本",
  xlsx: "Excel",
  xls: "Excel",
  csv: "CSV",
  pptx: "PPT",
  html: "HTML",
  htm: "HTML",
  wps: "WPS 文字",
  et: "WPS 表格",
  dps: "WPS 演示",
};
/** 文档终态：进入终态后不再轮询；其余状态（含 uploading/parsing/chunking/embedding 等）视为处理中。 */
const TERMINAL_DOC_STATUSES = new Set(["ready", "failed", "success"]);
/** 空数组常量：避免 data 为空时每次渲染生成新数组，导致 useMemo 依赖失效。 */
const EMPTY_KBS: KnowledgeBase[] = [];
const EMPTY_DOCS: KbDocument[] = [];
/** 新建知识库表单初始值。 */
const EMPTY_KB_FORM: KbFormInitial = { name: "", description: "", chunkSize: "", chunkOverlap: "" };

/**
 * 从异常对象提取可展示的中文错误文案；拿不到 Error.message 时回退到兜底文案。
 */
function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

/** 按 UTF-8 字节数计算长度，用于与后端数据库字节上限校验保持一致。 */
function byteLength(value: string): number {
  return new TextEncoder().encode(value).length;
}

/** 两位补零，供日期时间展示使用。 */
function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

/** 把字节数格式化为 B / KB / MB；非法或非正数回退为 0 B。 */
function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) {
    const kb = bytes / 1024;
    return `${kb >= 10 ? Math.round(kb) : kb.toFixed(1)} KB`;
  }
  const mb = bytes / 1024 / 1024;
  return `${mb >= 10 ? mb.toFixed(0) : mb.toFixed(1)} MB`;
}

/** 把 ISO 时间格式化为 YYYY-MM-DD；无法解析时返回「—」。 */
function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

/** 把 ISO 时间格式化为「今天 HH:mm / 昨天 HH:mm / MM-DD HH:mm / YYYY-MM-DD」；无法解析时返回「—」。 */
function formatDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const dayDiff = Math.round((startOfToday - startOfDate) / (24 * 60 * 60 * 1000));
  const clock = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  if (dayDiff === 0) return `今天 ${clock}`;
  if (dayDiff === 1) return `昨天 ${clock}`;
  if (date.getFullYear() === now.getFullYear()) {
    return `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${clock}`;
  }
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

/** 取文件名的小写扩展名；没有扩展名时返回空串。 */
function fileExtension(filename: string): string {
  const index = filename.lastIndexOf(".");
  return index >= 0 ? filename.slice(index + 1).toLowerCase() : "";
}

/** 把扩展名映射为展示用类型名；未收录的扩展名回退为大写扩展名。 */
function fileTypeLabel(filename: string): string {
  const ext = fileExtension(filename);
  if (!ext) return "文件";
  return EXT_LABELS[ext] ?? ext.toUpperCase();
}

/** 按扩展名给文档图标分配色调，返回 CSS 修饰名（pdf/word/sheet/slide/text）。 */
function docIconTone(filename: string): "pdf" | "word" | "sheet" | "slide" | "text" {
  const ext = fileExtension(filename);
  if (ext === "pdf") return "pdf";
  if (ext === "docx" || ext === "doc") return "word";
  if (["xlsx", "xls", "csv", "et"].includes(ext)) return "sheet";
  if (["pptx", "dps"].includes(ext)) return "slide";
  return "text";
}

/** 文档状态中文文案；未知状态回退原值，空状态回退「未知」。 */
function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? (status || "未知");
}

/** 文档是否仍处于处理中（非终态）：用于轮询判断、重索引禁用与状态徽标色调。 */
function isDocProcessing(status: string): boolean {
  return !TERMINAL_DOC_STATUSES.has(status);
}

/** 文档状态归类：ready/success、failed、其余归为处理中。 */
function docStatusKind(status: string): "ready" | "failed" | "processing" {
  if (status === "ready" || status === "success") return "ready";
  if (status === "failed") return "failed";
  return "processing";
}

/** 检索得分格式化：保留 4 位小数，非法值回退「—」。 */
function formatScore(score: number): string {
  if (!Number.isFinite(score)) return "—";
  return score.toFixed(4);
}

/** 校验知识库名称/描述（必填与字节上限）；返回错误文案或 null 表示通过。 */
function validateKbBasics(name: string, description: string): string | null {
  const trimmedName = name.trim();
  if (!trimmedName) return "请填写知识库名称";
  if (byteLength(trimmedName) > MAX_NAME_BYTES) {
    return `知识库名称最多 ${MAX_NAME_BYTES} 字节（约 40 个汉字）`;
  }
  if (byteLength(description.trim()) > MAX_DESCRIPTION_BYTES) {
    return `描述最多 ${MAX_DESCRIPTION_BYTES} 字节（约 166 个汉字）`;
  }
  return null;
}

/**
 * 校验并解析切片参数。
 * - create：允许留空，留空字段不返回（交给后端默认值）；但 overlap 仍要与「实际生效的 chunk_size」比较。
 * - edit：要求两项都填写。
 * 返回错误文案或解析后的数值；overlap 不得超过 chunk_size 的一半（与后端约束一致）。
 */
function validateChunkFields(
  chunkSizeText: string,
  chunkOverlapText: string,
  mode: "create" | "edit",
): { chunkSize?: number; chunkOverlap?: number; error?: string } {
  const sizeText = chunkSizeText.trim();
  const overlapText = chunkOverlapText.trim();
  /** 仅接受纯数字字符串，避免 number input 传入小数/科学计数法时被 Number 静默转换。 */
  const parseInteger = (text: string): number | null => (/^\d+$/.test(text) ? Number(text) : null);

  let chunkSize: number | undefined;
  let chunkOverlap: number | undefined;

  if (sizeText) {
    const parsed = parseInteger(sizeText);
    if (parsed === null) return { error: "切片长度需为整数" };
    if (parsed < 100 || parsed > 2000) return { error: "切片长度需在 100 – 2000 之间" };
    chunkSize = parsed;
  } else if (mode === "edit") {
    return { error: "请填写切片长度（100 – 2000）" };
  }

  if (overlapText) {
    const parsed = parseInteger(overlapText);
    if (parsed === null) return { error: "重叠长度需为整数" };
    if (parsed < 0 || parsed > 500) return { error: "重叠长度需在 0 – 500 之间" };
    chunkOverlap = parsed;
  } else if (mode === "edit") {
    return { error: "请填写重叠长度（0 – 500）" };
  }

  // 留空项按后端默认值代入后再比较，保证前端能提前拦住后端会拒绝的组合。
  const effectiveSize = chunkSize ?? DEFAULT_CHUNK_SIZE;
  const effectiveOverlap = chunkOverlap ?? DEFAULT_CHUNK_OVERLAP;
  if (effectiveOverlap > Math.floor(effectiveSize / 2)) {
    return { error: `重叠长度不能超过切片长度的一半（当前上限 ${Math.floor(effectiveSize / 2)}）` };
  }
  return { chunkSize, chunkOverlap };
}

/**
 * 上传前校验文件：白名单、旧版 .doc、空文件、单文件 20MB 上限。
 * 返回可上传文件与被跳过文件（含原因）；无效文件不进入请求，避免整批被后端拒绝。
 */
function validateUploadFiles(files: File[]): { accepted: File[]; skipped: string[] } {
  const accepted: File[] = [];
  const skipped: string[] = [];
  for (const file of files) {
    const ext = fileExtension(file.name);
    if (!ext) {
      skipped.push(`${file.name}（无扩展名）`);
      continue;
    }
    if (ext === "doc") {
      skipped.push(`${file.name}（旧版 .doc 请另存为 .docx）`);
      continue;
    }
    if (!ALLOWED_EXTENSIONS.has(ext)) {
      skipped.push(`${file.name}（格式不支持）`);
      continue;
    }
    if (file.size === 0) {
      skipped.push(`${file.name}（空文件）`);
      continue;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      skipped.push(`${file.name}（超过 20MB）`);
      continue;
    }
    accepted.push(file);
  }
  return { accepted, skipped };
}

/** 汇总被跳过文件的提示文案：最多列出两个文件及原因，更多文件只报总数。 */
function formatSkippedFiles(skipped: string[]): string {
  const preview = skipped.slice(0, 2).join("；");
  const suffix = skipped.length > 2 ? ` 等 ${skipped.length} 个` : "";
  return `已跳过 ${preview}${suffix}`;
}

/** 弹窗基础属性：标题、说明、关闭回调、提交中锁定、宽度与底部操作区。 */
interface KbpDialogProps {
  title: string;
  description?: string;
  onClose: () => void;
  /** 提交/删除进行中：禁止 Esc、遮罩和关闭按钮关闭弹窗。 */
  busy?: boolean;
  width?: "sm" | "md";
  children: ReactNode;
  footer: ReactNode;
}

/**
 * 知识库模块统一弹窗：固定定位遮罩 + 白色圆角面板。
 * 支持 Esc 与点击遮罩关闭，busy 时锁定；标题使用 useId 关联 aria-labelledby。
 */
function KbpDialog({ title, description, onClose, busy = false, width = "md", children, footer }: KbpDialogProps) {
  const titleId = useId();

  // 监听 Esc 关闭；busy 时忽略，避免请求未完成时误关。
  useEffect(() => {
    /** 键盘事件：Esc 且非提交中时关闭弹窗。 */
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !busy) onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [busy, onClose]);

  /** 遮罩点击与关闭按钮共用的关闭入口：提交中忽略。 */
  function requestClose() {
    if (!busy) onClose();
  }

  return (
    <div
      className="kbp-modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        // 只有点到遮罩自身（而非弹窗内部）才关闭。
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <div className={`kbp-modal kbp-modal--${width}`} role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <div className="kbp-modal-head">
          <div className="kbp-modal-head-copy">
            <h2 id={titleId}>{title}</h2>
            {description ? <p>{description}</p> : null}
          </div>
          <button
            type="button"
            className="kbp-icon-btn"
            aria-label="关闭弹窗"
            title="关闭"
            onClick={requestClose}
            disabled={busy}
          >
            <Icon name="x" size="sm" />
          </button>
        </div>
        <div className="kbp-modal-body">{children}</div>
        <div className="kbp-modal-foot">{footer}</div>
      </div>
    </div>
  );
}

/** 知识库表单弹窗属性：创建/编辑模式、初始值、嵌入模型快照、服务端错误与提交回调。 */
interface KbFormDialogProps {
  mode: "create" | "edit";
  initial: KbFormInitial;
  /** 仅编辑模式展示：只读的嵌入模型快照。 */
  embedding?: { model: string; dim: number };
  busy: boolean;
  /** 父组件调用接口失败时传入的错误文案，展示在弹窗内并保留用户输入。 */
  error: string | null;
  /** 用户修改任一字段时通知父组件清除服务端错误。 */
  onDirty: () => void;
  onClose: () => void;
  onSubmit: (values: KbFormValues) => void;
}

/**
 * 新建/编辑知识库表单弹窗：名称、描述与可展开的 chunk_size / chunk_overlap 高级设置。
 * 前端先按后端约束校验字节数与切片参数，校验错误在弹窗内提示；服务端错误由父级通过 error 传入并 toast。
 */
function KbFormDialog({ mode, initial, embedding, busy, error, onDirty, onClose, onSubmit }: KbFormDialogProps) {
  const isCreate = mode === "create";
  const formId = useId();
  const [name, setName] = useState(initial.name);
  const [description, setDescription] = useState(initial.description);
  const [chunkSize, setChunkSize] = useState(initial.chunkSize);
  const [chunkOverlap, setChunkOverlap] = useState(initial.chunkOverlap);
  // 新建时高级设置默认折叠（走默认值）；编辑时默认展开，方便直接调整切片参数。
  const [advancedOpen, setAdvancedOpen] = useState(!isCreate);
  const [formError, setFormError] = useState<string | null>(null);

  const nameBytes = byteLength(name.trim());
  const descriptionBytes = byteLength(description.trim());
  const formMessage = formError ?? error;

  /** 任一字段修改后清除本地校验错误与服务端错误，避免旧提示停留。 */
  function clearErrors() {
    setFormError(null);
    onDirty();
  }

  /** 提交前校验名称/描述字节上限与 chunk 约束；通过后把整理后的值交给父组件调接口。 */
  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const basicsError = validateKbBasics(name, description);
    if (basicsError) {
      setFormError(basicsError);
      return;
    }
    const chunkResult = validateChunkFields(chunkSize, chunkOverlap, mode);
    if (chunkResult.error) {
      setFormError(chunkResult.error);
      // 切片参数被折叠时自动展开，保证用户能看到出错字段。
      setAdvancedOpen(true);
      return;
    }
    setFormError(null);
    onSubmit({
      name: name.trim(),
      description: description.trim(),
      chunkSize: chunkResult.chunkSize,
      chunkOverlap: chunkResult.chunkOverlap,
    });
  }

  return (
    <KbpDialog
      title={isCreate ? "新建知识库" : "编辑知识库"}
      description={
        isCreate
          ? "创建后可上传文档；系统会记录当前嵌入模型快照。"
          : "修改名称、描述与切片参数；嵌入模型快照不可修改。"
      }
      onClose={onClose}
      busy={busy}
      width="md"
      footer={
        <>
          <button type="button" className="kbp-btn kbp-btn-ghost" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="kbp-btn kbp-btn-primary"
            disabled={busy || !name.trim()}
          >
            {busy ? (isCreate ? "创建中…" : "保存中…") : (isCreate ? "创建" : "保存修改")}
          </button>
        </>
      }
    >
      <form id={formId} className="kbp-form" onSubmit={handleSubmit} noValidate>
        {/* 视觉隐藏的提交按钮：让输入框回车也能触发表单提交（底部按钮在 form 外）。 */}
        <button type="submit" className="kbp-sr-only" tabIndex={-1} aria-hidden="true">提交</button>

        {formMessage ? (
          <div className="kbp-form-error" role="alert">
            <Icon name="alert-triangle" size="sm" />
            <span>{formMessage}</span>
          </div>
        ) : null}

        <div className="kbp-field">
          <div className="kbp-field-label-row">
            <label htmlFor={`${formId}-name`}>名称 <em>*</em></label>
            <span className={`kbp-field-count${nameBytes > MAX_NAME_BYTES ? " is-over" : ""}`}>
              {nameBytes} / {MAX_NAME_BYTES} 字节
            </span>
          </div>
          <input
            id={`${formId}-name`}
            className="kbp-input"
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              clearErrors();
            }}
            placeholder="例如：产品手册库"
            maxLength={120}
            autoComplete="off"
            autoFocus
            disabled={busy}
          />
          <p className="kbp-field-hint">最长约 40 个汉字或 120 个英文字符。</p>
        </div>

        <div className="kbp-field">
          <div className="kbp-field-label-row">
            <label htmlFor={`${formId}-description`}>描述（选填）</label>
            <span className={`kbp-field-count${descriptionBytes > MAX_DESCRIPTION_BYTES ? " is-over" : ""}`}>
              {descriptionBytes} / {MAX_DESCRIPTION_BYTES} 字节
            </span>
          </div>
          <textarea
            id={`${formId}-description`}
            className="kbp-textarea"
            rows={3}
            value={description}
            onChange={(event) => {
              setDescription(event.target.value);
              clearErrors();
            }}
            placeholder="这个知识库放什么内容、供哪些应用使用"
            maxLength={500}
            disabled={busy}
          />
          <p className="kbp-field-hint">最长约 166 个汉字或 500 个英文字符。</p>
        </div>

        {!isCreate && embedding ? (
          <div className="kbp-readonly">
            <div className="kbp-readonly-label">嵌入模型快照（只读）</div>
            <div className="kbp-readonly-value">
              <Icon name="sparkles" size="sm" />
              <span>{embedding.model} · {embedding.dim} 维</span>
            </div>
            <p>嵌入模型在创建知识库时快照，创建后不可修改；更换嵌入模型需要新建知识库。</p>
          </div>
        ) : null}

        <div className="kbp-advanced">
          <button
            type="button"
            className="kbp-advanced-toggle"
            aria-expanded={advancedOpen}
            aria-controls={`${formId}-advanced`}
            onClick={() => setAdvancedOpen((open) => !open)}
          >
            <Icon name={advancedOpen ? "chevron-down" : "chevron-right"} size="sm" />
            <span>高级设置（切片参数）</span>
            <em>{isCreate ? `默认 chunk ${DEFAULT_CHUNK_SIZE} / overlap ${DEFAULT_CHUNK_OVERLAP}` : `当前 chunk ${initial.chunkSize} / overlap ${initial.chunkOverlap}`}</em>
          </button>
          {advancedOpen ? (
            <div id={`${formId}-advanced`} className="kbp-advanced-body">
              <div className="kbp-field-row">
                <div className="kbp-field">
                  <label htmlFor={`${formId}-chunk-size`}>切片长度 chunk_size</label>
                  <input
                    id={`${formId}-chunk-size`}
                    className="kbp-input"
                    type="number"
                    inputMode="numeric"
                    min={100}
                    max={2000}
                    step={1}
                    value={chunkSize}
                    onChange={(event) => {
                      setChunkSize(event.target.value);
                      clearErrors();
                    }}
                    placeholder={isCreate ? `默认 ${DEFAULT_CHUNK_SIZE}` : undefined}
                    disabled={busy}
                  />
                  <p className="kbp-field-hint">100 – 2000，按字符数切块。</p>
                </div>
                <div className="kbp-field">
                  <label htmlFor={`${formId}-chunk-overlap`}>重叠长度 chunk_overlap</label>
                  <input
                    id={`${formId}-chunk-overlap`}
                    className="kbp-input"
                    type="number"
                    inputMode="numeric"
                    min={0}
                    max={500}
                    step={1}
                    value={chunkOverlap}
                    onChange={(event) => {
                      setChunkOverlap(event.target.value);
                      clearErrors();
                    }}
                    placeholder={isCreate ? `默认 ${DEFAULT_CHUNK_OVERLAP}` : undefined}
                    disabled={busy}
                  />
                  <p className="kbp-field-hint">0 – 500，且不超过切片长度的一半。</p>
                </div>
              </div>
              <p className="kbp-field-note">
                {isCreate
                  ? "留空则使用后端默认值；重叠长度不能超过切片长度的一半。"
                  : "修改切片参数后，仅对之后上传或重新索引的文档生效，已有切片不会自动重切。"}
              </p>
            </div>
          ) : null}
        </div>
      </form>
    </KbpDialog>
  );
}

/**
 * 工作室知识库页（/studio/kb）：主从工作台。
 * 左侧为知识库列表与搜索，右侧为当前知识库头部、文档管理与检索测试。
 * 全部数据走真实 kbApi（被应用引用统计额外复用 assistantApi.list）；无数据时展示空态，不内置示例数据。
 * 当前知识库通过 URL ?kb=<id> 记录，支持刷新/分享深链；无效 ID 自动回退到第一个知识库或空态。
 */
export function KnowledgeBasePage() {
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const kbParam = searchParams.get("kb");
  const isAdmin = user?.role === "admin";

  const fileInputRef = useRef<HTMLInputElement>(null);
  const moreRef = useRef<HTMLDivElement>(null);
  /** 拖拽进入/离开计数：在子元素间移动也会触发 enter/leave，用计数避免高亮闪烁。 */
  const dragDepthRef = useRef(0);
  /** 检索请求序号：切换知识库或发起新检索后，旧请求结果直接丢弃，避免串库。 */
  const searchRequestRef = useRef(0);

  // ── 界面交互状态 ──
  const [kbSearch, setKbSearch] = useState("");
  const [activeTab, setActiveTab] = useState<KbTab>("docs");
  const [docSearch, setDocSearch] = useState("");
  const [docStatusFilter, setDocStatusFilter] = useState<DocStatusFilter>("all");
  const [dragActive, setDragActive] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);

  // ── 检索测试状态 ──
  const [retrievalQuery, setRetrievalQuery] = useState("");
  const [topK, setTopK] = useState<TopKOption>(5);
  const [searching, setSearching] = useState(false);
  const [hits, setHits] = useState<RetrievalHit[] | null>(null);
  const [retrievalError, setRetrievalError] = useState<string | null>(null);
  const [expandedHitKeys, setExpandedHitKeys] = useState<Set<string>>(new Set());
  /** 最近一次成功/提交检索的提问，用于在结果头部标明结果对应的检索词。 */
  const [searchedQuery, setSearchedQuery] = useState("");

  // ── 弹窗状态 ──
  const [createOpen, setCreateOpen] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [deleteKbOpen, setDeleteKbOpen] = useState(false);
  const [deleteDocTarget, setDeleteDocTarget] = useState<KbDocument | null>(null);

  // ── 数据查询 ──
  const kbListQuery = useQuery({ queryKey: ["kbs"], queryFn: kbApi.list });
  const kbs = kbListQuery.data ?? EMPTY_KBS;
  // 只有「没有任何缓存数据」的失败才整面板报错；后台刷新失败时保留已有列表，避免数据闪没。
  const kbListFailed = kbListQuery.isError && !kbListQuery.data;

  /** 当前知识库 ID：URL ?kb= 优先；无效时回退到列表第一个；没有任何知识库时为 null。 */
  const activeId = useMemo(() => {
    if (kbs.length === 0) return null;
    if (kbParam && kbs.some((kb) => kb.id === kbParam)) return kbParam;
    return kbs[0].id;
  }, [kbs, kbParam]);

  // 当前知识库详情：以 kbApi.get 为准，列表项作为首屏/详情请求失败时的兜底展示。
  const detailQuery = useQuery({
    queryKey: ["kb", activeId],
    queryFn: () => {
      if (!activeId) throw new Error("未选择知识库");
      return kbApi.get(activeId);
    },
    enabled: !!activeId,
  });
  const activeKb = useMemo(() => {
    if (!activeId) return null;
    if (detailQuery.data && detailQuery.data.id === activeId) return detailQuery.data;
    return kbs.find((kb) => kb.id === activeId) ?? null;
  }, [activeId, detailQuery.data, kbs]);

  // 文档列表：仅当存在非终态文档时每 2.5 秒轮询；全部终态、轮询出错或组件卸载后自动停止。
  const docsQuery = useQuery({
    queryKey: ["kb-docs", activeId],
    queryFn: () => {
      if (!activeId) throw new Error("未选择知识库");
      return kbApi.documents(activeId);
    },
    enabled: !!activeId,
    refetchInterval: (query) => {
      // 轮询失败后暂停自动刷新，避免网络异常时持续请求；用户可在工具栏点「刷新」恢复。
      if (query.state.status === "error") return false;
      const rows = query.state.data;
      if (!rows || rows.length === 0) return false;
      // 只有存在非终态文档时才继续轮询；全部 ready/failed 后返回 false，定时器随之清空。
      return rows.some((doc) => isDocProcessing(doc.status)) ? DOC_POLL_INTERVAL_MS : false;
    },
  });
  const docs = docsQuery.data ?? EMPTY_DOCS;
  const docsLoaded = docsQuery.data !== undefined;

  // 被应用引用统计：只复用现有 assistantApi.list()，不新增接口；失败时降级为「未知」。
  const assistantsQuery = useQuery({
    queryKey: ["assistants"],
    queryFn: () => assistantApi.list(),
    enabled: !!activeId,
  });
  const referencingApps = useMemo(() => {
    if (!activeId || !assistantsQuery.data) return [];
    return assistantsQuery.data.filter((app) => Array.isArray(app.kb_ids) && app.kb_ids.includes(activeId));
  }, [activeId, assistantsQuery.data]);

  // ── 派生数据 ──
  /** 文档统计：供页签状态、索引标签、筛选计数与检索空态提示复用。 */
  const docStats = useMemo(() => {
    let processing = 0;
    let ready = 0;
    let failed = 0;
    for (const doc of docs) {
      const kind = docStatusKind(doc.status);
      if (kind === "ready") ready += 1;
      else if (kind === "failed") failed += 1;
      else processing += 1;
    }
    return { total: docs.length, processing, ready, failed };
  }, [docs]);

  // 文档已加载时以文档明细为准，刷新后计数/大小与列表保持一致；未加载时用知识库上的服务端统计兜底。
  const docCount = docsLoaded ? docs.length : (activeKb?.doc_count ?? 0);
  const totalSize = docsLoaded ? docs.reduce((sum, doc) => sum + doc.size, 0) : (activeKb?.size_bytes ?? 0);

  /** 左侧知识库搜索：按名称/描述前端过滤，输入即时生效。 */
  const filteredKbs = useMemo(() => {
    const keyword = kbSearch.trim().toLowerCase();
    if (!keyword) return kbs;
    return kbs.filter(
      (kb) => kb.name.toLowerCase().includes(keyword) || (kb.description ?? "").toLowerCase().includes(keyword),
    );
  }, [kbs, kbSearch]);

  /** 文档 ID -> 文件名映射：检索接口只返回 document_id，结果区借此展示来源文件名。 */
  const docNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const doc of docs) map.set(doc.id, doc.filename);
    return map;
  }, [docs]);

  /** 各状态文档数量：用于筛选按钮上的计数。 */
  const docCounts = useMemo(() => {
    const counts: Record<DocStatusFilter, number> = { all: docs.length, processing: 0, ready: 0, failed: 0 };
    for (const doc of docs) counts[docStatusKind(doc.status)] += 1;
    return counts;
  }, [docs]);

  /** 文档搜索 + 状态筛选（均为前端过滤），不改变服务端数据。 */
  const filteredDocs = useMemo(() => {
    const keyword = docSearch.trim().toLowerCase();
    return docs.filter((doc) => {
      if (docStatusFilter !== "all" && docStatusKind(doc.status) !== docStatusFilter) return false;
      if (!keyword) return true;
      return doc.filename.toLowerCase().includes(keyword);
    });
  }, [docs, docSearch, docStatusFilter]);

  const filtersActive = docSearch.trim() !== "" || docStatusFilter !== "all";

  /** 标题旁的索引状态标签：完全由文档真实状态推导，没有文档/状态未知时不伪造「就绪」。 */
  let indexTag: { label: string; tone: "green" | "amber" | "red" | "muted" } | null = null;
  if (docsQuery.isError) {
    // 文档列表请求失败（含轮询失败保留旧数据的情况）：不能保证状态是最新的，明确标注未知。
    indexTag = { label: "文档状态未知", tone: "muted" };
  } else if (!docsLoaded) {
    indexTag = null;
  } else if (docStats.total === 0) {
    indexTag = { label: "暂无文档", tone: "muted" };
  } else if (docStats.processing > 0) {
    indexTag = { label: "索引处理中", tone: "amber" };
  } else if (docStats.failed === 0) {
    indexTag = { label: "索引就绪", tone: "green" };
  } else if (docStats.ready > 0) {
    indexTag = { label: "部分失败", tone: "amber" };
  } else {
    indexTag = { label: "索引失败", tone: "red" };
  }

  /** 页签右侧的索引概览文案与色调，同样只反映真实的文档状态。 */
  let statusText = "正在读取文档状态…";
  let statusTone: "green" | "amber" | "red" | "muted" = "muted";
  if (docsQuery.isError) {
    statusText = "文档状态刷新失败，请刷新重试";
    statusTone = "amber";
  } else if (!docsLoaded) {
    statusText = "正在读取文档状态…";
  } else if (docStats.total === 0) {
    statusText = "尚未上传文档";
  } else if (docStats.processing > 0) {
    statusText = "文档处理中，自动刷新";
    statusTone = "amber";
  } else if (docStats.failed === 0) {
    statusText = "向量索引已就绪";
    statusTone = "green";
  } else if (docStats.ready > 0) {
    statusText = `${docStats.ready} 篇就绪 · ${docStats.failed} 篇失败`;
    statusTone = "amber";
  } else {
    statusText = `${docStats.failed} 篇文档索引失败`;
    statusTone = "red";
  }

  // ── 副作用 ──
  /**
   * 深链归一化：列表加载完成后，若 ?kb= 缺失/无效，则以 replace 写回第一个知识库；
   * 没有任何知识库时移除无效参数，避免刷新后残留错误 ID。
   */
  useEffect(() => {
    if (kbListQuery.isLoading || kbListFailed) return;
    if (kbs.length === 0) {
      if (kbParam) {
        setSearchParams((prev) => {
          const next = new URLSearchParams(prev);
          next.delete("kb");
          return next;
        }, { replace: true });
      }
      return;
    }
    if (!kbParam || !kbs.some((kb) => kb.id === kbParam)) {
      const fallbackId = kbs[0].id;
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        next.set("kb", fallbackId);
        return next;
      }, { replace: true });
    }
  }, [kbs, kbParam, kbListQuery.isLoading, kbListFailed, setSearchParams]);

  /**
   * 切换知识库（activeId 变化）时清理跨库状态：
   * 检索输入/结果/错误、文档搜索与筛选、拖拽高亮、更多菜单、文档删除与知识库删除/编辑弹窗全部复位，
   * 并递增检索请求序号，让仍在途的旧检索结果失效，防止串库。
   * 注意：新建弹窗不在此关闭——列表首次加载完成也会触发 activeId 变化，不能在用户填写时误关。
   */
  useEffect(() => {
    searchRequestRef.current += 1;
    dragDepthRef.current = 0;
    setDragActive(false);
    setDocSearch("");
    setDocStatusFilter("all");
    setMoreOpen(false);
    setRetrievalQuery("");
    setSearchedQuery("");
    setHits(null);
    setRetrievalError(null);
    setSearching(false);
    setExpandedHitKeys(new Set());
    setDeleteDocTarget(null);
    setEditOpen(false);
    setEditError(null);
    setDeleteKbOpen(false);
  }, [activeId]);

  /** 点击「更多」菜单外部或按 Esc 时收起菜单。 */
  useEffect(() => {
    if (!moreOpen) return;
    /** 指针按下：目标不在菜单容器内则收起。 */
    function handlePointerDown(event: PointerEvent) {
      if (!moreRef.current) return;
      if (event.target instanceof Node && !moreRef.current.contains(event.target)) setMoreOpen(false);
    }
    /** 键盘：Esc 收起更多菜单。 */
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setMoreOpen(false);
    }
    window.addEventListener("pointerdown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [moreOpen]);

  /**
   * 阻止文件被拖到上传区之外时浏览器直接打开/跳转文件；仅在当前有知识库时挂载。
   * 上传区自身的 drop 处理仍会正常执行，这里只做默认行为兜底。
   */
  useEffect(() => {
    if (!activeId) return;
    /** 仅拦截携带文件的拖拽，避免影响页面内文本拖拽。 */
    function preventFileDrop(event: DragEvent) {
      if (Array.from(event.dataTransfer?.types ?? []).includes("Files")) event.preventDefault();
    }
    window.addEventListener("dragover", preventFileDrop);
    window.addEventListener("drop", preventFileDrop);
    return () => {
      window.removeEventListener("dragover", preventFileDrop);
      window.removeEventListener("drop", preventFileDrop);
    };
  }, [activeId]);

  // ── 变更操作 ──
  /** 创建知识库：成功后写入缓存、选中新库并关闭弹窗；失败保留弹窗内容并 toast。 */
  const createKb = useMutation({
    mutationFn: (payload: KbCreatePayload) => kbApi.create(payload),
    onSuccess: (created) => {
      // 先同步写入列表/详情缓存，保证 URL 改成新 ID 时不会被「无效 ID 回退」逻辑改回旧库。
      qc.setQueryData<KnowledgeBase[]>(["kbs"], (prev) => [
        created,
        ...(prev ?? []).filter((item) => item.id !== created.id),
      ]);
      qc.setQueryData<KnowledgeBase>(["kb", created.id], created);
      void qc.invalidateQueries({ queryKey: ["kbs"] });
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        next.set("kb", created.id);
        return next;
      }, { replace: true });
      setCreateOpen(false);
      setCreateError(null);
      toast(`已创建知识库「${created.name}」`);
    },
    onError: (error) => {
      const message = errorMessage(error, "创建知识库失败，请稍后重试");
      setCreateError(message);
      toast(message);
    },
  });

  /** 编辑知识库：保存名称、描述与切片参数；嵌入模型快照只读，不参与提交。 */
  const patchKb = useMutation({
    mutationFn: (variables: { kbId: string; payload: KbPatchPayload }) => kbApi.patch(variables.kbId, variables.payload),
    onSuccess: (updated, variables) => {
      // 接口已返回最新快照：直接回写详情与列表缓存，再让列表后台刷新。
      qc.setQueryData<KnowledgeBase>(["kb", variables.kbId], updated);
      qc.setQueryData<KnowledgeBase[]>(["kbs"], (prev) => prev?.map((item) => (item.id === variables.kbId ? updated : item)));
      void qc.invalidateQueries({ queryKey: ["kbs"] });
      setEditOpen(false);
      setEditError(null);
      toast(`已更新知识库「${updated.name}」`);
    },
    onError: (error) => {
      const message = errorMessage(error, "保存失败，请稍后重试");
      setEditError(message);
      toast(message);
    },
  });

  /** 删除知识库：成功后从列表缓存移除并切到下一个知识库；没有剩余时移除参数回到空态。 */
  const deleteKb = useMutation({
    mutationFn: (variables: { kbId: string; name: string }) => kbApi.remove(variables.kbId),
    onSuccess: (_data, variables) => {
      const cached = qc.getQueryData<KnowledgeBase[]>(["kbs"]) ?? EMPTY_KBS;
      const nextId = cached.find((item) => item.id !== variables.kbId)?.id ?? null;
      qc.setQueryData<KnowledgeBase[]>(["kbs"], cached.filter((item) => item.id !== variables.kbId));
      void qc.invalidateQueries({ queryKey: ["kbs"] });
      // 删除知识库会级联解除应用绑定，重新拉取应用列表以更新「被应用使用」统计。
      void qc.invalidateQueries({ queryKey: ["assistants"] });
      setDeleteKbOpen(false);
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        if (nextId) next.set("kb", nextId);
        else next.delete("kb");
        return next;
      }, { replace: true });
      toast(`已删除知识库「${variables.name}」`);
    },
    onError: (error) => {
      const message = errorMessage(error, "删除知识库失败，请稍后重试");
      toast(message);
    },
  });

  /** 上传文档：成功后刷新文档、当前知识库统计与列表；处理中状态交给文档查询的轮询接管。 */
  const uploadDocuments = useMutation({
    mutationFn: (variables: { kbId: string; files: File[]; skipped: string[] }) =>
      kbApi.upload(variables.kbId, variables.files),
    onSuccess: (result, variables) => {
      // 把被跳过文件的信息并入成功提示，避免上传很快时先弹出的跳过提示被成功提示覆盖。
      const uploadedText = result.length > 0 ? `已上传 ${result.length} 个文档` : "上传完成";
      const skippedText = variables.skipped.length > 0 ? `；${formatSkippedFiles(variables.skipped)}` : "";
      toast(`${uploadedText}${skippedText}`);
      void qc.invalidateQueries({ queryKey: ["kb-docs", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kb", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (error) => toast(errorMessage(error, "上传失败，请检查文件后重试")),
  });
  const uploading = uploadDocuments.isPending;
  const uploadCount = uploading ? (uploadDocuments.variables?.files.length ?? 0) : 0;

  /** 重新索引文档：沿用现有 reindex 接口，完成后刷新文档状态与统计。 */
  const reindexDoc = useMutation({
    mutationFn: (variables: { kbId: string; docId: string }) => kbApi.reindex(variables.docId),
    onSuccess: (_data, variables) => {
      // 后端当前同步处理；若处理失败会体现在文档 status/error_msg 上，因此提示用户查看状态。
      toast("已重新索引，请查看文档状态");
      void qc.invalidateQueries({ queryKey: ["kb-docs", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kb", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (error) => toast(errorMessage(error, "重新索引失败，请稍后重试")),
  });

  /** 删除文档：自定义确认弹窗触发；成功后刷新文档与知识库统计。 */
  const deleteDoc = useMutation({
    mutationFn: (variables: { kbId: string; docId: string }) => kbApi.deleteDocument(variables.docId),
    onSuccess: (_data, variables) => {
      setDeleteDocTarget(null);
      toast("文档已删除");
      void qc.invalidateQueries({ queryKey: ["kb-docs", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kb", variables.kbId] });
      void qc.invalidateQueries({ queryKey: ["kbs"] });
    },
    onError: (error) => toast(errorMessage(error, "删除文档失败，请稍后重试")),
  });

  // ── 事件处理 ──
  /**
   * 上传期间锁定会影响当前选中/知识库结构的操作，避免上传归属与界面状态错乱。
   * 正在上传时弹 toast 提示并返回 true，调用方据此直接 return。
   */
  function blockWhileUploading(): boolean {
    if (!uploading) return false;
    toast("正在上传文档，请稍候");
    return true;
  }

  /** 切换当前知识库：只改 URL 查询参数，选中态、深链与刷新恢复都由 ?kb= 驱动。 */
  function selectKb(kbId: string) {
    if (!kbId || kbId === activeId) return;
    if (blockWhileUploading()) return;
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set("kb", kbId);
      return next;
    });
  }

  /** 打开新建弹窗：清除旧错误并收起更多菜单。 */
  function openCreateDialog() {
    if (blockWhileUploading()) return;
    setCreateError(null);
    setMoreOpen(false);
    setCreateOpen(true);
  }

  /** 关闭新建弹窗：提交中忽略，避免请求未完成时丢失上下文。 */
  function closeCreateDialog() {
    if (createKb.isPending) return;
    setCreateOpen(false);
    setCreateError(null);
  }

  /** 打开编辑弹窗：清除旧错误并收起更多菜单。 */
  function openEditDialog() {
    if (blockWhileUploading()) return;
    setEditError(null);
    setMoreOpen(false);
    setEditOpen(true);
  }

  /** 关闭编辑弹窗：保存中忽略。 */
  function closeEditDialog() {
    if (patchKb.isPending) return;
    setEditOpen(false);
    setEditError(null);
  }

  /** 打开删除知识库确认弹窗，同时收起更多菜单。 */
  function openDeleteKbDialog() {
    if (blockWhileUploading()) return;
    setMoreOpen(false);
    setDeleteKbOpen(true);
  }

  /** 关闭删除知识库确认弹窗：删除中忽略。 */
  function closeDeleteKbDialog() {
    if (deleteKb.isPending) return;
    setDeleteKbOpen(false);
  }

  /** 打开删除文档确认弹窗（记录目标文档，避免后续列表刷新影响确认对象）。 */
  function openDeleteDocDialog(doc: KbDocument) {
    if (blockWhileUploading()) return;
    setDeleteDocTarget(doc);
  }

  /** 关闭删除文档确认弹窗：删除中忽略。 */
  function closeDeleteDocDialog() {
    if (deleteDoc.isPending) return;
    setDeleteDocTarget(null);
  }

  /** 新建表单提交：只提交用户填写的字段，空 chunk 留给后端默认值。 */
  function handleCreateSubmit(values: KbFormValues) {
    setCreateError(null);
    const payload: KbCreatePayload = { name: values.name };
    if (values.description) payload.description = values.description;
    if (values.chunkSize !== undefined) payload.chunk_size = values.chunkSize;
    if (values.chunkOverlap !== undefined) payload.chunk_overlap = values.chunkOverlap;
    createKb.mutate(payload);
  }

  /** 编辑表单提交：名称/描述/chunk 全量提交；description 清空时显式传 null 以清除旧值。 */
  function handleEditSubmit(values: KbFormValues) {
    if (!activeKb) return;
    setEditError(null);
    const payload: KbPatchPayload = {
      name: values.name,
      description: values.description || null,
    };
    if (values.chunkSize !== undefined) payload.chunk_size = values.chunkSize;
    if (values.chunkOverlap !== undefined) payload.chunk_overlap = values.chunkOverlap;
    patchKb.mutate({ kbId: activeKb.id, payload });
  }

  /** 确认删除当前知识库：参数在点击时快照，避免删除期间选中项变化导致删错。 */
  function handleDeleteKbConfirm() {
    if (!activeKb || deleteKb.isPending) return;
    deleteKb.mutate({ kbId: activeKb.id, name: activeKb.name });
  }

  /** 确认删除目标文档：按文档自身 kb_id 刷新，避免删除期间切换知识库导致刷新错库。 */
  function handleDeleteDocConfirm() {
    if (!deleteDocTarget || deleteDoc.isPending) return;
    deleteDoc.mutate({ kbId: deleteDocTarget.kb_id, docId: deleteDocTarget.id });
  }

  /** 打开系统文件选择器；上传中或未选中知识库时忽略。 */
  function openFilePicker() {
    if (!activeId) return;
    if (blockWhileUploading()) return;
    fileInputRef.current?.click();
  }

  /** 处理一次选择的文件：先做白名单/大小/空文件校验，跳过的文件提示用户，其余上传。 */
  function handleUploadFiles(files: File[]) {
    if (!activeId || files.length === 0) return;
    if (blockWhileUploading()) return;
    const { accepted, skipped } = validateUploadFiles(files);
    if (skipped.length > 0 && accepted.length === 0) {
      // 整批都不可上传时只提示跳过原因，不发请求。
      toast(formatSkippedFiles(skipped));
      return;
    }
    if (accepted.length === 0) return;
    // 上传开始后切回「文档」页签，确保用户能看到上传中的状态与相应文档。
    setActiveTab("docs");
    uploadDocuments.mutate({ kbId: activeId, files: accepted, skipped });
  }

  /** 原生 file input 变化：转成数组后清空 value，允许再次选择同一文件（例如删除后重传）。 */
  function handleFileInputChange(event: ChangeEvent<HTMLInputElement>) {
    const files = event.target.files ? Array.from(event.target.files) : [];
    event.target.value = "";
    handleUploadFiles(files);
  }

  /** 拖拽进入上传区：只有携带文件时才高亮，使用计数兼容子元素间移动。 */
  function handleUploadDragEnter(event: ReactDragEvent<HTMLDivElement>) {
    if (!activeId || uploading) return;
    if (!Array.from(event.dataTransfer.types).includes("Files")) return;
    event.preventDefault();
    dragDepthRef.current += 1;
    setDragActive(true);
  }

  /** 拖拽悬停：必须阻止默认行为，浏览器才允许 drop；上传中显示禁止光标。 */
  function handleUploadDragOver(event: ReactDragEvent<HTMLDivElement>) {
    if (!Array.from(event.dataTransfer.types).includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = uploading ? "none" : "copy";
  }

  /** 拖拽离开上传区：计数归零时取消高亮。 */
  function handleUploadDragLeave(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDragActive(false);
  }

  /** 拖拽放下文件：取消高亮并走同一套校验/上传流程；上传中忽略重复 drop。 */
  function handleUploadDrop(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault();
    dragDepthRef.current = 0;
    setDragActive(false);
    if (uploading) return;
    handleUploadFiles(Array.from(event.dataTransfer.files));
  }

  /** 上传区键盘操作：仅当焦点在容器本身时响应 Enter/空格，避免与内部「选择文件」按钮重复触发。 */
  function handleUploadZoneKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openFilePicker();
    }
  }

  /**
   * 执行检索测试：只调用 kbApi.search 验证召回，不写会话/不修改业务数据。
   * 通过请求序号丢弃切换知识库后返回的旧结果，防止把旧库结果渲染到新库。
   */
  async function runSearch() {
    if (!activeId || searching) return;
    const keyword = retrievalQuery.trim();
    if (!keyword) {
      setRetrievalError("请输入要检索的问题");
      return;
    }
    const requestId = searchRequestRef.current + 1;
    searchRequestRef.current = requestId;
    setSearching(true);
    setRetrievalError(null);
    setHits(null);
    setExpandedHitKeys(new Set());
    setSearchedQuery(keyword);
    try {
      const result = await kbApi.search(activeId, keyword, topK);
      if (requestId !== searchRequestRef.current) return;
      setHits(result);
    } catch (error) {
      if (requestId !== searchRequestRef.current) return;
      const message = errorMessage(error, "检索失败，请稍后重试");
      setRetrievalError(message);
      toast(message);
    } finally {
      if (requestId === searchRequestRef.current) setSearching(false);
    }
  }

  /** 切换 top_k 时清空旧结果（结果与 top_k 绑定），避免显示与当前选择不一致。 */
  function handleTopKChange(event: ChangeEvent<HTMLSelectElement>) {
    setTopK(Number(event.target.value) as TopKOption);
    setHits(null);
    setSearchedQuery("");
    setRetrievalError(null);
    setExpandedHitKeys(new Set());
  }

  /** 展开/收起单条命中片段。 */
  function toggleHitExpanded(key: string) {
    setExpandedHitKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  /** 清空文档搜索与状态筛选，恢复完整文档列表。 */
  function resetDocFilters() {
    setDocSearch("");
    setDocStatusFilter("all");
  }

  /** 应用引用提示：有数据时展示真实数量/未引用；加载中显示统计中；接口失败显示未知，绝不伪造数量。 */
  function renderUsageChip() {
    if (assistantsQuery.isError && !assistantsQuery.data) {
      return (
        <span className="kbp-chip" title="应用列表加载失败，暂时无法统计引用">
          <Icon name="bot" size="sm" />应用引用未知
        </span>
      );
    }
    if (!assistantsQuery.data) {
      return (
        <span className="kbp-chip">
          <Icon name="bot" size="sm" />统计应用引用…
        </span>
      );
    }
    if (referencingApps.length > 0) {
      return (
        <span
          className="kbp-chip kbp-chip--blue"
          title={`引用的应用（含草稿）：${referencingApps.map((app) => app.name).join("、")}`}
        >
          <Icon name="bot" size="sm" />被 {referencingApps.length} 个应用使用
        </span>
      );
    }
    return (
      <span className="kbp-chip" title="当前没有应用在知识库绑定中选择它">
        <Icon name="bot" size="sm" />尚未被应用引用
      </span>
    );
  }

  return (
    <main className="kb-page">
      <div className="kbp-inner">
        {/* 页头：星夜背景上的白色标题与操作；内部知识库入口仅管理员可见 */}
        <header className="kbp-page-head">
          <div className="kbp-page-title">
            <div className="kbp-kicker">KNOWLEDGE BASE</div>
            <h1>知识库</h1>
            <p>为工作室应用提供可检索的文档资料；文档会切块并建立向量索引。</p>
          </div>
          <div className="kbp-head-actions">
            {isAdmin ? (
              <button
                type="button"
                className="kbp-btn kbp-btn-ghost"
                onClick={() => navigate("/studio/kb/internal")}
                title="管理员：管理通用对话使用的内部知识库"
              >
                <Icon name="settings" size="sm" />
                <span className="kbp-btn-label">内部知识库</span>
              </button>
            ) : null}
            <button type="button" className="kbp-btn kbp-btn-primary" onClick={openCreateDialog} title="新建知识库">
              <Icon name="plus" size="sm" />
              <span className="kbp-btn-label">新建知识库</span>
            </button>
          </div>
        </header>

        {/* 窄屏替代左侧列表的知识库下拉选择；桌面隐藏 */}
        {kbs.length > 0 ? (
          <div className="kbp-mobile-picker">
            <label htmlFor="kbp-mobile-kb-select">当前知识库</label>
            <select
              id="kbp-mobile-kb-select"
              value={activeId ?? ""}
              onChange={(event) => selectKb(event.target.value)}
            >
              {kbs.map((kb) => (
                <option key={kb.id} value={kb.id}>{kb.name}（{kb.doc_count} 篇文档）</option>
              ))}
            </select>
          </div>
        ) : null}

        <div className="kbp-workspace">
          {/* 左侧：知识库列表（搜索、文档数/大小、当前高亮、新建入口与格式说明） */}
          <aside className="kbp-list" aria-label="知识库列表">
            <div className="kbp-list-head">
              <h2>我的知识库</h2>
              <span className="kbp-list-count" aria-label={`共 ${kbs.length} 个知识库`}>{kbs.length}</span>
            </div>
            <div className="kbp-search">
              <Icon name="search" size="sm" />
              <input
                value={kbSearch}
                onChange={(event) => setKbSearch(event.target.value)}
                placeholder="搜索知识库"
                aria-label="搜索知识库"
                disabled={kbs.length === 0 && !kbListQuery.isLoading}
              />
              {kbSearch ? (
                <button
                  type="button"
                  className="kbp-search-clear"
                  aria-label="清空知识库搜索"
                  title="清空搜索"
                  onClick={() => setKbSearch("")}
                >
                  <Icon name="x" size="sm" />
                </button>
              ) : null}
            </div>
            <div className="kbp-list-scroll">
              {kbListQuery.isLoading ? (
                <div className="kbp-list-state">
                  <span className="kbp-spinner" aria-hidden="true" />正在加载知识库…
                </div>
              ) : kbListFailed ? (
                <div className="kbp-list-state">知识库列表加载失败</div>
              ) : kbs.length === 0 ? (
                <div className="kbp-list-state">还没有知识库，点击下方「新建知识库」开始。</div>
              ) : filteredKbs.length === 0 ? (
                <div className="kbp-list-state">没有匹配「{kbSearch.trim()}」的知识库。</div>
              ) : (
                filteredKbs.map((kb) => {
                  const isActive = kb.id === activeId;
                  return (
                    <button
                      type="button"
                      key={kb.id}
                      className={`kbp-item${isActive ? " is-active" : ""}`}
                      aria-current={isActive ? "true" : undefined}
                      title={kb.description || kb.name}
                      onClick={() => selectKb(kb.id)}
                    >
                      <span className="kbp-item-ico"><Icon name="book" size="sm" /></span>
                      <span className="kbp-item-copy">
                        <span className="kbp-item-name">{kb.name}</span>
                        <span className="kbp-item-meta">{kb.doc_count} 篇文档 · {formatSize(kb.size_bytes)}</span>
                      </span>
                    </button>
                  );
                })
              )}
            </div>
            <div className="kbp-list-foot">
              <button type="button" className="kbp-new" onClick={openCreateDialog}>
                <Icon name="plus" size="sm" />新建知识库
              </button>
              <p className="kbp-list-note">支持 PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS。</p>
            </div>
          </aside>

          {/* 右侧：当前知识库详情；按列表/详情加载与错误状态切换 */}
          <section className="kbp-detail" aria-label="当前知识库">
            {kbListQuery.isLoading ? (
              <div className="kbp-state">
                <span className="kbp-spinner" aria-hidden="true" />
                <p>正在加载知识库…</p>
              </div>
            ) : kbListFailed ? (
              <div className="kbp-state">
                <span className="kbp-state-ico kbp-state-ico--error"><Icon name="alert-triangle" /></span>
                <h2>知识库列表加载失败</h2>
                <p>{errorMessage(kbListQuery.error, "请检查网络或后端服务后重试。")}</p>
                <div className="kbp-state-actions">
                  <button
                    type="button"
                    className="kbp-btn kbp-btn-primary"
                    onClick={() => void kbListQuery.refetch()}
                    disabled={kbListQuery.isFetching}
                  >
                    <Icon name="refresh" size="sm" />{kbListQuery.isFetching ? "重试中…" : "重试"}
                  </button>
                </div>
              </div>
            ) : kbs.length === 0 ? (
              <div className="kbp-state kbp-state--welcome">
                <span className="kbp-state-ico"><Icon name="book" /></span>
                <h2>还没有知识库</h2>
                <p>创建第一个知识库，上传 PDF、Word、Markdown 等资料，供工作室应用检索使用。</p>
                <div className="kbp-state-actions">
                  <button type="button" className="kbp-btn kbp-btn-primary" onClick={openCreateDialog}>
                    <Icon name="plus" size="sm" />新建知识库
                  </button>
                </div>
                <div className="kbp-empty-formats">
                  <div className="kbp-empty-formats-title">支持的文件格式</div>
                  <p>PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS；单个文件不超过 20MB，可一次上传多个文件。</p>
                </div>
              </div>
            ) : activeKb ? (
              <>
                {/* 当前知识库头部：名称/标签/描述 + 上传、编辑、更多删除 */}
                <div className="kbp-detail-head">
                  <span className="kbp-detail-ico"><Icon name="book" /></span>
                  <div className="kbp-detail-copy">
                    <div className="kbp-title-row">
                      <h2 className="kbp-title" title={activeKb.name}>{activeKb.name}</h2>
                      <span className="kbp-tag kbp-tag--blue">应用检索</span>
                      {indexTag ? <span className={`kbp-tag kbp-tag--${indexTag.tone}`}>{indexTag.label}</span> : null}
                    </div>
                    <p className="kbp-desc" title={activeKb.description || undefined}>
                      {activeKb.description || "暂无描述，可点击「编辑」补充这个知识库的用途。"}
                    </p>
                  </div>
                  <div className="kbp-detail-actions">
                    <button
                      type="button"
                      className="kbp-btn kbp-btn-primary kbp-btn--sm"
                      onClick={openFilePicker}
                      disabled={uploading}
                      title="上传文档"
                    >
                      <Icon name="upload" size="sm" />
                      <span className="kbp-btn-label">{uploading ? "上传中…" : "上传文档"}</span>
                    </button>
                    <button
                      type="button"
                      className="kbp-btn kbp-btn-ghost kbp-btn--sm"
                      onClick={openEditDialog}
                      title="编辑知识库"
                    >
                      <Icon name="edit" size="sm" />
                      <span className="kbp-btn-label">编辑</span>
                    </button>
                    <div className="kbp-more" ref={moreRef}>
                      <button
                        type="button"
                        className="kbp-icon-btn"
                        aria-label="更多操作"
                        aria-haspopup="menu"
                        aria-expanded={moreOpen}
                        title="更多操作"
                        onClick={() => setMoreOpen((open) => !open)}
                      >
                        <Icon name="more" />
                      </button>
                      {moreOpen ? (
                        <div className="kbp-more-menu" role="menu" aria-label="知识库更多操作">
                          <button
                            type="button"
                            role="menuitem"
                            className="kbp-more-item kbp-more-item--danger"
                            onClick={openDeleteKbDialog}
                          >
                            <Icon name="trash" size="sm" />删除知识库
                          </button>
                        </div>
                      ) : null}
                    </div>
                  </div>
                </div>

                {/* 概览 chips：文档数、总大小、chunk、嵌入模型快照、被应用使用情况 */}
                <div className="kbp-chips">
                  <span className="kbp-chip"><Icon name="file" size="sm" />{docCount} 篇文档</span>
                  <span className="kbp-chip"><Icon name="layers" size="sm" />{formatSize(totalSize)}</span>
                  <span className="kbp-chip">chunk {activeKb.chunk_size} · overlap {activeKb.chunk_overlap}</span>
                  <span className="kbp-chip kbp-chip--green" title="创建知识库时快照的嵌入模型，不可修改">
                    <Icon name="sparkles" size="sm" />{activeKb.embedding_model} · {activeKb.embedding_dim} 维
                  </span>
                  {renderUsageChip()}
                </div>

                {/* 页签：文档 / 检索测试；右侧展示真实的索引状态概览 */}
                <div className="kbp-tabs-row">
                  <div className="kbp-tabs" role="tablist" aria-label="知识库内容视图">
                    <button
                      type="button"
                      role="tab"
                      id="kbp-tab-docs"
                      aria-selected={activeTab === "docs"}
                      aria-controls="kbp-panel-docs"
                      className={`kbp-tab${activeTab === "docs" ? " is-active" : ""}`}
                      onClick={() => setActiveTab("docs")}
                    >
                      文档<em>{docCount}</em>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      id="kbp-tab-retrieval"
                      aria-selected={activeTab === "retrieval"}
                      aria-controls="kbp-panel-retrieval"
                      className={`kbp-tab${activeTab === "retrieval" ? " is-active" : ""}`}
                      onClick={() => setActiveTab("retrieval")}
                    >
                      检索测试
                    </button>
                  </div>
                  <span className={`kbp-tab-status kbp-tab-status--${statusTone}`}>
                    <span className="kbp-dot" aria-hidden="true" />{statusText}
                  </span>
                </div>

                {/* 隐藏的文件输入框放在页签外：即使在「检索测试」页签，页头的「上传文档」也能直接唤起选择器。 */}
                <input
                  ref={fileInputRef}
                  className="kbp-file-input"
                  type="file"
                  multiple
                  accept={KB_ACCEPT}
                  disabled={uploading}
                  onChange={handleFileInputChange}
                />

                {activeTab === "docs" ? (
                  <div className="kbp-body" id="kbp-panel-docs" role="tabpanel" aria-labelledby="kbp-tab-docs">
                    {/* 上传区：支持拖拽 + 点击选择，多文件；上传中禁用并显示正在上传 */}
                    <div
                      className={`kbp-upload-zone${dragActive ? " is-dragging" : ""}${uploading ? " is-busy" : ""}`}
                      role="button"
                      tabIndex={0}
                      aria-label="上传文档：拖拽文件到此处，或点击选择文件"
                      aria-disabled={uploading || !activeId}
                      onClick={openFilePicker}
                      onKeyDown={handleUploadZoneKeyDown}
                      onDragEnter={handleUploadDragEnter}
                      onDragOver={handleUploadDragOver}
                      onDragLeave={handleUploadDragLeave}
                      onDrop={handleUploadDrop}
                    >
                      <span className="kbp-upload-ico"><Icon name="upload" /></span>
                      <span className="kbp-upload-copy">
                        <span className="kbp-upload-title">
                          {uploading
                            ? (uploadCount > 0 ? `正在上传 ${uploadCount} 个文件…` : "正在上传…")
                            : dragActive
                              ? "松开鼠标即可上传"
                              : "拖拽文件到此处，或点击上传"}
                        </span>
                        <span
                          className="kbp-upload-sub"
                          title="支持 PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS；单文件不超过 20MB，可一次上传多个文件"
                        >
                          支持 PDF / Word / Markdown / TXT / Excel / CSV / PPT / HTML / WPS；单文件不超过 20MB，可一次上传多个文件
                        </span>
                      </span>
                      <button
                        type="button"
                        className="kbp-upload-btn"
                        disabled={uploading}
                        onClick={(event) => {
                          // 阻止冒泡，避免外层上传区的点击再次触发文件选择。
                          event.stopPropagation();
                          openFilePicker();
                        }}
                      >
                        {uploading ? "上传中…" : "选择文件"}
                      </button>
                    </div>
                    {docsQuery.isLoading ? (
                      <div className="kbp-docs-state">
                        <span className="kbp-spinner" aria-hidden="true" />正在加载文档…
                      </div>
                    ) : docsQuery.isError && !docsQuery.data ? (
                      <div className="kbp-docs-state kbp-docs-state--error">
                        <span className="kbp-state-ico kbp-state-ico--error"><Icon name="alert-triangle" /></span>
                        <div className="kbp-docs-state-copy">
                          <strong>文档列表加载失败</strong>
                          <p>{errorMessage(docsQuery.error, "请稍后重试。")}</p>
                        </div>
                        <button
                          type="button"
                          className="kbp-btn kbp-btn-ghost kbp-btn--sm"
                          onClick={() => void docsQuery.refetch()}
                          disabled={docsQuery.isFetching}
                        >
                          <Icon name="refresh" size="sm" />{docsQuery.isFetching ? "重试中…" : "重试"}
                        </button>
                      </div>
                    ) : docs.length === 0 ? (
                      <div className="kbp-docs-empty">
                        <span className="kbp-state-ico"><Icon name="file" /></span>
                        <div className="kbp-docs-empty-title">还没有文档</div>
                        <p>上传第一份资料，开始构建知识库；文档处理完成后即可在「检索测试」中验证召回。</p>
                        <button
                          type="button"
                          className="kbp-btn kbp-btn-ghost kbp-btn--sm"
                          onClick={openFilePicker}
                          disabled={uploading}
                        >
                          <Icon name="upload" size="sm" />选择文件
                        </button>
                      </div>
                    ) : (
                      <>
                        {/* 文档工具栏：前端搜索 + 状态筛选 + 计数 + 手动刷新 */}
                        <div className="kbp-doc-toolbar">
                          <div className="kbp-doc-search">
                            <Icon name="search" size="sm" />
                            <input
                              value={docSearch}
                              onChange={(event) => setDocSearch(event.target.value)}
                              placeholder="搜索文档"
                              aria-label="搜索文档"
                            />
                            {docSearch ? (
                              <button
                                type="button"
                                className="kbp-search-clear"
                                aria-label="清空文档搜索"
                                title="清空搜索"
                                onClick={() => setDocSearch("")}
                              >
                                <Icon name="x" size="sm" />
                              </button>
                            ) : null}
                          </div>
                          <div className="kbp-doc-filter" role="group" aria-label="按状态筛选文档">
                            {DOC_STATUS_FILTERS.map((filter) => {
                              const isActive = docStatusFilter === filter.value;
                              return (
                                <button
                                  type="button"
                                  key={filter.value}
                                  className={isActive ? "is-active" : undefined}
                                  aria-pressed={isActive}
                                  onClick={() => setDocStatusFilter(filter.value)}
                                >
                                  {filter.label}<em>{docCounts[filter.value]}</em>
                                </button>
                              );
                            })}
                          </div>
                          <span className="kbp-doc-count">
                            {filtersActive ? `共 ${filteredDocs.length} 条展示 · ${docCount} 篇文档` : `共 ${docCount} 篇文档`}
                          </span>
                          <button
                            type="button"
                            className="kbp-icon-btn kbp-doc-refresh"
                            aria-label="刷新文档列表"
                            title="刷新文档列表"
                            onClick={() => void docsQuery.refetch()}
                            disabled={docsQuery.isFetching}
                          >
                            <Icon name="refresh" size="sm" className={docsQuery.isFetching ? "kbp-spin" : undefined} />
                          </button>
                        </div>

                        {filteredDocs.length === 0 ? (
                          <div className="kbp-doc-empty">
                            <Icon name="search" />
                            <div>没有符合条件的文档</div>
                            <button type="button" className="kbp-link-btn" onClick={resetDocFilters}>
                              清除搜索与筛选
                            </button>
                          </div>
                        ) : (
                          <div className="kbp-doc-table" role="table" aria-label="文档列表">
                            <div className="kbp-doc-head" role="row">
                              <span role="columnheader">文档</span>
                              <span role="columnheader" className="kbp-doc-col-size">大小</span>
                              <span role="columnheader" className="kbp-doc-col-chunks">块数</span>
                              <span role="columnheader">状态</span>
                              <span role="columnheader" className="kbp-doc-actions-head">操作</span>
                            </div>
                            {filteredDocs.map((doc) => {
                              const kind = docStatusKind(doc.status);
                              const processing = isDocProcessing(doc.status);
                              const reindexingThis = reindexDoc.isPending && reindexDoc.variables?.docId === doc.id;
                              const errorText = doc.error_msg?.trim() || "可尝试重新索引或删除后重新上传";
                              return (
                                <div className="kbp-doc-row" role="row" key={doc.id}>
                                  <div className="kbp-doc-file" role="cell">
                                    <span className={`kbp-doc-ico kbp-doc-ico--${docIconTone(doc.filename)}`}>
                                      <Icon name="file" size="sm" />
                                    </span>
                                    <div className="kbp-doc-file-copy">
                                      <div className="kbp-doc-name" title={doc.filename}>{doc.filename}</div>
                                      {kind === "failed" ? (
                                        <div className="kbp-doc-error" title={`处理失败：${errorText}`}>
                                          <Icon name="alert-triangle" size="sm" />
                                          <span>处理失败：{errorText}</span>
                                        </div>
                                      ) : (
                                        <div className="kbp-doc-sub">
                                          {fileTypeLabel(doc.filename)} · 创建于 {formatDateTime(doc.created_at)}
                                          {typeof doc.page_count === "number" && doc.page_count > 0 ? ` · ${doc.page_count} 页` : ""}
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                  <span className="kbp-doc-cell kbp-doc-col-size" role="cell">{formatSize(doc.size)}</span>
                                  <span className="kbp-doc-cell kbp-doc-col-chunks" role="cell">
                                    {doc.chunk_count > 0 ? `${doc.chunk_count} 块` : "—"}
                                  </span>
                                  <span className="kbp-doc-col-status" role="cell">
                                    <span className={`kbp-doc-status kbp-doc-status--${kind}`}>
                                      <span className="kbp-dot" aria-hidden="true" />
                                      {statusLabel(doc.status)}
                                    </span>
                                  </span>
                                  <div className="kbp-doc-actions" role="cell">
                                    <button
                                      type="button"
                                      className="kbp-link-btn"
                                      disabled={processing || reindexDoc.isPending || deleteDoc.isPending || uploading}
                                      title={processing ? "文档处理中，完成后再重新索引" : "重新解析、切片并建立向量索引"}
                                      onClick={() => reindexDoc.mutate({ kbId: doc.kb_id, docId: doc.id })}
                                    >
                                      {reindexingThis ? "重索引中…" : "重索引"}
                                    </button>
                                    <button
                                      type="button"
                                      className="kbp-link-btn kbp-link-btn--danger"
                                      disabled={reindexDoc.isPending || deleteDoc.isPending || uploading}
                                      onClick={() => openDeleteDocDialog(doc)}
                                    >
                                      删除
                                    </button>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                ) : (
                  <div className="kbp-body" id="kbp-panel-retrieval" role="tabpanel" aria-labelledby="kbp-tab-retrieval">
                    {/* 检索测试：只验证召回，不写业务数据 */}
                    <form
                      className="kbp-retrieval-form"
                      onSubmit={(event) => {
                        // 点击「检索」或输入框回车统一走 runSearch，阻止表单刷新页面。
                        event.preventDefault();
                        void runSearch();
                      }}
                    >
                      <div className="kbp-retrieval-input">
                        <Icon name="search" size="sm" />
                        <input
                          value={retrievalQuery}
                          onChange={(event) => {
                            setRetrievalQuery(event.target.value);
                            if (retrievalError) setRetrievalError(null);
                          }}
                          placeholder="输入一个问题，验证知识库的召回效果"
                          aria-label="检索问题"
                          maxLength={1000}
                          disabled={searching}
                        />
                      </div>
                      <label className="kbp-topk">
                        <span>返回条数</span>
                        <select value={topK} onChange={handleTopKChange} disabled={searching} aria-label="返回条数">
                          {TOP_K_OPTIONS.map((option) => (
                            <option key={option} value={option}>{option} 条</option>
                          ))}
                        </select>
                      </label>
                      <button
                        type="submit"
                        className="kbp-btn kbp-btn-primary"
                        disabled={searching || !retrievalQuery.trim()}
                      >
                        {searching ? "检索中…" : (
                          <>
                            <Icon name="search" size="sm" />
                            <span className="kbp-btn-label">检索</span>
                          </>
                        )}
                      </button>
                    </form>

                    <div className="kbp-retrieval-note">
                      <Icon name="help" size="sm" />
                      <span>检索测试只用于验证召回效果，不会写入会话，也不会修改任何业务数据。</span>
                    </div>

                    {retrievalError ? (
                      <div className="kbp-inline-error" role="alert">
                        <Icon name="alert-triangle" size="sm" />
                        <span>{retrievalError}</span>
                      </div>
                    ) : null}

                    {searching ? (
                      <div className="kbp-retrieval-state">
                        <span className="kbp-spinner" aria-hidden="true" />正在检索…
                      </div>
                    ) : hits === null && retrievalError ? null : hits === null ? (
                      <div className="kbp-retrieval-empty">
                        <Icon name="sparkles" />
                        <div>输入问题开始检索</div>
                        <p>将按当前知识库的向量索引召回最相关的文档片段，仅用于验证召回效果。</p>
                      </div>
                    ) : hits.length === 0 ? (
                      <div className="kbp-retrieval-empty">
                        <Icon name="search" />
                        <div>未命中任何片段</div>
                        <p>
                          {docsLoaded && docStats.ready === 0
                            ? "当前知识库还没有已就绪的文档，请先上传文档并等待索引完成。"
                            : "可以换一种问法，或确认相关文档已完成索引。"}
                        </p>
                      </div>
                    ) : (
                      <div className="kbp-hits">
                        <div className="kbp-hits-head" title={`检索词：${searchedQuery}`}>
                          共命中 {hits.length} 条结果 · top_k {topK} · 检索词「{searchedQuery}」
                        </div>
                        {hits.map((hit, index) => {
                          const hitKey = `${hit.chunk_id}-${index}`;
                          const expanded = expandedHitKeys.has(hitKey);
                          // 检索接口只返回 document_id，文件名由当前知识库文档列表映射；映射不到时不伪造。
                          const filename = docNameById.get(hit.document_id) ?? "来源文档未知";
                          const scoreKind = hit.score_kind ? (SCORE_KIND_LABEL[hit.score_kind] ?? hit.score_kind) : null;
                          const canExpand = hit.content.length > 180;
                          return (
                            <article className="kbp-hit" key={hitKey}>
                              <div className="kbp-hit-head">
                                <span className="kbp-hit-index" aria-label={`第 ${index + 1} 条`}>{index + 1}</span>
                                <div className="kbp-hit-meta">
                                  <span className="kbp-hit-file" title={filename}>
                                    <Icon name="file" size="sm" />{filename}
                                  </span>
                                  <span className="kbp-hit-page">
                                    {typeof hit.page_no === "number" && hit.page_no > 0 ? `第 ${hit.page_no} 页` : "无页码"}
                                  </span>
                                </div>
                                <div className="kbp-hit-score">
                                  <span>得分 {formatScore(hit.score)}</span>
                                  {scoreKind ? <span className="kbp-hit-kind">{scoreKind}</span> : null}
                                </div>
                              </div>
                              <p className={`kbp-hit-content${canExpand && !expanded ? " is-clamped" : ""}`}>
                                {hit.content || "（片段内容为空）"}
                              </p>
                              {canExpand ? (
                                <button
                                  type="button"
                                  className="kbp-link-btn kbp-hit-toggle"
                                  onClick={() => toggleHitExpanded(hitKey)}
                                >
                                  {expanded ? "收起" : "展开全文"}
                                </button>
                              ) : null}
                            </article>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {/* 页脚：轮询说明 + 创建时间（知识库无 updated_at，不伪造「最近更新」） */}
                <div className="kbp-foot">
                  <span className="kbp-foot-left">
                    <Icon name="refresh" size="sm" />
                    {docsQuery.isError
                      ? "文档状态刷新失败，请重试"
                      : docStats.processing > 0
                        ? `正在处理 ${docStats.processing} 篇文档，每 ${DOC_POLL_INTERVAL_MS / 1000} 秒自动刷新`
                        : "处理中的文档会自动刷新状态"}
                  </span>
                  <span className="kbp-foot-right">创建于 {formatDate(activeKb.created_at)}</span>
                </div>
              </>
            ) : (
              <div className="kbp-state">
                <span className="kbp-spinner" aria-hidden="true" />
                <p>正在加载当前知识库…</p>
              </div>
            )}
          </section>
        </div>
      </div>

      {/* 新建知识库弹窗 */}
      {createOpen ? (
        <KbFormDialog
          mode="create"
          initial={EMPTY_KB_FORM}
          busy={createKb.isPending}
          error={createError}
          onDirty={() => setCreateError(null)}
          onClose={closeCreateDialog}
          onSubmit={handleCreateSubmit}
        />
      ) : null}

      {/* 编辑知识库弹窗：嵌入模型快照只读展示 */}
      {editOpen && activeKb ? (
        <KbFormDialog
          key={activeKb.id}
          mode="edit"
          initial={{
            name: activeKb.name,
            description: activeKb.description ?? "",
            chunkSize: String(activeKb.chunk_size),
            chunkOverlap: String(activeKb.chunk_overlap),
          }}
          embedding={{ model: activeKb.embedding_model, dim: activeKb.embedding_dim }}
          busy={patchKb.isPending}
          error={editError}
          onDirty={() => setEditError(null)}
          onClose={closeEditDialog}
          onSubmit={handleEditSubmit}
        />
      ) : null}

      {/* 删除知识库确认弹窗：说明文档/切片/向量索引会一并删除，并提示被应用引用情况 */}
      {deleteKbOpen && activeKb ? (
        <KbpDialog
          title="删除知识库"
          description="删除后无法恢复，请确认影响范围。"
          width="sm"
          busy={deleteKb.isPending}
          onClose={closeDeleteKbDialog}
          footer={
            <>
              <button
                type="button"
                className="kbp-btn kbp-btn-ghost"
                onClick={closeDeleteKbDialog}
                disabled={deleteKb.isPending}
                autoFocus
              >
                取消
              </button>
              <button
                type="button"
                className="kbp-btn kbp-btn-danger"
                onClick={handleDeleteKbConfirm}
                disabled={deleteKb.isPending}
              >
                {deleteKb.isPending ? "删除中…" : "删除知识库"}
              </button>
            </>
          }
        >
          <div className="kbp-confirm">
            <span className="kbp-confirm-ico"><Icon name="alert-triangle" /></span>
            <div>
              <p className="kbp-confirm-title">确定删除「{activeKb.name}」吗？</p>
              <p className="kbp-confirm-text">
                该知识库下的 {docCount} 篇文档、切片与向量索引会一并删除，且不可恢复。
              </p>
              {referencingApps.length > 0 ? (
                <p className="kbp-confirm-warn">
                  当前有 {referencingApps.length} 个应用引用了该知识库（{referencingApps.map((app) => app.name).join("、")}），删除后这些应用将无法再检索其中的资料。
                </p>
              ) : null}
            </div>
          </div>
        </KbpDialog>
      ) : null}

      {/* 删除文档确认弹窗 */}
      {deleteDocTarget ? (
        <KbpDialog
          title="删除文档"
          description="删除后需要重新上传并建立索引才能恢复。"
          width="sm"
          busy={deleteDoc.isPending}
          onClose={closeDeleteDocDialog}
          footer={
            <>
              <button
                type="button"
                className="kbp-btn kbp-btn-ghost"
                onClick={closeDeleteDocDialog}
                disabled={deleteDoc.isPending}
                autoFocus
              >
                取消
              </button>
              <button
                type="button"
                className="kbp-btn kbp-btn-danger"
                onClick={handleDeleteDocConfirm}
                disabled={deleteDoc.isPending}
              >
                {deleteDoc.isPending ? "删除中…" : "删除文档"}
              </button>
            </>
          }
        >
          <div className="kbp-confirm">
            <span className="kbp-confirm-ico"><Icon name="alert-triangle" /></span>
            <div>
              <p className="kbp-confirm-title">确定删除文档「{deleteDocTarget.filename}」吗？</p>
              <p className="kbp-confirm-text">
                该文档的切片与向量索引会一并删除，且不可恢复；知识库中的其他文档不受影响。
              </p>
            </div>
          </div>
        </KbpDialog>
      ) : null}
    </main>
  );
}
