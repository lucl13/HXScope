# HXScope website

Standalone marketing site, separate from the analysis application in `frontend/` and `backend/`. Inspired by the product-first layout of orca.dev and the concise presentation of tinycast.dev.

From the repository root:

```sh
npm install
uv venv backend/.venv
uv pip install --python backend/.venv/bin/python -e './backend[dev]'
npm run dev
```

Open http://localhost:5174. `npm run dev` starts Vite and the demo backend on 127.0.0.1:8766. The backend generates the synthetic Apo/Bound comparison once at startup. You can override the Python executable with `HXSCOPE_PYTHON`.

Application baseline: **`86efeb0`**. The website branch was fast-forwarded from `9a3266c` to this commit; the full demo includes Uptake Grid, canonical state colors, refined RT handles, and fast-patch curation.

The homepage renders `ProductOverview` directly in React as a concise, at-a-glance version of the HXScope workspace with zero internal scrolling. Open `overview.html` for the same preview on its own. All preview styles are scoped to `.hx-ws`. The preview reads a saved synthetic Apo and Bound comparison from `src/data/overview.json` and needs no backend session.

The preview distills HXScope to its core structure: minimal top bar (`HXScope` + **Open full demo**), clean 6-peptide rail (sequence, range, charge), dual tabs (**Peptide** and **Uptake Grid**) with an `Apo`/`Bound` switcher, **DEUTERIUM UPTAKE** card (`Apo` `#74ade8` vs `Bound` `#a1c181` with `FD` ceiling), and a single non-scrolling panel showing three widely spaced labeling times (**1s**, **100s**, **1ks**) so the rightward isotope shift is immediately visible across XIC, MS1 Envelope & Fit, and uptake readouts. RT handles and click-to-mask peaks remain quietly interactive; clicking **Uptake Grid** shows all six peptides in a 3×2 overview. Open **Open full demo** for all 22 acquisitions, full QC controls, live reintegration, refitting, and HXMS export.

The synthetic input uses separate reference and fully deuterated (FD) controls for each state with bi-exponential exchange kinetics (`Bound` exchanges 5 times more slowly). All acquisitions share exact peptide apex retention times with sharp XIC peaks (`sigma = 0.015 min`, about `0.035 min` FWHM, 2,000 scans per acquisition). Spectra and chromatograms use per-row intensity normalization. Two-state projects in the full app use the same sky blue (`#74ade8`) and sage green (`#a1c181`) palette as the homepage preview.

Clicking **Open full demo** opens `demo.html`, which imports `frontend/src/App.tsx` and its original stylesheet directly. Full application controls, Uptake Grid and scientific interactions are available there. Both entries isolate application styles from the landing page.

To regenerate the overview data after changing the scientific code or demo, run `backend/.venv/bin/python site/scripts/export_overview.py`. This uses the backend development dependencies (`httpx` / TestClient). Keep the generated JSON in source control so the homepage works without Python at runtime.

The full demo backend (`site/scripts/serve_demo.py`) resolves its seed project in this order:
1. `HXSCOPE_DEMO_PROJECT` environment variable (any `.hdxproj` directory)
2. Curated real Bruker Q-TOF GR1 bundle (`site/demo_data/gr1_demo.hdxproj`, generated via `backend/.venv/bin/python site/scripts/export_gr1_demo.py` — 16 representative peptides spanning residues 1–47, `AP`/`FP`/`NP` states, real interference auto-masking, `High`/`Med`/`Low`/`Rej` QC, precomputed PFNet overlays, and trimmed `SliceStore v2` profile grids)
3. Synthetic Apo/Bound comparison fallback (`site/scripts/comparison_demo.py:create_comparison_demo`)

Each session copies only `project.sqlite` (~450 KB for the curated GR1 demo) and symlinks the read-only `slices/` directory, keeping session creation under a few milliseconds with minimal disk overhead under concurrent traffic. RT dragging, peak masks, fitting, QC, review, undo, settings, and CSV/HXMS export use the production analysis code. File import/opening and PFNet execution are disabled in website mode and blocked by the demo server. The normal app defaults to unrestricted desktop mode as before.

Sessions expire after 30 minutes of inactivity; expired copies are removed on the next session creation, and all copies are deleted on shutdown. There is a 32-session cap per process. Reset/reloading creates a fresh session; previous sessions expire normally. This is a single-worker demo service. For public hosting, configure reverse-proxy request/body/rate limits appropriate to the site's traffic.

Build with `npm run build`; `npm run preview` starts the production build plus the demo backend. The homepage and simplified overview work on static hosting. The **full live demo** also requires the Python demo service, with `/demo-api/*` reverse-proxied to port 8766 on the same origin. Static hosting alone cannot run the live scientific calculations. Do not expose the normal app's unrestricted filesystem API as a substitute.

Checks: `backend/.venv/bin/python -m pytest site/scripts/test_demo.py -q`. These compare demo data with the normal app, exercise real RT/mask/fit calculations and undo/export, and verify session isolation and unavailable actions.

Content is based on the root README. Setup documentation is bundled at `public/guide.md`. No release URL or repository remote was configured, so calls to action point to the included setup guide instead of an assumed download or GitHub URL.

Fonts are requested from Google Fonts, with system-font fallbacks. All other site assets are bundled locally.

The website uses the analysis application's Zed One Dark palette from `frontend/src/styles.css`: background `#23272e`, surface `#2c313a`, text `#dce0e5`, and accent `#74ade8`. The preview uses ice blue (`#7cb7f0`), lavender (`#b7a3e6`) and a sage quality indicator. Theme tokens live at the top of `src/style.css`. The brand uses a spectral peak mark with blue **HX** and gray **Scope**; a reusable lockup is in `public/hxscope-logo.svg`, with the matching icon in `public/favicon.svg`.
