import { cn } from "@/lib/utils";
import "./session-activity.css";

interface SessionActivityIndicatorProps {
  /** streaming：会话正在生成；unread：生成完成但尚未查看的回复数量。 */
  phase: "streaming" | "unread";
  /** 未读回复数量；仅 unread 阶段使用，最少显示 1。 */
  count?: number;
}

interface ParticleSpec {
  x: number;
  y: number;
  rotate: number;
  scale: number;
  delay: number;
  pink: boolean;
}

const RINGS = [
  { radius: 8.2, count: 6, offset: 0, scale: 1, pinkEvery: 3 },
  { radius: 11.4, count: 12, offset: 15, scale: 0.95, pinkEvery: 5 },
  { radius: 14.8, count: 12, offset: 0, scale: 0.85, pinkEvery: 7 },
];

/** 按参考图的六边形粒子场生成固定粒子，避免每次渲染重新随机导致动画抖动。 */
const PARTICLES: ParticleSpec[] = RINGS.flatMap((ring) =>
  Array.from({ length: ring.count }, (_, index) => {
    const angleDeg = ring.offset + (360 / ring.count) * index;
    const angle = (angleDeg * Math.PI) / 180;
    return {
      x: 20 + Math.cos(angle) * ring.radius,
      y: 20 + Math.sin(angle) * ring.radius,
      rotate: angleDeg + 90,
      scale: ring.scale,
      // 粒子错峰明灭，形成参考图里的呼吸/闪动感。
      delay: (index * 110 + ring.radius * 25) % 1800,
      pink: index % ring.pinkEvery === ring.pinkEvery - 1,
    };
  }),
);

/**
 * 会话侧栏状态标识：
 * - 输出中：白色中心六边形 + 周围白色/粉色三角粒子，适配侧栏 30px 尺寸；
 * - 输出完成：红色数字徽标，数字表示该会话尚未查看的完成回复数。
 */
export function SessionActivityIndicator({ phase, count = 1 }: SessionActivityIndicatorProps) {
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
      <svg viewBox="0 0 40 40" aria-hidden="true">
        <g className="ssi-orbit">
          {PARTICLES.map((particle, index) => (
            <g
              key={`${particle.x.toFixed(1)}-${particle.y.toFixed(1)}-${index}`}
              transform={`translate(${particle.x.toFixed(2)} ${particle.y.toFixed(2)}) rotate(${particle.rotate.toFixed(1)}) scale(${particle.scale})`}
            >
              <polygon
                className={cn("ssi-particle", particle.pink && "ssi-pink")}
                points="0,-1.45 1.25,1.0 -1.25,1.0"
                style={{ animationDelay: `${particle.delay}ms` }}
              />
            </g>
          ))}
        </g>
        <polygon
          className="ssi-hex"
          points="20,13.8 25.37,16.9 25.37,23.1 20,26.2 14.63,23.1 14.63,16.9"
        />
      </svg>
    </span>
  );
}
