/** The room of what is on its way. It shows only after a moment, so that a quick answer does not flash. */
export function Loading({ rows = 4 }: { rows?: number }) {
  return (
    <div className="loading" role="status">
      <span className="visually-hidden">Loading…</span>
      {Array.from({ length: rows }, (_, i) => <i key={i} />)}
    </div>
  );
}
