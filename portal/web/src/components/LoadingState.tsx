interface LoadingStateProps {
  label: string;
}

/** Shared, announced loading state for panels and tables. */
export default function LoadingState({ label }: LoadingStateProps) {
  return (
    <div className="px-4 py-6 text-center text-sm text-dim" role="status">
      {label}
    </div>
  );
}
