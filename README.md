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

## Quick Start (One-Line Install, Browser Mode)

HXScope ships as a self-contained Python wheel (including the compiled React frontend — no Node.js required for end users):

```bash
# Install from a built wheel (local file, GitHub Release URL, or PyPI)
uv tool install hxscope
# or with pip:
pip install hxscope

# Launch immediately with the built-in 6-peptide synthetic demo project and open your browser
hxscope serve --demo --open
```

To open an existing `.hdxproj` project directly:

```bash
hxscope serve --project /path/to/my_experiment.hdxproj --open
```

For remote Linux servers, run `hxscope serve --host 127.0.0.1 --port 8765`, forward port `8765` over SSH (`ssh -L 8765:127.0.0.1:8765 <server>`), and open `http://127.0.0.1:8765` locally.

## Optional: PFNet Integration

HXScope can invoke [PFNet](https://github.com/glasgowlab/PFNet) on demand from the toolbar `PFNet` dialog for residue-level protection factor prediction and reconstructed isotopic envelope overlays:

```bash
# Install PFNet once via Pixi (see https://github.com/glasgowlab/PFNet)
git clone https://github.com/glasgowlab/PFNet.git ~/PFNet
cd ~/PFNet && pixi install   # or: pixi install -e cuda
```

HXScope auto-detects `~/PFNet` and `./PFNet`, or you can set `HXSCOPE_PFNET_ROOT=/path/to/PFNet` (or enter the PFNet folder directly in the `PFNet` modal).

## Development & Building a Release Wheel

```bash
# Build a self-contained wheel (frontend + backend) into dist/hxscope-*.whl
./scripts/build_wheel.sh --verify

# Editable dev setup
cd frontend && npm install && npm run build
cd ../backend && uv pip install --no-deps -e .
.venv/bin/hxscope serve --demo
```

## Desktop Wrapper (Optional)

An experimental Electron desktop shell lives in [`electron/`](./electron/); for most local and remote HPC workflows, the Python wheel + browser mode above is recommended.

## License

MIT License — Copyright (c) 2026 Chenlin Lu. See [LICENSE](./LICENSE) for details.
