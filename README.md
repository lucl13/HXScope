# HXScope

An open-source, interactive HDX-MS spectral analysis, peak curation, and isotopic envelope review studio.

## Core Capabilities

- **Flexible Peptide List & Open MS Format Support**: Accepts CSV, TSV, TXT, or Excel peptide lists with configurable column mapping (`Sequence`, `Start`, `End`, `Charge`, `RT`), and streams `.mzXML` / `.mzML` acquisitions (non-deuterated references, deuterated timepoints, and fully deuterated controls).
- **Direct `.hxms` Import & Standard HXMS v1.0 Export**: Load any existing HXMS v1.0 file (including `MATCH` spectral records) directly into the same review UI (`Load HXMS`), or export curated envelopes and uptake values in the published HXMS v1.0 format (`METADATA`, `TP`, `PTM`, and optional `MATCH` section with uncentroided fine-structure `m/z:intensity` spectra; defaulting to `High + Medium + Low` with only `Rej` excluded) and CSV.
- **MS1 Profile Peak Picking & Multi-Gaussian Deconvolution (`SliceStore v2`)**: Stores compact per-channel local MS1 profile grids (`[-40, +40] ppm`) for profile spectra, performs physics-aware `13C/2H` mass-defect center tracking and multi-channel mass-drift calibration, and runs Multi-Gaussian NNLS peak deconvolution in real time during RT window dragging.
- **Interactive 3-Column Curation Workspace (Zed One Dark / One Light)**:
  - **Left Sidebar (`Peptide Explorer`)**: Review progress bar (`Reviewed X/N`), `All / Unrev / Review / Locked` scope tabs, multi-toggle Peptide Confidence chips (`H / M / L / REJ`), sorting (`Pos`, `Lowest R²`, `Confidence`, `Charge`, `PFNet Max AE`), and collapsible filters (`TP Flag`, `State`, `Charge`, overlapping `Residue From–To`).
  - **Top Full-Width Raw Uptake Plot**: Unified project-wide time scale (`Log10` / `Linear`), `#D` / `%D` toggle, measured FD horizontal dashed line (omitted when no valid FD exists), interactive hover tooltips (`State · Time · QC · Uptake · R²`), and optional PFNet predicted uptake trajectory.
  - **3-Column Aligned Timepoint Stack**: `1. XIC` (draggable RT window handles, interactive Y-axis zoom), `2. MS1 Envelope & Fit` (unmasked auto-Y scaling, interactive Y-axis zoom, click-to-mask peaks, `Unimodal / Bimodal / NNLS / Centroid` fits, optional dashed-purple PFNet reconstructed envelope), and `3. Timepoint Status` (metrics, fit selector, QC override, reset).
- **High-Speed Curation & Project Management**:
  - Independent `Reviewed` tracking (does not alter `Auto QC`), `Sync RT`, `Sync Mask`, per-peptide `Undo`, and `Project Settings & Sample Table` modal to edit actual labeling times (`timepoint_sec`), states, replicates, `D2O` fraction, and protein sequence in place.
  - On-demand native **PFNet** integration via a single `PFNet` modal (never auto-runs on project open).

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `J` / `K` or `↓` / `↑` | Next / previous peptide |
| `→` / `←` | Next / previous timepoint row |
| `V` | Mark current peptide `Reviewed` and jump to next unreviewed peptide |
| `Shift + V` | Toggle `Reviewed` status without advancing |
| `1` / `2` / `3` / `0` | Set active timepoint QC to `High` / `Med` / `Low` / `Rej` |
| `Shift + 1` / `2` / `3` / `0` | Set Peptide QC to `High` / `Med` / `Low` / `Rej` (press again to revert to `Auto`) |
| `Ctrl/Cmd + Z` | Undo last manual edit on active peptide |
| `Shift + Wheel` / Y-strip drag | Zoom Y-axis on XIC or Envelope plot (`Double-click` to reset) |

## Quick Start (Browser Mode)

```bash
# 1. Build the frontend once
cd frontend && npm install && npm run build

# 2. Install the Python backend in editable mode
cd ../backend && uv pip install --no-deps -e .

# 3. Generate a synthetic 6-peptide demo .hdxproj
.venv/bin/hxscope demo -o /tmp/demo_protein.hdxproj

# 4. Launch the backend + built web UI (open http://127.0.0.1:8765)
.venv/bin/hxscope serve --project /tmp/demo_protein.hdxproj --host 127.0.0.1 --port 8765
```

For remote Linux servers, forward port `8765` over SSH (`ssh -L 8765:127.0.0.1:8765 <server>`) and open `http://127.0.0.1:8765` locally.

## Documentation

See [PLAN.md](./PLAN.md) for the architecture overview and scientific algorithm specifications.
