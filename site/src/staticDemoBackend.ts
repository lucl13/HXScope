import type {
  ConfidenceLevel,
  EnvelopeData,
  FitMode,
  MeasurementResult,
  PeptideDetailResponse,
  PreviewEvaluateResponse,
  ProjectSummary,
  RawUptakePoint,
  RawUptakeSummary,
  RowPatchResponse,
  TimepointRowData,
  UptakeGridPeptide,
  UptakeGridResponse,
} from "../../frontend/src/types";

export interface StaticDemoBundle {
  schema_version: number;
  project: ProjectSummary;
  uptake_grid: UptakeGridResponse;
  peptides: Record<string, PeptideDetailResponse>;
  natural_dists: Record<string, number[]>;
}

const MAX_UNDO = 40;

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function weightedCentroid(mzs: number[], ints: number[], maskSet?: Set<number>): number {
  let num = 0;
  let den = 0;
  for (let i = 0; i < mzs.length; i++) {
    if (maskSet?.has(i)) continue;
    const v = Math.max(0, ints[i] ?? 0);
    num += mzs[i] * v;
    den += v;
  }
  return den > 0 ? num / den : mzs[0] ?? 0;
}

function convolve(a: number[], b: number[], outLen: number): number[] {
  const out = new Array<number>(outLen).fill(0);
  for (let i = 0; i < a.length; i++) {
    const ai = a[i];
    if (ai === 0) continue;
    for (let j = 0; j < b.length && i + j < outLen; j++) {
      out[i + j] += ai * b[j];
    }
  }
  return out;
}

function binomialPmf(n: number, p: number): number[] {
  const count = Math.max(0, Math.round(n));
  const prob = Math.min(1, Math.max(0, p));
  const dp = new Array<number>(count + 1).fill(0);
  dp[0] = 1;
  const q = 1 - prob;
  for (let step = 0; step < count; step++) {
    for (let k = step + 1; k >= 1; k--) {
      dp[k] = dp[k] * q + dp[k - 1] * prob;
    }
    dp[0] *= q;
  }
  return dp;
}

function fitScaleAndSse(
  obs: number[],
  template: number[],
  maskSet: Set<number>,
): { scale: number; sse: number } {
  let num = 0;
  let den = 0;
  for (let i = 0; i < obs.length; i++) {
    if (maskSet.has(i)) continue;
    const t = template[i] ?? 0;
    const y = Math.max(0, obs[i] ?? 0);
    num += y * t;
    den += t * t;
  }
  const scale = den > 1e-18 ? Math.max(0, num / den) : 0;
  let sse = 0;
  for (let i = 0; i < obs.length; i++) {
    if (maskSet.has(i)) continue;
    const diff = Math.max(0, obs[i] ?? 0) - scale * (template[i] ?? 0);
    sse += diff * diff;
  }
  return { scale, sse };
}

function computeFitQuality(
  obs: number[],
  fit: number[],
  maskSet: Set<number>,
): { r2: number; cosine: number } {
  const ys: number[] = [];
  const fs: number[] = [];
  for (let i = 0; i < obs.length; i++) {
    if (maskSet.has(i)) continue;
    ys.push(Math.max(0, obs[i] ?? 0));
    fs.push(Math.max(0, fit[i] ?? 0));
  }
  if (ys.length === 0) return { r2: 0, cosine: 0 };
  const mean = ys.reduce((acc, v) => acc + v, 0) / ys.length;
  let ssRes = 0;
  let ssTot = 0;
  let dot = 0;
  let normY = 0;
  let normF = 0;
  for (let i = 0; i < ys.length; i++) {
    const d = ys[i] - fs[i];
    ssRes += d * d;
    const dy = ys[i] - mean;
    ssTot += dy * dy;
    dot += ys[i] * fs[i];
    normY += ys[i] * ys[i];
    normF += fs[i] * fs[i];
  }
  const r2 = ssTot > 1e-12 ? Math.max(0, Math.min(1, 1 - ssRes / ssTot)) : 1;
  const cosine =
    normY > 1e-12 && normF > 1e-12
      ? Math.max(0, Math.min(1, dot / Math.sqrt(normY * normF)))
      : 0;
  return { r2, cosine };
}

function fitUnimodal(
  obs: number[],
  p0: number[],
  maxD: number,
  maskSet: Set<number>,
): { fitted: number[]; p: number } {
  const n = obs.length;
  const evalP = (p: number) => {
    const tmpl = convolve(p0, binomialPmf(maxD, p), n);
    const { scale, sse } = fitScaleAndSse(obs, tmpl, maskSet);
    return { p, tmpl, scale, sse };
  };

  let best = evalP(0);
  const steps = 28;
  for (let i = 1; i <= steps; i++) {
    const cand = evalP(i / steps);
    if (cand.sse < best.sse) best = cand;
  }

  let lo = Math.max(0, best.p - 1 / steps);
  let hi = Math.min(1, best.p + 1 / steps);
  const phi = (Math.sqrt(5) - 1) / 2;
  let c = hi - phi * (hi - lo);
  let d = lo + phi * (hi - lo);
  let fc = evalP(c);
  let fd = evalP(d);
  for (let iter = 0; iter < 18; iter++) {
    if (fc.sse < fd.sse) {
      hi = d;
      d = c;
      fd = fc;
      c = hi - phi * (hi - lo);
      fc = evalP(c);
    } else {
      lo = c;
      c = d;
      fc = fd;
      d = lo + phi * (hi - lo);
      fd = evalP(d);
    }
  }
  const finalBest = fc.sse < fd.sse ? fc : fd;
  return {
    fitted: finalBest.tmpl.map((v) => v * finalBest.scale),
    p: finalBest.p,
  };
}

function fitBimodal(
  obs: number[],
  p0: number[],
  maxD: number,
  maskSet: Set<number>,
): { fitted: number[]; lowD: number; highD: number; highFrac: number } {
  const n = obs.length;
  const grid = [0.02, 0.1, 0.2, 0.32, 0.45, 0.6, 0.75, 0.9];
  const bases = grid.map((p) => convolve(p0, binomialPmf(maxD, p), n));

  let bestSse = Infinity;
  let bestP1 = 0.1;
  let bestP2 = 0.6;
  let bestW = 0.5;
  let bestFitted = new Array<number>(n).fill(0);

  for (let i = 0; i < grid.length; i++) {
    for (let j = i + 1; j < grid.length; j++) {
      const b1 = bases[i];
      const b2 = bases[j];
      for (const w of [0.2, 0.35, 0.5, 0.65, 0.8]) {
        const tmpl = new Array<number>(n);
        for (let k = 0; k < n; k++) {
          tmpl[k] = (1 - w) * b1[k] + w * b2[k];
        }
        const { scale, sse } = fitScaleAndSse(obs, tmpl, maskSet);
        if (sse < bestSse) {
          bestSse = sse;
          bestP1 = grid[i];
          bestP2 = grid[j];
          bestW = w;
          bestFitted = tmpl.map((v) => v * scale);
        }
      }
    }
  }

  return {
    fitted: bestFitted,
    lowD: bestP1 * maxD,
    highD: bestP2 * maxD,
    highFrac: bestW,
  };
}

function fitNnls(
  obs: number[],
  p0: number[],
  maxD: number,
  maskSet: Set<number>,
): number[] {
  const n = obs.length;
  const cols = Math.min(n, Math.max(1, maxD + 1));
  const basis: number[][] = [];
  for (let d = 0; d < cols; d++) {
    const col = new Array<number>(n).fill(0);
    for (let k = 0; k < p0.length && d + k < n; k++) {
      col[d + k] = p0[k];
    }
    basis.push(col);
  }

  const weights = new Array<number>(cols).fill(0);
  const residual = obs.map((v, i) => (maskSet.has(i) ? 0 : Math.max(0, v)));
  const colNorms = basis.map((col) => {
    let s = 0;
    for (let i = 0; i < n; i++) {
      if (!maskSet.has(i)) s += col[i] * col[i];
    }
    return s;
  });

  for (let iter = 0; iter < 50; iter++) {
    for (let c = 0; c < cols; c++) {
      const denom = colNorms[c];
      if (denom <= 1e-18) continue;
      const col = basis[c];
      let dot = 0;
      for (let i = 0; i < n; i++) {
        if (!maskSet.has(i)) dot += col[i] * residual[i];
      }
      const nextW = Math.max(0, weights[c] + dot / denom);
      const delta = nextW - weights[c];
      if (Math.abs(delta) > 1e-12) {
        weights[c] = nextW;
        for (let i = 0; i < n; i++) {
          if (!maskSet.has(i)) residual[i] -= delta * col[i];
        }
      }
    }
  }

  const fitted = new Array<number>(n).fill(0);
  for (let c = 0; c < cols; c++) {
    if (weights[c] <= 0) continue;
    for (let i = 0; i < n; i++) {
      fitted[i] += weights[c] * basis[c][i];
    }
  }
  return fitted;
}

function maxExchangeableForSeq(sequence: string, ntermFastExchange: number): number {
  const k = Math.max(0, Math.min(2, Math.round(ntermFastExchange)));
  const tail = sequence.slice(k);
  let prolines = 0;
  for (let i = 0; i < tail.length; i++) {
    if (tail[i].toUpperCase() === "P") prolines += 1;
  }
  return Math.max(1, tail.length - prolines);
}

function derivePeptideQc(rows: TimepointRowData[]): ConfidenceLevel {
  const deutRows = rows.filter((r) => r.file.role === "deuterated");
  const pool = deutRows.length > 0 ? deutRows : rows;
  if (pool.length === 0) return "low";
  const active = pool.filter((r) => r.measurement.confidence !== "excluded");
  if (active.length === 0) return "excluded";
  const nHigh = active.filter((r) => r.measurement.confidence === "high").length;
  const nGood = active.filter(
    (r) => r.measurement.confidence === "high" || r.measurement.confidence === "medium",
  ).length;
  if (nHigh / active.length >= 0.7 && active.length / pool.length >= 0.5) return "high";
  if (nGood / active.length >= 0.5) return "medium";
  return "low";
}

function recomputeSummaries(points: RawUptakePoint[]): RawUptakeSummary[] {
  const grouped = new Map<string, RawUptakePoint[]>();
  for (const pt of points) {
    if (pt.role !== "deuterated" || pt.confidence === "excluded") continue;
    if (pt.uptake_da === null || !Number.isFinite(pt.uptake_da)) continue;
    const key = `${pt.state}::${pt.timepoint_sec}`;
    const list = grouped.get(key);
    if (list) list.push(pt);
    else grouped.set(key, [pt]);
  }
  const out: RawUptakeSummary[] = [];
  for (const list of grouped.values()) {
    const first = list[0];
    const das = list.map((p) => p.uptake_da as number);
    const meanDa = das.reduce((a, b) => a + b, 0) / das.length;
    const sdDa =
      das.length > 1
        ? Math.sqrt(das.reduce((a, v) => a + (v - meanDa) ** 2, 0) / (das.length - 1))
        : 0;
    const pcts = list
      .map((p) => p.uptake_pct)
      .filter((v): v is number => v !== null && Number.isFinite(v));
    const meanPct = pcts.length > 0 ? pcts.reduce((a, b) => a + b, 0) / pcts.length : null;
    const sdPct =
      pcts.length > 1 && meanPct !== null
        ? Math.sqrt(pcts.reduce((a, v) => a + (v - meanPct) ** 2, 0) / (pcts.length - 1))
        : pcts.length === 1
          ? 0
          : null;
    out.push({
      state: first.state,
      timepoint_sec: first.timepoint_sec,
      n_replicates: das.length,
      mean_da: meanDa,
      sd_da: sdDa,
      mean_pct: meanPct,
      sd_pct: sdPct,
    });
  }
  out.sort((a, b) => a.state.localeCompare(b.state) || a.timepoint_sec - b.timepoint_sec);
  return out;
}

export class StaticDemoBackend {
  private project: ProjectSummary;
  private grid: UptakeGridResponse;
  private peptides: Map<number, PeptideDetailResponse>;
  private initialPeptides: Map<number, PeptideDetailResponse>;
  private naturalDists: Map<number, number[]>;
  private undoStacks: Map<number, PeptideDetailResponse[]>;
  private onNotice?: (message: string) => void;

  constructor(bundle: StaticDemoBundle, onNotice?: (message: string) => void) {
    this.project = clone(bundle.project);
    this.grid = clone(bundle.uptake_grid);
    this.peptides = new Map();
    this.initialPeptides = new Map();
    this.naturalDists = new Map();
    this.undoStacks = new Map();
    this.onNotice = onNotice;

    for (const [k, dist] of Object.entries(bundle.natural_dists || {})) {
      this.naturalDists.set(Number(k), dist);
    }

    for (const [k, rawDetail] of Object.entries(bundle.peptides)) {
      const pid = Number(k);
      const detail = clone(rawDetail);
      // Restore deduplicated reference XIC traces from matching reference_group
      const refXicByGroup = new Map<string, { rts: number[]; intensities: number[] }>();
      for (const row of detail.rows) {
        if (row.file.role === "reference" && row.xic.rts.length > 0) {
          refXicByGroup.set(row.file.reference_group, {
            rts: row.xic.rts,
            intensities: row.xic.intensities,
          });
        }
      }
      const fallbackRef = refXicByGroup.values().next().value;
      for (const row of detail.rows) {
        if (row.file.role !== "reference" && row.xic.ref_rts.length === 0) {
          const ref = refXicByGroup.get(row.file.reference_group) ?? fallbackRef;
          if (ref) {
            row.xic.ref_rts = [...ref.rts];
            row.xic.ref_intensities = [...ref.intensities];
          }
        }
      }
      this.peptides.set(pid, detail);
      this.initialPeptides.set(pid, clone(detail));
      this.undoStacks.set(pid, []);
    }
  }

  private pushUndo(pid: number): void {
    const cur = this.peptides.get(pid);
    if (!cur) return;
    const stack = this.undoStacks.get(pid) ?? [];
    stack.push(clone(cur));
    if (stack.length > MAX_UNDO) stack.shift();
    this.undoStacks.set(pid, stack);
  }

  private recomputeGlobalCounts(): Record<string, number> {
    const counts: Record<string, number> = {
      high: 0,
      medium: 0,
      low: 0,
      excluded: 0,
    };
    let reviewedCount = 0;
    for (const detail of this.peptides.values()) {
      if (detail.reviewed) reviewedCount += 1;
      for (const row of detail.rows) {
        counts[row.measurement.confidence] = (counts[row.measurement.confidence] ?? 0) + 1;
      }
    }
    this.project.confidence_counts = counts;
    this.project.reviewed_count = reviewedCount;
    return counts;
  }

  private recalculateUptake(
    detail: PeptideDetailResponse,
    opts: {
      recalcAllDa?: boolean;
      recalcDaFileIds?: Set<number>;
      recalcRefGroups?: Set<string>;
      recalcAllPct?: boolean;
    } = {},
  ): void {
    const charge = detail.peptide.charge;
    const maxD = detail.peptide.max_exchangeable;
    const d2o = this.project.config?.d2o_fraction ?? detail.config.d2o_fraction ?? 0.863;
    detail.config.d2o_fraction = d2o;

    // Reference centroid per reference_group: preserve existing row.ref_centroid_mz
    // unless that group's reference row was explicitly edited.
    const refCentroidByGroup = new Map<string, number>();
    const refApexByGroup = new Map<string, number | null>();
    for (const row of detail.rows) {
      if (row.file.role === "reference") {
        const groupEdited = opts.recalcRefGroups?.has(row.file.reference_group);
        const c = groupEdited
          ? row.measurement.fit_mode === "centroid"
            ? row.measurement.observed_centroid_mz
            : row.measurement.fitted_centroid_mz || row.measurement.observed_centroid_mz
          : row.ref_centroid_mz || row.measurement.observed_centroid_mz;
        if (c > 0) {
          refCentroidByGroup.set(row.file.reference_group, c);
          refApexByGroup.set(row.file.reference_group, row.measurement.apex_rt_min);
        }
      }
    }
    const defaultRefCentroid =
      refCentroidByGroup.values().next().value ??
      detail.ref_centroid_mz ??
      detail.peptide.natural_centroid_mz;
    if (opts.recalcRefGroups && opts.recalcRefGroups.size > 0) {
      detail.ref_centroid_mz = defaultRefCentroid;
    }

    const fdByGroup = new Map<string, number>();
    const validFds: number[] = [];
    for (const row of detail.rows) {
      const groupEdited = Boolean(opts.recalcRefGroups?.has(row.file.reference_group));
      const rowEdited = Boolean(opts.recalcDaFileIds?.has(row.file.file_id));
      const refC = groupEdited
        ? refCentroidByGroup.get(row.file.reference_group) ?? defaultRefCentroid
        : row.ref_centroid_mz ??
          refCentroidByGroup.get(row.file.reference_group) ??
          defaultRefCentroid;
      if (groupEdited) {
        row.ref_centroid_mz = refC;
        if (refApexByGroup.has(row.file.reference_group)) {
          row.ref_apex_rt = refApexByGroup.get(row.file.reference_group) ?? null;
        }
      }

      if (row.file.role === "reference") {
        if (opts.recalcAllDa || groupEdited || rowEdited) {
          row.measurement.uptake_da = 0;
          row.measurement.uptake_pct = 0;
        }
      } else if (row.file.role === "fully_deuterated") {
        if (opts.recalcAllDa || groupEdited || rowEdited) {
          const c =
            row.measurement.fit_mode === "centroid"
              ? row.measurement.observed_centroid_mz
              : row.measurement.fitted_centroid_mz || row.measurement.observed_centroid_mz;
          row.measurement.uptake_da = (c - refC) * charge;
        }
        if (opts.recalcAllDa || opts.recalcAllPct || groupEdited || rowEdited) {
          const da = row.measurement.uptake_da;
          row.measurement.uptake_pct =
            da !== null && maxD * d2o > 0 ? (da / (maxD * d2o)) * 100 : null;
        }
        if (
          row.measurement.confidence !== "excluded" &&
          row.measurement.uptake_da !== null &&
          row.measurement.uptake_da > 0
        ) {
          fdByGroup.set(row.file.reference_group, row.measurement.uptake_da);
          validFds.push(row.measurement.uptake_da);
        }
      }
    }

    const meanFdDa =
      validFds.length > 0
        ? validFds.reduce((a, b) => a + b, 0) / validFds.length
        : null;
    detail.fd_uptake_da = meanFdDa;
    detail.fd_uptake_pct =
      meanFdDa !== null && maxD * d2o > 0 ? (meanFdDa / (maxD * d2o)) * 100 : null;

    for (const row of detail.rows) {
      if (row.file.role !== "deuterated") continue;
      const groupEdited = Boolean(opts.recalcRefGroups?.has(row.file.reference_group));
      const rowEdited = Boolean(opts.recalcDaFileIds?.has(row.file.file_id));
      const refC =
        row.ref_centroid_mz ??
        refCentroidByGroup.get(row.file.reference_group) ??
        defaultRefCentroid;

      if (opts.recalcAllDa || groupEdited || rowEdited) {
        const c =
          row.measurement.fit_mode === "centroid"
            ? row.measurement.observed_centroid_mz
            : row.measurement.fitted_centroid_mz || row.measurement.observed_centroid_mz;
        row.measurement.uptake_da = (c - refC) * charge;
      }
      if (opts.recalcAllDa || opts.recalcAllPct || groupEdited || rowEdited) {
        const da = row.measurement.uptake_da;
        if (da !== null) {
          const fdDa = fdByGroup.get(row.file.reference_group) ?? meanFdDa;
          row.measurement.uptake_pct =
            fdDa !== null && fdDa > 0
              ? (da / fdDa) * 100
              : maxD * d2o > 0
                ? (da / (maxD * d2o)) * 100
                : null;
        }
      }
    }
  }

  private syncPeptideDerivedState(
    detail: PeptideDetailResponse,
    recalcOpts?: {
      recalcAllDa?: boolean;
      recalcDaFileIds?: Set<number>;
      recalcRefGroups?: Set<string>;
      recalcAllPct?: boolean;
      refreshPfnet?: boolean;
    },
  ): void {
    const pid = detail.peptide.peptide_id;
    const maxD = detail.peptide.max_exchangeable;
    const d2o = this.project.config?.d2o_fraction ?? detail.config.d2o_fraction ?? 0.863;
    detail.config.d2o_fraction = d2o;

    if (recalcOpts) {
      this.recalculateUptake(detail, recalcOpts);
    }

    // Refresh PFNet discrepancy metrics when requested
    if (recalcOpts?.refreshPfnet) {
      const pfnetAes: number[] = [];
      for (const row of detail.rows) {
        const pf = row.envelope.pfnet;
        if (pf && pf.normalized.length === row.envelope.observed_intensities.length) {
          const maskSet = new Set<number>(row.measurement.masked_channels);
          let obsTotal = 0;
          const cleanObs = row.envelope.observed_intensities.map((v, idx) => {
            const val = maskSet.has(idx) ? 0 : Math.max(0, v);
            obsTotal += val;
            return val;
          });
          if (obsTotal <= 0) {
            obsTotal = row.envelope.observed_intensities.reduce(
              (acc, v) => acc + Math.max(0, v),
              0,
            );
          }
          pf.intensities = pf.normalized.map((p) => p * obsTotal);
          if (obsTotal > 0) {
            let ae = 0;
            for (let i = 0; i < pf.normalized.length; i++) {
              ae += Math.abs(pf.normalized[i] - cleanObs[i] / obsTotal);
            }
            pf.ae = ae;
            if (row.file.role === "deuterated" && row.measurement.confidence !== "excluded") {
              pfnetAes.push(ae);
            }
          }
          pf.delta_d =
            row.measurement.uptake_da !== null
              ? row.measurement.uptake_da - pf.uptake_da
              : null;
        }
      }
      if (pfnetAes.length > 0) {
        detail.pfnet_mean_ae = pfnetAes.reduce((a, b) => a + b, 0) / pfnetAes.length;
        detail.pfnet_max_ae = Math.max(...pfnetAes);
      }
    }

    // 4. Rebuild raw_uptake points & summaries
    const points: RawUptakePoint[] = detail.rows.map((r) => ({
      file_id: r.file.file_id,
      file_name: r.file.name,
      state: r.file.state,
      timepoint_sec: r.file.timepoint_sec,
      replicate: r.file.replicate,
      role: r.file.role,
      uptake_da: r.measurement.uptake_da,
      uptake_pct: r.measurement.uptake_pct,
      confidence: r.measurement.confidence,
      is_manual: r.measurement.is_manual,
      r2: r.measurement.r2,
    }));
    detail.raw_uptake.points = points;
    detail.raw_uptake.summaries = recomputeSummaries(points);

    // 5. Recompute peptide_qc (if auto) & global confidence counts
    if (!detail.peptide_qc_manual) {
      detail.peptide_qc = derivePeptideQc(detail.rows);
    }
    detail.can_undo = (this.undoStacks.get(pid)?.length ?? 0) > 0;
    const counts = this.recomputeGlobalCounts();
    detail.confidence_counts = { ...counts };

    // 6. Sync project sidebar summary & Uptake Grid entry
    if (this.project.peptides) {
      const idx = this.project.peptides.findIndex((p) => p.peptide_id === pid);
      if (idx >= 0) {
        this.project.peptides[idx] = {
          ...this.project.peptides[idx],
          max_exchangeable: maxD,
          peptide_qc: detail.peptide_qc,
          peptide_qc_manual: detail.peptide_qc_manual,
          reviewed: detail.reviewed,
          pfnet_mean_ae: detail.pfnet_mean_ae,
          pfnet_max_ae: detail.pfnet_max_ae,
          statuses: detail.rows.map((r) => ({
            file_id: r.file.file_id,
            label: r.label,
            role: r.file.role,
            timepoint_sec: r.file.timepoint_sec,
            confidence: r.measurement.confidence,
            is_manual: r.measurement.is_manual,
            r2: r.measurement.r2,
            uptake_da: r.measurement.uptake_da,
          })),
        };
      }
    }

    const gIdx = this.grid.peptides.findIndex((p) => p.peptide_id === pid);
    if (gIdx >= 0) {
      const prevGrid: UptakeGridPeptide = this.grid.peptides[gIdx];
      this.grid.d2o_fraction = d2o;
      this.grid.peptides[gIdx] = {
        ...prevGrid,
        max_exchangeable: maxD,
        peptide_qc: detail.peptide_qc,
        peptide_qc_manual: detail.peptide_qc_manual,
        reviewed: detail.reviewed,
        pfnet_mean_ae: detail.pfnet_mean_ae,
        pfnet_max_ae: detail.pfnet_max_ae,
        fd_uptake_da: detail.fd_uptake_da,
        fd_uptake_pct: detail.fd_uptake_pct,
        points: detail.rows
          .filter((r) => r.file.role === "deuterated")
          .map((r) => ({
            file_id: r.file.file_id,
            state: r.file.state,
            timepoint_sec: r.file.timepoint_sec,
            replicate: r.file.replicate,
            uptake_da: r.measurement.uptake_da,
            uptake_pct: r.measurement.uptake_pct,
            confidence: r.measurement.confidence,
            is_manual: r.measurement.is_manual,
            r2: r.measurement.r2,
          })),
      };
    }
  }

  private refitRow(
    detail: PeptideDetailResponse,
    row: TimepointRowData,
    fitMode: FitMode,
    maskedChannels: number[],
  ): void {
    const pid = detail.peptide.peptide_id;
    const p0 = this.naturalDists.get(pid) ?? [1];
    const mzs = row.envelope.isotope_mzs;
    const obs = row.envelope.observed_intensities;
    const cleanMask = Array.from(
      new Set(maskedChannels.filter((c) => Number.isInteger(c) && c >= 0 && c < mzs.length)),
    ).sort((a, b) => a - b);
    const maskSet = new Set<number>(cleanMask);
    const maxD = detail.peptide.max_exchangeable;

    const obsCentroid = weightedCentroid(mzs, obs, maskSet);
    let fitted: number[];
    let bimodalLow: number | null = null;
    let bimodalHigh: number | null = null;
    let bimodalFrac: number | null = null;

    if (row.file.role === "reference") {
      if (fitMode === "centroid") {
        fitted = obs.map((v, i) => (maskSet.has(i) ? 0 : Math.max(0, v)));
      } else {
        const tmpl = mzs.map((_, i) => p0[i] ?? 0);
        const { scale } = fitScaleAndSse(obs, tmpl, maskSet);
        fitted = tmpl.map((v) => v * scale);
      }
    } else if (fitMode === "centroid") {
      fitted = obs.map((v, i) => (maskSet.has(i) ? 0 : Math.max(0, v)));
    } else if (fitMode === "bimodal") {
      const bi = fitBimodal(obs, p0, maxD, maskSet);
      fitted = bi.fitted;
      bimodalLow = bi.lowD;
      bimodalHigh = bi.highD;
      bimodalFrac = bi.highFrac;
    } else if (fitMode === "nnls") {
      fitted = fitNnls(obs, p0, maxD, maskSet);
    } else {
      fitted = fitUnimodal(obs, p0, maxD, maskSet).fitted;
    }

    const fitCentroid =
      fitMode === "centroid" ? obsCentroid : weightedCentroid(mzs, fitted);
    const { r2, cosine } = computeFitQuality(obs, fitted, maskSet);
    const residuals = obs.map((v, i) => (maskSet.has(i) ? 0 : v - (fitted[i] ?? 0)));

    row.envelope = {
      ...row.envelope,
      fit_mode: fitMode,
      fitted_intensities: fitted,
      residuals,
      masked_channels: cleanMask,
      observed_centroid_mz: obsCentroid,
      fitted_centroid_mz: fitCentroid,
      r2,
      cosine,
      bimodal_low_d: bimodalLow,
      bimodal_high_d: bimodalHigh,
      bimodal_high_fraction: bimodalFrac,
    };

    row.measurement = {
      ...row.measurement,
      fit_mode: fitMode,
      masked_channels: cleanMask,
      observed_centroid_mz: obsCentroid,
      fitted_centroid_mz: fitCentroid,
      r2,
      cosine,
      is_manual: true,
    };
  }

  private buildRowPatch(
    detail: PeptideDetailResponse,
    row: TimepointRowData,
    includeEnvelope: boolean,
    includeCascade: boolean,
  ): RowPatchResponse {
    const updated: Record<string, MeasurementResult> = {};
    if (includeCascade) {
      for (const r of detail.rows) {
        updated[String(r.file.file_id)] = clone(r.measurement);
      }
    }
    return {
      patch: true,
      peptide_id: detail.peptide.peptide_id,
      file_id: row.file.file_id,
      measurement: clone(row.measurement),
      envelope: includeEnvelope ? clone(row.envelope) : null,
      updated_measurements: includeCascade ? updated : undefined,
      reference_group: row.file.reference_group,
      group_ref_centroid_mz: row.ref_centroid_mz ?? detail.ref_centroid_mz,
      group_ref_apex_rt: row.ref_apex_rt ?? detail.ref_apex_rt,
      fd_uptake_da: detail.fd_uptake_da,
      fd_uptake_pct: detail.fd_uptake_pct,
      raw_uptake: clone(detail.raw_uptake),
      peptide_qc: detail.peptide_qc,
      peptide_qc_manual: detail.peptide_qc_manual,
      reviewed: detail.reviewed,
      can_undo: detail.can_undo,
      pfnet_mean_ae: detail.pfnet_mean_ae,
      pfnet_max_ae: detail.pfnet_max_ae,
      confidence_counts: { ...detail.confidence_counts },
    } as RowPatchResponse;
  }

  public async handleRequest(
    path: string,
    method: string,
    body?: Record<string, unknown>,
  ): Promise<{ status: number; data: unknown }> {
    const cleanPath = path.split("?")[0];

    if (method === "GET" && cleanPath === "/api/project") {
      return { status: 200, data: clone(this.project) };
    }

    if (method === "GET" && cleanPath === "/api/uptake-grid") {
      return { status: 200, data: clone(this.grid) };
    }

    const pepMatch = cleanPath.match(/^\/api\/peptides\/(\d+)$/);
    if (method === "GET" && pepMatch) {
      const pid = Number(pepMatch[1]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      return { status: 200, data: clone(detail) };
    }

    const evalMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/files\/(\d+)\/evaluate$/);
    if (method === "POST" && evalMatch) {
      const pid = Number(evalMatch[1]);
      const fid = Number(evalMatch[2]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      const row = detail.rows.find((r) => r.file.file_id === fid);
      if (!row) return { status: 404, data: { detail: "Row not found" } };

      const commit = Boolean(body?.commit);
      const fastPatch = Boolean(body?.fast_patch);
      const fitMode = (body?.fit_mode as FitMode | undefined) ?? row.measurement.fit_mode;
      const masked = Array.isArray(body?.masked_channels)
        ? (body.masked_channels as number[])
        : row.measurement.masked_channels;
      const reqStart = Number(body?.rt_start_min ?? row.measurement.rt_start_min);
      const reqEnd = Number(body?.rt_end_min ?? row.measurement.rt_end_min);
      const rtChanged =
        Math.abs(reqStart - row.measurement.rt_start_min) > 1e-4 ||
        Math.abs(reqEnd - row.measurement.rt_end_min) > 1e-4;

      if (!commit) {
        const preview: PreviewEvaluateResponse = {
          preview: true,
          file_id: fid,
          measurement: clone(row.measurement),
          envelope: clone(row.envelope),
          raw_uptake: clone(detail.raw_uptake),
        };
        return { status: 200, data: preview };
      }

      if (rtChanged) {
        this.onNotice?.(
          "Browser demo uses pre-extracted MS1 envelopes. Run `pip install hxscope` locally for live RT window re-deconvolution.",
        );
      }

      const maskChanged =
        masked.length !== row.measurement.masked_channels.length ||
        masked.some((v, idx) => v !== row.measurement.masked_channels[idx]);
      const modeChanged = fitMode !== row.measurement.fit_mode;
      const confOverride = body?.confidence_override as ConfidenceLevel | null | undefined;

      if (maskChanged || modeChanged || confOverride) {
        this.pushUndo(pid);
        if (maskChanged || modeChanged) {
          this.refitRow(detail, row, fitMode, masked);
        }
        if (confOverride) {
          row.measurement.confidence = confOverride;
          row.measurement.is_manual = true;
        }
        this.syncPeptideDerivedState(detail, {
          recalcDaFileIds: new Set([fid]),
          recalcRefGroups:
            row.file.role === "reference"
              ? new Set([row.file.reference_group])
              : undefined,
          recalcAllPct: row.file.role === "fully_deuterated",
          refreshPfnet: true,
        });
      }

      if (fastPatch) {
        const isGroupDriver =
          row.file.role === "reference" || row.file.role === "fully_deuterated";
        return {
          status: 200,
          data: this.buildRowPatch(detail, row, true, isGroupDriver),
        };
      }
      return { status: 200, data: clone(detail) };
    }

    const confMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/files\/(\d+)\/confidence$/);
    if (method === "POST" && confMatch) {
      const pid = Number(confMatch[1]);
      const fid = Number(confMatch[2]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      const row = detail.rows.find((r) => r.file.file_id === fid);
      if (!row) return { status: 404, data: { detail: "Row not found" } };
      const conf = body?.confidence as ConfidenceLevel;
      const fastPatch = Boolean(body?.fast_patch);

      this.pushUndo(pid);
      row.measurement.confidence = conf;
      row.measurement.is_manual = true;
      this.syncPeptideDerivedState(
        detail,
        row.file.role === "fully_deuterated"
          ? { recalcAllPct: true }
          : undefined,
      );

      if (fastPatch) {
        return {
          status: 200,
          data: this.buildRowPatch(detail, row, false, row.file.role === "fully_deuterated"),
        };
      }
      return { status: 200, data: clone(detail) };
    }

    const rowResetMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/files\/(\d+)\/reset$/);
    if (method === "POST" && rowResetMatch) {
      const pid = Number(rowResetMatch[1]);
      const fid = Number(rowResetMatch[2]);
      const detail = this.peptides.get(pid);
      const initial = this.initialPeptides.get(pid);
      if (!detail || !initial) return { status: 404, data: { detail: "Peptide not found" } };
      const rowIdx = detail.rows.findIndex((r) => r.file.file_id === fid);
      const initRow = initial.rows.find((r) => r.file.file_id === fid);
      if (rowIdx < 0 || !initRow) return { status: 404, data: { detail: "Row not found" } };

      this.pushUndo(pid);
      detail.rows[rowIdx] = clone(initRow);
      this.syncPeptideDerivedState(
        detail,
        initRow.file.role === "reference"
          ? { recalcRefGroups: new Set([initRow.file.reference_group]), refreshPfnet: true }
          : initRow.file.role === "fully_deuterated"
            ? { recalcAllPct: true }
            : undefined,
      );
      return { status: 200, data: clone(detail) };
    }

    const pepResetMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/reset$/);
    if (method === "POST" && pepResetMatch) {
      const pid = Number(pepResetMatch[1]);
      const initial = this.initialPeptides.get(pid);
      if (!initial) return { status: 404, data: { detail: "Peptide not found" } };

      this.pushUndo(pid);
      const restored = clone(initial);
      this.peptides.set(pid, restored);
      this.syncPeptideDerivedState(restored);
      return { status: 200, data: clone(restored) };
    }

    const undoMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/undo$/);
    if (method === "POST" && undoMatch) {
      const pid = Number(undoMatch[1]);
      const stack = this.undoStacks.get(pid) ?? [];
      const prev = stack.pop();
      if (prev) {
        this.peptides.set(pid, prev);
        this.syncPeptideDerivedState(prev);
        return { status: 200, data: clone(prev) };
      }
      const cur = this.peptides.get(pid);
      if (!cur) return { status: 404, data: { detail: "Peptide not found" } };
      return { status: 200, data: clone(cur) };
    }

    const reviewedMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/reviewed$/);
    if (method === "POST" && reviewedMatch) {
      const pid = Number(reviewedMatch[1]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      detail.reviewed = Boolean(body?.reviewed);
      this.syncPeptideDerivedState(detail);
      return { status: 200, data: clone(detail) };
    }

    const qcMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/qc$/);
    if (method === "POST" && qcMatch) {
      const pid = Number(qcMatch[1]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      const conf = (body?.confidence ?? null) as ConfidenceLevel | null;
      if (conf === null) {
        detail.peptide_qc_manual = false;
        detail.peptide.qc_status = null;
      } else {
        detail.peptide_qc_manual = true;
        detail.peptide_qc = conf;
        detail.peptide.qc_status = conf;
      }
      this.syncPeptideDerivedState(detail);
      return { status: 200, data: clone(detail) };
    }

    const syncMaskMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/sync-mask$/);
    if (method === "POST" && syncMaskMatch) {
      const pid = Number(syncMaskMatch[1]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      const masked = Array.isArray(body?.masked_channels)
        ? (body.masked_channels as number[])
        : [];
      const refGroup = (body?.reference_group as string | null | undefined) ?? null;
      const includeRef = Boolean(body?.include_reference);

      this.pushUndo(pid);
      const editedIds = new Set<number>();
      const editedRefGroups = new Set<string>();
      let touchedFd = false;
      for (const row of detail.rows) {
        if (refGroup && row.file.reference_group !== refGroup) continue;
        if (!includeRef && row.file.role === "reference") continue;
        this.refitRow(detail, row, row.measurement.fit_mode, masked);
        editedIds.add(row.file.file_id);
        if (row.file.role === "reference") editedRefGroups.add(row.file.reference_group);
        if (row.file.role === "fully_deuterated") touchedFd = true;
      }
      this.syncPeptideDerivedState(detail, {
        recalcDaFileIds: editedIds,
        recalcRefGroups: editedRefGroups.size > 0 ? editedRefGroups : undefined,
        recalcAllPct: touchedFd,
        refreshPfnet: true,
      });
      return { status: 200, data: clone(detail) };
    }

    const syncRtMatch = cleanPath.match(/^\/api\/peptides\/(\d+)\/sync-rt$/);
    if (method === "POST" && syncRtMatch) {
      const pid = Number(syncRtMatch[1]);
      const detail = this.peptides.get(pid);
      if (!detail) return { status: 404, data: { detail: "Peptide not found" } };
      this.onNotice?.(
        "Sync RT requires raw MS1 profile slices. Run `pip install hxscope` locally for live RT window re-extraction.",
      );
      return { status: 200, data: clone(detail) };
    }

    if (method === "PUT" && cleanPath === "/api/project/settings") {
      if (typeof body?.name === "string" && body.name.trim()) {
        this.project.name = body.name.trim();
      }
      if (typeof body?.protein_name === "string") {
        this.project.protein_name = body.protein_name.trim() || null;
      }
      if (typeof body?.protein_sequence === "string") {
        this.project.protein_sequence = body.protein_sequence.trim();
      }
      if (this.project.config) {
        if (typeof body?.d2o_fraction === "number" && Number.isFinite(body.d2o_fraction)) {
          this.project.config.d2o_fraction = Math.min(1, Math.max(0.05, body.d2o_fraction));
        }
        if (typeof body?.ppm_tolerance === "number" && Number.isFinite(body.ppm_tolerance)) {
          this.project.config.ppm_tolerance = body.ppm_tolerance;
        }
        if (
          typeof body?.nterm_fast_exchange === "number" &&
          Number.isFinite(body.nterm_fast_exchange)
        ) {
          this.project.config.nterm_fast_exchange = body.nterm_fast_exchange;
        }
      }
      const nterm = this.project.config?.nterm_fast_exchange ?? 1;
      for (const detail of this.peptides.values()) {
        detail.peptide.max_exchangeable = maxExchangeableForSeq(
          detail.peptide.sequence,
          nterm,
        );
        this.syncPeptideDerivedState(detail, { recalcAllPct: true });
      }
      return { status: 200, data: clone(this.project) };
    }

    return {
      status: 403,
      data: { detail: "This action is only available in the installed HXScope app." },
    };
  }

  public exportCsv(): { filename: string; content: string; mime: string } {
    const header = [
      "peptide_id",
      "sequence",
      "charge",
      "start",
      "end",
      "state",
      "role",
      "timepoint_sec",
      "replicate",
      "file_name",
      "uptake_da",
      "uptake_pct",
      "r2",
      "confidence",
      "is_manual",
      "masked_channels",
    ];
    const lines = [header.join(",")];
    for (const detail of this.peptides.values()) {
      const p = detail.peptide;
      for (const row of detail.rows) {
        const m = row.measurement;
        lines.push(
          [
            p.peptide_id,
            p.sequence,
            p.charge,
            p.start ?? "",
            p.end ?? "",
            row.file.state,
            row.file.role,
            row.file.timepoint_sec,
            row.file.replicate,
            row.file.name,
            m.uptake_da !== null ? m.uptake_da.toFixed(4) : "",
            m.uptake_pct !== null ? m.uptake_pct.toFixed(2) : "",
            m.r2.toFixed(4),
            m.confidence,
            m.is_manual ? "true" : "false",
            `"${m.masked_channels.join(";")}"`,
          ].join(","),
        );
      }
    }
    const base = (this.project.name || "hxscope_demo").replace(/[^a-zA-Z0-9_-]+/g, "_");
    return {
      filename: `${base}_uptake.csv`,
      content: `${lines.join("\n")}\n`,
      mime: "text/csv;charset=utf-8",
    };
  }

  public exportHxms(queryString: string): { filename: string; content: string; mime: string } {
    const params = new URLSearchParams(queryString);
    const proteinName = params.get("protein_name") || this.project.protein_name || "GR1";
    const proteinState = params.get("protein_state") || "APO";
    const tempK = Number(params.get("temperature_k") || "293.15");
    const phRead = Number(params.get("ph_read") || "6.17");
    const d2oSat = Number(
      params.get("d2o_saturation") || String(this.project.config?.d2o_fraction ?? 0.863),
    );
    const includeConfs = new Set(
      (params.get("include_confidences") || "high,medium,low")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
    );
    const respectPepQc = params.get("respect_peptide_qc") !== "false";
    const envSource = params.get("envelope_source") === "fitted" ? "fitted" : "observed";

    const lines: string[] = [
      "METADATA",
      `PROTEIN_NAME ${proteinName}`,
      `PROTEIN_STATE ${proteinState}`,
      `PROTEIN_SEQUENCE ${this.project.protein_sequence || ""}`,
      `TEMPERATURE(K) ${tempK.toFixed(2)}`,
      `PH_READ ${phRead.toFixed(2)}`,
      `D2O_SATURATION ${d2oSat.toFixed(4)}`,
      "",
      "TITLE_TP START END CHARGE TIME(Sec) UPTAKE ENV",
    ];

    const formatEnv = (env: EnvelopeData): number[] => {
      const maskSet = new Set<number>(env.masked_channels);
      const raw =
        envSource === "fitted"
          ? env.fitted_intensities.map((v) => Math.max(0, v))
          : env.observed_intensities.map((v, i) => (maskSet.has(i) ? 0 : Math.max(0, v)));
      const sum = raw.reduce((a, b) => a + b, 0);
      if (sum <= 0) return raw.map(() => 0);
      return raw.map((v) => v / sum);
    };

    for (const detail of this.peptides.values()) {
      if (respectPepQc && detail.peptide_qc === "excluded") continue;
      const p = detail.peptide;
      if (p.start == null || p.end == null) continue;

      const eligible = detail.rows.filter(
        (r) => r.file.role === "reference" || includeConfs.has(r.measurement.confidence),
      );
      if (!eligible.some((r) => r.file.role === "deuterated")) continue;

      for (const row of eligible) {
        const timeStr =
          row.file.role === "reference"
            ? "0.0000e+00"
            : row.file.role === "fully_deuterated"
              ? "inf"
              : row.file.timepoint_sec.toExponential(4);
        const uptake =
          row.file.role === "reference"
            ? 0
            : row.measurement.uptake_da ?? 0;
        const normEnv = formatEnv(row.envelope);
        const envStr = normEnv.map((v) => v.toFixed(5)).join(",");
        lines.push(
          `TP ${p.start} ${p.end} ${p.charge} ${timeStr} ${uptake.toFixed(4)} ${envStr}`,
        );
      }
    }

    lines.push("", "PTM 0000 NAN", "");
    const base = `${proteinName}_${proteinState}`.replace(/[^a-zA-Z0-9_-]+/g, "_");
    return {
      filename: `${base}.hxms`,
      content: lines.join("\n"),
      mime: "text/plain;charset=utf-8",
    };
  }
}
