# HXScope website

Standalone static marketing site and browser-native live demo for HXScope, deployable directly to **Cloudflare Pages** with zero backend server.

## Quick start & Cloudflare Pages build

From the repository root:

```sh
npm install
npm run dev      # http://localhost:5174 (pure static Vite, zero Python needed)
npm run build    # outputs production static bundle to site/dist/
```

Cloudflare Pages settings:
- **Build command:** `npm run build`
- **Build output directory:** `site/dist`
- **Node version:** `20` (or `22`)

## Architecture

- **Homepage tour (`index.html#preview`)** — `src/ProductFilm.jsx` plays the single 91-second recording in `public/hxscope-tour.mp4`. The six text tabs and captions in `src/chapters.js` share one timeline. The previous `tour.html` URL redirects here.
  - The first 56 seconds show spectra, peak masking, uptake, PFNet overlays and structure mapping for EEHEE_rd4_087. The ΔG view uses Amber, followed by the original confidence scale.
  - Agent QC combines an illustrated Codex conversation with recorded MCP actions on the synthetic Demo_Protein project. A narrower RT window raises R² from 0.662 to 0.952 for 13–24 TYTFSNPEEAKK (+2) at Apo 100s. Edit History shows the saved change before the film returns to the structure.
- **Repository README** — `public/hxscope-tour.webp` loops every 14.5 seconds. Explore spectra scrolls through all 16 timepoints for one peptide with All States selected (0–5.5 s). The Uptake Grid stays in #D (5.5–9 s), then the structure rotates with PFNet ΔG mapped in Amber (9–14.5 s). The image and the text below it both link to the same homepage tour.
- **Browser-native Full Demo (`demo.html` / `src/demo.tsx` + `src/staticDemoBackend.ts`):** Loads the real `frontend/src/App.tsx` workspace directly in the browser on top of `public/gr1-demo-data.json` (~789 KB gzipped), exported from the curated 16-peptide real Bruker Q-TOF GR1 dataset (`AP`/`FP`/`NP`, fine MS1 profiles, real interference auto-masking, `High`/`Med`/`Low`/`Rej` QC, Uptake Grid, and precomputed PFNet overlays).
  - Runs 100% client-side with zero backend latency: peptide exploration, Uptake Grid, PFNet overlays, theme toggle, interactive peak masking & client-side envelope refitting (unimodal / bimodal / NNLS / centroid), QC overrides, review workflow, undo/reset, project settings, and client-side CSV / HXMS / PNG export.
  - Dragging an RT window or clicking `Sync RT` displays a subtle notice explaining that live RT re-deconvolution from raw MS1 profile slices is available in the locally installed app (`pip install hxscope`).

## Regenerating demo data (optional, requires Python backend)

```sh
# Regenerate the standalone overview.html snapshot
backend/.venv/bin/python site/scripts/export_overview.py

# Regenerate curated 16-peptide GR1 static browser bundle
backend/.venv/bin/python site/scripts/export_gr1_demo.py
backend/.venv/bin/python site/scripts/export_gr1_static.py
```

Commit `site/src/data/overview.json` and `site/public/gr1-demo-data.json` so Cloudflare Pages builds require only Node.js.

An optional local Python demo server (`site/scripts/serve_demo.py`, `npm run dev:backend`) remains available for testing against a live FastAPI backend.

## Design tokens

The website uses HXScope's Zed One Dark palette (`#23272e` background, `#2c313a` surface, `#dce0e5` text, `#74ade8` accent) and the plain typographic two-tone **HXScope** wordmark (bold blue **HX** + light **Scope**, `public/hxscope-logo.svg`, favicon `public/favicon.svg`).
