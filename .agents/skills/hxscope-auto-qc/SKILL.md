---
name: hxscope-auto-qc
description: Review HX-MS peptides, evaluate XIC windows and isotope interference, and commit verified QC fixes using HXScope MCP.
---

# HXScope HX-MS QC

Use numeric data throughout. Render PNGs only when explicitly requested.
Identify peptides in progress and results by range and sequence, e.g.
`16–25 FSNPEEAKKF`. Include charge for ambiguous matches. For sequences
longer than 15 residues use the first and last six separated by `...`.
Omit unavailable coordinates. Identify measurements by state and time or
control label, e.g. `NP 105s`, `AP 0s Ref`, or `FP FD #2`. Keep file and
peptide IDs internal, including in saved edit reasons.

## Scope and live review

1. Confirm the loaded project with `get_project_summary`. Use `list_peptides`
   and `find_qc_outliers` to prioritize flags when choosing targets.
   For full coverage use `list_peptides(filter="all", limit=200)` and
   advance `offset` by `returned` until reaching `total_matching`.
   A flag warrants inspection — only save a change when numeric evidence
   confirms a real physical improvement.
2. **Edit mode vs. read-only mode**:
   - Standard requests to **QC, auto-QC, curate, or fix** authorize previewing
     and committing verified fixes on non-manual, unreviewed rows (all edits
     are logged in HXScope Edit History with conflict-checked undo).
   - Stay strictly **read-only** only when the user asks to inspect, triage,
     audit, dry-run, or report without making changes.
   - Always protect `reviewed` peptides and `is_manual` human-curated rows
     (`allow_manual=false`) unless explicitly authorized to overwrite them.
3. For live review, start `qc_session(action="start", total=N)` before
   scanning. Set N to the number of rows to scan. Keep normal cards
   interactive. Avoid sleeps, viewer acknowledgements, trial playback
   and per-candidate navigation.
   Reserve `focus_ui(..., preview_id=...)` for an explicit unsaved comparison.
4. Choose one path per row and data version.
   - **Peptide scan (default).** Call `scan_peptide_qc` once per peptide.
     It returns stored detail and ordered `results`, and follows each row
     automatically in a live session. Pass `follow=false` when unattended.
     Omit `file_ids` for every measured run or pass distinct runs in the
     desired order. For triage, `top_n` limits alternatives after scoring
     and `include_detail=false` omits detail. Retrieve full evidence before saving.
   - **Row-by-row QC or older servers.** Call `get_peptide_detail` once per
     peptide. Use `focus_ui` at the start of each live row. Call
     `optimize_rt_window` once per row.
   - **Current window only.** Use `diagnose_interference` alone if no
     search is needed and no current baseline is available.
5. Read interference diagnostics from `baseline` and compare the ranked
   `candidates`. Skip `diagnose_interference` when evaluating windows on
   the same version. Use `get_peptide_detail` with `xic_file_ids` for extra
   traces. Record manual locks, review state, excluded files, reference
   groups and original metrics.
6. Respect Pause and Stop. Never restart a stopped run automatically.
   Check `qc_session(action="status")` after interruptions. On completion or
   failure, finish a running session via `qc_session(action="finish")`.
   For unattended runs omit navigation and avoid changing reviewed or manual
   measurements. Leave `Reviewed` sign-off to the user.

## Evaluate each reference group

1. Check the 0 s reference first, then all FD controls and samples in time
   order. Inspect both members of a discordant pair. Compare reference shape,
   apex position, scan coverage and natural envelope. A clipped XIC cannot
   establish a true apex. Weak controls warrant explicit uncertainty.
2. Use the baseline for residual spikes and possible secondary populations.
   Check drift, FD spread and charge comparisons in the same response.
   `batch_evaluate_windows` accepts up to 64 explicit candidates for a
   single file and includes the same baseline diagnostics.
3. Compare against BOTH the stored fit and the same-window baseline. Separate
   recalculation effects from RT movement. Inspect absolute and relative gains,
   R², cosine, SNR, aliasing, retained signal, scan count and reference agreement.
   A high candidate score alone cannot justify saving. Check local stability
   using slightly shifted windows. Prefer leaving a stable fit unchanged.
4. Compare neighboring times, exact-time replicates, other charge states,
   measured group FD and PFNet residuals. Large coherent drift calls for
   rechecking local controls. Never move peaks to match predictions or
   manually raise confidence solely to remove a Low label.
5. Test one isolated excess channel at a time. Preserve unmodified masks.
   Never hide more than 30% of active channels or remove a broad population
   to improve R². For two multi-channel populations compare unimodal and
   bimodal fits across adjacent times. Treat EX1 as a hypothesis.
   See [decision rules](references/qc_decision_rules.md) for screening thresholds.
6. Sample `%D` and the uptake plot FD reference guide use the peptide-wide
   arithmetic mean of positive, valid, non-excluded FD controls across
   reference groups (falling back to theoretical capacity `maxD * D2O` only
   when no valid FD exists). Per-group FD means (`fd_by_group`) remain
   available for diagnostics, and individual FD percentages describe
   back-exchange retention. Report discordant controls or unexpected changes
   in normalization.

## Save and verify

- For explicitly read-only requests leave all measurements unchanged.
  For QC/curation requests, when a candidate achieves a verified physical
  improvement on a non-manual, unreviewed row, call `preview_window_override`
  with the selected bounds and batch `version`. Omitted fit and mask preserve
  current values. An explicit empty mask clears all channels. No image or UI
  interruption is needed.
- Check the numeric preview, residuals, PFNet AE if present and uptake.
  Call `commit_window_override` with peptide ID, file ID, the exact
  `preview_id` and a concise `reason` (or `set_row_confidence` to mark
  unrecoverable noise `excluded`). Do not reuse stale previews.
  If data changed, reread and reassess. Use `allow_manual=true` only when
  explicitly authorized to replace protected manual/reviewed edits. Avoid
  broad sync unless all affected rows have been checked.
- Each write invalidates the peptide scan version. Refresh affected rows
  before another preview, especially after editing controls. If the
  result regresses, undo that complete AI edit with `undo_or_reset` and
  `action="undo_last_override"` and verify restoration. Stop on conflicts.
- Report counts, actual before/after changes, remaining uncertainty and
  excluded rows. Preserve Reviewed status unless explicitly instructed.
  Run PFNet or export HXMS only when requested. Compare like-for-like
  inference settings, eligible counts and mean AE before interpreting changes.
