import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { cn } from "@/lib/utils";
import { systemNotices, type NoticeCategory, type SystemNotice } from "./notices";
import "./system-notices.css";

const CATEGORY_LABEL: Record<NoticeCategory, string> = {
  update: "版本更新",
  maintenance: "维护通知",
  info: "系统提示",
};

const CATEGORY_BADGE: Record<NoticeCategory, string> = {
  update: "",
  maintenance: "amber",
  info: "green",
};

/** 系统通告：替代首页/工作室的“快速开始”演示区块。 */
export function SystemNotices() {
  const [selected, setSelected] = useState<SystemNotice | null>(null);

  return <section className="panel system-notices">
    <div className="panel-head">
      <h3>系统通告</h3>
      <span className="text-sm faint">{systemNotices.length} 条</span>
    </div>
    <div className="notice-list">
      {systemNotices.map((notice) => (
        <button
          type="button"
          className="notice-item"
          key={notice.id}
          onClick={() => setSelected(notice)}
          title="查看通告详情"
        >
          <span className={cn("notice-dot", notice.category)} />
          <span className="notice-main">
            <span className="notice-top">
              <strong className="notice-title">{notice.title}</strong>
              {notice.pinned && <span className="badge">置顶</span>}
            </span>
            <span className="notice-meta">
              <span className={cn("badge", CATEGORY_BADGE[notice.category])}>{CATEGORY_LABEL[notice.category]}</span>
              <span>{notice.published_at}</span>
            </span>
            <span className="notice-summary">{notice.summary}</span>
          </span>
          <Icon name="arrow" size="sm" className="notice-arrow" />
        </button>
      ))}
    </div>

    {selected && <div className="modal-backdrop" onClick={() => setSelected(null)}>
      <div className="modal notice-modal" role="dialog" aria-modal="true" aria-label={selected.title} onClick={(event) => event.stopPropagation()}>
        <div className="notice-modal-meta">
          <span className={cn("badge", CATEGORY_BADGE[selected.category])}>{CATEGORY_LABEL[selected.category]}</span>
          <span>{selected.published_at}</span>
        </div>
        <h3>{selected.title}</h3>
        <div className="notice-modal-content">
          {selected.content.split("\n").map((line, index) => (
            <p key={index}>{line || "\u00a0"}</p>
          ))}
        </div>
        <div className="modal-actions">
          <Button onClick={() => setSelected(null)}>关闭</Button>
        </div>
      </div>
    </div>}
  </section>;
}
