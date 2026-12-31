export const chapters = [
  { start: 0, name: "Explore spectra" },
  { start: 6, name: "Mask peaks" },
  { start: 15, name: "Uptake grid" },
  { start: 21, name: "PFNet overlay" },
  { start: 36, name: "Structure painting" },
  { start: 56, name: "Agent QC" },
];
export const duration = 91;
export const closing = 87.55;
export function caption(t) {
  if (t < 3) return "Select a peptide in the EEHEE_rd4_087 project.";
  if (t < 6) return "Filter by state to inspect the NP spectra.";
  if (t < 8.7)
    return "Inspect the unmasked fit for 1–7 GSHMTQV (+2) at NP 105s.";
  if (t < 12.3)
    return "Mask the three isolated peaks outside the fitted envelope.";
  if (t < 15) return "R² improves from 0.276 to 0.996. Uptake stays at 1.08 D.";
  if (t < 18) return "Compare EEHEE_rd4_087 uptake across 16 peptides.";
  if (t < 21) return "Switch from deuterons to percent uptake.";
  if (t < 23.8) return "Open PFNet and turn on the saved predictions.";
  if (t < 28.2)
    return "The dashed purple curves show predicted uptake across the grid.";
  if (t < 31)
    return "NP 1074s · Compare the predicted envelope in purple with the observed peaks.";
  if (t < 33.4) return "NP 10073s · Follow the envelope as uptake increases.";
  if (t < 36) return "NP 40071s · Compare the same peptide at a later time.";
  if (t < 41.2)
    return "Map 15–28 TFSNPEEAKKFADE (+3) onto the EEHEE_rd4_087 structure.";
  if (t < 43) return "Color each residue by peptide coverage.";
  if (t < 46.5) return "Map deuterium uptake at AP 1574s.";
  if (t < 49.6) return "Advance to AP 5073s to see how uptake changes.";
  if (t < 53)
    return "Map residue-level ΔG from a separate EEHEE_rd4_087 PFNet analysis.";
  if (t < 56) return "Switch to PFNet confidence for the same residues.";
  if (t < 58) return "Open MCP to connect an AI assistant.";
  if (t < 60.5) return "Connect Codex with the QC skill enabled.";
  if (t < 63) return "Restart your agent session to load the new tools.";
  if (t < 71)
    return "Ask Codex to check the weakest fit and save an RT correction.";
  if (t < 74)
    return "Follow 13–24 TYTFSNPEEAKK (+2) from the reference to Apo 100s.";
  if (t < 74.85) return "Apo 100s has the weakest fit. R² is 0.662.";
  if (t < 76.6) return "Codex inspects the two peaks at Apo 100s.";
  if (t < 78.7)
    return "Codex moves the right edge to 5.30 min to exclude the later peak.";
  if (t < 82)
    return "Codex saves the new window. R² rises from 0.662 to 0.952 without masking peaks.";
  if (t < 85.8) return "Open Edit History.";
  if (t < closing) return "Check the saved RT and R² changes in Agent history.";
  return "EEHEE_rd4_087 · Residue-level PFNet ΔG";
}
