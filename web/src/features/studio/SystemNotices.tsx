import { useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { useToast } from "@/components/ui/Toast";
import { systemNoticeApi } from "@/lib/api";
import type { SystemNotice } from "@/types";
import { cn } from "@/lib/utils";
import { NOTICE_CATEGORY_BADGE, NOTICE_CATEGORY_LABEL } from "./notices";
import "./system-notices.css";

/** 系统通告：读取管理员发布的公告（草稿不返回）。 */
export function SystemNotices() {
  const toast = useToast();
  const [notices, setNotices] = useState<SystemNotice[]>([]);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<SystemNotice | null>(null);

  useEffect(() => {
    let alive = true;
    systemNoticeApi.listPublished()
      .then((list) => { if (alive) setNotices(list); })
      .catch((error: unknown) => toast(error instanceof Error ? error.message : "加载系统通告失败"))
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [toast]);

  return <section className="panel system-notices">
    <div className="panel-head">
      <h3>系统通告</h3>
      <span className="text-sm faint">{notices.length} 条</span>
    </div>
    {loading ? <div className="notice-empty">加载中…</div>
      : notices.length === 0 ? <div className="notice-empty">暂无系统通告</div>
      : <div className="notice-list">
          {notices.map((notice) => (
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
                  <span className={cn("badge", NOTICE_CATEGORY_BADGE[notice.category])}>{NOTICE_CATEGORY_LABEL[notice.category]}</span>
                  <span>{notice.published_at?.slice(0, 10) ?? ""}</span>
                </span>
                <span className="notice-summary">{notice.summary}</span>
              </span>
              <Icon name="arrow" size="sm" className="notice-arrow" />
            </button>
          ))}
        </div>}

    {selected && <div className="modal-backdrop" onClick={() => setSelected(null)}>
      <div className="modal notice-modal" role="dialog" aria-modal="true" aria-label={selected.title} onClick={(event) => event.stopPropagation()}>
        <div className="notice-modal-meta">
          <span className={cn("badge", NOTICE_CATEGORY_BADGE[selected.category])}>{NOTICE_CATEGORY_LABEL[selected.category]}</span>
          <span>{selected.published_at?.slice(0, 10) ?? ""}</span>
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
