# Getting started with HXScope

HXScope is an open-source, interactive HX-MS spectral analysis, peak curation, and isotopic envelope review studio.

## Quick install (Python 3.11+)

```sh
pip install hxscope
hxscope serve --demo --open
```

The workspace opens automatically in your browser. Press `G` to explore the Uptake Grid.

To open an existing project or start blank:

```sh
hxscope serve --open
hxscope serve --project path/to/your_project.hdxproj --open
```

## Use your own data

- Choose **New** to import a peptide list and `.mzML` or `.mzXML` acquisitions, and assign states and labeling times.
- Choose **Load HXMS** to open an existing HXMS format (`.hxms`) file directly in the review workspace.
- Vendor raw files (such as Bruker `.d` or Thermo `.raw`) convert cleanly to `.mzML` or `.mzXML` via ProteoWizard `msconvert`.

## Review

- Inspect chromatograms (XIC), MS1 isotope envelopes, and timepoint quality side by side.
- Drag retention time windows and click peaks to mask co-eluting interference.
- Choose unimodal, bimodal, NNLS, or centroid fits.
- Track reviewed peptides independently of automated quality scores.
- Compare uptake curves across states in the main plot or across the entire protein in Uptake Grid.
- With [PFNet](https://github.com/glasgowlab/PFNet) installed, infer residue-level protection factors and overlay predicted uptake curves and reconstructed isotope envelopes on your measurements.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| `J` / `K` or `↓` / `↑` | Next / previous peptide |
| `→` / `←` | Next / previous timepoint |
| `G` | Toggle Uptake Grid |
| `V` | Mark reviewed and advance to the next unreviewed peptide |
| `Shift + V` | Toggle reviewed status |
| `1` / `2` / `3` / `0` | Set timepoint QC to High / Medium / Low / Rejected |
| `Ctrl/Cmd + Z` | Undo the last manual edit on the active peptide |

## Export

Export curated envelopes and uptake values in the standard HXMS format (with metadata, timepoints, PTMs, and optional MATCH spectral records) or save uptake values and Uptake Grid PNG figures.

## Working on a remote server

Launch HXScope on the server (`hxscope serve --host 127.0.0.1 --port 8765`), forward port `8765` over SSH (`ssh -L 8765:127.0.0.1:8765 <server>`), and open `http://127.0.0.1:8765` locally.

## Installing from source (development)

```sh
git clone https://github.com/lucl13/HXScope.git
cd HXScope/frontend && npm install && npm run build
cd ../backend && uv venv && uv pip install -e .
.venv/bin/hxscope serve --demo --open
```

---

The homepage shows a concise static preview of a synthetic Apo / Bound comparison. Open the live demo to explore the full HXScope interface right in your browser on a curated 16-peptide Bruker Q-TOF GR1 dataset (interference masking, live envelope refitting, Uptake Grid, precomputed PFNet overlays, and CSV/HXMS/PNG export). Install locally (`pip install hxscope`) for live RT window re-deconvolution on raw MS1 profile data.
