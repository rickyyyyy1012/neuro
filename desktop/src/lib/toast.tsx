/** Short messages in the corner. Good news goes by itself; what went wrong stays until it is dismissed. */
import { createContext, type ReactNode, use, useCallback, useRef, useState } from "react";

import { Icon } from "./icons";

const SHOWN_MS = 6000;
const MAX_SHOWN = 3;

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
  const remove = useCallback((id: number) => setToasts((old) => old.filter((toast) => toast.id !== id)), []);
  const show = useCallback<Show>((text, { bad = false } = {}) => {
    const id = ++lastId.current;
    setToasts((old) => [...old.filter((toast) => toast.text !== text), { id, text, bad }].slice(-MAX_SHOWN)); // the same trouble once
    if (!bad) window.setTimeout(remove, SHOWN_MS, id);
  }, [remove]);
  return (
    <ToastContext value={show}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map(({ id, text, bad }) => (
          <div key={id} className={bad ? "toast bad" : "toast"}>
            <p>{text}</p>
            {bad && <button aria-label="Dismiss" title="Dismiss" onClick={() => remove(id)}><Icon name="close" size={14} /></button>}
          </div>
        ))}
      </div>
    </ToastContext>
  );
}
