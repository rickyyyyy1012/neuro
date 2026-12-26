/** Our own icons: lines on a 16 x 16 grid, in the colour of the text around them. What they mean always stands next to them in words. */
import type { ReactNode } from "react";

const ICONS = {
  chat: <path d="M3.5 2.5h9A1.5 1.5 0 0 1 14 4v5.5a1.5 1.5 0 0 1-1.5 1.5H8l-3 2.75V11H3.5A1.5 1.5 0 0 1 2 9.5V4a1.5 1.5 0 0 1 1.5-1.5z" />,
  // Three thoughts that belong together, as on the page itself.
  brain: <><path d="M5.3 5.2l1.9 4.5M6 3.9l4.1 1M11 6.9L9.2 9.9" /><circle cx="4.5" cy="3.6" r="1.6" /><circle cx="11.9" cy="5.4" r="1.6" /><circle cx="8" cy="11.8" r="2" /></>,
  memory: <path d="M4.5 2h7a1 1 0 0 1 1 1v11L8 10.8 3.5 14V3a1 1 0 0 1 1-1z" />,
  backups: <path d="M2 2.75h12v3H2zM3 5.75v6.5a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-6.5M6.4 8.5h3.2" />,
  settings: <><path d="M2 4.5h6.4M11.6 4.5H14M2 11.5h2.4M7.6 11.5H14" /><circle cx="10" cy="4.5" r="1.6" /><circle cx="6" cy="11.5" r="1.6" /></>,
  status: <path d="M1.5 8.5h2.8l2-5.2 3.4 9.4 2-4.2h2.8" />,
  send: <path d="M8 13.2V3M3.6 7.2L8 2.8l4.4 4.4" />,
  close: <path d="M4 4l8 8M12 4l-8 8" />,
  delete: <path d="M2.5 4.5h11M6 4.5v-2h4v2M4 4.5l.6 9h6.8l.6-9M6.7 7v4M9.3 7v4" />,
  add: <path d="M8 3v10M3 8h10" />,
} satisfies Record<string, ReactNode>;

export function Icon({ name, size = 16 }: { name: keyof typeof ICONS; size?: number }) {
  return (
    <svg
      className="icon" viewBox="0 0 16 16" width={size} height={size} aria-hidden="true"
      fill="none" stroke="currentColor" strokeWidth={1.35} strokeLinecap="round" strokeLinejoin="round"
    >
      {ICONS[name]}
    </svg>
  );
}
