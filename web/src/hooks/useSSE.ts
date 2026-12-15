import { useCallback, useRef, useState } from "react";
import type { SseEvent } from "@/types";

interface StreamOptions {
  // 允许异步：done 事件里可 await 服务端回读，保证消息完整后再清流。
  onEvent: (event: SseEvent) => void | Promise<void>;
  onError?: (message: string) => void;
}

/** SSE 流解析：不自动重连，避免重复扣 token；返回 abort 供组件卸载时取消。 */
export function useSSE() {
  const [streaming, setStreaming] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  const start = useCallback(async (
    open: (signal: AbortSignal) => Promise<Response>,
    options: StreamOptions,
  ) => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setStreaming(true);
    try {
      const response = await open(controller.signal);
      const reader = response.body?.getReader();
      if (!reader) throw new Error("响应无数据流");
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;
      while (!finished) {
        const result = await reader.read();
        finished = result.done;
        const value = result.value;
        if (finished) break;
        buffer += decoder.decode(value, { stream: true });
        // SSE 以空行分帧，逐帧解析。
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";
        for (const frame of frames) {
          const name = frame.match(/^event: (.+)$/m)?.[1];
          const raw = frame.match(/^data: (.+)$/m)?.[1];
          if (!name || !raw) continue;
          try {
            await options.onEvent({ type: name, data: JSON.parse(raw) } as SseEvent);
          } catch {
            // 单帧解析失败不影响后续帧。
          }
        }
      }
    } catch (error) {
      if ((error as Error).name !== "AbortError") {
        options.onError?.((error as Error).message || "连接中断");
      }
    } finally {
      setStreaming(false);
      controllerRef.current = null;
    }
  }, []);

  const abort = useCallback(() => controllerRef.current?.abort(), []);
  return { start, abort, streaming };
}
