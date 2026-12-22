# OpenHDE

An open-source, interactive HDX-MS data processing and manual curation application inspired by **HDExaminer**.

## Core Capabilities

- **Flexible Peptide List Import**: Accepts CSV, TSV, TXT, or Excel tables with configurable column mapping for `Sequence`, `Start`, `End`, `Charge`, and `RT`.
- **Open Mass Spec Formats**: Native streaming support for `.mzXML` and `.mzML` (non-deuterated MS/MS or MS1 references, deuterated timepoints, and fully deuterated controls).
- **Reference-Guided Peak Finding**: Anchors retention time, natural isotopic envelope, and baseline centroid ($M_{ND}$) in non-deuterated controls, then aligns and tracks deuterated samples with two-pass RT drift correction.
- **VS Code-Style Interactive Analysis UI**:
  - **Left Sidebar (`Peptide Explorer`)**: Fast search, `All` / `Review` / `Locked` filtering, and per-timepoint color-coded status dots with manual-lock rings.
  - **Top Full-Width Raw Uptake Card**: Displays raw `#D` / `%D` points across `Log10` or `Linear` time (no kinetic curve fitting) with FD / `maxD` reference line and live update during RT window adjustments.
  - **Bottom 3-Column Aligned Timepoint Stack**: Every timepoint displayed simultaneously in strictly separated columns — `1. XIC` (shared RT axis, draggable RT window handles), `2. MS1 Envelope & Fit` (shared m/z axis, click-to-mask peaks, Unimodal / NNLS / Bimodal / Centroid fits), and `3. Timepoint Status` (metrics, fit selector, confidence override, and reset).
- **Architecture**: Electron desktop wrapper + React/TypeScript/HTML5 Canvas frontend + Python FastAPI/NumPy/SciPy scientific backend + fast `.hdxproj` SQLite & indexed compressed slice cache (also runnable directly in a browser over SSH against a remote Linux server).

## Quick Start (Browser Mode — Ready Now)

```bash
# 1. Build the frontend once
cd frontend && npm install && npm run build

# 2. Generate a realistic 6-peptide, 6-timepoint demo .hdxproj
cd ../backend
.venv/bin/open-hde demo -o /tmp/demo_protein.hdxproj

# 3. Launch the backend + built web UI (then open http://127.0.0.1:8765 in your browser)
.venv/bin/open-hde serve --project /tmp/demo_protein.hdxproj --host 127.0.0.1 --port 8765
```

For remote Linux servers, forward port `8765` over SSH (`ssh -L 8765:127.0.0.1:8765 <server>`) and open `http://127.0.0.1:8765` locally.

## Documentation

See [PLAN.md](./PLAN.md) for the full architecture, scientific algorithm specification, and phased roadmap.
