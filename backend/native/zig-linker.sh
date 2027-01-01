#!/usr/bin/env bash
set -euo pipefail
# Rust passes this GCC-only option on ARM. Zig uses Clang.
args=()
for arg in "$@"; do
  if [[ "$arg" != -mfix-cortex-a53-843419 ]]; then args+=("$arg"); fi
done
exec python -m ziglang cc -target "$(uname -m)-linux-gnu.2.17" "${args[@]}"
