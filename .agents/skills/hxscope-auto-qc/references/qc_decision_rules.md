# HX-MS Spectral QC Decision Rules for HXScope MCP

Detailed biophysical criteria used alongside `SKILL.md` when curating spectra via
`hxscope` MCP tools.

## 1. Optional User-Requested Plots (`render_peptide_spectra`)

Each panel in the rendered PNG shows one measurement row (`[F<file_id>] <label>`):

- **Left (XIC):**
  - Solid blue trace: sample XIC.
  - Dashed gray trace: linked `0s` reference XIC (scaled for shape/RT comparison).
  - Shaded light-blue band: active integration window `[rt_start_min, rt_end_min]`.
  - Dashed amber vertical line: `expected_rt_min`.
- **Right (MS1 Isotopic Envelope):**
  - Blue bars: unmasked observed isotope channels (`0, 1, 2, ...` above monoisotopic m/z).
  - Red bars on pink bands: masked channels (`masked_channels`).
  - Green line + dots: fitted isotopic envelope (`unimodal`, `nnls`, `bimodal`, or `centroid`).
  - Purple dashed line: PFNet predicted envelope (when PFNet results exist).
  - Thin gray background trace: raw profile MS1 trace (when available).
  - Amber top tick: observed centroid m/z.

## 2. Quantitative Triage Thresholds

Apply these screening guidelines to numerical data. Confirm each flag against linked controls.

| Metric | Healthy | Borderline (Inspect) | Reject / Fix Required |
|---|---|---|---|
| `r2` | `>= 0.92` | `0.80 – 0.92` | `< 0.80` |
| `cosine` | `>= 0.97` | `0.92 – 0.97` | `< 0.92` |
| `snr` | `>= 8` | `3 – 8` | `< 3` |
| `|rt_delta_min|` | `<= 0.15 min` | `0.15 – 0.35 min` | `> 0.35 min` (unless uniform group drift) |
| `aliasing_ratio` | `< 0.05` | `0.05 – 0.15` | `> 0.15` (envelope truncated or heavy tail interference) |
| `pfnet.ae` (L1) | `< 0.20` | `0.20 – 0.35` | `> 0.35` (check for missed contaminant or wrong peak) |

## 3. Common Failure Patterns and Exact Fixes

### A. Single-Channel Interference Spike
- **Signature:** One isolated channel `k` jumps well above neighbors and breaks the
  smooth binomial-convolved bell shape, often pushing centroid and uptake away from
  replicates or PFNet.
- **Fix:** Preview adding `k` to `masked_channels`. If the spike repeats at the same
  channel across deuterated timepoints in the same `reference_group`, apply
  `sync_masked_channels(..., reference_group=..., include_reference=False)`.

### B. Co-Eluting Shoulder / Shifted RT Window
- **Signature:** Sample XIC shows a split peak or secondary contaminant lobe inside
  `[rt_start_min, rt_end_min]`, while the dashed `0s` Ref XIC aligns cleanly with one
  specific lobe.
- **Fix:** Narrow or shift `[rt_start_min, rt_end_min]` onto the core (~30% height
  FWHM) of the lobe matching `0s` Ref. Preview first; avoid windows narrower than
  ~0.04 min (too few MS1 scans).

### C. Bimodal EX1 Kinetics vs. Interference
- **Bimodal EX1:** Two smooth, multi-channel (`>= 3` consecutive bins) isotopic
  envelopes whose relative high-mass population grows progressively with quench time.
  Switch `fit_mode="bimodal"` and preserve both populations.
- **Interference:** Narrow 1–2 bin spike, non-progressive with quench time, or
  different charge-state spacing (e.g., half-integer `+0.5 Da` peaks in raw trace).
  Mask the spike or narrow the RT window; exclude if severe.

### D. Control (`0s Ref` / `FD`) Checks
- **`0s` Reference:** Must match theoretical natural isotopic distribution (`r2 >= 0.95`,
  channel `0` and `+1` clean). A bad `0s` centroid shifts **every** deuterated row's
  `#D` in that group.
- **Fully Deuterated (`FD`):** Uptake retention (`uptake_pct`) should be physically
  consistent with back-exchange (~50–90% of `maxD * D2O`). If an `FD` row is pure
  noise, mark it `excluded` so deuterated `%D` falls back cleanly to another valid
  `FD` replicate or theoretical `maxD * D2O`.

### E. Cross-Timepoint Physics Sanity Check
After committing fixes on a peptide, verify across timepoints within each state:
1. Uptake `#D` / `%D` increases monotonically (within ~0.2 Da / ~3%D experimental noise)
   from shortest to longest quench time.
2. Replicates at the same `(state, timepoint_sec)` agree closely.
3. No deuterated row dramatically exceeds `FD` (or `max_exchangeable * d2o_fraction`).
