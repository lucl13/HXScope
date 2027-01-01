#!/usr/bin/env bash
# Build a self-contained HXScope wheel (Python backend + compiled React UI)
# and optionally verify it in an isolated clean virtual environment.
#
# Usage:
#   ./scripts/build_wheel.sh            # build dist/hxscope-*.whl
#   ./scripts/build_wheel.sh --verify   # build + clean-venv smoke test

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_DIR="$REPO_ROOT/frontend"
BACKEND_DIR="$REPO_ROOT/backend"
STAGED_UI_DIR="$BACKEND_DIR/hxscope/_frontend_dist"
STAGED_SKILLS_DIR="$BACKEND_DIR/hxscope/_skills"
STAGED_LICENSE="$BACKEND_DIR/LICENSE"
OUT_DIR="$REPO_ROOT/dist"

DO_VERIFY=0
PLATFORMS=0
for arg in "$@"; do
  case "$arg" in
    --verify) DO_VERIFY=1 ;;
    --platforms) PLATFORMS=1 ;;
    -h|--help)
      echo "Usage: $0 [--verify] [--platforms]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 1
      ;;
  esac
done

cleanup() {
  rm -rf "$STAGED_UI_DIR" "$STAGED_SKILLS_DIR"
  rm -f "$STAGED_LICENSE"
}
trap cleanup EXIT

echo "==> [1/3] Building React frontend (frontend/dist)"
(cd "$FRONTEND_DIR" && npm run build)
if [[ ! -f "$FRONTEND_DIR/dist/index.html" ]]; then
  echo "ERROR: frontend/dist/index.html was not produced." >&2
  exit 1
fi

echo "==> [2/3] Staging frontend assets, skills, and building wheel"
rm -rf "$STAGED_UI_DIR" "$STAGED_SKILLS_DIR"
cp -R "$FRONTEND_DIR/dist" "$STAGED_UI_DIR"
if [[ -d "$REPO_ROOT/.agents/skills" ]]; then
  cp -R "$REPO_ROOT/.agents/skills" "$STAGED_SKILLS_DIR"
fi
if [[ -f "$REPO_ROOT/LICENSE" ]]; then
  cp "$REPO_ROOT/LICENSE" "$STAGED_LICENSE"
fi
mkdir -p "$OUT_DIR"
rm -f "$OUT_DIR"/hxscope-*.whl

(cd "$BACKEND_DIR" && uv build --wheel --out-dir "$OUT_DIR")

WHEEL_PATH="$(ls -1t "$OUT_DIR"/hxscope-*.whl | head -n 1)"
if [[ -z "$WHEEL_PATH" || ! -f "$WHEEL_PATH" ]]; then
  echo "ERROR: wheel not found in $OUT_DIR" >&2
  exit 1
fi

echo "==> [3/3] Inspecting wheel contents: $WHEEL_PATH"
python3 - "$WHEEL_PATH" <<'PY'
import sys, zipfile

whl = sys.argv[1]
with zipfile.ZipFile(whl) as zf:
    names = zf.namelist()
has_index = "hxscope/_frontend_dist/index.html" in names
has_assets = any(n.startswith("hxscope/_frontend_dist/assets/") for n in names)
has_skill = "hxscope/_skills/hxscope-auto-qc/SKILL.md" in names
print(f"Wheel size: {sum(i.compress_size for i in zipfile.ZipFile(whl).infolist()) / 1024:.1f} KB ({len(names)} files)")
if not has_index or not has_assets:
    raise SystemExit("ERROR: Wheel is missing bundled _frontend_dist/index.html or assets/")
if not has_skill:
    raise SystemExit("ERROR: Wheel is missing bundled _skills/hxscope-auto-qc/SKILL.md")
print("Verified bundled UI assets and hxscope-auto-qc skill inside wheel.")
PY

if [[ "$PLATFORMS" -eq 1 ]]; then
  for lib in Darwin-arm64.dylib Linux-x86_64.so Linux-aarch64.so Windows-AMD64.dll; do
    test -s "$BACKEND_DIR/hxscope/_native/$lib"
    (cd "$BACKEND_DIR" && HXSCOPE_WHEEL_TARGET="$lib" uv build --wheel --out-dir "$OUT_DIR")
  done
  python3 - "$OUT_DIR" <<'PYTHON'
from pathlib import Path
import sys, zipfile

wheels = list(Path(sys.argv[1]).glob("hxscope-*.whl"))
assert len(wheels) == 5
for path in wheels:
    with zipfile.ZipFile(path) as wheel:
        libraries = [n for n in wheel.namelist() if n.startswith("hxscope/_native/")]
        assert len(libraries) == (0 if path.name.endswith("-any.whl") else 1)
PYTHON
  if [[ "$DO_VERIFY" -eq 1 ]]; then
    case "$(uname -s)-$(uname -m)" in
      Darwin-arm64) tag=macosx_11_0_arm64 ;;
      Linux-x86_64) tag=manylinux_2_17_x86_64 ;;
      Linux-aarch64) tag=manylinux_2_17_aarch64 ;;
      *) echo "No native smoke test for this host" >&2; exit 1 ;;
    esac
    WHEEL_PATH="$(ls "$OUT_DIR"/hxscope-*-"$tag".whl)"
  fi
fi

if [[ "$DO_VERIFY" -eq 1 ]]; then
  echo "==> Running isolated clean-venv smoke test"
  TMP_DIR="$(mktemp -d -t hxscope_wheel_test_XXXXXX)"
  SMOKE_VENV="$TMP_DIR/venv"
  SMOKE_DEMO="$TMP_DIR/demo.hdxproj"
  SMOKE_LOG="$TMP_DIR/server.log"

  smoke_cleanup() {
    if [[ -n "${SRV_PID:-}" ]] && kill -0 "$SRV_PID" 2>/dev/null; then
      kill "$SRV_PID" 2>/dev/null || true
      wait "$SRV_PID" 2>/dev/null || true
    fi
    rm -rf "$TMP_DIR"
    cleanup
  }
  trap smoke_cleanup EXIT

  # Prefer Python 3.12 (matching local uv cache), falling back to default python3
  uv venv "$SMOKE_VENV" --python 3.12 >/dev/null 2>&1 || uv venv "$SMOKE_VENV"
  uv pip install --python "$SMOKE_VENV/bin/python" "$WHEEL_PATH"

  if [[ "$PLATFORMS" -eq 1 ]]; then
    "$SMOKE_VENV/bin/python" -I -c 'from hxscope.core.native import status; assert all(status().values())'
  fi
  TEST_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"

  # Launch from TMP_DIR (completely outside the source repo) to prove self-containment
  (
    cd "$TMP_DIR"
    HOME="$TMP_DIR" exec "$SMOKE_VENV/bin/hxscope" serve --demo --project "$SMOKE_DEMO" --host 127.0.0.1 --port "$TEST_PORT" \
      >"$SMOKE_LOG" 2>&1
  ) &
  SRV_PID=$!

  python3 - "$TEST_PORT" "$SMOKE_LOG" <<'PY'
import json, re, sys, time, urllib.request

port = int(sys.argv[1])
log_path = sys.argv[2]
base = f"http://127.0.0.1:{port}"

last_err = None
for _ in range(80):
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=1.0) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        break
    except Exception as exc:
        last_err = exc
        time.sleep(0.25)
else:
    log_txt = open(log_path, encoding="utf-8", errors="replace").read()
    raise SystemExit(f"Server did not become ready: {last_err}\n--- server.log ---\n{log_txt}")

assert health["status"] == "ok", health
assert health["project_loaded"] is True, health
assert health["ui_available"] is True, health

with urllib.request.urlopen(f"{base}/", timeout=2.0) as resp:
    html = resp.read().decode("utf-8")
assert '<div id="root">' in html, "index.html missing #root"

m = re.search(r'src="(/assets/[^"]+\.js)"', html)
assert m is not None, "index.html missing JS bundle reference"
with urllib.request.urlopen(f"{base}{m.group(1)}", timeout=2.0) as resp:
    js_bytes = resp.read()
assert len(js_bytes) > 10_000, "Unexpectedly small JS bundle"

with urllib.request.urlopen(f"{base}/api/project", timeout=2.0) as resp:
    proj = json.loads(resp.read().decode("utf-8"))
assert proj["loaded"] is True
assert len(proj["peptides"]) >= 6

print(
    f"Smoke test PASSED: /api/health ok, ui_available=True, "
    f"JS asset={len(js_bytes)//1024} KB, demo peptides={len(proj['peptides'])}"
)
PY
  (
    cd "$TMP_DIR"
    export HOME="$TMP_DIR"
    echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' |
      "$SMOKE_VENV/bin/hxscope" mcp --auto |
      python3 -c 'import json, sys
tools = json.load(sys.stdin)["result"]["tools"]
assert any(t["name"] == "find_qc_outliers" and t["annotations"]["readOnlyHint"] for t in tools)
assert any(t["name"] == "scan_peptide_qc" and t["annotations"]["readOnlyHint"] for t in tools)
print(f"Authenticated MCP discovery passed ({len(tools)} tools)")'
  )
fi

echo "==> Done! Wheel ready at: $WHEEL_PATH"
