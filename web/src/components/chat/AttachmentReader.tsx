import { type KeyboardEvent as ReactKeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "@/components/ui/Icon";
import { attachmentApi } from "@/lib/api";
import type {
  AttachmentOutline,
  AttachmentUsage,
  ChatAttachment,
} from "@/types";
import "./chat-attachments.css";

/** 把 0 基片段索引格式化为 1 基的紧凑范围文本，例如“1–3、6”。 */
export function formatChunkRanges(indices: number[] | undefined): string {
  const values = [...new Set(indices ?? [])].filter((value) => Number.isInteger(value) && value >= 0)
    .sort((a, b) => a - b);
  if (values.length === 0) return "无";
  const ranges: string[] = [];
  let start = values[0] + 1;
  let end = start;
  for (let i = 1; i < values.length; i += 1) {
    const value = values[i] + 1;
    if (value === end + 1) end = value;
    else {
      ranges.push(start === end ? String(start) : `${start}–${end}`);
      start = value;
      end = value;
    }
  }
  ranges.push(start === end ? String(start) : `${start}–${end}`);
  return ranges.join("、");
}

/** 阅读模式文案：让用户知道本轮片段是自动选取、手动选择还是继续读取。 */
function modeLabel(mode: string | undefined): string {
  switch (mode) {
    case "manual": return "手动选片";
    case "continue": return "继续读取";
    case "all": return "全文放入";
    case "full": return "通读摘要";
    default: return "按问题选取";
  }
}

/**
 * 文档目录/页码/片段选择对话框。
 * 未勾选任何片段时保持自动检索；勾选章节、页码或单段后只把这些片段交给后端。
 */
export function AttachmentDocumentDialog({
  attachment, selection, onApply, onClose,
}: {
  attachment: ChatAttachment;
  selection: number[] | undefined;
  onApply: (indices: number[]) => void;
  onClose: () => void;
}) {
  const [outline, setOutline] = useState<AttachmentOutline | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Set<number>>(() => new Set(selection ?? []));

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    attachmentApi.outline(attachment.id).then((data) => {
      if (!active) return;
      setOutline(data);
      setSelected(new Set(selection ?? []));
    }).catch((reason) => {
      if (active) setError(reason instanceof Error ? reason.message : "文档目录加载失败");
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [attachment.id, selection]);

  const dialogRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    /** S13：打开时聚焦对话框内首个可操作控件，关闭/卸载时归还焦点。 */
    previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const dialog = dialogRef.current;
    const first = dialog?.querySelector<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    );
    (first ?? dialog)?.focus();
    return () => {
      previousFocusRef.current?.focus?.();
    };
  }, []);

  useEffect(() => {
    /** v1.3 建议：即使焦点暂时不在 dialog 内，Escape 也能关闭当前附件阅读弹窗。 */
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  /** S13：Escape 仅在对话框获得焦点时响应；Tab/Shift+Tab 在对话框内循环。 */
  const handleDialogKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    )).filter((element) => element.offsetParent !== null);
    if (focusable.length === 0) {
      event.preventDefault();
      dialog.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const activeEl = document.activeElement;
    if (activeEl === dialog) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
      return;
    }
    if (event.shiftKey && (activeEl === first || !dialog.contains(activeEl))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && activeEl === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const total = outline?.chunks.length ?? 0;
  const selectedTokens = useMemo(() => {
    if (!outline) return 0;
    return outline.chunks.reduce(
      (sum, chunk) => selected.has(chunk.index) ? sum + chunk.token_count : sum, 0,
    );
  }, [outline, selected]);

  /** 批量勾选/取消一段连续索引，供章节、页码与全选按钮复用。 */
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

  /** 章节/页码范围起止索引之间存在的片段索引。 */
  const indicesInRange = (start: number, end: number): number[] => (
    outline?.chunks.filter((chunk) => chunk.index >= start && chunk.index <= end).map((chunk) => chunk.index) ?? []
  );

  /** 判断某个章节/页码范围内的片段是否已经全选。 */
  const allChecked = (indices: number[]) => indices.length > 0 && indices.every((index) => selected.has(index));

  const dialog = (
    <div
      className="chat-doc-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        className="chat-doc-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={`附件阅读范围：${attachment.filename}`}
        tabIndex={-1}
        onKeyDown={handleDialogKeyDown}
      >
        <header className="chat-doc-header">
          <div>
            <h3>附件阅读范围</h3>
            <p className="chat-doc-filename" title={attachment.filename}>{attachment.filename}</p>
            {attachment.summary ? <p className="chat-doc-summary">{attachment.summary}</p> : null}
          </div>
          <button type="button" className="chat-doc-close" aria-label="关闭附件阅读范围" title="关闭" onClick={onClose}>
            <Icon name="x" />
          </button>
        </header>

        {loading ? (
          <div className="chat-doc-state" role="status"><span className="chat-attach-spinner" />正在加载目录与片段…</div>
        ) : error ? (
          <div className="chat-doc-state chat-doc-error" role="alert">{error}</div>
        ) : !outline || total === 0 ? (
          <div className="chat-doc-state">该附件没有可选择的文档片段（图片或旧附件请直接发送）。</div>
        ) : (
          <>
            <div className="chat-doc-toolbar">
              <span>已选 <b>{selected.size}</b> / {total} 段{selected.size > 0 ? ` · 约 ${selectedTokens} token` : " · 当前按问题自动检索"}</span>
              <div>
                <button type="button" onClick={() => setSelected(new Set(outline.chunks.map((chunk) => chunk.index)))}>全选片段</button>
                <button type="button" onClick={() => setSelected(new Set())}>清空</button>
              </div>
            </div>
            <div className="chat-doc-body">
              <aside className="chat-doc-toc" aria-label="章节目录与页码">
                <h4>章节目录</h4>
                <div className="chat-doc-toc-scroll">
                  {outline.sections.length > 0 && outline.sections.some((section) => section.title !== "未分章节") ? (
                    outline.sections.map((section, index) => {
                      const indices = indicesInRange(section.start_index, section.end_index);
                      const checked = allChecked(indices);
                      return (
                        <label className="chat-doc-group" key={`${section.title}-${index}`}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(event) => toggleIndices(indices, event.target.checked)}
                          />
                          <span title={section.title}>
                            {section.title}
                            <small>{section.chunk_count} 段{section.page_start ? ` · 第 ${section.page_start}${section.page_end && section.page_end !== section.page_start ? `–${section.page_end}` : ""} 页` : ""}</small>
                          </span>
                        </label>
                      );
                    })
                  ) : (
                    <p className="chat-doc-toc-empty">未识别到章节标题，可按页码或片段选择。</p>
                  )}
                  <h4>页码</h4>
                  {outline.pages.length > 0 ? (
                    <div className="chat-doc-pages">
                      {outline.pages.map((page) => {
                        const indices = indicesInRange(page.start_index, page.end_index);
                        const checked = allChecked(indices);
                        return (
                          <label className="chat-doc-page" key={page.page_no}>
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={(event) => toggleIndices(indices, event.target.checked)}
                            />
                            <span>第 {page.page_no} 页</span>
                          </label>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="chat-doc-toc-empty">该文档没有页码信息，请按章节或片段选择。</p>
                  )}
                </div>
              </aside>

              <section className="chat-doc-fragments" aria-label="片段列表">
                {outline.chunks.map((chunk) => (
                  <label className={`chat-doc-chunk ${selected.has(chunk.index) ? "is-selected" : ""}`} key={chunk.index}>
                    <input
                      type="checkbox"
                      checked={selected.has(chunk.index)}
                      onChange={(event) => toggleIndices([chunk.index], event.target.checked)}
                    />
                    <span className="chat-doc-chunk-copy">
                      <span className="chat-doc-chunk-head">
                        片段 {chunk.index + 1}/{total}
                        {chunk.page_no ? ` · 第 ${chunk.page_no} 页` : ""}
                        {chunk.section_title ? ` · ${chunk.section_title}` : ""}
                        <small>约 {chunk.token_count} token</small>
                      </span>
                      <span className="chat-doc-chunk-preview">{chunk.preview || "（空片段）"}</span>
                    </span>
                  </label>
                ))}
              </section>
            </div>
            <footer className="chat-doc-footer">
              <button type="button" className="chat-doc-secondary" onClick={() => onApply([])}>恢复自动按问题检索</button>
              <button
                type="button"
                className="chat-doc-primary"
                disabled={selected.size === 0}
                onClick={() => onApply([...selected].sort((a, b) => a - b))}
              >
                应用所选（{selected.size} 段）
              </button>
            </footer>
            <p className="chat-doc-hint">不勾选片段时按问题自动检索；勾选后仅向模型发送所选范围，单轮超出 token 预算时剩余片段可用“继续读取”分批处理。</p>
          </>
        )}
      </div>
    </div>
  );
  return createPortal(dialog, document.body);
}

/**
 * 用户消息下方的附件阅读进度面板：显示本轮实际使用片段、尚未读取片段，
 * 并提供“查看目录/选择片段”和“继续读取下一批”按钮。
 */
export function AttachmentUsagePanel({
  attachments, context, onOpenDocument, onContinue, busy = false,
}: {
  attachments?: ChatAttachment[];
  context?: AttachmentUsage | null;
  onOpenDocument?: (attachment: ChatAttachment) => void;
  onContinue?: (attachment: ChatAttachment) => void;
  busy?: boolean;
}) {
  if (!context || !attachments) return null;
  const files = attachments.filter((item) => item.kind === "file" && context.total?.[item.id] !== undefined);
  if (files.length === 0) return null;
  return (
    <div className="chat-attach-usage" aria-label="附件阅读进度">
      {files.map((attachment) => {
        const used = context.used?.[attachment.id] ?? [];
        const unread = context.unread?.[attachment.id] ?? [];
        const total = context.total?.[attachment.id] ?? 0;
        return (
          <div className="chat-attach-usage-item" key={attachment.id}>
            <div className="chat-attach-usage-head">
              <strong title={attachment.filename}>{attachment.filename}</strong>
              <span className="chat-attach-usage-mode">{modeLabel(context.modes?.[attachment.id])}</span>
            </div>
            <div className="chat-attach-usage-line"><span>本轮使用：</span>{used.length ? `片段 ${formatChunkRanges(used)}` : "未使用片段"}</div>
            <div className="chat-attach-usage-line"><span>尚未读取：</span>{unread.length ? `片段 ${formatChunkRanges(unread)}（共 ${unread.length}/${total} 段）` : "已读取全部片段"}</div>
            <div className="chat-attach-usage-actions">
              {onOpenDocument ? (
                <button type="button" onClick={() => onOpenDocument(attachment)}>查看目录 / 选择片段</button>
              ) : null}
              {unread.length > 0 && onContinue ? (
                <button type="button" disabled={busy} onClick={() => onContinue(attachment)}>继续读取下一批</button>
              ) : null}
            </div>
          </div>
        );
      })}
    </div>
  );
}
