# HXScope

HXScope automatically picks peaks and calculates deuterium uptake from HX-MS data. Click a point in the Uptake Grid to see the chromatogram and isotope envelope behind it.

[Website & Live Demo](https://hxscope.cl4354.workers.dev/) · [Full Workspace Demo](https://hxscope.cl4354.workers.dev/demo.html)

- **Compare peptides.** The Uptake Grid shows curves across experimental conditions on a shared time axis.
- **Correct a peak.** Drag the retention time window or click an interfering peak to mask it. HXScope refits the envelope and updates uptake immediately.
- **Check predictions.** With [PFNet](https://github.com/glasgowlab/PFNet) installed, overlay predicted uptake curves and reconstructed isotope envelopes on your measurements.

## Try the demo

On Apple Silicon, the [HXScope desktop app](electron/README.md) includes Python and supports both local HX-MS analysis and Remote SSH. Choose **Explore the demo** to review a synthetic project.

Explore the browser demo at [hxscope.cl4354.workers.dev](https://hxscope.cl4354.workers.dev/), or run locally with Python 3.11 or later:

```bash
pip install hxscope
hxscope serve --demo --open
```

The demo opens in your browser. Press `G` to explore the Uptake Grid.

## Updates

The installed CLI checks PyPI on interactive startup. Accept the prompt to update in the current Python environment with pip or uv and continue your command. Run `hxscope update` to check manually or `hxscope update --check` to check without installing. Redirected commands and source checkouts skip automatic checks. Set `HXSCOPE_NO_UPDATE_CHECK=1` to disable automatic checks.

The [desktop updater](electron/README.md#updates) checks GitHub Releases separately.

## Use your own data

Choose **New** to import a peptide list and `.mzML`, `.mzXML`, Thermo `.raw`, Bruker `.d` (`analysis.tdf` natively; `analysis.baf` on Linux/Windows via `pyBaf2Sql` or `msconvert`), or Agilent `.d` runs, or **Load HXMS** to review an existing `.hxms` file. Export curated envelopes and uptake values as HXMS, or save uptake values as CSV.

[MIT License](LICENSE)
