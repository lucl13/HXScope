import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = fileURLToPath(new URL("../..", import.meta.url));
const python =
  process.env.HXSCOPE_PYTHON ||
  path.join(
    root,
    "backend",
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
if (!existsSync(python)) {
  console.error(
    "Install the demo backend first: uv venv backend/.venv && uv pip install --python backend/.venv/bin/python -e ./backend",
  );
  process.exit(1);
}
const children = [];
let stopping = false;
function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  for (const child of children) child.kill("SIGTERM");
  process.exitCode = code;
}
function run(command, args) {
  const child = spawn(command, args, { cwd: root, stdio: "inherit" });
  children.push(child);
  child.on("error", (error) => {
    console.error(error.message);
    stop(1);
  });
  child.on("exit", (code) => {
    if (!stopping) stop(code || 0);
  });
}
run(python, ["site/scripts/serve_demo.py"]);
process.on("SIGINT", () => stop());
process.on("SIGTERM", () => stop());
let ready = false;
for (let attempt = 0; attempt < 120 && !stopping; attempt++) {
  try {
    const response = await fetch("http://127.0.0.1:8766/demo-api/health");
    if (response.ok) {
      ready = true;
      break;
    }
  } catch {
    /* The real demo generator is still initializing. */
  }
  await new Promise((resolve) => setTimeout(resolve, 500));
}
if (!stopping && ready) {
  run(process.execPath, [
    "node_modules/vite/bin/vite.js",
    ...(process.argv.includes("--preview") ? ["preview"] : []),
    "site",
    "--host",
    "0.0.0.0",
    "--port",
    "5174",
    "--strictPort",
  ]);
} else if (!stopping) {
  console.error("The demo backend did not become ready within 60 seconds.");
  stop(1);
}
