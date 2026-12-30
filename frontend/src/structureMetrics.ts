import type {
  StructureChainInfo,
  StructureColorMode,
  StructureMeta,
  StructureRepMode,
  UptakeGridPeptide,
  UptakeGridResponse,
} from './types';

export interface ResidueMetricMap {
  /** Project 1-based residue index -> scalar metric value */
  values: Map<number, number>;
  /** Project 1-based residue index -> hex color string (#rrggbb) */
  colors: Map<number, string>;
  /** Project 1-based residue index -> covering peptides (sorted shortest first) */
  peptidesByRes: Map<number, UptakeGridPeptide[]>;
  minVal: number;
  maxVal: number;
  unitLabel: string;
  legendTitle: string;
  legendStops: Array<{ pct: number; color: string; label?: string }>;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

function hexToRgb(hex: string): [number, number, number] {
  const clean = hex.replace('#', '');
  const num = parseInt(clean, 16);
  return [(num >> 16) & 255, (num >> 8) & 255, num & 255];
}

function rgbToHex(r: number, g: number, b: number): string {
  const to2 = (n: number) => Math.round(clamp(n, 0, 255)).toString(16).padStart(2, '0');
  return `#${to2(r)}${to2(g)}${to2(b)}`;
}

export function interpolatePalette(stops: Array<[number, string]>, tRaw: number): string {
  const t = clamp(tRaw, 0, 1);
  if (t <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    const [t1, c1] = stops[i];
    if (t <= t1) {
      const [t0, c0] = stops[i - 1];
      const frac = t1 > t0 ? (t - t0) / (t1 - t0) : 0;
      const [r0, g0, b0] = hexToRgb(c0);
      const [r1, g1, b1] = hexToRgb(c1);
      return rgbToHex(lerp(r0, r1, frac), lerp(g0, g1, frac), lerp(b0, b1, frac));
    }
  }
  return stops[stops.length - 1][1];
}

export interface StructurePalettePreset {
  id: string;
  label: string;
  kind: 'sequential' | 'diverging';
  stops: Array<[number, string]>;
}

export interface ModePaletteOverride {
  presetId: string;
  reverse?: boolean;
  customLow?: string;
  customMid?: string;
  customHigh?: string;
  minVal?: number | null;
  maxVal?: number | null;
  confMinVal?: number | null;
  confMaxVal?: number | null;
}

export type PaletteModeKey = Exclude<StructureColorMode, 'peptide'> | 'pfnet_conf';

export interface StructureColorSettings {
  modes: Partial<Record<PaletteModeKey, ModePaletteOverride>>;
  peptideAccent?: string | null;
  uncoveredColor?: string | null;
}

export const SEQUENTIAL_PALETTES: StructurePalettePreset[] = [
  {
    id: 'af_conf',
    label: 'AF3 Conf.',
    kind: 'sequential',
    stops: [
      [0.0, '#e04f4f'],
      [0.599, '#e04f4f'],
      [0.6, '#65cbf3'],
      [0.799, '#65cbf3'],
      [0.8, '#1a5cd8'],
      [1.0, '#1a5cd8'],
    ],
  },
  {
    id: 'sky',
    label: 'Sky',
    kind: 'sequential',
    stops: [
      [0.0, '#f3f7fc'],
      [0.35, '#c2e0fa'],
      [0.7, '#72baf5'],
      [1.0, '#2986d8'],
    ],
  },
  {
    id: 'greens',
    label: 'Green',
    kind: 'sequential',
    stops: [
      [0.0, '#edf7f0'],
      [0.35, '#95d9ab'],
      [0.7, '#34a85e'],
      [1.0, '#18753e'],
    ],
  },
  {
    id: 'blues',
    label: 'Blue',
    kind: 'sequential',
    stops: [
      [0.0, '#eef5fc'],
      [0.35, '#a4cef0'],
      [0.7, '#4290d6'],
      [1.0, '#165aa8'],
    ],
  },
  {
    id: 'reds',
    label: 'Red',
    kind: 'sequential',
    stops: [
      [0.0, '#f4f0f1'],
      [0.35, '#fca5a5'],
      [0.7, '#e54242'],
      [1.0, '#a61e22'],
    ],
  },
  {
    id: 'teals',
    label: 'Teal',
    kind: 'sequential',
    stops: [
      [0.0, '#ecf8f6'],
      [0.35, '#86ddd0'],
      [0.7, '#27aba0'],
      [1.0, '#146f68'],
    ],
  },
  {
    id: 'ambers',
    label: 'Amber',
    kind: 'sequential',
    stops: [
      [0.0, '#fbf5e8'],
      [0.35, '#fcd560'],
      [0.7, '#e58a17'],
      [1.0, '#a1530b'],
    ],
  },
  {
    id: 'purples',
    label: 'Purple',
    kind: 'sequential',
    stops: [
      [0.0, '#f5f2fc'],
      [0.35, '#c9b8fd'],
      [0.7, '#8b5cf6'],
      [1.0, '#5b21b6'],
    ],
  },
  {
    id: 'viridis',
    label: 'Viridis',
    kind: 'sequential',
    stops: [
      [0.0, '#440154'],
      [0.33, '#31688e'],
      [0.66, '#35b779'],
      [1.0, '#fde725'],
    ],
  },
];

export const DIVERGING_PALETTES: StructurePalettePreset[] = [
  {
    id: 'bwr',
    label: 'Blue ↔ Red',
    kind: 'diverging',
    stops: [
      [0.0, '#1d4ed8'],
      [0.25, '#60a5fa'],
      [0.5, '#e5e7eb'],
      [0.75, '#f87171'],
      [1.0, '#b91c1c'],
    ],
  },
  {
    id: 'teal_orange',
    label: 'Teal ↔ Orange',
    kind: 'diverging',
    stops: [
      [0.0, '#0f766e'],
      [0.25, '#5eead4'],
      [0.5, '#e5e7eb'],
      [0.75, '#fdba74'],
      [1.0, '#c2410c'],
    ],
  },
  {
    id: 'purple_green',
    label: 'Purple ↔ Green',
    kind: 'diverging',
    stops: [
      [0.0, '#6d28d9'],
      [0.25, '#c4b5fd'],
      [0.5, '#e5e7eb'],
      [0.75, '#86efac'],
      [1.0, '#15803d'],
    ],
  },
  {
    id: 'cyan_magenta',
    label: 'Cyan ↔ Magenta',
    kind: 'diverging',
    stops: [
      [0.0, '#0369a1'],
      [0.25, '#7dd3fc'],
      [0.5, '#e5e7eb'],
      [0.75, '#f0abfc'],
      [1.0, '#a21caf'],
    ],
  },
];

export const DEFAULT_MODE_PRESET: Record<PaletteModeKey, string> = {
  uptake: 'greens',
  coverage: 'blues',
  pfnet: 'blues',
  pfnet_conf: 'af_conf',
  diff: 'bwr',
};

export function getPalettePresetsForMode(mode: PaletteModeKey): StructurePalettePreset[] {
  return mode === 'diff' ? DIVERGING_PALETTES : SEQUENTIAL_PALETTES;
}

export function resolveModeStops(
  mode: PaletteModeKey,
  settings?: StructureColorSettings,
): Array<[number, string]> {
  const override = settings?.modes?.[mode];
  const presets = getPalettePresetsForMode(mode);
  const defaultId = DEFAULT_MODE_PRESET[mode];
  const presetId = override?.presetId || defaultId;

  let stops: Array<[number, string]>;
  if (presetId === 'custom') {
    if (mode === 'diff') {
      stops = [
        [0.0, override?.customLow || '#1d4ed8'],
        [0.5, override?.customMid || '#e5e7eb'],
        [1.0, override?.customHigh || '#b91c1c'],
      ];
    } else {
      stops = [
        [0.0, override?.customLow || '#eef0f4'],
        [1.0, override?.customHigh || '#b91c1c'],
      ];
    }
  } else {
    const found = presets.find((p) => p.id === presetId) ?? presets[0];
    stops = found.stops;
  }

  if (override?.reverse) {
    return stops
      .map(([t, c]): [number, string] => [Number((1 - t).toFixed(4)), c])
      .sort((a, b) => a[0] - b[0]);
  }
  return stops;
}

export function stopsToGradientCss(stops: Array<[number, string]>): string {
  return `linear-gradient(90deg, ${stops
    .map(([t, c]) => `${c} ${Number((t * 100).toFixed(2))}%`)
    .join(', ')})`;
}

const SIDECHAIN_PARAMS: Record<string, [number, number, number, number]> = {
  A: [0.0, 0.0, 0.0, 0.0],
  C: [-0.54, -0.46, 0.62, 0.55],
  D0: [0.9, 0.58, 0.1, -0.18],
  'D+': [-0.9, -0.12, 0.69, 0.6],
  E0: [-0.9, 0.31, -0.11, -0.15],
  'E+': [-0.6, -0.27, 0.24, 0.39],
  F: [-0.52, -0.43, -0.24, 0.06],
  G: [-0.22, 0.22, -0.03, 0.17],
  H0: [0.0, 0.0, -0.1, 0.14],
  'H+': [-0.8, -0.51, 0.8, 0.83],
  I: [-0.91, -0.59, -0.73, -0.23],
  K: [-0.56, -0.29, -0.04, 0.12],
  L: [-0.57, -0.13, -0.58, -0.21],
  M: [-0.64, -0.28, -0.01, 0.11],
  N: [-0.58, -0.13, 0.49, 0.32],
  P: [Number.NaN, -0.19, Number.NaN, -0.24],
  Q: [-0.47, -0.27, 0.06, 0.2],
  R: [-0.59, -0.32, 0.08, 0.22],
  S: [-0.44, -0.39, 0.37, 0.3],
  T: [-0.79, -0.47, -0.07, 0.2],
  V: [-0.74, -0.3, -0.7, -0.14],
  W: [-0.4, -0.44, -0.41, -0.11],
  Y: [-0.41, -0.37, -0.27, 0.05],
};

function mixIonizable(prot: number, deprot: number, pd: number, pka: number): number {
  const num = 10 ** (prot - pd) + 10 ** (deprot - pka);
  const den = 10 ** -pka + 10 ** -pd;
  return Math.log10(num / den);
}

/** Bai (1993) / Nguyen (2018) intrinsic exchange rate -> dG (kJ/mol) and log10(PF). */
export function computePfnetDgClient(
  sequence: string,
  logKex: Array<number | null> | null | undefined,
  temperatureK = 293.15,
  phRead = 7.0,
  d2oSaturation = 1.0,
): { dgKjMol: Array<number | null>; logPf: Array<number | null> } {
  const seq = (sequence || '').toUpperCase().replace(/[^A-Z]/g, '');
  if (!seq || !logKex || !logKex.length) {
    return { dgKjMol: [], logPf: [] };
  }
  const R_CAL = 1.987;
  const R_J = 8.3145;
  const sat = clamp(d2oSaturation, 0, 1);
  const pd = phRead + 0.4 * sat;
  const concD = 10 ** -pd;
  const concOd = 10 ** (pd - 15.05);
  const invDtCat = 1 / temperatureK - 1 / 293.0;
  const kAcid = (10 ** 1.62 / 60.0) * Math.exp((-14000.0 * invDtCat) / R_CAL);
  const kBase = (10 ** 10.18 / 60.0) * Math.exp((-17000.0 * invDtCat) / R_CAL);
  const kWater = (10 ** -1.5 / 60.0) * Math.exp((-19000.0 * invDtCat) / R_CAL);

  const invDtPka = 1 / temperatureK - 1 / 278.0;
  const params: Record<string, [number, number, number, number]> = { ...SIDECHAIN_PARAMS };
  const pkaRef: Record<string, number> = { D: 4.48, E: 4.93, H: 7.42 };
  const eaIon: Record<string, number> = { D: 1000.0, E: 1083.0, H: 7500.0 };
  let pkaE = pkaRef.E;
  for (const aa of ['D', 'E', 'H']) {
    const pka = -Math.log10(10 ** -pkaRef[aa] * Math.exp((-eaIon[aa] * invDtPka) / R_CAL));
    if (aa === 'E') pkaE = pka;
    const p0 = SIDECHAIN_PARAMS[`${aa}0`];
    const pp = SIDECHAIN_PARAMS[`${aa}+`];
    params[aa] = [
      mixIonizable(pp[0], p0[0], pd, pka),
      mixIonizable(pp[1], p0[1], pd, pka),
      mixIonizable(pp[2], p0[2], pd, pka),
      mixIonizable(pp[3], p0[3], pd, pka),
    ];
  }
  const ctermAcidLeft = mixIonizable(0.05, 0.96, pd, pkaE);
  const rtLn10Kj = (R_J * temperatureK * Math.LN10) / 1000.0;

  const n = Math.max(seq.length, logKex.length);
  const dgKjMol: Array<number | null> = [];
  const logPf: Array<number | null> = [];
  for (let i = 0; i < n; i++) {
    const aa = seq[i];
    const lk = logKex[i];
    if (
      i === 0 ||
      !aa ||
      aa === 'P' ||
      lk == null ||
      !Number.isFinite(lk) ||
      lk <= -50
    ) {
      dgKjMol.push(null);
      logPf.push(null);
      continue;
    }
    const prevAa = seq[i - 1];
    const prevP = params[prevAa];
    const currP = params[aa];
    if (!prevP || !currP) {
      dgKjMol.push(null);
      logPf.push(null);
      continue;
    }
    let acidExp = prevP[1] + currP[0];
    let baseExp = prevP[3] + currP[2];
    if (i === 1) {
      acidExp += -1.32;
      baseExp += 1.62;
    }
    if (i === seq.length - 1) {
      acidExp += ctermAcidLeft;
      baseExp += -1.8;
    }
    const fa = 10 ** acidExp;
    const fb = 10 ** baseExp;
    const kTot = fa * kAcid * concD + fb * kBase * concOd + fb * kWater;
    if (!Number.isFinite(kTot) || kTot <= 0) {
      dgKjMol.push(null);
      logPf.push(null);
      continue;
    }
    const lpf = Math.log10(kTot) - lk;
    logPf.push(Math.round(lpf * 10000) / 10000);
    dgKjMol.push(Math.round(rtLn10Kj * lpf * 1000) / 1000);
  }
  return { dgKjMol, logPf };
}

export function formatTimepointShort(sec: number): string {
  if (!Number.isFinite(sec)) return '?';
  return `${Number.isInteger(sec) ? sec : Number(sec.toFixed(1))}s`;
}

export function getAvailableTimepoints(
  gridData: UptakeGridResponse | null,
  state?: string,
  hideRejected = true,
): number[] {
  if (!gridData) return [];
  const set = new Set<number>();
  for (const pep of gridData.peptides) {
    if (hideRejected && pep.peptide_qc === 'excluded') continue;
    for (const pt of pep.points) {
      if (pt.confidence === 'excluded') continue;
      if (pt.timepoint_sec <= 0) continue;
      if (state && pt.state !== state) continue;
      set.add(pt.timepoint_sec);
    }
  }
  return Array.from(set).sort((a, b) => a - b);
}

export function getDiffTimepoints(
  gridData: UptakeGridResponse | null,
  stateA: string,
  stateB: string,
  hideRejected = true,
): number[] {
  const tA = getAvailableTimepoints(gridData, stateA, hideRejected);
  const tB = getAvailableTimepoints(gridData, stateB, hideRejected);
  if (!tA.length || !tB.length) return [];
  // Strict exact timepoint match only (no interpolation or tolerance snapping)
  return tA.filter((ta) => tB.some((tb) => Math.abs(ta - tb) < 1e-6));
}

function peptideTimeSeries(
  pep: UptakeGridPeptide,
  state: string,
  d2oFraction: number,
): Array<[number, number]> {
  const byTime = new Map<number, number[]>();
  for (const pt of pep.points) {
    if (pt.confidence === 'excluded') continue;
    if (pt.state !== state || pt.timepoint_sec <= 0) continue;
    let pct: number | null = null;
    if (pt.uptake_pct != null && Number.isFinite(pt.uptake_pct)) {
      pct = pt.uptake_pct;
    } else if (
      pt.uptake_da != null &&
      Number.isFinite(pt.uptake_da) &&
      pep.max_exchangeable > 0 &&
      d2oFraction > 0
    ) {
      pct = (pt.uptake_da / (pep.max_exchangeable * d2oFraction)) * 100;
    }
    if (pct == null) continue;
    const key = Math.round(pt.timepoint_sec * 100) / 100;
    const arr = byTime.get(key) || [];
    arr.push(pct);
    byTime.set(key, arr);
  }
  return Array.from(byTime.entries())
    .sort((a, b) => a[0] - b[0])
    .map(([t, arr]) => [t, arr.reduce((s, v) => s + v, 0) / arr.length]);
}

function peptideUptakePctAt(
  pep: UptakeGridPeptide,
  state: string,
  timeSec: number,
  d2oFraction: number,
): number | null {
  const series = peptideTimeSeries(pep, state, d2oFraction);
  for (const [t, y] of series) {
    if (Math.abs(t - timeSec) < 1e-6) return y;
  }
  return null;
}

function peptideUptakePctAvg(
  pep: UptakeGridPeptide,
  state: string,
  d2oFraction: number,
): number | null {
  const series = peptideTimeSeries(pep, state, d2oFraction);
  if (!series.length) return null;
  return series.reduce((s, [, y]) => s + y, 0) / series.length;
}

function peptideDiffPctAvg(
  pep: UptakeGridPeptide,
  stateA: string,
  stateB: string,
  d2oFraction: number,
): number | null {
  const avgA = peptideUptakePctAvg(pep, stateA, d2oFraction);
  const avgB = peptideUptakePctAvg(pep, stateB, d2oFraction);
  if (avgA == null || avgB == null) return null;
  return avgB - avgA;
}

export type StructureTimeSelection = number | 'avg' | null;

export function computeResidueMetrics(options: {
  mode: StructureColorMode;
  gridData: UptakeGridResponse | null;
  activePeptideId: number | null;
  stateA: string;
  stateB: string;
  timeSec: StructureTimeSelection;
  hideRejected: boolean;
  ntermFastExchange: number;
  pfnetDgKjMol: Array<number | null> | null;
  pfnetConfidence?: Array<number | null> | null;
  pfnetField?: 'dg' | 'conf';
  colorSettings?: StructureColorSettings;
  theme: 'dark' | 'light';
}): ResidueMetricMap {
  const {
    mode,
    gridData,
    activePeptideId,
    stateA,
    stateB,
    timeSec,
    hideRejected,
    ntermFastExchange,
    pfnetDgKjMol,
    pfnetConfidence,
    pfnetField = 'dg',
    colorSettings,
    theme,
  } = options;

  const values = new Map<number, number>();
  const colors = new Map<number, string>();
  const peptidesByRes = new Map<number, UptakeGridPeptide[]>();

  const peptides = (gridData?.peptides || []).filter(
    (p) => p.start != null && p.end != null && (!hideRejected || p.peptide_qc !== 'excluded'),
  );

  for (const pep of peptides) {
    const s = pep.start!;
    const e = pep.end!;
    for (let r = s; r <= e; r++) {
      let arr = peptidesByRes.get(r);
      if (!arr) {
        arr = [];
        peptidesByRes.set(r, arr);
      }
      arr.push(pep);
    }
  }
  for (const arr of peptidesByRes.values()) {
    arr.sort((a, b) => (a.end! - a.start!) - (b.end! - b.start!) || a.charge - b.charge);
  }

  if (mode === 'peptide') {
    const active = (gridData?.peptides || []).find((p) => p.peptide_id === activePeptideId);
    const accent = colorSettings?.peptideAccent || (theme === 'dark' ? '#e5c07b' : '#d97706');
    const contextColor = colorSettings?.uncoveredColor || (theme === 'dark' ? '#4f5869' : '#cbd2de');
    if (active && active.start != null && active.end != null) {
      for (let r = active.start; r <= active.end; r++) {
        values.set(r, 1);
        colors.set(r, accent);
      }
    }
    return {
      values,
      colors,
      peptidesByRes,
      minVal: 0,
      maxVal: 1,
      unitLabel: '',
      legendTitle: active && active.start != null && active.end != null
        ? `Selected ${active.start}–${active.end}`
        : 'Selected Peptide',
      legendStops: [
        { pct: 0, color: contextColor, label: 'Other' },
        { pct: 100, color: accent, label: 'Active' },
      ],
    };
  }

  if (mode === 'coverage') {
    const covStops = resolveModeStops('coverage', colorSettings);
    const ov = colorSettings?.modes?.coverage;
    let maxCov = 1;
    for (const [res, arr] of peptidesByRes.entries()) {
      const uniqueSpans = new Set(arr.map((p) => `${p.start}-${p.end}`)).size;
      values.set(res, uniqueSpans);
      if (uniqueSpans > maxCov) maxCov = uniqueSpans;
    }
    const lo = ov?.minVal != null && Number.isFinite(ov.minVal) ? ov.minVal : 1;
    const hi =
      ov?.maxVal != null && Number.isFinite(ov.maxVal) && ov.maxVal > lo ? ov.maxVal : Math.max(lo + 1, maxCov);
    for (const [res, cov] of values.entries()) {
      const t = hi > lo ? (cov - lo) / (hi - lo) : 0.6;
      colors.set(res, interpolatePalette(covStops, t));
    }
    return {
      values,
      colors,
      peptidesByRes,
      minVal: lo,
      maxVal: maxCov <= 1 && ov?.maxVal == null ? 1 : hi,
      unitLabel: 'peptides',
      legendTitle: 'Peptide Coverage',
      legendStops: covStops.map(([t, color]) => ({ pct: Math.round(t * 100), color })),
    };
  }

  if (mode === 'uptake') {
    const uptakeStops = resolveModeStops('uptake', colorSettings);
    const ov = colorSettings?.modes?.uptake;
    const d2o = gridData?.d2o_fraction ?? 0.863;
    const weightedSum = new Map<number, number>();
    const weightTotal = new Map<number, number>();
    if (stateA && timeSec != null) {
      for (const pep of peptides) {
        const pct =
          timeSec === 'avg'
            ? peptideUptakePctAvg(pep, stateA, d2o)
            : peptideUptakePctAt(pep, stateA, timeSec, d2o);
        if (pct == null) continue;
        const s = pep.start! + Math.max(0, ntermFastExchange);
        const e = pep.end!;
        const spanLen = Math.max(1, pep.end! - pep.start! + 1);
        const w = 1 / spanLen;
        for (let r = Math.min(s, e); r <= e; r++) {
          weightedSum.set(r, (weightedSum.get(r) ?? 0) + pct * w);
          weightTotal.set(r, (weightTotal.get(r) ?? 0) + w);
        }
      }
    }
    const lo = ov?.minVal != null && Number.isFinite(ov.minVal) ? ov.minVal : 0;
    const hi =
      ov?.maxVal != null && Number.isFinite(ov.maxVal) && ov.maxVal > lo ? ov.maxVal : Math.max(lo + 1, 100);
    for (const [res, num] of weightedSum.entries()) {
      const val = num / (weightTotal.get(res) || 1);
      values.set(res, val);
      colors.set(res, interpolatePalette(uptakeStops, (val - lo) / (hi - lo)));
    }
    return {
      values,
      colors,
      peptidesByRes,
      minVal: lo,
      maxVal: hi,
      unitLabel: '%D',
      legendTitle:
        stateA && timeSec != null
          ? `${stateA} · ${timeSec === 'avg' ? 'Avg' : formatTimepointShort(timeSec)} (%D)`
          : 'Uptake (%D)',
      legendStops: uptakeStops.map(([t, color]) => ({ pct: Math.round(t * 100), color })),
    };
  }

  if (mode === 'diff') {
    const diffStops = resolveModeStops('diff', colorSettings);
    const ov = colorSettings?.modes?.diff;
    const d2o = gridData?.d2o_fraction ?? 0.863;
    const weightedSum = new Map<number, number>();
    const weightTotal = new Map<number, number>();
    if (stateA && stateB && timeSec != null) {
      for (const pep of peptides) {
        let delta: number | null = null;
        if (timeSec === 'avg') {
          delta = peptideDiffPctAvg(pep, stateA, stateB, d2o);
        } else {
          const pctA = peptideUptakePctAt(pep, stateA, timeSec, d2o);
          const pctB = peptideUptakePctAt(pep, stateB, timeSec, d2o);
          if (pctA != null && pctB != null) delta = pctB - pctA;
        }
        if (delta == null) continue;
        const s = pep.start! + Math.max(0, ntermFastExchange);
        const e = pep.end!;
        const spanLen = Math.max(1, pep.end! - pep.start! + 1);
        const w = 1 / spanLen;
        for (let r = Math.min(s, e); r <= e; r++) {
          weightedSum.set(r, (weightedSum.get(r) ?? 0) + delta * w);
          weightTotal.set(r, (weightTotal.get(r) ?? 0) + w);
        }
      }
    }
    let maxAbs = 20;
    for (const [res, num] of weightedSum.entries()) {
      const val = num / (weightTotal.get(res) || 1);
      values.set(res, val);
      if (Math.abs(val) > maxAbs) maxAbs = Math.abs(val);
    }
    maxAbs = Math.ceil(maxAbs / 5) * 5;
    let lo = -maxAbs;
    let hi = maxAbs;
    if (ov?.minVal != null && Number.isFinite(ov.minVal) && ov?.maxVal != null && Number.isFinite(ov.maxVal) && ov.maxVal > ov.minVal) {
      lo = ov.minVal;
      hi = ov.maxVal;
    } else if (ov?.maxVal != null && Number.isFinite(ov.maxVal) && ov.maxVal > 0) {
      lo = -ov.maxVal;
      hi = ov.maxVal;
    } else if (ov?.minVal != null && Number.isFinite(ov.minVal) && ov.minVal < 0) {
      lo = ov.minVal;
      hi = -ov.minVal;
    }
    for (const [res, val] of values.entries()) {
      const t = hi > lo ? (val - lo) / (hi - lo) : 0.5;
      colors.set(res, interpolatePalette(diffStops, t));
    }
    return {
      values,
      colors,
      peptidesByRes,
      minVal: lo,
      maxVal: hi,
      unitLabel: 'Δ%D',
      legendTitle:
        stateA && stateB && timeSec != null
          ? `${stateB} − ${stateA} · ${timeSec === 'avg' ? 'Avg' : formatTimepointShort(timeSec)}`
          : 'Diff (Δ%D)',
      legendStops: diffStops.map(([t, color]) => ({ pct: Math.round(t * 100), color })),
    };
  }

  // PFNet local unfolding free energy ΔG (kJ/mol) or Confidence (0..1)
  if (pfnetField === 'conf') {
    const confStops = resolveModeStops('pfnet_conf', colorSettings);
    const confOv = colorSettings?.modes?.pfnet_conf ?? colorSettings?.modes?.pfnet;
    const lo =
      confOv?.minVal != null && Number.isFinite(confOv.minVal)
        ? confOv.minVal
        : confOv?.confMinVal != null && Number.isFinite(confOv.confMinVal)
        ? confOv.confMinVal
        : 0;
    const hiRaw =
      confOv?.maxVal != null && Number.isFinite(confOv.maxVal)
        ? confOv.maxVal
        : confOv?.confMaxVal != null && Number.isFinite(confOv.confMaxVal)
        ? confOv.confMaxVal
        : 1;
    const hi = hiRaw > lo ? hiRaw : Math.max(lo + 0.1, 1);
    if (pfnetConfidence) {
      pfnetConfidence.forEach((v, idx0) => {
        if (v != null && Number.isFinite(v)) {
          const res = idx0 + 1;
          const c = clamp(v, 0, 1);
          values.set(res, c);
          colors.set(res, interpolatePalette(confStops, (c - lo) / (hi - lo)));
        }
      });
    }
    return {
      values,
      colors,
      peptidesByRes,
      minVal: lo,
      maxVal: hi,
      unitLabel: '',
      legendTitle: 'PFNet Confidence',
      legendStops: confStops.map(([t, color]) => ({
        pct: Number((t * 100).toFixed(2)),
        color,
      })),
    };
  }

  const pfnetStops = resolveModeStops('pfnet', colorSettings);
  const pfOv = colorSettings?.modes?.pfnet;

  let autoMin = Infinity;
  let autoMax = -Infinity;
  if (pfnetDgKjMol) {
    pfnetDgKjMol.forEach((v, idx0) => {
      if (v != null && Number.isFinite(v)) {
        const res = idx0 + 1;
        values.set(res, v);
        if (v < autoMin) autoMin = v;
        if (v > autoMax) autoMax = v;
      }
    });
  }
  if (!Number.isFinite(autoMin) || !Number.isFinite(autoMax) || autoMax <= autoMin) {
    autoMin = 0;
    autoMax = 40;
  } else {
    autoMin = Math.min(0, Math.floor(autoMin));
    autoMax = Math.ceil(autoMax);
  }
  const lo = pfOv?.minVal != null && Number.isFinite(pfOv.minVal) ? pfOv.minVal : autoMin;
  const hi =
    pfOv?.maxVal != null && Number.isFinite(pfOv.maxVal) && pfOv.maxVal > lo
      ? pfOv.maxVal
      : Math.max(lo + 1, autoMax);
  for (const [res, val] of values.entries()) {
    const t = (val - lo) / (hi - lo);
    colors.set(res, interpolatePalette(pfnetStops, t));
  }
  return {
    values,
    colors,
    peptidesByRes,
    minVal: lo,
    maxVal: hi,
    unitLabel: 'kJ/mol',
    legendTitle: 'PFNet ΔG (kJ/mol)',
    legendStops: pfnetStops.map(([t, color]) => ({ pct: Math.round(t * 100), color })),
  };
}

export interface ResidueAllMetrics {
  uniqueCoverage: number;
  uptakePct: number | null;
  diffPct: number | null;
}

export function computeSingleResidueSummary(options: {
  projRes: number;
  peptides: UptakeGridPeptide[];
  d2oFraction: number;
  stateA: string;
  stateB: string;
  timeSec: StructureTimeSelection;
  ntermFastExchange: number;
}): ResidueAllMetrics {
  const { projRes, peptides, d2oFraction, stateA, stateB, timeSec, ntermFastExchange } = options;
  const uniqueSpans = new Set<string>();
  let uNum = 0;
  let uDen = 0;
  let dNum = 0;
  let dDen = 0;

  for (const pep of peptides) {
    if (pep.start == null || pep.end == null) continue;
    uniqueSpans.add(`${pep.start}-${pep.end}`);
    const exStart = Math.min(pep.start + Math.max(0, ntermFastExchange), pep.end);
    if (projRes < exStart || projRes > pep.end) continue;
    const spanLen = Math.max(1, pep.end - pep.start + 1);
    const w = 1 / spanLen;

    if (stateA && timeSec != null) {
      const pctA =
        timeSec === 'avg'
          ? peptideUptakePctAvg(pep, stateA, d2oFraction)
          : peptideUptakePctAt(pep, stateA, timeSec, d2oFraction);
      if (pctA != null) {
        uNum += pctA * w;
        uDen += w;
      }
      if (stateB && stateB !== stateA) {
        let delta: number | null = null;
        if (timeSec === 'avg') {
          delta = peptideDiffPctAvg(pep, stateA, stateB, d2oFraction);
        } else {
          const pctB = peptideUptakePctAt(pep, stateB, timeSec, d2oFraction);
          if (pctA != null && pctB != null) delta = pctB - pctA;
        }
        if (delta != null) {
          dNum += delta * w;
          dDen += w;
        }
      }
    }
  }

  return {
    uniqueCoverage: uniqueSpans.size,
    uptakePct: uDen > 0 ? uNum / uDen : null,
    diffPct: dDen > 0 ? dNum / dDen : null,
  };
}

/** Group residue numbers by identical color into compact PyMOL/ChimeraX selection ranges */
function compressRanges(nums: number[]): string {
  if (!nums.length) return '';
  const sorted = Array.from(new Set(nums)).sort((a, b) => a - b);
  const parts: string[] = [];
  let start = sorted[0];
  let prev = sorted[0];
  for (let i = 1; i < sorted.length; i++) {
    const cur = sorted[i];
    if (cur === prev + 1) {
      prev = cur;
    } else {
      parts.push(start === prev ? `${start}` : `${start}-${prev}`);
      start = cur;
      prev = cur;
    }
  }
  parts.push(start === prev ? `${start}` : `${start}-${prev}`);
  return parts.join('+');
}

export interface ResidueResolutionInfo {
  singleResolved: boolean;
  blockStart: number;
  blockEnd: number;
  blockSize: number;
  blockResidues: number[];
}

export type PfnetResolutionDisplayMode = 'all' | 'mark' | 'single';

/**
 * Compute exact HX-MS peptide-overlap resolution via Reduced Row Echelon Form (RREF)
 * on the unique exchangeable peptide-residue incidence matrix.
 * A residue is single-resolved iff its unit basis vector lies in the peptide row space.
 */
export function computeResolutionMap(options: {
  gridData: UptakeGridResponse | null;
  proteinSequence: string;
  ntermFastExchange: number;
  hideRejected: boolean;
}): Map<number, ResidueResolutionInfo> {
  const { gridData, proteinSequence, ntermFastExchange, hideRejected } = options;
  const out = new Map<number, ResidueResolutionInfo>();
  if (!gridData) return out;

  const seq = (proteinSequence || '').toUpperCase().replace(/[^A-Z]/g, '');
  const peptides = gridData.peptides.filter(
    (p) => p.start != null && p.end != null && (!hideRejected || p.peptide_qc !== 'excluded'),
  );
  if (!peptides.length) return out;

  // Unique exchangeable peptide spans [start + ntermFastExchange, end]
  const spanMap = new Map<string, [number, number]>();
  for (const p of peptides) {
    const s = p.start! + Math.max(0, ntermFastExchange);
    const e = p.end!;
    if (s <= e) {
      spanMap.set(`${s}-${e}`, [s, e]);
    }
  }
  const spans = Array.from(spanMap.values());
  if (!spans.length) return out;

  const resSet = new Set<number>();
  for (const [s, e] of spans) {
    for (let r = s; r <= e; r++) {
      if (r <= 1) continue;
      if (seq && r <= seq.length && seq[r - 1] === 'P') continue;
      resSet.add(r);
    }
  }
  const coveredRes = Array.from(resSet).sort((a, b) => a - b);
  const cols = coveredRes.length;
  const rows = spans.length;
  if (!cols || !rows) return out;

  const colOf = new Map<number, number>();
  coveredRes.forEach((r, idx) => colOf.set(r, idx));

  // Build dense matrix M (rows x cols)
  const M: Float64Array[] = spans.map(([s, e]) => {
    const row = new Float64Array(cols);
    for (let r = s; r <= e; r++) {
      const c = colOf.get(r);
      if (c !== undefined) row[c] = 1.0;
    }
    return row;
  });

  // Gauss-Jordan RREF with partial pivoting
  let rIdx = 0;
  for (let c = 0; c < cols && rIdx < rows; c++) {
    let piv = -1;
    let bestAbs = 1e-9;
    for (let r = rIdx; r < rows; r++) {
      const a = Math.abs(M[r][c]);
      if (a > bestAbs) {
        bestAbs = a;
        piv = r;
      }
    }
    if (piv < 0) continue;
    if (piv !== rIdx) {
      const tmp = M[rIdx];
      M[rIdx] = M[piv];
      M[piv] = tmp;
    }
    const pv = M[rIdx][c];
    const pivRow = M[rIdx];
    if (Math.abs(pv - 1.0) > 1e-12) {
      for (let j = c; j < cols; j++) pivRow[j] /= pv;
    }
    for (let r = 0; r < rows; r++) {
      if (r === rIdx) continue;
      const factor = M[r][c];
      if (Math.abs(factor) <= 1e-10) continue;
      const curRow = M[r];
      for (let j = c; j < cols; j++) {
        curRow[j] -= factor * pivRow[j];
      }
    }
    rIdx++;
  }

  // Classify single-resolved residues vs multi-residue resolution blocks
  const singleSet = new Set<number>();
  const multiBlocks: number[][] = [];
  for (let r = 0; r < rIdx; r++) {
    const nz: number[] = [];
    const curRow = M[r];
    for (let c = 0; c < cols; c++) {
      if (Math.abs(curRow[c]) > 1e-6) nz.push(coveredRes[c]);
    }
    if (nz.length === 1) {
      singleSet.add(nz[0]);
      out.set(nz[0], {
        singleResolved: true,
        blockStart: nz[0],
        blockEnd: nz[0],
        blockSize: 1,
        blockResidues: [nz[0]],
      });
    } else if (nz.length > 1) {
      multiBlocks.push(nz);
    }
  }

  // Assign every remaining covered residue to its smallest containing RREF block
  for (const res of coveredRes) {
    if (singleSet.has(res)) continue;
    let bestBlock: number[] | null = null;
    for (const blk of multiBlocks) {
      if (blk.includes(res)) {
        if (!bestBlock || blk.length < bestBlock.length) bestBlock = blk;
      }
    }
    const members = bestBlock ?? [res];
    out.set(res, {
      singleResolved: false,
      blockStart: members[0],
      blockEnd: members[members.length - 1],
      blockSize: members.length,
      blockResidues: members,
    });
  }

  return out;
}

export function generatePymolScript(options: {
  meta: StructureMeta;
  metrics: ResidueMetricMap;
  repMode: StructureRepMode;
  uncoveredColor?: string | null;
  pfnetResMode?: PfnetResolutionDisplayMode;
  singleResolvedResidues?: Set<number>;
}): string {
  const {
    meta,
    metrics,
    repMode,
    uncoveredColor,
    pfnetResMode = 'all',
    singleResolvedResidues,
  } = options;
  const baseColor = uncoveredColor ? `0x${uncoveredColor.replace('#', '')}` : 'gray80';
  const lines: string[] = [
    `# HXScope 3D HX-MS Coloring Script (PyMOL)`,
    `# Structure: ${meta.name} | Chain: ${meta.chain} | Offset: ${meta.residue_offset} | Metric: ${metrics.legendTitle}`,
    `hide everything`,
    repMode === 'surface'
      ? `show surface`
      : repMode === 'cartoon_sticks'
      ? `show cartoon\nshow sticks, chain ${meta.chain}`
      : `show cartoon`,
    `color ${baseColor}, all`,
  ];

  const byColor = new Map<string, number[]>();
  const singleStructRes: number[] = [];
  const blockStructRes: number[] = [];
  const restrictSingle = pfnetResMode === 'single' && singleResolvedResidues;

  for (const [projRes, hex] of metrics.colors.entries()) {
    const isSingle = Boolean(singleResolvedResidues?.has(projRes));
    const structRes = projRes - meta.residue_offset;
    if (isSingle) singleStructRes.push(structRes);
    else blockStructRes.push(structRes);
    if (restrictSingle && !isSingle) continue;
    const arr = byColor.get(hex) || [];
    arr.push(structRes);
    byColor.set(hex, arr);
  }

  for (const [hex, resList] of byColor.entries()) {
    const pymolHex = `0x${hex.replace('#', '')}`;
    const sel = compressRanges(resList);
    if (sel) {
      lines.push(`color ${pymolHex}, chain ${meta.chain} and resi ${sel}`);
    }
  }

  if (pfnetResMode !== 'all' && singleResolvedResidues && repMode !== 'surface') {
    const sSel = compressRanges(singleStructRes);
    if (pfnetResMode === 'mark') {
      const bSel = compressRanges(blockStructRes);
      if (bSel) {
        lines.push(`set cartoon_transparency, 0.35, chain ${meta.chain} and resi ${bSel}`);
      }
    } else if (pfnetResMode === 'single') {
      lines.push(`set cartoon_transparency, 0.62, chain ${meta.chain}`);
      if (sSel) {
        lines.push(`set cartoon_transparency, 0.0, chain ${meta.chain} and resi ${sSel}`);
      }
    }
  }

  lines.push(`bg_color white`);
  lines.push(`set ray_opaque_background, off`);
  return lines.join('\n') + '\n';
}

export function generateChimeraxScript(options: {
  meta: StructureMeta;
  metrics: ResidueMetricMap;
  repMode: StructureRepMode;
  uncoveredColor?: string | null;
  pfnetResMode?: PfnetResolutionDisplayMode;
  singleResolvedResidues?: Set<number>;
}): string {
  const {
    meta,
    metrics,
    repMode,
    uncoveredColor,
    pfnetResMode = 'all',
    singleResolvedResidues,
  } = options;
  const baseColor = uncoveredColor || '#c8cdd5';
  const lines: string[] = [
    `# HXScope 3D HX-MS Coloring Script (UCSF ChimeraX)`,
    `# Structure: ${meta.name} | Chain: ${meta.chain} | Offset: ${meta.residue_offset} | Metric: ${metrics.legendTitle}`,
    `hide atoms`,
    repMode === 'surface'
      ? `surface show`
      : repMode === 'cartoon_sticks'
      ? `cartoon show\nshow /${meta.chain} atoms`
      : `cartoon show`,
    `color all ${baseColor}`,
  ];

  const byColor = new Map<string, number[]>();
  const singleStructRes: number[] = [];
  const blockStructRes: number[] = [];
  const restrictSingle = pfnetResMode === 'single' && singleResolvedResidues;

  for (const [projRes, hex] of metrics.colors.entries()) {
    const isSingle = Boolean(singleResolvedResidues?.has(projRes));
    const structRes = projRes - meta.residue_offset;
    if (isSingle) singleStructRes.push(structRes);
    else blockStructRes.push(structRes);
    if (restrictSingle && !isSingle) continue;
    const arr = byColor.get(hex) || [];
    arr.push(structRes);
    byColor.set(hex, arr);
  }

  for (const [hex, resList] of byColor.entries()) {
    const sel = compressRanges(resList).replace(/\+/g, ',');
    if (sel) {
      lines.push(`color /${meta.chain}:${sel} ${hex}`);
    }
  }

  if (pfnetResMode !== 'all' && singleResolvedResidues && repMode !== 'surface') {
    const sSel = compressRanges(singleStructRes).replace(/\+/g, ',');
    if (pfnetResMode === 'mark') {
      const bSel = compressRanges(blockStructRes).replace(/\+/g, ',');
      if (bSel) {
        lines.push(`transparency /${meta.chain}:${bSel} 35 cartoons`);
      }
    } else if (pfnetResMode === 'single') {
      lines.push(`transparency /${meta.chain} 62 cartoons`);
      if (sSel) {
        lines.push(`transparency /${meta.chain}:${sSel} 0 cartoons`);
      }
    }
  }

  lines.push(`set bgColor white`);
  return lines.join('\n') + '\n';
}

/** Lightweight client-side chain parser used only in standalone websiteDemo mode */
export function parseLocalStructureClientMeta(
  filename: string,
  content: string,
): StructureMeta {
  const lower = filename.toLowerCase();
  const format: 'pdb' | 'cif' =
    lower.endsWith('.cif') || lower.endsWith('.mmcif') || content.includes('_atom_site.')
      ? 'cif'
      : 'pdb';
  const chainNums = new Map<string, Set<number>>();
  if (format === 'pdb') {
    for (const line of content.split(/\r?\n/)) {
      if (!line.startsWith('ATOM  ') && !line.startsWith('HETATM')) continue;
      if (line.length < 26) continue;
      const atom = line.slice(12, 16).trim();
      if (atom !== 'CA') continue;
      const ch = line.slice(21, 22).trim() || 'A';
      const rn = parseInt(line.slice(22, 26).trim(), 10);
      if (Number.isFinite(rn)) {
        const s = chainNums.get(ch) || new Set<number>();
        s.add(rn);
        chainNums.set(ch, s);
      }
    }
  }
  const chains: StructureChainInfo[] = [];
  for (const [id, set] of chainNums.entries()) {
    const arr = Array.from(set).sort((a, b) => a - b);
    chains.push({
      id,
      residue_count: arr.length,
      res_min: arr[0] ?? 1,
      res_max: arr[arr.length - 1] ?? 1,
      suggested_offset: 0,
      match_fraction: 0,
    });
  }
  if (!chains.length) {
    chains.push({
      id: 'A',
      residue_count: 0,
      res_min: 1,
      res_max: 1,
      suggested_offset: 0,
      match_fraction: 0,
    });
  }
  return {
    name: filename.replace(/\.(pdb|cif|mmcif|ent)$/i, '') || 'Structure',
    filename,
    format,
    source: `local:${filename}`,
    chain: chains[0].id,
    residue_offset: 0,
    match_fraction: 0,
    chains,
  };
}
