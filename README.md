# HXScope

Interactive HX-MS spectral analysis, peak curation, 3D structure mapping, and AI-assisted QC—locally or over Remote SSH.

[Website](https://hxscope.cl4354.workers.dev/) · [Live Demo](https://hxscope.cl4354.workers.dev/demo.html) · [Releases](https://github.com/lucl13/HXScope/releases)

[![HXScope showing peptide spectra, the Uptake Grid, and a rotating EEHEE_rd4_087 structure colored by PFNet ΔG](site/public/hxscope-tour.webp)](https://hxscope.cl4354.workers.dev/#preview)

[Watch the full tour →](https://hxscope.cl4354.workers.dev/#preview)

## What it does

- **Automated uptake & Uptake Grid** — Pick peaks, fit isotope envelopes, and compare deuterium uptake across states on a shared time axis. Click any point to inspect its chromatogram and spectrum.
- **Direct spectral curation** — Drag retention-time windows (with on-demand caching beyond the initial window), mask interfering isotope peaks, switch unimodal/bimodal fits, and undo or revert any change in **History**.
- **3D structure mapping** — Map peptide-level uptake, state differences (ΔD), and coverage directly onto PDB or AlphaFold structures with publication-ready exports.
- **AI-assisted QC (MCP)** — Connect Claude Code, Claude Desktop, Codex, or Cursor in one click from the **MCP** panel to screen suspicious peptides and propose verified fixes while keeping manual edits protected.
- **Optional PFNet overlays** — Overlay predicted uptake curves and reconstructed isotope envelopes when [PFNet](https://github.com/glasgowlab/PFNet) is installed.

## Quick start

### Python CLI / Web

Requires Python 3.11+:

```bash
pip install hxscope
hxscope serve --demo --open
```

### Desktop app

Download the installer for macOS (Apple Silicon), Linux (AppImage), or Windows from [GitHub Releases](https://github.com/lucl13/HXScope/releases). Python and all HX-MS dependencies are bundled, with built-in **Local** and **Remote SSH** workspaces. Choose **Explore the demo** to try a built-in project immediately. See [electron/README.md](electron/README.md) for platform details.

## Supported formats

`.mzML`, `.mzXML`, Thermo `.raw`, Bruker `.d` (TIMS ON/OFF), Agilent `.d`, and `.hxms`.

## License

[MIT License](LICENSE)
