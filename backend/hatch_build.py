"""Custom Hatchling metadata hook to embed the monorepo root README.md into wheel metadata."""

from __future__ import annotations

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.metadata.plugin.interface import MetadataHookInterface


class CustomMetadataHook(MetadataHookInterface):
    """Load long description from repo-root README.md while keeping backend/ self-contained."""

    def update(self, metadata: dict) -> None:
        root_dir = Path(self.root)
        for candidate in (root_dir / "README.md", root_dir.parent / "README.md"):
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8")
                # PyPI cannot resolve paths relative to the checkout.
                homepage = metadata["urls"]["Homepage"].rstrip("/")
                metadata["readme"] = {
                    "content-type": "text/markdown",
                    "text": text.replace("](site/public/", f"]({homepage}/"),
                }
                return


class CustomBuildHook(BuildHookInterface):
    """Add one prebuilt library to platform wheels. Keep the portable wheel pure."""

    def initialize(self, version: str, build_data: dict) -> None:
        import os

        target = os.environ.get("HXSCOPE_WHEEL_TARGET")
        if not target or version == "editable":
            return
        tags = {
            "Darwin-arm64.dylib": "macosx_11_0_arm64",
            "Linux-x86_64.so": "manylinux_2_17_x86_64",
            "Linux-aarch64.so": "manylinux_2_17_aarch64",
            "Windows-AMD64.dll": "win_amd64",
        }
        build_data["tag"] = "py3-none-" + tags[target]
        build_data["pure_python"] = False
        name = "hxscope/_native/" + target
        build_data["force_include"][str(Path(self.root) / name)] = name
