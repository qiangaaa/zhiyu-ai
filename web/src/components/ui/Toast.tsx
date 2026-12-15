import { createContext, useCallback, useContext, useEffect, useState, type PropsWithChildren } from "react";

const ToastContext = createContext<(message: string) => void>(() => undefined);

export function ToastProvider({ children }: PropsWithChildren) {
  const [message, setMessage] = useState("");
  const toast = useCallback((text: string) => setMessage(text), []);
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(""), 2600);
    return () => window.clearTimeout(timer);
  }, [message]);
  return <ToastContext.Provider value={toast}>{children}{message && <div className="toast" role="status">{message}</div>}</ToastContext.Provider>;
}

export function useToast() { return useContext(ToastContext); }
