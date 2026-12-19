import { useEffect, useMemo, useState } from "react";
import { Icon } from "@/components/ui/Icon";
import { attachmentApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { AttachmentOutline, ChatAttachment } from "@/types";
import type { ConversationAttachmentFile } from "./attachmentRailUtils";
import "./attachment-rail.css";

/** 根据文件扩展名/类型生成类似 Office 文档图标的色块与字母标记。 */
function fileTypeMeta(attachment: ChatAttachment): { tone: string; label: string } {
  if (attachment.kind === "image") return { tone: "image", label: "图" };
  const ext = attachment.filename.toLowerCase().split(".").pop() ?? "";
  if (["doc", "docx", "wps"].includes(ext)) return { tone: "word", label: "W" };
  if (["xls", "xlsx", "et", "csv"].includes(ext)) return { tone: "excel", label: "X" };
  if (["ppt", "pptx", "dps"].includes(ext)) return { tone: "ppt", label: "P" };
  if (ext === "pdf") return { tone: "pdf", label: "PDF" };
  if (["json", "xml", "yaml", "yml", "py", "js", "jsx", "ts", "tsx", "java", "sql", "css", "sh"].includes(ext)) {
    return { tone: "code", label: "</>" };
  }
  return { tone: "text", label: ext ? ext.toUpperCase().slice(0, 4) : "FILE" };
}

/** 画一个不依赖外部素材的文档图标：纸页 + 条纹 + 类型印章。 */
function RailDocumentIcon({ attachment }: { attachment: ChatAttachment }) {
  const meta = fileTypeMeta(attachment);
  return (
    <span
      className={cn("gc-rail-doc", `tone-${meta.tone}`, meta.label.length > 2 && "is-wide")}
      aria-hidden="true"
    >
      <span className="gc-rail-doc-lines"><i /><i /><i /></span>
      <span className="gc-rail-doc-badge">{meta.label}</span>
    </span>
  );
}

/**
 * 通用对话右侧的独立附件栏（不覆盖消息区/输入框）：
 * 文件图标网格 → 点击文件后在同一个栏内切换到章节片段简介与手动选片。
 */
export function ConversationAttachmentRail({
  files,
  activeAttachment,
  selections,
  collapsed,
  onToggleCollapsed,
  onOpenFile,
  onCloseFile,
  onApply,
}: {
  files: ConversationAttachmentFile[];
  activeAttachment: ChatAttachment | null;
  selections: Record<string, number[]>;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  onOpenFile: (attachment: ChatAttachment) => void;
  onCloseFile: () => void;
  onApply: (attachment: ChatAttachment, indices: number[]) => void;
}) {
  const [outline, setOutline] = useState<AttachmentOutline | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Set<number>>(() => new Set());
  const [reloadNonce, setReloadNonce] = useState(0);

  const active = activeAttachment;
  const activeId = active?.id;
  const activeKind = active?.kind;
  const activeSelection = activeId ? selections[activeId] : undefined;

  /** 只在真正进入某个文档详情时拉取 outline；返回文件列表时不重复请求。 */
  useEffect(() => {
    if (!activeId || activeKind !== "file") {
      setOutline(null);
      setLoading(false);
      setError("");
      return;
    }
    let alive = true;
    setLoading(true);
    setError("");
    setOutline(null);
    attachmentApi.outline(activeId).then((data) => {
      if (alive) setOutline(data);
    }).catch((reason) => {
      if (alive) setError(reason instanceof Error ? reason.message : "文档目录加载失败");
    }).finally(() => {
      if (alive) setLoading(false);
    });
    return () => { alive = false; };
  }, [activeId, activeKind, reloadNonce]);

  /** 草稿/历史选区变化或切换文件时，同步当前文件已应用的选片范围。 */
  useEffect(() => {
    setSelected(new Set(activeSelection ?? []));
  }, [activeId, activeSelection]);

  const total = outline?.chunks.length ?? 0;
  const totalTokens = useMemo(
    () => (outline?.chunks ?? []).reduce((sum, chunk) => sum + chunk.token_count, 0),
    [outline],
  );
  const hasRealSections = useMemo(
    () => (outline?.sections ?? []).some((section) => section.title !== "未分章节"),
    [outline],
  );

  /** 切换一组连续片段索引（章节行/片段行复用）。 */
  const toggleIndices = (indices: number[], checked: boolean) => {
    setSelected((previous) => {
      const next = new Set(previous);
      for (const index of indices) {
        if (checked) next.add(index);
        else next.delete(index);
      }
      return next;
    });
  };

  /** 某章节起止索引（闭区间）内实际存在的片段索引。 */
  const indicesInRange = (start: number, end: number): number[] => (
    outline?.chunks.filter((chunk) => chunk.index >= start && chunk.index <= end).map((chunk) => chunk.index) ?? []
  );

  /** 某范围是否全部片段都已勾选。 */
  const allChecked = (indices: number[]): boolean => (
    indices.length > 0 && indices.every((index) => selected.has(index))
  );

  const storedCount = active ? selections[active.id]?.length ?? 0 : 0;
  const selectedAscending = [...selected].sort((a, b) => a - b);

  if (collapsed) {
    return (
      <aside className="gc-attachment-rail is-collapsed" aria-label="本对话附件">
        <button
          type="button"
          className="gc-rail-expand"
          title="展开附件栏"
          aria-label={`展开附件栏（${files.length} 个文件）`}
          onClick={onToggleCollapsed}
        >
          <Icon name="file" />
          <span className="gc-rail-expand-count">{files.length}</span>
        </button>
      </aside>
    );
  }

  return (
    <aside className="gc-attachment-rail" aria-label="本对话附件">
      <div className="gc-rail-card">
      <header className="gc-rail-head">
        {active ? (
          <button
            type="button"
            className="gc-rail-icon-btn"
            aria-label="返回文件列表"
            title="返回文件列表"
            onClick={onCloseFile}
          >
            <Icon name="arrow-left" />
          </button>
        ) : null}
        <div className="gc-rail-title-wrap">
          <strong className="gc-rail-title" title={active?.filename ?? "本对话附件"}>
            {active ? active.filename : "本对话附件"}
          </strong>
          <span className="gc-rail-subtitle">
            {active
              ? (active.kind === "image" ? "图片附件" : "按章节选择片段")
              : `${files.length} 个文件`}
          </span>
        </div>
        <button
          type="button"
          className="gc-rail-icon-btn"
          aria-label="收起附件栏"
          title="收起附件栏，释放对话宽度"
          onClick={onToggleCollapsed}
        >
          <Icon name="chevron-right" />
        </button>
      </header>

      {!active ? (
        <ul className="gc-rail-grid" aria-label="本对话文件">
          {files.map(({ attachment, pending }) => {
            const selectedCount = selections[attachment.id]?.length ?? 0;
            return (
              <li className="gc-rail-file-cell" key={attachment.id}>
                <button
                  type="button"
                  className="gc-rail-file"
                  title={attachment.filename}
                  onClick={() => onOpenFile(attachment)}
                >
                  <RailDocumentIcon attachment={attachment} />
                  <span className="gc-rail-file-name">{attachment.filename}</span>
                  <span className="gc-rail-file-badges">
                    {pending ? <span className="gc-rail-badge is-pending">待发送</span> : null}
                    {selectedCount > 0 ? <span className="gc-rail-badge is-selected">已选 {selectedCount} 段</span> : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : active.kind === "image" ? (
        <div className="gc-rail-state">
          <Icon name="file" />
          <p>图片不参与章节选片，发送消息时会随附件一起提供给模型。</p>
        </div>
      ) : loading ? (
        <div className="gc-rail-state" role="status">
          <span className="gc-rail-spinner" aria-hidden="true" />
          <p>正在加载章节片段…</p>
        </div>
      ) : error ? (
        <div className="gc-rail-state is-error" role="alert">
          <p>{error}</p>
          <button type="button" className="gc-rail-btn" onClick={() => setReloadNonce((value) => value + 1)}>
            重新加载
          </button>
        </div>
      ) : !outline || total === 0 ? (
        <div className="gc-rail-state">
          <p>该附件没有可选择的章节片段，发送时会按普通文件处理。</p>
        </div>
      ) : (
        <>
          <div className="gc-rail-detail-meta">
            <span>{total} 段</span>
            <span>约 {totalTokens} token</span>
          </div>
          <div className="gc-rail-list" aria-label={`${active.filename} 的章节片段`}>
            {hasRealSections ? outline.sections.map((section, index) => {
              const indices = indicesInRange(section.start_index, section.end_index);
              if (indices.length === 0) return null;
              const checked = allChecked(indices);
              const firstChunk = outline.chunks.find(
                (chunk) => chunk.index >= section.start_index && chunk.index <= section.end_index,
              );
              const pageText = section.page_start
                ? `第 ${section.page_start}${section.page_end && section.page_end !== section.page_start ? `–${section.page_end}` : ""} 页`
                : "";
              return (
                <label className={cn("gc-rail-row", checked && "is-selected")} key={`${section.title}-${index}`}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(event) => toggleIndices(indices, event.target.checked)}
                  />
                  <span className="gc-rail-row-copy">
                    <span className="gc-rail-row-title" title={section.title}>{section.title}</span>
                    <span className="gc-rail-row-preview">{firstChunk?.preview || "（空片段）"}</span>
                    <span className="gc-rail-row-meta">
                      {section.chunk_count} 段{pageText ? ` · ${pageText}` : ""}
                    </span>
                  </span>
                </label>
              );
            }) : outline.chunks.map((chunk) => {
              const checked = selected.has(chunk.index);
              return (
                <label className={cn("gc-rail-row", checked && "is-selected")} key={chunk.index}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(event) => toggleIndices([chunk.index], event.target.checked)}
                  />
                  <span className="gc-rail-row-copy">
                    <span className="gc-rail-row-title" title={chunk.section_title || `片段 ${chunk.index + 1}`}>
                      {chunk.section_title || `片段 ${chunk.index + 1}/${total}`}
                    </span>
                    <span className="gc-rail-row-preview">{chunk.preview || "（空片段）"}</span>
                    <span className="gc-rail-row-meta">
                      约 {chunk.token_count} token{chunk.page_no ? ` · 第 ${chunk.page_no} 页` : ""}
                    </span>
                  </span>
                </label>
              );
            })}
          </div>
          <footer className="gc-rail-footer">
            <div className="gc-rail-selected-line">
              已选 <b>{selected.size}</b> / {total} 段
              {selected.size === 0 ? <span> · 默认按问题自动检索</span> : null}
            </div>
            <div className="gc-rail-actions">
              <button
                type="button"
                className="gc-rail-btn"
                title="清空手动选片范围，按问题自动检索；不撤回已加入草稿的附件"
                disabled={storedCount === 0 && selected.size === 0}
                onClick={() => onApply(active, [])}
              >
                恢复自动
              </button>
              <button
                type="button"
                className="gc-rail-btn is-primary"
                disabled={selected.size === 0}
                onClick={() => onApply(active, selectedAscending)}
              >
                应用所选
              </button>
            </div>
          </footer>
        </>
      )}
      </div>
    </aside>
  );
}
