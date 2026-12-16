import type { CSSProperties } from "react";
import "./chat-sky.css";

interface SkyStar {
  x: number;
  y: number;
  r: number;
  opacity: number;
  duration: number;
  delay: number;
  color: string;
}

/** 星点坐标固定，避免每次渲染随机跳动；闪烁由 CSS 动画负责。 */
const SKY_STARS: SkyStar[] = [
  { x: 28, y: 34, r: 1.7, opacity: 0.7, duration: 4.8, delay: 0.2, color: "#6f8fe6" },
  { x: 92, y: 18, r: 1.1, opacity: 0.95, duration: 3.8, delay: 1.1, color: "#ffffff" },
  { x: 156, y: 76, r: 1.4, opacity: 0.7, duration: 5.4, delay: 2.4, color: "#7f9cf0" },
  { x: 246, y: 42, r: 2, opacity: 0.95, duration: 4.2, delay: 0.8, color: "#ffffff" },
  { x: 304, y: 116, r: 1.3, opacity: 0.68, duration: 5.8, delay: 3.2, color: "#6f8fe6" },
  { x: 48, y: 142, r: 1.5, opacity: 0.92, duration: 4.6, delay: 1.8, color: "#ffffff" },
  { x: 188, y: 168, r: 1.1, opacity: 0.7, duration: 6.2, delay: 0.5, color: "#7b98ea" },
  { x: 286, y: 206, r: 1.6, opacity: 0.9, duration: 5.1, delay: 2.8, color: "#ffffff" },
  { x: 122, y: 214, r: 1.3, opacity: 0.68, duration: 4.4, delay: 3.7, color: "#7f9cf0" },
  { x: 230, y: 110, r: 0.9, opacity: 0.8, duration: 3.6, delay: 1.5, color: "#ffffff" },
  { x: 60, y: 82, r: 1, opacity: 0.74, duration: 5.6, delay: 4.2, color: "#8ca9f5" },
  { x: 354, y: 58, r: 1.4, opacity: 0.88, duration: 4.1, delay: 2.1, color: "#ffffff" },
  { x: 396, y: 178, r: 1.1, opacity: 0.72, duration: 5.9, delay: 0.4, color: "#9ab5ff" },
  { x: 510, y: 92, r: 1.8, opacity: 0.92, duration: 4.7, delay: 3.1, color: "#ffffff" },
  { x: 640, y: 148, r: 1.2, opacity: 0.7, duration: 5.2, delay: 1.3, color: "#8fa9f4" },
  { x: 768, y: 70, r: 1.5, opacity: 0.88, duration: 3.9, delay: 2.6, color: "#ffffff" },
  { x: 880, y: 204, r: 1.2, opacity: 0.74, duration: 6.4, delay: 0.9, color: "#9ab5ff" },
  { x: 1020, y: 112, r: 1.7, opacity: 0.9, duration: 4.3, delay: 3.4, color: "#ffffff" },
  { x: 1126, y: 148, r: 2.4, opacity: 0.98, duration: 5.5, delay: 1.6, color: "#ffffff" },
  { x: 1190, y: 126, r: 2, opacity: 0.82, duration: 6.1, delay: 2.3, color: "#ffffff" },
  { x: 1262, y: 170, r: 2.2, opacity: 0.9, duration: 4.9, delay: 0.7, color: "#ffffff" },
  { x: 1364, y: 82, r: 1.5, opacity: 0.92, duration: 5.3, delay: 3.8, color: "#ffffff" },
  { x: 1450, y: 192, r: 1.1, opacity: 0.68, duration: 4.5, delay: 1.2, color: "#9ab5ff" },
  { x: 242, y: 360, r: 1.4, opacity: 0.84, duration: 5.7, delay: 2.9, color: "#ffffff" },
  { x: 430, y: 552, r: 1.8, opacity: 0.88, duration: 4.8, delay: 1.9, color: "#ffffff" },
  { x: 660, y: 470, r: 1.1, opacity: 0.68, duration: 6.6, delay: 4.1, color: "#8fa9f4" },
  { x: 908, y: 620, r: 1.5, opacity: 0.84, duration: 4.2, delay: 0.3, color: "#ffffff" },
  { x: 1108, y: 720, r: 1.2, opacity: 0.72, duration: 5.8, delay: 2.7, color: "#9ab5ff" },
  { x: 1310, y: 486, r: 1.6, opacity: 0.86, duration: 4.9, delay: 1.4, color: "#ffffff" },
  { x: 1510, y: 646, r: 1.2, opacity: 0.7, duration: 6.3, delay: 3.5, color: "#8fa9f4" },
  { x: 548, y: 840, r: 1.1, opacity: 0.72, duration: 5.1, delay: 0.6, color: "#ffffff" },
  { x: 778, y: 906, r: 1.3, opacity: 0.78, duration: 4.6, delay: 2.5, color: "#7f9cf0" },
  { x: 1206, y: 884, r: 1.4, opacity: 0.8, duration: 5.6, delay: 3.9, color: "#ffffff" },
];

/** 确定性生成的细小星尘，补足大面积空白但保持低对比度，不影响正文阅读。 */
const SKY_DUST: SkyStar[] = Array.from({ length: 24 }, (_, index) => ({
  x: (index * 197 + 113) % 1560 + 20,
  y: (index * 131 + 67) % 940 + 20,
  r: 0.8 + (index % 3) * 0.22,
  opacity: 0.34 + (index % 4) * 0.1,
  duration: 4.2 + (index % 5) * 0.8,
  delay: (index % 7) * 0.7,
  color: index % 3 === 0 ? "#ffffff" : "#9ab5ff",
}));

/** 少量亮星：比普通星点更大更亮，用于拉开星点的层次。 */
const SKY_NODES = [
  { x: 1120, y: 150 },
  { x: 1190, y: 126 },
  { x: 1262, y: 170 },
  { x: 1322, y: 138 },
  { x: 240, y: 580 },
  { x: 308, y: 552 },
  { x: 368, y: 590 },
  { x: 430, y: 558 },
  { x: 900, y: 720 },
  { x: 968, y: 694 },
  { x: 1034, y: 726 },
];

/**
 * 通用对话动态星空背景层。
 *
 * 只叠加装饰性 SVG，不承载文字或交互，因此始终 aria-hidden 且 pointer-events:none；
 * 动画仅使用 opacity/stroke-dashoffset/轻量 transform，不引入 Canvas/WebGL/模糊滤镜。
 */
export function ChatSkyBackdrop() {
  return (
    <div className="gc-sky-backdrop" aria-hidden="true">
      <svg
        className="gc-sky-svg"
        viewBox="0 0 1600 1000"
        preserveAspectRatio="xMidYMid slice"
        role="presentation"
      >
        <defs>
          <radialGradient id="gc-sky-glow-top" cx="0.82" cy="0.06" r="0.74">
            <stop offset="0" stopColor="#86a9ff" stopOpacity="0.48" />
            <stop offset="0.5" stopColor="#a9c2ff" stopOpacity="0.2" />
            <stop offset="1" stopColor="#a9c2ff" stopOpacity="0" />
          </radialGradient>
          <radialGradient id="gc-sky-glow-left" cx="0.04" cy="0.94" r="0.66">
            <stop offset="0" stopColor="#8fd0ff" stopOpacity="0.34" />
            <stop offset="0.58" stopColor="#b7e0ff" stopOpacity="0.14" />
            <stop offset="1" stopColor="#b7e0ff" stopOpacity="0" />
          </radialGradient>
          <radialGradient id="gc-sky-glow-mid" cx="0.45" cy="0.4" r="0.5">
            <stop offset="0" stopColor="#c8b6ff" stopOpacity="0.28" />
            <stop offset="1" stopColor="#c8b6ff" stopOpacity="0" />
          </radialGradient>
        </defs>

        <g className="gc-sky-glows">
          <circle className="gc-sky-glow gc-sky-glow-top" cx="1310" cy="60" r="760" fill="url(#gc-sky-glow-top)" />
          <circle className="gc-sky-glow gc-sky-glow-left" cx="60" cy="940" r="700" fill="url(#gc-sky-glow-left)" />
          <circle className="gc-sky-glow gc-sky-glow-mid" cx="720" cy="400" r="560" fill="url(#gc-sky-glow-mid)" />
        </g>

        <g className="gc-sky-stars">
          {[...SKY_STARS, ...SKY_DUST].map((star, index) => {
            // 每颗星使用确定但各不相同的漂移方向/周期，避免整片星点同时移动。
            const driftX = ((index % 5) - 2) * 2.4;
            const driftY = ((index % 7) - 3) * 1.8;
            const driftDuration = 11 + (index % 6) * 2.2;
            const driftDelay = (index % 5) * 0.75;
            return (
            <circle
              key={`${star.x}-${star.y}`}
              cx={star.x}
              cy={star.y}
              r={star.r}
              fill={star.color}
              className="gc-sky-star"
              style={{
                "--sky-op": star.opacity,
                "--sky-drift-x": `${driftX}px`,
                "--sky-drift-y": `${driftY}px`,
                "--sky-twinkle-duration": `${star.duration}s`,
                "--sky-twinkle-delay": `${star.delay}s`,
                "--sky-drift-duration": `${driftDuration}s`,
                "--sky-drift-delay": `${driftDelay}s`,
              } as CSSProperties}
            />
            );
          })}
          {SKY_NODES.map((node, index) => {
            const driftX = ((index % 3) - 1) * 1.8;
            const driftY = ((index % 4) - 1.5) * 1.5;
            return (
            <circle
              key={`node-${node.x}-${node.y}`}
              cx={node.x}
              cy={node.y}
              r="2.2"
              fill="#ffffff"
              className="gc-sky-node"
              style={{
                "--sky-op": 0.95,
                "--sky-drift-x": `${driftX}px`,
                "--sky-drift-y": `${driftY}px`,
                "--sky-twinkle-duration": `${4.8 + (index % 4) * 0.7}s`,
                "--sky-twinkle-delay": `${(index % 5) * 0.6}s`,
                "--sky-drift-duration": `${13 + (index % 5) * 2}s`,
                "--sky-drift-delay": `${(index % 4) * 0.9}s`,
              } as CSSProperties}
            />
            );
          })}
        </g>
      </svg>
    </div>
  );
}
