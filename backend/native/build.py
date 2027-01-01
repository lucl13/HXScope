"""Build a CPU-portable shared library for the local machine or a cross target."""

from __future__ import annotations

import argparse
import platform
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT = HERE.parent / "hxscope" / "_native"
TARGETS = {
    "Darwin-arm64": ("aarch64-apple-darwin", "dylib"),
    "Linux-x86_64": ("x86_64-unknown-linux-gnu", "so"),
    "Linux-aarch64": ("aarch64-unknown-linux-gnu", "so"),
    "Windows-AMD64": ("x86_64-pc-windows-msvc", "dll"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "platform",
        nargs="?",
        choices=TARGETS,
        default=f"{platform.system()}-{platform.machine()}",
    )
    parser.add_argument("--linker")
    parser.add_argument("--mingw", action="store_true")
    args = parser.parse_args()
    target, ext = TARGETS[args.platform]
    if args.mingw:
        target = target.replace("-msvc", "-gnu")
    OUTPUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUTPUT) as tmp:
        path = Path(tmp) / f"{args.platform}.{ext}"
        cmd = [
            "rustc",
            "--edition=2021",
            "--crate-type=cdylib",
            "--target",
            target,
            "-C",
            "opt-level=3",
            "-C",
            "strip=symbols",
            "-C",
            "panic=abort",
        ]
        if args.linker:
            cmd.extend(["-C", f"linker={args.linker}"])
        subprocess.run([*cmd, str(HERE / "kernel.rs"), "-o", str(path)], check=True)
        print(path.replace(OUTPUT / path.name))


if __name__ == "__main__":
    main()
