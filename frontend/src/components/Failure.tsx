interface Props {
  problem: Error;
  /** Left out where the form itself is the way to try again. */
  onRetry?: () => void;
}

export function Failure({ problem, onRetry }: Props) {
  return (
    <div className="failure" role="alert">
      <p>{problem.message}</p>
      {onRetry && (
        <button type="button" onClick={() => onRetry()}>
          Try again
        </button>
      )}
    </div>
  );
}
