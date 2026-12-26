import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import App from "../../frontend/src/App";
import "../../frontend/src/styles.css";

function LiveDemo() {
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    async function start() {
      setError("");
      try {
        const response = await fetch("/demo-api/session", {
          method: "POST",
          signal: controller.signal,
        });
        if (!response.ok)
          throw new Error(
            "The demo service is unavailable. Please try again shortly.",
          );
        const session = await response.json();
        window.hxscope = { backendBaseUrl: session.base_url };
        setReady(true);
      } catch (error) {
        if (!controller.signal.aborted)
          setError(error instanceof Error ? error.message : String(error));
      }
    }
    start();
    return () => controller.abort();
  }, [attempt]);

  if (ready) return <App websiteDemo />;
  return (
    <div className="empty-state" role="status">
      <h2>HXScope live demo</h2>
      <p>{error || "Preparing your demo workspace…"}</p>
      {error && (
        <button
          className="btn-primary"
          onClick={() => setAttempt((n) => n + 1)}
        >
          Try again
        </button>
      )}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<LiveDemo />);
