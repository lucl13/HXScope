# OpenHDE

An open-source, interactive HDX-MS data processing and manual curation application inspired by **HDExaminer**.

## Core Capabilities (Planned)

- **Flexible Peptide List Import**: Accepts CSV, TSV, TXT, or Excel tables with an interactive column mapper for `Sequence`, `Start`, `End`, `Charge`, and `RT`.
- **Open Mass Spec Formats**: Native support for `.mzXML` and `.mzML` (both non-deuterated MS/MS or MS1 references and deuterated / FD acquisitions).
- **Reference-Guided Peak Finding**: Anchors retention time, natural isotopic envelope, and baseline centroid ($M_{ND}$) in non-deuterated controls, then tracks and aligns deuterated samples.
- **Interactive 4-Pane Analysis View**:
  - Color-coded Peptide × Charge × Timepoint matrix (`High` / `Medium` / `Low` / `Manual Lock`).
  - **Chromatogram (XIC)** with draggable RT integration boundaries.
  - **MS1 Spectrum & Envelope Fit** comparing raw data vs theoretical/fitted envelopes (Unimodal, NNLS, Bimodal, Direct Centroid) with peak masking.
  - **Raw Deuterium Uptake View** (no kinetic curve fitting — raw `#D` / `%D` points across timepoints and replicates, updating live during RT window adjustment).
- **Architecture**: Electron desktop wrapper + React/TypeScript/HTML5 Canvas UI + Python FastAPI/NumPy/SciPy scientific engine + fast local `.hdxproj` slice cache (also runnable in browser/remote-server mode).

## Documentation

See [PLAN.md](./PLAN.md) for the detailed architecture, scientific algorithm specification, UI/UX design, and phased implementation roadmap.
