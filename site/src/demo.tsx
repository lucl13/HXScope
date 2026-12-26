import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import App from "../../frontend/src/App";
import "../../frontend/src/styles.css";
import {
  StaticDemoBackend,
  type StaticDemoBundle,
} from "./staticDemoBackend";

const STATIC_API_PREFIX = "/__hxscope_static__";

function triggerDownload(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function LiveDemo() {
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState(0);
  const noticeTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const originalFetch = window.fetch.bind(window);
    let installed = false;
    let backend: StaticDemoBackend | null = null;

    const showNotice = (msg: string) => {
      setNotice(msg);
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
      noticeTimerRef.current = window.setTimeout(() => {
        setNotice("");
        noticeTimerRef.current = null;
      }, 6000);
    };

    const handleExportClick = (event: MouseEvent) => {
      if (!backend) return;
      const target = event.target as HTMLElement | null;
      const anchor = target?.closest("a") as HTMLAnchorElement | null;
      if (!anchor) return;
      const href = anchor.getAttribute("href") || "";
      if (!href.startsWith(`${STATIC_API_PREFIX}/api/export/`)) return;
      event.preventDefault();
      event.stopPropagation();
      const rel = href.slice(STATIC_API_PREFIX.length);
      const [pathPart, queryPart = ""] = rel.split("?");
      if (pathPart === "/api/export/csv") {
        const res = backend.exportCsv();
        triggerDownload(res.filename, res.content, res.mime);
      } else if (pathPart === "/api/export/hxms") {
        const res = backend.exportHxms(queryPart);
        triggerDownload(res.filename, res.content, res.mime);
      }
    };

    async function start() {
      setError("");
      try {
        const response = await originalFetch("./gr1-demo-data.json", {
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(
            `Unable to load demo dataset (HTTP ${response.status}).`,
          );
        }
        const bundle = (await response.json()) as StaticDemoBundle;
        if (controller.signal.aborted) return;

        backend = new StaticDemoBackend(bundle, showNotice);

        window.hxscope = { backendBaseUrl: STATIC_API_PREFIX };
        window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
          const urlStr =
            typeof input === "string"
              ? input
              : input instanceof URL
                ? input.toString()
                : input.url;

          let pathname = urlStr;
          try {
            if (urlStr.startsWith("http://") || urlStr.startsWith("https://")) {
              const parsed = new URL(urlStr);
              pathname = `${parsed.pathname}${parsed.search}`;
            }
          } catch {
            // Keep raw string
          }

          if (pathname.startsWith(STATIC_API_PREFIX) && backend) {
            const apiPath = pathname.slice(STATIC_API_PREFIX.length);
            const method = (init?.method || "GET").toUpperCase();
            let parsedBody: Record<string, unknown> | undefined;
            if (typeof init?.body === "string" && init.body.trim()) {
              try {
                parsedBody = JSON.parse(init.body) as Record<string, unknown>;
              } catch {
                parsedBody = undefined;
              }
            }
            const res = await backend.handleRequest(apiPath, method, parsedBody);
            return new Response(JSON.stringify(res.data), {
              status: res.status,
              headers: { "Content-Type": "application/json" },
            });
          }
          return originalFetch(input, init);
        };
        document.addEventListener("click", handleExportClick, true);
        installed = true;
        setReady(true);
      } catch (err) {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : String(err));
        }
      }
    }

    start();

    return () => {
      controller.abort();
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
      if (installed) {
        window.fetch = originalFetch;
        document.removeEventListener("click", handleExportClick, true);
      }
    };
  }, [attempt]);

  if (ready) {
    return (
      <>
        <App websiteDemo />
        {notice && (
          <div
            role="status"
            aria-live="polite"
            style={{
              position: "fixed",
              right: 16,
              bottom: 16,
              zIndex: 9999,
              maxWidth: 420,
              display: "flex",
              alignItems: "center",
              gap: 10,
              padding: "10px 14px",
              borderRadius: 8,
              background: "var(--bg-elevated, #2e343e)",
              color: "var(--text-primary, #dce0e5)",
              border: "1px solid rgba(116, 173, 232, 0.35)",
              boxShadow: "0 12px 32px rgba(0, 0, 0, 0.36)",
              fontSize: 12.5,
              lineHeight: 1.45,
            }}
          >
            <span>{notice}</span>
            <button
              type="button"
              aria-label="Dismiss notice"
              onClick={() => setNotice("")}
              style={{
                background: "transparent",
                border: "none",
                color: "var(--text-muted, #878a98)",
                cursor: "pointer",
                fontSize: 15,
                lineHeight: 1,
                padding: "2px 4px",
              }}
            >
              ×
            </button>
          </div>
        )}
      </>
    );
  }

  return (
    <div className="empty-state" role="status">
      <h2>HXScope live demo</h2>
      <p>{error || "Loading GR1 dataset in browser…"}</p>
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
