import type { ReactNode } from "react";

export const card = "flex flex-col overflow-hidden rounded-xl bg-panel shadow-panel";

export function CardHeader({
  title,
  hint,
  action,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-2.5">
      <div className="min-w-0">
        <h2 className="eyebrow text-ink-2">{title}</h2>
        {hint ? <p className="mt-0.5 text-xs text-ink-4">{hint}</p> : null}
      </div>
      {action}
    </div>
  );
}
