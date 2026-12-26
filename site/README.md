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

- **Homepage (`index.html` / `src/main.jsx`):** Renders the Zed One Dark landing page with an embedded 16:9 `ProductOverview` (`src/overview.tsx`) backed by `src/data/overview.json` (synthetic Apo/Bound comparison across 6 peptides, 3 featured timepoints, and Uptake Grid).
- **Browser-native Full Demo (`demo.html` / `src/demo.tsx` + `src/staticDemoBackend.ts`):** Loads the real `frontend/src/App.tsx` workspace directly in the browser on top of `public/gr1-demo-data.json` (~789 KB gzipped), exported from the curated 16-peptide real Bruker Q-TOF GR1 dataset (`AP`/`FP`/`NP`, fine MS1 profiles, real interference auto-masking, `High`/`Med`/`Low`/`Rej` QC, Uptake Grid, and precomputed PFNet overlays).
  - Runs 100% client-side with zero backend latency: peptide exploration, Uptake Grid, PFNet overlays, theme toggle, interactive peak masking & client-side envelope refitting (unimodal / bimodal / NNLS / centroid), QC overrides, review workflow, undo/reset, project settings, and client-side CSV / HXMS / PNG export.
  - Dragging an RT window or clicking `Sync RT` displays a subtle notice explaining that live RT re-deconvolution from raw MS1 profile slices is available in the locally installed app (`pip install hxscope`).

## Regenerating demo data (optional, requires Python backend)

```sh
# Regenerate homepage synthetic Apo/Bound overview snapshot
backend/.venv/bin/python site/scripts/export_overview.py

# Regenerate curated 16-peptide GR1 static browser bundle
backend/.venv/bin/python site/scripts/export_gr1_demo.py
backend/.venv/bin/python site/scripts/export_gr1_static.py
```

Commit `site/src/data/overview.json` and `site/public/gr1-demo-data.json` so Cloudflare Pages builds require only Node.js.

An optional local Python demo server (`site/scripts/serve_demo.py`, `npm run dev:backend`) remains available for testing against a live FastAPI backend.

## Design tokens

The website uses HXScope's Zed One Dark palette (`#23272e` background, `#2c313a` surface, `#dce0e5` text, `#74ade8` accent) and the plain typographic two-tone **HXScope** wordmark (bold blue **HX** + light **Scope**, `public/hxscope-logo.svg`, favicon `public/favicon.svg`).
