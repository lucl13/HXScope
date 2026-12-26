# Getting started with HXScope

HXScope is an interactive HX-MS analysis and spectral curation studio. This guide assumes you have a local checkout of the HXScope repository, Node.js/npm, Python 3.11 or newer, and uv installed.

## Build and launch (macOS / Linux)

From the repository root:

```sh
cd frontend
npm install
npm run build
cd ../backend
uv venv
uv pip install -e .
source .venv/bin/activate
hxscope demo -o demo_protein.hdxproj
hxscope serve --project demo_protein.hdxproj --host 127.0.0.1 --port 8765
```

Open http://127.0.0.1:8765 in your browser. The generated project contains synthetic example data.

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1` instead of `source .venv/bin/activate`.

## Bring your own data

Use the application's import workflow to select CSV, TSV, TXT, or Excel peptide lists and map sequence, start, end, charge, and retention-time columns. Add mzML or mzXML acquisitions and assign experimental states and labeling times. Existing HXMS v1.0 files can be opened through Load HXMS.

## Review

- Inspect XIC, MS1 envelope, and timepoint quality side by side.
- Adjust retention windows and mask interfering peaks.
- Select unimodal, bimodal, NNLS, or centroid fits.
- Track reviewed peptides independently of automated quality scores.
- Explore uptake using #D or %D and linear or logarithmic time scales.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| J / K or down / up | Next / previous peptide |
| Right / left | Next / previous timepoint |
| V | Mark reviewed and advance to the next unreviewed peptide |
| Shift + V | Toggle reviewed status |
| 1 / 2 / 3 / 0 | Set timepoint QC to High / Medium / Low / Rejected |
| Ctrl/Cmd + Z | Undo the last manual edit on the active peptide |

## Export

Export curated results as HXMS v1.0 or CSV. HXMS supports metadata, timepoints, PTMs, and optional MATCH spectral records. By default, High, Medium, and Low confidence records are included; rejected records are excluded.

## Working on a remote server

Forward port 8765 with `ssh -L 8765:127.0.0.1:8765 <server>` and open http://127.0.0.1:8765 locally.

The homepage shows a simplified product visualization with normalized spectra from a synthetic Apo / Bound comparison processed by the normal analysis pipeline. Open the full demo to use the actual HXScope interface, Uptake Grid, and analysis backend. Changes there apply to an isolated, temporary session. Importing experimental data and running PFNet require the installed application.
