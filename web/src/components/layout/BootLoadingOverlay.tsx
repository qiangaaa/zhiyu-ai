import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/hooks/useAuth";
import "./boot-loading.css";

type BootMode = "first" | "refresh";
type BootPhase = "loading" | "fading" | "done";

const BOOT_SEEN_KEY = "yiming.boot.seen";
const TIMING: Record<BootMode, { minMs: number; progressMs: number; fadeMs: number }> = {
  // 首次打开多给一点展示时间，刷新则快速经过，避免干扰日常使用。
  first: { minMs: 1400, progressMs: 1100, fadeMs: 360 },
  refresh: { minMs: 260, progressMs: 200, fadeMs: 160 },
};

/** 判断本次是首次打开还是刷新；sessionStorage 在同标签页刷新时保留。 */
function detectBootMode(): BootMode {
  if (typeof window === "undefined") return "refresh";
  try {
    const seen = window.sessionStorage.getItem(BOOT_SEEN_KEY) === "1";
    window.sessionStorage.setItem(BOOT_SEEN_KEY, "1");
    return seen ? "refresh" : "first";
  } catch {
    return "first";
  }
}

/** 模块加载时只判定一次，避免 StrictMode 双执行把首次打开误判成刷新。 */
const BOOT_MODE: BootMode = detectBootMode();

/**
 * 全屏启动加载动画：首次打开展示完整动画，刷新时加速通过。
 *
 * 只覆盖首次加载/刷新期间；SPA 内部切换路由不会重新挂载这个组件。
 * 进度以真实 auth bootstrap 完成为门槛，配合最短展示时间与淡出，不阻塞登录逻辑。
 */
export function BootLoadingOverlay() {
  const { initialized } = useAuth();
  const mode = useRef<BootMode>(BOOT_MODE).current;
  const timing = TIMING[mode];
  const startedAt = useRef(performance.now());
  const [phase, setPhase] = useState<BootPhase>("loading");
  const [minElapsed, setMinElapsed] = useState(false);
  const [progress, setProgress] = useState(8);

  useEffect(() => {
    const remaining = Math.max(0, timing.minMs - (performance.now() - startedAt.current));
    const timer = window.setTimeout(() => setMinElapsed(true), remaining);
    return () => window.clearTimeout(timer);
  }, [timing.minMs]);

  // 进度平滑爬升到 88%，最后 12% 必须等 auth bootstrap 完成后才走完。
  useEffect(() => {
    if (phase !== "loading") return;
    const start = performance.now();
    const timer = window.setInterval(() => {
      const ratio = Math.min(1, (performance.now() - start) / timing.progressMs);
      const eased = 1 - Math.pow(1 - ratio, 2);
      setProgress(Math.min(88, Math.round(10 + eased * 76)));
    }, 70);
    return () => window.clearInterval(timer);
  }, [phase, timing.progressMs]);

  useEffect(() => {
    if (phase !== "loading" || !initialized || !minElapsed) return;
    setProgress(100);
    setPhase("fading");
  }, [phase, initialized, minElapsed]);

  useEffect(() => {
    if (phase !== "fading") return;
    const timer = window.setTimeout(() => setPhase("done"), timing.fadeMs);
    return () => window.clearTimeout(timer);
  }, [phase, timing.fadeMs]);

  if (phase === "done") return null;

  const status = phase === "fading"
    ? "准备就绪"
    : !initialized && progress >= 88
      ? "本地服务响应较慢，正在等待…"
      : progress < 35
        ? "正在初始化本地环境…"
        : progress < 72
          ? "正在恢复登录状态…"
          : "正在准备本地工作台…";

  return (
    <div
      className={`boot-splash boot-splash--${mode}${phase === "fading" ? " is-leaving" : ""}`}
      role="status"
      aria-label="翊鸣正在启动"
      style={{ transitionDuration: `${timing.fadeMs}ms` }}
    >
      <div className="boot-scene" aria-hidden="true" />
      <div className="boot-scene-sheen" aria-hidden="true" />
      <div className="boot-content">
        <div className="boot-logo-wrap">
          <img
            className="boot-logo"
            src="/assets/brand-phoenix.png"
            alt="翊鸣"
            draggable={false}
          />
        </div>
        <div className="boot-brand">翊鸣</div>
        <div className="boot-subtitle">本地智能工作台</div>
        <div
          className="boot-progress"
          role="progressbar"
          aria-label="启动进度"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={progress}
        >
          <div className="boot-progress-track">
            <span className="boot-progress-fill" style={{ width: `${progress}%` }} />
          </div>
          <div className="boot-progress-meta">
            <span aria-live="polite">{status}</span>
            <span className="boot-percent">{progress}%</span>
          </div>
        </div>
        <div className="boot-foot">云翼天衡 · 翊鸣</div>
      </div>
    </div>
  );
}
