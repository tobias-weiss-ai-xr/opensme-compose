import type { ReactNode } from "react";

interface EmptyStateProps {
  title: string;
  detail?: string;
  action?: ReactNode;
}

/** Shared empty-state presentation for panels and tables. */
export default function EmptyState({ title, detail, action }: EmptyStateProps) {
  return (
    <div className="px-4 py-6 text-center text-sm text-dim">
      <p className="font-medium">{title}</p>
      {detail && <p className="mt-1">{detail}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}
