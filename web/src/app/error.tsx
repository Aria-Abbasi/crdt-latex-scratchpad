"use client";

export default function ErrorBoundary({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="error-screen" role="alert">
      <h1>The scratchpad hit an error</h1>
      <p>{error.message}</p>
      <button type="button" onClick={reset}>
        Reload the room
      </button>
    </main>
  );
}
