"""Custom Hatchling metadata hook to embed the monorepo root README.md into wheel metadata."""

from __future__ import annotations

from pathlib import Path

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
