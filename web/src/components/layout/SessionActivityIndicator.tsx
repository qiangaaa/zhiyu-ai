import { useEffect, useState } from "react";
import "./session-activity.css";

interface SessionActivityIndicatorProps {
  /** streaming：会话正在生成；unread：生成完成但尚未查看的回复数量。 */
  phase: "streaming" | "unread";
  /** 未读回复数量；仅 unread 阶段使用，最少显示 1。 */
  count?: number;
}

/** 检测系统是否开启“减少动态效果”，开启时显示加载动画的静态帧。 */
function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(media.matches);
    update();
    media.addEventListener?.("change", update);
    return () => media.removeEventListener?.("change", update);
  }, []);
  return reduced;
}

/**
 * 会话侧栏状态标识：
 * - 输出中：使用参考录屏转换出的透明红白六边形粒子动画，背景直接透出侧栏蓝；
 * - 输出完成：红色数字徽标，数字表示该会话尚未查看的完成回复数。
 */
export function SessionActivityIndicator({ phase, count = 1 }: SessionActivityIndicatorProps) {
  const reducedMotion = useReducedMotion();

  if (phase === "unread") {
    const safeCount = Math.max(1, Math.floor(count));
    const label = `${safeCount} 条已完成回复`;
    return (
      <span className="session-unread-badge" title={label} aria-label={label}>
        {safeCount > 99 ? "99+" : safeCount}
      </span>
    );
  }

  return (
    <span
      className="session-activity"
      role="status"
      aria-label="正在生成回答"
      title="正在生成回答"
    >
      <img
        className="session-activity-image"
        src={reducedMotion ? "/assets/session-loading-static.png" : "/assets/session-loading.webp"}
        alt=""
        draggable={false}
        decoding="async"
      />
    </span>
  );
}
