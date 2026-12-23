/** Short messages in the corner. */
import { createContext, type ReactNode, use, useCallback, useRef, useState } from "react";

const SHOWN_MS = 6000;

interface Toast {
  id: number;
  text: string;
  bad: boolean;
}

type Show = (text: string, options?: { bad?: boolean }) => void;
const ToastContext = createContext<Show>(() => {});
export const useToast = () => use(ToastContext);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const lastId = useRef(0);
  const show = useCallback<Show>((text, options) => {
    const id = ++lastId.current;
    setToasts((old) => [...old.slice(-2), { id, text, bad: options?.bad ?? false }]);
    window.setTimeout(() => setToasts((old) => old.filter((toast) => toast.id !== id)), SHOWN_MS);
  }, []);
  return (
    <ToastContext value={show}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={toast.bad ? "toast bad" : "toast"}>{toast.text}</div>
        ))}
      </div>
    </ToastContext>
  );
}
