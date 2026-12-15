import { useCallback, useEffect, useMemo, useState } from "react";
import { Icon } from "@/components/ui/Icon";
import { systemNoticeApi } from "@/lib/api";
import { NOTICE_CATEGORY_LABEL } from "@/features/studio/notices";
import { cn } from "@/lib/utils";
import type { SystemNotice } from "@/types";

const DISMISS_KEY = "zhiyu.notice.dismissed";

/** 侧栏左下角系统公告：展示最新一条，支持关闭、查看全部与通知铃铛触发。 */
export function SidebarNotice() {
  const [notices, setNotices] = useState<SystemNotice[]>([]);
  const [dismissedId, setDismissedId] = useState<string>(() => localStorage.getItem(DISMISS_KEY) ?? "");
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<SystemNotice | null>(null);

  /** 拉取已发布公告，置顶优先，其次按发布时间倒序。 */
  const loadNotices = useCallback(async () => {
    try {
      const list = await systemNoticeApi.listPublished();
      const sorted = [...list].sort((a, b) => {
        if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
        return Date.parse(b.published_at ?? b.created_at) - Date.parse(a.published_at ?? a.created_at);
      });
      setNotices(sorted);
    } catch {
      // 公告失败不影响主流程，保持静默。
    }
  }, []);

  useEffect(() => {
    void loadNotices();
  }, [loadNotices]);

  useEffect(() => {
    /** 顶栏通知铃铛打开公告弹窗。 */
    const openAll = () => {
      setOpen(true);
      setSelected(null);
    };
    window.addEventListener("zhiyu:open-notices", openAll);
    return () => window.removeEventListener("zhiyu:open-notices", openAll);
  }, []);

  const latest = notices[0] ?? null;
  const visible = latest !== null && latest.id !== dismissedId;
  const publishedAt = useMemo(
    () => (latest?.published_at ?? latest?.created_at ?? "").slice(0, 10),
    [latest],
  );

  /** 关闭当前最新公告：本机记录 ID，有新公告时重新展示。 */
  const dismiss = () => {
    if (!latest) return;
    localStorage.setItem(DISMISS_KEY, latest.id);
    setDismissedId(latest.id);
  };

  return <>
    {visible && latest ? (
      <div className="ws-notice">
        <div className="ws-notice-top">
          <span className="ws-notice-icon"><Icon name="megaphone" size="sm" /></span>
          <span className="ws-notice-label">系统公告<span className="ws-notice-new">NEW</span></span>
          <button type="button" className="ws-notice-close" title="关闭公告" aria-label="关闭公告" onClick={dismiss}>
            <Icon name="x" size="sm" />
          </button>
        </div>
        <div className="ws-notice-title">{latest.title}</div>
        <p className="ws-notice-text">{latest.summary || latest.content}</p>
        <div className="ws-notice-foot">
          <span>{publishedAt}</span>
          <button type="button" className="ws-notice-link" onClick={() => { setOpen(true); setSelected(null); }}>
            查看全部<Icon name="arrow" size="sm" />
          </button>
        </div>
      </div>
    ) : null}

    {open ? (
      <div className="ws-modal-backdrop" onClick={() => setOpen(false)}>
        <div className="ws-notice-modal" role="dialog" aria-modal="true" aria-label="系统公告" onClick={(event) => event.stopPropagation()}>
          <div className="ws-notice-modal-head">
            <div>
              <strong>{selected ? "公告详情" : "系统公告"}</strong>
              <span>{selected ? NOTICE_CATEGORY_LABEL[selected.category] : `${notices.length} 条已发布公告`}</span>
            </div>
            <button type="button" className="ws-icon-btn" aria-label="关闭公告" onClick={() => setOpen(false)}>
              <Icon name="x" size="sm" />
            </button>
          </div>
          {selected ? (
            <div className="ws-notice-detail">
              <h3>{selected.title}</h3>
              <div className="ws-notice-detail-meta">
                <span>{NOTICE_CATEGORY_LABEL[selected.category]}</span>
                <span>{(selected.published_at ?? selected.created_at).slice(0, 10)}</span>
              </div>
              <div className="ws-notice-content">
                {selected.content.split("\n").map((line, index) => <p key={index}>{line || "\u00a0"}</p>)}
              </div>
              <button type="button" className="ws-notice-back" onClick={() => setSelected(null)}>
                <Icon name="arrow-left" size="sm" />返回列表
              </button>
            </div>
          ) : (
            <div className="ws-notice-list">
              {notices.length === 0 ? <div className="ws-notice-empty">暂无系统公告</div> : notices.map((notice) => (
                <button type="button" className="ws-notice-item" key={notice.id} onClick={() => setSelected(notice)}>
                  <span className="ws-notice-item-title">
                    {notice.pinned ? <span className="ws-notice-pin">置顶</span> : null}
                    {notice.title}
                  </span>
                  <span className="ws-notice-item-meta">
                    <span className={cn("ws-notice-cat", notice.category)}>{NOTICE_CATEGORY_LABEL[notice.category]}</span>
                    <span>{(notice.published_at ?? notice.created_at).slice(0, 10)}</span>
                  </span>
                  <span className="ws-notice-item-summary">{notice.summary}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    ) : null}
  </>;
}
