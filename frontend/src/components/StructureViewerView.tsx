import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeftRight,
  ArrowUpRight,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Code2,
  Download,
  FileUp,
  Globe,
  Palette,
  RefreshCw,
  RotateCcw,
  Sun,
  Trash2,
  X,
} from 'lucide-react';
import {
  deleteStructure,
  fetchRemoteStructure,
  fetchStructure,
  loadStructurePath,
  local,
  updateStructureSettings,
  uploadStructureFile,
} from '../api';
import {
  computePfnetDgClient,
  computeResidueMetrics,
  computeResolutionMap,
  computeSingleResidueSummary,
  DEFAULT_MODE_PRESET,
  formatTimepointShort,
  generateChimeraxScript,
  generatePymolScript,
  getAvailableTimepoints,
  getDiffTimepoints,
  getPalettePresetsForMode,
  parseLocalStructureClientMeta,
  resolveModeStops,
  stopsToGradientCss,
  type ModePaletteOverride,
  type PaletteModeKey,
  type PfnetResolutionDisplayMode,
  type StructureColorSettings,
  type StructureTimeSelection,
} from '../structureMetrics';
import { buildStateColorMap } from '../stateColors';
import type {
  PeptideSummaryItem,
  PfnetSummary,
  PlotColorsConfig,
  StructureColorMode,
  StructureRepMode,
  StructureResponse,
  UptakeGridPeptide,
  UptakeGridResponse,
} from '../types';

interface StructureViewerViewProps {
  projectDir: string | null;
  projectName: string;
  proteinSequence: string;
  ntermFastExchange: number;
  projectStates: string[];
  plotColors?: PlotColorsConfig | null;
  peptides: PeptideSummaryItem[];
  activePeptideId: number | null;
  gridData: UptakeGridResponse | null;
  gridLoading: boolean;
  hasPfnet: boolean;
  pfnetSummary?: PfnetSummary | null;
  theme: 'dark' | 'light';
  websiteDemo?: boolean;
  onRefreshGrid: () => void;
  onSelectPeptide: (peptideId: number, openDetailTab?: boolean) => void;
  onToast: (msg: string) => void;
}

interface HoveredResidue {
  chain: string;
  structResi: number;
  projResi: number;
  resn: string;
}

interface SelectedResidue extends HoveredResidue {}

const STRUCTURE_COLORS_STORAGE_KEY = 'hxscope.structure_colors.v1';
const PEPTIDE_SWATCHES = ['#e5c07b', '#61afef', '#e06c75', '#98c379', '#c678dd', '#56b6c2'];

function loadSavedStructureColors(): StructureColorSettings {
  try {
    const raw = window.localStorage.getItem(STRUCTURE_COLORS_STORAGE_KEY);
    if (!raw) return { modes: {} };
    const parsed = JSON.parse(raw) as StructureColorSettings;
    if (parsed && typeof parsed === 'object') {
      return {
        modes: parsed.modes && typeof parsed.modes === 'object' ? parsed.modes : {},
        peptideAccent: parsed.peptideAccent ?? null,
        uncoveredColor: parsed.uncoveredColor ?? null,
      };
    }
  } catch {
    // ignore storage errors
  }
  return { modes: {} };
}

function triggerTextDownload(filename: string, text: string, mime = 'text/plain') {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const QC_RANK: Record<string, number> = { high: 3, medium: 2, low: 1, excluded: 0 };

const MiniUptakeSparkline: React.FC<{
  peptide: UptakeGridPeptide;
  states: string[];
  stateColorMap: Map<string, string>;
  timeRange: [number, number] | null;
  d2oFraction: number;
}> = ({ peptide, states, stateColorMap, timeRange, d2oFraction }) => {
  const S = 24;
  const pad = 2;

  // Group non-excluded deuterated points by state -> timepoint -> mean %D
  const stateMap = new Map<string, Map<number, number[]>>();
  let localMinT = Infinity;
  let localMaxT = -Infinity;

  for (const pt of peptide.points) {
    if (pt.confidence === 'excluded' || pt.timepoint_sec <= 0) continue;
    let pct: number | null = null;
    if (pt.uptake_pct != null && Number.isFinite(pt.uptake_pct)) {
      pct = pt.uptake_pct;
    } else if (
      pt.uptake_da != null &&
      Number.isFinite(pt.uptake_da) &&
      peptide.max_exchangeable > 0 &&
      d2oFraction > 0
    ) {
      pct = (pt.uptake_da / (peptide.max_exchangeable * d2oFraction)) * 100;
    }
    if (pct == null) continue;
    if (pt.timepoint_sec < localMinT) localMinT = pt.timepoint_sec;
    if (pt.timepoint_sec > localMaxT) localMaxT = pt.timepoint_sec;
    let tMap = stateMap.get(pt.state);
    if (!tMap) {
      tMap = new Map<number, number[]>();
      stateMap.set(pt.state, tMap);
    }
    const key = Math.round(pt.timepoint_sec * 100) / 100;
    const arr = tMap.get(key) || [];
    arr.push(pct);
    tMap.set(key, arr);
  }

  const minT = timeRange && timeRange[0] > 0 ? timeRange[0] : localMinT;
  const maxT = timeRange && timeRange[1] > 0 ? timeRange[1] : localMaxT;
  if (!Number.isFinite(minT) || !Number.isFinite(maxT) || stateMap.size === 0) {
    return <span className="sv-spark-empty" />;
  }

  const logMin = Math.log10(Math.max(1e-3, minT));
  const logMax = Math.log10(Math.max(minT * 1.01, maxT));
  const logSpan = Math.max(1e-4, logMax - logMin);

  const toX = (t: number) => {
    const frac = (Math.log10(Math.max(1e-3, t)) - logMin) / logSpan;
    return pad + Math.max(0, Math.min(1, frac)) * (S - pad * 2);
  };
  const toY = (pct: number) => {
    const frac = Math.max(0, Math.min(1, pct / 105));
    return S - pad - frac * (S - pad * 2);
  };

  const orderedStates = states.length ? states : Array.from(stateMap.keys()).sort();

  return (
    <svg
      className="sv-spark"
      width={S}
      height={S}
      viewBox={`0 0 ${S} ${S}`}
      aria-hidden="true"
    >
      {orderedStates.map((st) => {
        const tMap = stateMap.get(st);
        if (!tMap || !tMap.size) return null;
        const pts = Array.from(tMap.entries())
          .sort((a, b) => a[0] - b[0])
          .map(([t, vals]) => {
            const mean = vals.reduce((s, v) => s + v, 0) / vals.length;
            return [toX(t), toY(mean)] as const;
          });
        const color = stateColorMap.get(st) || '#74ade8';
        if (pts.length === 1) {
          return <circle key={st} cx={pts[0][0]} cy={pts[0][1]} r={1.8} fill={color} />;
        }
        const poly = pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
        return (
          <polyline
            key={st}
            points={poly}
            fill="none"
            stroke={color}
            strokeWidth={1.5}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        );
      })}
    </svg>
  );
};

export const StructureViewerView: React.FC<StructureViewerViewProps> = ({
  projectDir,
  projectName,
  proteinSequence,
  ntermFastExchange,
  projectStates,
  plotColors = null,
  peptides,
  activePeptideId,
  gridData,
  gridLoading,
  hasPfnet,
  pfnetSummary = null,
  theme,
  websiteDemo = false,
  onRefreshGrid,
  onSelectPeptide,
  onToast,
}) => {
  const [structData, setStructData] = useState<StructureResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyMsg, setBusyMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);

  // Remote fetch form
  const [fetchSource, setFetchSource] = useState<'rcsb' | 'alphafold'>('rcsb');
  const [fetchId, setFetchId] = useState('');

  // Visualization controls
  const [colorMode, setColorMode] = useState<StructureColorMode>('uptake');
  const [pfnetField, setPfnetField] = useState<'dg' | 'conf'>('dg');
  const [pfnetResMode, setPfnetResMode] = useState<PfnetResolutionDisplayMode>('mark');
  const [repMode, setRepMode] = useState<StructureRepMode>('cartoon');
  const [hideRejected, setHideRejected] = useState(true);
  const [whiteBg, setWhiteBg] = useState(false);
  const [showActiveSticks, setShowActiveSticks] = useState(false);
  const [colorSettings, setColorSettings] = useState<StructureColorSettings>(() =>
    loadSavedStructureColors(),
  );
  const [paletteOpen, setPaletteOpen] = useState(false);
  const paletteWrapRef = useRef<HTMLDivElement | null>(null);
  const [replaceOpen, setReplaceOpen] = useState(false);
  const replaceWrapRef = useRef<HTMLDivElement | null>(null);
  const [scriptsOpen, setScriptsOpen] = useState(false);
  const scriptsWrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    try {
      window.localStorage.setItem(STRUCTURE_COLORS_STORAGE_KEY, JSON.stringify(colorSettings));
    } catch {
      // ignore storage errors
    }
  }, [colorSettings]);

  useEffect(() => {
    if (!paletteOpen && !replaceOpen && !scriptsOpen) return;
    const onDocDown = (e: MouseEvent) => {
      if (paletteOpen && paletteWrapRef.current && !paletteWrapRef.current.contains(e.target as Node)) {
        setPaletteOpen(false);
      }
      if (replaceOpen && replaceWrapRef.current && !replaceWrapRef.current.contains(e.target as Node)) {
        setReplaceOpen(false);
      }
      if (scriptsOpen && scriptsWrapRef.current && !scriptsWrapRef.current.contains(e.target as Node)) {
        setScriptsOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setPaletteOpen(false);
        setReplaceOpen(false);
        setScriptsOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocDown);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [paletteOpen, replaceOpen, scriptsOpen]);

  const activePaletteKey: PaletteModeKey | null =
    colorMode === 'peptide'
      ? null
      : colorMode === 'pfnet' && pfnetField === 'conf'
      ? 'pfnet_conf'
      : colorMode;

  const updateActiveModePalette = useCallback(
    (patch: Partial<ModePaletteOverride>) => {
      if (!activePaletteKey) return;
      setColorSettings((prev) => {
        const cur = prev.modes[activePaletteKey] ?? {
          presetId: DEFAULT_MODE_PRESET[activePaletteKey],
        };
        return {
          ...prev,
          modes: {
            ...prev.modes,
            [activePaletteKey]: { ...cur, ...patch },
          },
        };
      });
    },
    [activePaletteKey],
  );

  const resetActiveModePalette = useCallback(() => {
    setColorSettings((prev) => {
      if (!activePaletteKey) {
        return { ...prev, peptideAccent: null, uncoveredColor: null };
      }
      const nextModes = { ...prev.modes };
      delete nextModes[activePaletteKey];
      return { ...prev, modes: nextModes, uncoveredColor: null };
    });
  }, [activePaletteKey]);

  // State & Timepoint controls
  const states = useMemo(
    () => (projectStates.length ? projectStates : gridData?.states || []),
    [projectStates, gridData?.states],
  );
  const [stateA, setStateA] = useState<string>('');
  const [stateB, setStateB] = useState<string>('');
  const [selectedTimeSec, setSelectedTimeSec] = useState<StructureTimeSelection>(null);

  // Local offset input text (for smooth editing before committing)
  const [offsetInput, setOffsetInput] = useState('0');

  // Hover & click residue inspection
  const [hoveredRes, setHoveredRes] = useState<HoveredResidue | null>(null);
  const [selectedRes, setSelectedRes] = useState<SelectedResidue | null>(null);

  // 3Dmol dynamic module & viewer refs
  const containerRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const viewerRef = useRef<any>(null);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const molModuleRef = useRef<any>(null);
  const initialViewRef = useRef<number[] | null>(null);
  const [engineReady, setEngineReady] = useState(false);
  const [modelVersion, setModelVersion] = useState(0);

  // Keep latest chain/offset in ref for 3Dmol callbacks
  const metaRef = useRef(structData?.meta ?? null);
  metaRef.current = structData?.meta ?? null;

  // Load persisted structure when project changes or PFNet state updates
  const reloadStructure = useCallback(async () => {
    if (websiteDemo) return;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchStructure();
      setStructData(data);
      setOffsetInput(String(data.meta?.residue_offset ?? 0));
      setSelectedRes(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [websiteDemo]);

  useEffect(() => {
    void reloadStructure();
  }, [projectDir, hasPfnet, reloadStructure]);

  // Sync default stateA / stateB
  useEffect(() => {
    if (!states.length) return;
    setStateA((prev) => (prev && states.includes(prev) ? prev : states[0]));
    setStateB((prev) =>
      prev && states.includes(prev)
        ? prev
        : states.length > 1
        ? states[1]
        : states[0],
    );
  }, [states]);

  // Available timepoints for active mode/state
  const availableTimepoints = useMemo(() => {
    if (colorMode === 'uptake' && stateA) {
      return getAvailableTimepoints(gridData, stateA, hideRejected);
    }
    if (colorMode === 'diff' && stateA && stateB) {
      return getDiffTimepoints(gridData, stateA, stateB, hideRejected);
    }
    return getAvailableTimepoints(gridData, undefined, hideRejected);
  }, [gridData, colorMode, stateA, stateB, hideRejected]);

  const hasAnyTimepoints = useMemo(
    () =>
      colorMode === 'diff'
        ? getAvailableTimepoints(gridData, stateA, hideRejected).length > 0 &&
          getAvailableTimepoints(gridData, stateB, hideRejected).length > 0
        : availableTimepoints.length > 0,
    [colorMode, gridData, stateA, stateB, hideRejected, availableTimepoints.length],
  );

  const timeOptions = useMemo<Array<'avg' | number>>(
    () => (hasAnyTimepoints ? ['avg', ...availableTimepoints] : []),
    [hasAnyTimepoints, availableTimepoints],
  );

  useEffect(() => {
    if (!hasAnyTimepoints) {
      setSelectedTimeSec(null);
      return;
    }
    setSelectedTimeSec((prev) => {
      if (prev === 'avg') return 'avg';
      if (prev != null && availableTimepoints.includes(prev)) return prev;
      if (!availableTimepoints.length) return 'avg';
      // Pick a middle exact timepoint by default so uptake contrast is immediately visible
      return availableTimepoints[Math.floor(availableTimepoints.length / 2)];
    });
  }, [hasAnyTimepoints, availableTimepoints]);

  // Resolve PFNet ΔG (kJ/mol) and log10(PF) from backend or compute client-side from log_kex
  const resolvedPfnet = useMemo(() => {
    if (structData?.pfnet_dg_kj_mol?.some((v) => v != null)) {
      return {
        dgKjMol: structData.pfnet_dg_kj_mol,
        logPf: structData.pfnet_log_pf ?? null,
      };
    }
    if (structData?.pfnet_log_kex?.some((v) => v != null)) {
      const seq = structData.pfnet_sequence || structData.protein_sequence || proteinSequence;
      if (seq) {
        const res = computePfnetDgClient(
          seq,
          structData.pfnet_log_kex,
          pfnetSummary?.temperature_k ?? 293.15,
          pfnetSummary?.ph_read ?? 7.0,
          pfnetSummary?.d2o_saturation ?? gridData?.d2o_fraction ?? 1.0,
        );
        return { dgKjMol: res.dgKjMol, logPf: res.logPf };
      }
    }
    return { dgKjMol: null, logPf: null };
  }, [
    structData?.pfnet_dg_kj_mol,
    structData?.pfnet_log_pf,
    structData?.pfnet_log_kex,
    structData?.pfnet_sequence,
    structData?.protein_sequence,
    proteinSequence,
    pfnetSummary?.temperature_k,
    pfnetSummary?.ph_read,
    pfnetSummary?.d2o_saturation,
    gridData?.d2o_fraction,
  ]);

  const pfnetAvailable = Boolean(resolvedPfnet.dgKjMol?.some((v) => v != null));
  useEffect(() => {
    if (colorMode === 'diff' && states.length < 2) setColorMode('uptake');
    if (colorMode === 'pfnet' && !pfnetAvailable) setColorMode('uptake');
  }, [colorMode, states.length, pfnetAvailable]);

  // Compute residue-level metrics & colors
  const metrics = useMemo(
    () =>
      computeResidueMetrics({
        mode: colorMode,
        gridData,
        activePeptideId,
        stateA,
        stateB,
        timeSec: selectedTimeSec,
        hideRejected,
        ntermFastExchange,
        pfnetDgKjMol: resolvedPfnet.dgKjMol,
        pfnetConfidence: structData?.pfnet_confidence ?? null,
        pfnetField,
        colorSettings,
        theme,
      }),
    [
      colorMode,
      gridData,
      activePeptideId,
      stateA,
      stateB,
      selectedTimeSec,
      hideRejected,
      ntermFastExchange,
      resolvedPfnet.dgKjMol,
      structData?.pfnet_confidence,
      pfnetField,
      colorSettings,
      theme,
    ],
  );

  // Exact HX-MS peptide-overlap resolution map (single-resolved vs multi-residue block)
  const resolutionMap = useMemo(
    () =>
      computeResolutionMap({
        gridData,
        proteinSequence: structData?.protein_sequence || proteinSequence,
        ntermFastExchange,
        hideRejected,
      }),
    [gridData, structData?.protein_sequence, proteinSequence, ntermFastExchange, hideRejected],
  );

  const singleResolvedSet = useMemo(() => {
    const s = new Set<number>();
    for (const [res, info] of resolutionMap.entries()) {
      if (info.singleResolved) s.add(res);
    }
    return s;
  }, [resolutionMap]);

  const pfnetResolutionCounts = useMemo(() => {
    let single = 0;
    let block = 0;
    if (colorMode === 'pfnet') {
      for (const res of metrics.values.keys()) {
        if (singleResolvedSet.has(res)) single++;
        else block++;
      }
    }
    return { single, block };
  }, [colorMode, metrics.values, singleResolvedSet]);

  const activePeptide = useMemo(
    () => peptides.find((p) => p.peptide_id === activePeptideId) ?? null,
    [peptides, activePeptideId],
  );

  // Lazily import 3dmol when component mounts
  useEffect(() => {
    let cancelled = false;
    import('3dmol')
      .then((mod) => {
        if (cancelled) return;
        // Handle both ESM namespace and default UMD interop
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const resolved = (mod as any).createViewer ? mod : (mod as any).default ?? mod;
        molModuleRef.current = resolved;
        setEngineReady(true);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(`Failed to load 3Dmol viewer engine: ${String(err)}`);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Initialize / teardown 3Dmol WebGL viewer whenever structure is loaded and container mounts
  const hasLoadedModel = Boolean(structData?.loaded && structData.content && structData.meta);

  useEffect(() => {
    if (!engineReady || !hasLoadedModel || !containerRef.current || !molModuleRef.current) {
      if (viewerRef.current) {
        try {
          viewerRef.current.clear();
        } catch {
          // ignore cleanup errors
        }
        viewerRef.current = null;
      }
      return;
    }

    const $3Dmol = molModuleRef.current;
    const el = containerRef.current;
    el.innerHTML = '';

    const bgHex = whiteBg ? '#ffffff' : theme === 'light' ? '#f6f7f9' : '#1e222a';
    const viewer = $3Dmol.createViewer(el, {
      backgroundColor: bgHex,
      antialias: true,
      cartoonQuality: 12,
    });
    viewerRef.current = viewer;

    const fmt = structData!.meta!.format === 'cif' ? 'cif' : 'pdb';
    viewer.addModel(structData!.content!, fmt);

    // Register residue hover & click callbacks
    viewer.setHoverDuration(60);
    viewer.setHoverable(
      {},
      true,
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      (atom: any) => {
        if (!atom || atom.resi == null) return;
        const m = metaRef.current;
        const off = m?.residue_offset ?? 0;
        setHoveredRes({
          chain: String(atom.chain || m?.chain || 'A'),
          structResi: Number(atom.resi),
          projResi: Number(atom.resi) + off,
          resn: String(atom.resn || ''),
        });
      },
      () => {
        setHoveredRes(null);
      },
    );

    viewer.setClickable(
      {},
      true,
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      (atom: any) => {
        if (!atom || atom.resi == null) return;
        const m = metaRef.current;
        const off = m?.residue_offset ?? 0;
        setSelectedRes({
          chain: String(atom.chain || m?.chain || 'A'),
          structResi: Number(atom.resi),
          projResi: Number(atom.resi) + off,
          resn: String(atom.resn || ''),
        });
      },
    );

    viewer.zoomTo();
    viewer.render();
    try {
      const v = viewer.getView();
      if (Array.isArray(v) && v.length >= 8) {
        initialViewRef.current = [...v];
      }
    } catch {
      initialViewRef.current = null;
    }
    setModelVersion((v) => v + 1);

    const ro = new ResizeObserver(() => {
      try {
        viewer.resize();
        viewer.render();
      } catch {
        // ignore resize race on unmount
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      try {
        viewer.clear();
      } catch {
        // ignore cleanup errors
      }
      viewerRef.current = null;
    };
    // Intentionally rebuild model only when content or format changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engineReady, hasLoadedModel, structData?.content, structData?.meta?.format]);

  // Apply styling, colors, background, and representation reactively (fast, no model reload)
  useEffect(() => {
    const viewer = viewerRef.current;
    const $3Dmol = molModuleRef.current;
    const meta = structData?.meta;
    if (!viewer || !$3Dmol || !meta) return;

    const bgHex = whiteBg ? '#ffffff' : theme === 'light' ? '#f6f7f9' : '#1e222a';
    viewer.setBackgroundColor(bgHex, 1.0);

    const targetChain = meta.chain;
    const offset = meta.residue_offset;
    const uncoveredColor =
      colorSettings.uncoveredColor || (whiteBg || theme === 'light' ? '#cbd2de' : '#525b6c');
    const otherChainColor = whiteBg || theme === 'light' ? '#e2e6ee' : '#3a414f';

    viewer.removeAllSurfaces();
    viewer.setStyle({}, {});

    // Dim non-selected chains if multi-chain structure
    if (meta.chains.length > 1) {
      viewer.setStyle(
        { chain: targetChain, invert: true },
        {
          cartoon: {
            color: otherChainColor,
            opacity: 0.32,
          },
        },
      );
    }

    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const colorfunc = (atom: any): string => {
      const projRes = Number(atom.resi) + offset;
      if (colorMode === 'pfnet' && pfnetResMode === 'single' && !singleResolvedSet.has(projRes)) {
        return uncoveredColor;
      }
      return metrics.colors.get(projRes) ?? uncoveredColor;
    };

    const isPfnetStratified = colorMode === 'pfnet' && pfnetResMode !== 'all';
    const singleStructResList: number[] = [];
    if (isPfnetStratified) {
      for (const projRes of metrics.values.keys()) {
        if (singleResolvedSet.has(projRes)) {
          singleStructResList.push(projRes - offset);
        }
      }
    }

    if (repMode === 'cartoon') {
      if (isPfnetStratified) {
        // Softer translucent cartoon across non-single-resolved residues
        viewer.setStyle(
          { chain: targetChain },
          {
            cartoon: {
              colorfunc,
              arrows: true,
              thickness: 0.42,
              opacity: pfnetResMode === 'single' ? 0.38 : 0.65,
            },
          },
        );
        // Full-opacity cartoon on single-resolved residues
        if (singleStructResList.length > 0) {
          viewer.setStyle(
            { chain: targetChain, resi: singleStructResList },
            {
              cartoon: {
                colorfunc,
                arrows: true,
                thickness: 0.42,
                opacity: 1.0,
              },
            },
          );
        }
      } else {
        viewer.setStyle(
          { chain: targetChain },
          {
            cartoon: {
              colorfunc,
              arrows: true,
              thickness: 0.42,
            },
          },
        );
      }
    } else if (repMode === 'cartoon_sticks') {
      viewer.setStyle(
        { chain: targetChain },
        {
          cartoon: {
            colorfunc,
            arrows: true,
            opacity: isPfnetStratified ? (pfnetResMode === 'single' ? 0.38 : 0.65) : 0.85,
          },
          stick: {
            colorfunc,
            radius: 0.13,
          },
        },
      );
      if (isPfnetStratified && singleStructResList.length > 0) {
        viewer.setStyle(
          { chain: targetChain, resi: singleStructResList },
          {
            cartoon: {
              colorfunc,
              arrows: true,
              opacity: 1.0,
            },
            stick: {
              colorfunc,
              radius: 0.13,
            },
          },
        );
      }
    } else {
      // Surface mode: keep subtle cartoon underneath and add fast VDW surface
      viewer.setStyle(
        { chain: targetChain },
        {
          cartoon: {
            colorfunc,
            opacity: 0.45,
          },
        },
      );
      const surfType = $3Dmol.SurfaceType?.VDW ?? 1;
      viewer.addSurface(
        surfType,
        {
          opacity: 0.94,
          colorfunc,
        },
        { chain: targetChain },
      );
    }

    // Highlight active peptide with sticks in 'peptide' mode or when explicitly requested
    if (
      activePeptide &&
      activePeptide.start != null &&
      activePeptide.end != null &&
      (colorMode === 'peptide' || showActiveSticks)
    ) {
      const sStruct = activePeptide.start - offset;
      const eStruct = activePeptide.end - offset;
      const hiColor =
        colorSettings.peptideAccent || (theme === 'dark' ? '#e5c07b' : '#d97706');
      viewer.addStyle(
        { chain: targetChain, resi: `${sStruct}-${eStruct}` },
        {
          stick: {
            color: colorMode === 'peptide' ? hiColor : undefined,
            colorfunc: colorMode === 'peptide' ? undefined : colorfunc,
            radius: 0.16,
          },
        },
      );
    }

    // Highlight clicked residue with a crisp white/gold sphere on CA
    if (selectedRes) {
      viewer.addStyle(
        { chain: selectedRes.chain, resi: selectedRes.structResi, atom: 'CA' },
        {
          sphere: {
            radius: 0.72,
            color: theme === 'dark' ? '#ffffff' : '#111827',
            opacity: 0.92,
          },
        },
      );
    }

    viewer.render();
  }, [
    modelVersion,
    structData?.meta,
    metrics,
    repMode,
    colorMode,
    pfnetResMode,
    singleResolvedSet,
    activePeptide,
    showActiveSticks,
    selectedRes,
    colorSettings,
    theme,
    whiteBg,
  ]);

  // Handlers for loading / updating / deleting structure
  const handleFileUpload = useCallback(
    async (file: File) => {
      setError(null);
      setBusyMsg(`Loading ${file.name}...`);
      try {
        if (websiteDemo) {
          const text = await file.text();
          const meta = parseLocalStructureClientMeta(file.name, text);
          setStructData({
            loaded: true,
            meta,
            content: text,
            protein_sequence: proteinSequence,
            pfnet_log_kex: null,
            pfnet_dg_kj_mol: null,
            pfnet_log_pf: null,
            pfnet_confidence: null,
            pfnet_sequence: null,
          });
          setOffsetInput('0');
          setSelectedRes(null);
          onToast(`Loaded ${meta.name} locally`);
          return;
        }
        const data = await uploadStructureFile(file);
        setStructData(data);
        setOffsetInput(String(data.meta?.residue_offset ?? 0));
        setSelectedRes(null);
        onToast(`Loaded ${data.meta?.name || file.name}`);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusyMsg(null);
      }
    },
    [websiteDemo, proteinSequence, onToast],
  );

  const handleBrowseStructure = useCallback(async () => {
    if (!websiteDemo && local && window.hxscope?.pickFiles) {
      const picked = await window.hxscope.pickFiles({
        title: 'Select Structure File (.pdb or .cif)',
        multiple: false,
        extensions: ['pdb', 'cif', 'mmcif', 'ent'],
      });
      if (picked && picked.length > 0) {
        setError(null);
        setBusyMsg('Loading structure...');
        try {
          const data = await loadStructurePath(picked[0]);
          setStructData(data);
          setOffsetInput(String(data.meta?.residue_offset ?? 0));
          setSelectedRes(null);
          onToast(`Loaded ${data.meta?.name || 'structure'}`);
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
        } finally {
          setBusyMsg(null);
        }
      }
      return;
    }
    fileInputRef.current?.click();
  }, [websiteDemo, onToast]);

  const handleFetchRemote = useCallback(
    async (e?: React.FormEvent) => {
      if (e) e.preventDefault();
      const id = fetchId.trim();
      if (!id) return;
      setError(null);
      setBusyMsg(
        fetchSource === 'rcsb'
          ? `Fetching PDB ${id.toUpperCase()}...`
          : `Fetching AlphaFold ${id.toUpperCase()}...`,
      );
      try {
        const data = await fetchRemoteStructure(fetchSource, id);
        setStructData(data);
        setOffsetInput(String(data.meta?.residue_offset ?? 0));
        setSelectedRes(null);
        setFetchId('');
        setReplaceOpen(false);
        onToast(`Fetched ${data.meta?.name || id.toUpperCase()}`);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusyMsg(null);
      }
    },
    [fetchId, fetchSource, onToast],
  );

  const handleChangeChain = useCallback(
    async (nextChain: string) => {
      if (!structData?.meta) return;
      const chainInfo = structData.meta.chains.find((c) => c.id === nextChain);
      const suggestedOff = chainInfo?.suggested_offset ?? structData.meta.residue_offset;
      if (websiteDemo) {
        setStructData((prev) =>
          prev && prev.meta
            ? {
                ...prev,
                meta: {
                  ...prev.meta,
                  chain: nextChain,
                  residue_offset: suggestedOff,
                },
              }
            : prev,
        );
        setOffsetInput(String(suggestedOff));
        return;
      }
      try {
        const data = await updateStructureSettings({
          chain: nextChain,
          residue_offset: suggestedOff,
        });
        setStructData(data);
        setOffsetInput(String(data.meta?.residue_offset ?? 0));
        setSelectedRes(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [structData?.meta, websiteDemo],
  );

  const handleCommitOffset = useCallback(
    async (raw: string) => {
      const parsed = parseInt(raw, 10);
      if (!Number.isFinite(parsed) || !structData?.meta) return;
      if (parsed === structData.meta.residue_offset) return;
      if (websiteDemo) {
        setStructData((prev) =>
          prev && prev.meta
            ? { ...prev, meta: { ...prev.meta, residue_offset: parsed } }
            : prev,
        );
        return;
      }
      try {
        const data = await updateStructureSettings({ residue_offset: parsed });
        setStructData(data);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [structData?.meta, websiteDemo],
  );

  const handleDeleteStructure = useCallback(async () => {
    if (websiteDemo) {
      setStructData(null);
      setSelectedRes(null);
      return;
    }
    try {
      const data = await deleteStructure();
      setStructData(data);
      setSelectedRes(null);
      onToast('Structure removed');
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [websiteDemo, onToast]);

  const handleResetView = useCallback(() => {
    const viewer = viewerRef.current;
    if (!viewer) return;
    if (initialViewRef.current && typeof viewer.setView === 'function') {
      viewer.setView([...initialViewRef.current]);
    } else {
      viewer.zoomTo();
    }
    viewer.render();
  }, []);

  const handleExportPng = useCallback(() => {
    const viewer = viewerRef.current;
    const hostEl = containerRef.current;
    if (!viewer || !structData?.meta) return;
    const bgHex = whiteBg ? '#ffffff' : theme === 'light' ? '#f6f7f9' : '#1e222a';
    const canvas: HTMLCanvasElement | null =
      typeof viewer.getCanvas === 'function' ? viewer.getCanvas() : null;
    const renderer = viewer.renderer;
    const origCssW = canvas?.style.width ?? '';
    const origCssH = canvas?.style.height ?? '';
    const origW = hostEl?.clientWidth || viewer.WIDTH || 900;
    const origH = hostEl?.clientHeight || viewer.HEIGHT || 600;
    let resized = false;
    let outW = canvas?.width || origW;
    let outH = canvas?.height || origH;

    try {
      // Supersample WebGL buffer to ~3200px on the long edge (capped to WebGL limits)
      if (renderer && typeof renderer.setSize === 'function' && canvas) {
        const gl = renderer._gl;
        const maxDim = gl
          ? Math.min(
              4096,
              Number(gl.getParameter(gl.MAX_RENDERBUFFER_SIZE) || 4096),
              Number(gl.getParameter(gl.MAX_TEXTURE_SIZE) || 4096),
            )
          : 4096;
        const curDpr = Math.max(1, Number(renderer.devicePixelRatio || window.devicePixelRatio || 1));
        const curLong = Math.max(origW, origH) * curDpr;
        const targetLong = Math.min(maxDim, Math.max(3200, curLong));
        const mul = targetLong / Math.max(1, curLong);
        if (mul > 1.05) {
          const hiW = Math.floor(origW * mul);
          const hiH = Math.floor(origH * mul);
          renderer.setSize(hiW, hiH);
          // Keep displayed CSS size unchanged so the layout never flickers
          canvas.style.width = origCssW || `${origW}px`;
          canvas.style.height = origCssH || `${origH}px`;
          resized = true;
          outW = canvas.width;
          outH = canvas.height;
        }
      }

      viewer.setBackgroundColor(bgHex, 0.0);
      viewer.render();
      const uri: string = viewer.pngURI();
      const a = document.createElement('a');
      a.href = uri;
      a.download = `${projectName || 'hxscope'}_${structData.meta.name}_${colorMode}.png`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      onToast(`Exported PNG (${outW}×${outH})`);
    } catch (err) {
      setError(`PNG export failed: ${String(err)}`);
    } finally {
      try {
        if (resized && renderer && typeof renderer.setSize === 'function') {
          renderer.setSize(origW, origH);
          if (canvas) {
            canvas.style.width = origCssW || `${origW}px`;
            canvas.style.height = origCssH || `${origH}px`;
          }
        }
        viewer.setBackgroundColor(bgHex, 1.0);
        viewer.render();
      } catch {
        // ignore restore errors
      }
    }
  }, [projectName, structData?.meta, colorMode, whiteBg, theme, onToast]);

  const handleExportPymol = useCallback(() => {
    if (!structData?.meta) return;
    const script = generatePymolScript({
      meta: structData.meta,
      metrics,
      repMode,
      uncoveredColor: colorSettings.uncoveredColor,
      pfnetResMode: colorMode === 'pfnet' ? pfnetResMode : 'all',
      singleResolvedResidues: colorMode === 'pfnet' ? singleResolvedSet : undefined,
    });
    triggerTextDownload(
      `${projectName || 'hxscope'}_${structData.meta.name}_${colorMode}.pml`,
      script,
    );
    onToast('Exported PyMOL (.pml)');
  }, [
    projectName,
    structData?.meta,
    metrics,
    repMode,
    colorMode,
    pfnetResMode,
    singleResolvedSet,
    colorSettings.uncoveredColor,
    onToast,
  ]);

  const handleExportChimerax = useCallback(() => {
    if (!structData?.meta) return;
    const script = generateChimeraxScript({
      meta: structData.meta,
      metrics,
      repMode,
      uncoveredColor: colorSettings.uncoveredColor,
      pfnetResMode: colorMode === 'pfnet' ? pfnetResMode : 'all',
      singleResolvedResidues: colorMode === 'pfnet' ? singleResolvedSet : undefined,
    });
    triggerTextDownload(
      `${projectName || 'hxscope'}_${structData.meta.name}_${colorMode}.cxc`,
      script,
    );
    onToast('Exported ChimeraX (.cxc)');
  }, [
    projectName,
    structData?.meta,
    metrics,
    repMode,
    colorMode,
    pfnetResMode,
    singleResolvedSet,
    colorSettings.uncoveredColor,
    onToast,
  ]);

  const stepTimepoint = useCallback(
    (delta: number) => {
      if (!timeOptions.length || selectedTimeSec == null) return;
      const idx = timeOptions.indexOf(selectedTimeSec);
      if (idx < 0) return;
      const nextIdx = Math.max(0, Math.min(timeOptions.length - 1, idx + delta));
      setSelectedTimeSec(timeOptions[nextIdx]);
    },
    [timeOptions, selectedTimeSec],
  );

  // Format scalar metric value cleanly for hover HUD & inspector
  const formatMetricValue = useCallback(
    (projRes: number): string | null => {
      const val = metrics.values.get(projRes);
      if (val == null || !Number.isFinite(val)) return null;
      if (colorMode === 'peptide') return 'Active peptide';
      if (colorMode === 'coverage') return `${Math.round(val)} ${val === 1 ? 'peptide' : 'peptides'}`;
      if (colorMode === 'uptake') return `${val.toFixed(1)}% D`;
      if (colorMode === 'diff') return `${val >= 0 ? '+' : ''}${val.toFixed(1)} Δ%D`;
      if (colorMode === 'pfnet') {
        const conf = structData?.pfnet_confidence?.[projRes - 1];
        const dg = resolvedPfnet.dgKjMol?.[projRes - 1];
        if (pfnetField === 'conf') {
          const dgPart = dg != null ? ` · ΔG ${dg.toFixed(1)} kJ/mol` : '';
          return `Conf ${val.toFixed(2)}${dgPart}`;
        }
        const confPart = conf != null ? ` · conf ${conf.toFixed(2)}` : '';
        return `ΔG ${val.toFixed(1)} kJ/mol${confPart}`;
      }
      return val.toFixed(2);
    },
    [metrics.values, colorMode, pfnetField, structData?.pfnet_confidence, resolvedPfnet.dgKjMol],
  );

  const selectedCoveringPeptides: UptakeGridPeptide[] = useMemo(() => {
    if (!selectedRes) return [];
    return metrics.peptidesByRes.get(selectedRes.projResi) || [];
  }, [selectedRes, metrics.peptidesByRes]);

  const selectedUniquePeptides: UptakeGridPeptide[] = useMemo(() => {
    const bySpan = new Map<string, UptakeGridPeptide>();
    for (const pep of selectedCoveringPeptides) {
      const key = `${pep.start}-${pep.end}`;
      const prev = bySpan.get(key);
      if (!prev) {
        bySpan.set(key, pep);
      } else if (pep.peptide_id === activePeptideId) {
        bySpan.set(key, pep);
      } else if (
        prev.peptide_id !== activePeptideId &&
        (QC_RANK[pep.peptide_qc] ?? 0) > (QC_RANK[prev.peptide_qc] ?? 0)
      ) {
        bySpan.set(key, pep);
      }
    }
    return Array.from(bySpan.values());
  }, [selectedCoveringPeptides, activePeptideId]);

  const stateColorMap = useMemo(
    () => buildStateColorMap(states, theme, plotColors?.states),
    [states, theme, plotColors?.states],
  );

  const selectedResSummary = useMemo(() => {
    if (!selectedRes) return null;
    return computeSingleResidueSummary({
      projRes: selectedRes.projResi,
      peptides: selectedCoveringPeptides,
      d2oFraction: gridData?.d2o_fraction ?? 0.863,
      stateA,
      stateB,
      timeSec: selectedTimeSec ?? 'avg',
      ntermFastExchange,
    });
  }, [
    selectedRes,
    selectedCoveringPeptides,
    gridData?.d2o_fraction,
    stateA,
    stateB,
    selectedTimeSec,
    ntermFastExchange,
  ]);

  const legendGradientCss = useMemo(() => {
    const stops = metrics.legendStops.map((s) => `${s.color} ${s.pct}%`).join(', ');
    return `linear-gradient(90deg, ${stops})`;
  }, [metrics.legendStops]);

  const hiddenFileInput = (
    <input
      ref={fileInputRef}
      type="file"
      accept=".pdb,.cif,.mmcif,.ent"
      style={{ display: 'none' }}
      onChange={(e) => {
        const f = e.target.files?.[0];
        if (f) void handleFileUpload(f);
        e.target.value = '';
      }}
    />
  );

  return (
    <div
      className="sv-root"
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        const f = e.dataTransfer.files?.[0];
        if (f) void handleFileUpload(f);
      }}
    >
      {hiddenFileInput}

      {error && (
        <div className="error-banner" style={{ margin: '10px 18px 0 18px' }}>
          <span>{error}</span>
          <button
            type="button"
            className="btn-ghost"
            style={{ marginLeft: 'auto', padding: '1px 6px' }}
            onClick={() => setError(null)}
          >
            <X size={12} />
          </button>
        </div>
      )}

      {!hasLoadedModel ? (
        <div className="sv-empty-wrap">
          <div className={`sv-dropcard${dragOver ? ' drag-over' : ''}`}>
            <div className="sv-drop-title">3D Protein Structure Viewer</div>
            <p className="sv-drop-sub">
              Load a <code>.pdb</code> or <code>.cif</code> (mmCIF) model to map HX-MS peptide
              coverage, deuterium uptake (<code>%D</code>), state differences (<code>Δ%D</code>),
              and PFNet protection factors directly onto the 3D fold.
            </p>

            <div className="sv-upload-area">
              <button
                type="button"
                className="btn-primary"
                disabled={Boolean(busyMsg) || loading}
                onClick={() => void handleBrowseStructure()}
              >
                <FileUp size={14} />
                <span>{busyMsg || 'Upload .pdb / .cif File'}</span>
              </button>
              <span className="sv-or-hint">or drag and drop a structure file anywhere here</span>
            </div>

            {!websiteDemo && (
              <form className="sv-fetch-row" onSubmit={(e) => void handleFetchRemote(e)}>
                <div className="seg">
                  <button
                    type="button"
                    className={fetchSource === 'rcsb' ? 'active' : ''}
                    onClick={() => setFetchSource('rcsb')}
                  >
                    RCSB PDB
                  </button>
                  <button
                    type="button"
                    className={fetchSource === 'alphafold' ? 'active' : ''}
                    onClick={() => setFetchSource('alphafold')}
                  >
                    AlphaFold DB
                  </button>
                </div>
                <input
                  type="text"
                  className="sv-id-input"
                  value={fetchId}
                  onChange={(e) => setFetchId(e.target.value)}
                  placeholder={fetchSource === 'rcsb' ? 'PDB ID (e.g. 1UBQ)' : 'UniProt ID (e.g. P0CG48)'}
                  disabled={Boolean(busyMsg)}
                />
                <button
                  type="submit"
                  className="btn-ghost"
                  disabled={!fetchId.trim() || Boolean(busyMsg)}
                >
                  <Globe size={13} />
                  <span>Fetch</span>
                </button>
              </form>
            )}

            <div className="sv-empty-note">
              Structures are saved inside <code>.hdxproj</code> and automatically aligned to your
              project protein sequence ({proteinSequence ? `${proteinSequence.length} aa` : 'no sequence set'}).
            </div>
          </div>
        </div>
      ) : (
        <>
          {/* Compact Top Controls */}
          <div className="sv-toolbar">
            <div className="sv-tb-row">
              <div className="sv-tb-group">
                <span className="sv-model-badge" title={`Source: ${structData!.meta!.source}`}>
                  <strong>{structData!.meta!.name}</strong>
                  <span className="sv-fmt-tag">{structData!.meta!.format.toUpperCase()}</span>
                </span>

                {structData!.meta!.chains.length > 0 && (
                  <label className="sv-inline-field" title="Active chain mapped to HX-MS peptides">
                    <span>Chain</span>
                    <select
                      className="sv-select"
                      value={structData!.meta!.chain}
                      onChange={(e) => void handleChangeChain(e.target.value)}
                    >
                      {structData!.meta!.chains.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.id} ({c.residue_count} aa
                          {c.match_fraction > 0 ? ` · ${Math.round(c.match_fraction * 100)}%` : ''})
                        </option>
                      ))}
                    </select>
                  </label>
                )}

                <label
                  className="sv-inline-field"
                  title="Residue numbering offset: project residue = structure residue + offset"
                >
                  <span>Offset</span>
                  <input
                    type="number"
                    className="sv-offset-input"
                    value={offsetInput}
                    onChange={(e) => setOffsetInput(e.target.value)}
                    onBlur={() => void handleCommitOffset(offsetInput)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void handleCommitOffset(offsetInput);
                    }}
                  />
                </label>

                {structData!.meta!.match_fraction > 0 && (
                  <span
                    className="sv-match-pill"
                    title="Sequence alignment match between selected chain and project protein sequence"
                  >
                    {Math.round(structData!.meta!.match_fraction * 100)}% match
                  </span>
                )}
              </div>

              <div className="sv-tb-group">
                <div className="seg" title="3D representation style">
                  <button
                    type="button"
                    className={repMode === 'cartoon' ? 'active' : ''}
                    onClick={() => setRepMode('cartoon')}
                  >
                    Cartoon
                  </button>
                  <button
                    type="button"
                    className={repMode === 'surface' ? 'active' : ''}
                    onClick={() => setRepMode('surface')}
                  >
                    Surface
                  </button>
                  <button
                    type="button"
                    className={repMode === 'cartoon_sticks' ? 'active' : ''}
                    onClick={() => setRepMode('cartoon_sticks')}
                  >
                    Sticks
                  </button>
                </div>
                <span className="tool-divider" />
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={handleExportPng}
                  title="Export high-resolution transparent PNG"
                >
                  <Download size={12} />
                  <span>PNG</span>
                </button>
                <div className="sv-pal-wrap" ref={scriptsWrapRef}>
                  <button
                    type="button"
                    className={scriptsOpen ? 'btn-ghost active' : 'btn-ghost'}
                    onClick={() => setScriptsOpen((v) => !v)}
                    title="Export PyMOL (.pml) or ChimeraX (.cxc) coloring script"
                  >
                    <Code2 size={12} />
                    <span>Script</span>
                    <ChevronDown size={11} />
                  </button>
                  {scriptsOpen && (
                    <div className="sv-script-menu" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setScriptsOpen(false);
                          handleExportPymol();
                        }}
                      >
                        <span>PyMOL Script</span>
                        <code>.pml</code>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          setScriptsOpen(false);
                          handleExportChimerax();
                        }}
                      >
                        <span>ChimeraX Script</span>
                        <code>.cxc</code>
                      </button>
                    </div>
                  )}
                </div>
                <span className="tool-divider" />
                <div className="sv-pal-wrap" ref={replaceWrapRef}>
                  <button
                    type="button"
                    className={replaceOpen ? 'btn-ghost active' : 'btn-ghost'}
                    onClick={() => setReplaceOpen((v) => !v)}
                    title="Replace structure from local file, RCSB PDB, or AlphaFold DB"
                  >
                    <FileUp size={12} />
                    <span>Replace</span>
                  </button>
                  {replaceOpen && (
                    <div
                      className="sv-pal-popover sv-replace-popover"
                      role="dialog"
                      aria-label="Replace structure"
                    >
                      <div className="sv-pal-hdr">
                        <span>Replace Structure</span>
                        <button
                          type="button"
                          className="sv-pal-reset"
                          onClick={() => setReplaceOpen(false)}
                          aria-label="Close replace popover"
                        >
                          <X size={12} />
                        </button>
                      </div>
                      <button
                        type="button"
                        className="btn-primary sv-replace-upload-btn"
                        disabled={Boolean(busyMsg)}
                        onClick={() => {
                          setReplaceOpen(false);
                          void handleBrowseStructure();
                        }}
                      >
                        <FileUp size={13} />
                        <span>Upload Local .pdb / .cif</span>
                      </button>
                      {!websiteDemo && (
                        <form
                          className="sv-replace-fetch"
                          onSubmit={(e) => void handleFetchRemote(e)}
                        >
                          <div className="sv-pal-sub">Fetch Remote</div>
                          <div className="seg sv-replace-seg">
                            <button
                              type="button"
                              className={fetchSource === 'rcsb' ? 'active' : ''}
                              onClick={() => setFetchSource('rcsb')}
                            >
                              RCSB PDB
                            </button>
                            <button
                              type="button"
                              className={fetchSource === 'alphafold' ? 'active' : ''}
                              onClick={() => setFetchSource('alphafold')}
                            >
                              AlphaFold DB
                            </button>
                          </div>
                          <div className="sv-replace-input-row">
                            <input
                              type="text"
                              className="sv-id-input"
                              value={fetchId}
                              onChange={(e) => setFetchId(e.target.value)}
                              placeholder={
                                fetchSource === 'rcsb' ? 'PDB ID (e.g. 1UBQ)' : 'UniProt (e.g. P0CG48)'
                              }
                              disabled={Boolean(busyMsg)}
                            />
                            <button
                              type="submit"
                              className="btn-ghost"
                              disabled={!fetchId.trim() || Boolean(busyMsg)}
                            >
                              <Globe size={12} />
                              <span>Fetch</span>
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => void handleDeleteStructure()}
                  title="Remove structure from project"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            </div>

            {/* Row 2: Fixed Color Mode Switcher (never shifts) + Right-Anchored Filters & Palette */}
            <div className="sv-tb-row sv-tb-mode-row">
              <div className="sv-tb-group">
                <div className="seg" role="tablist" aria-label="3D HX-MS color mode">
                  <button
                    type="button"
                    className={colorMode === 'peptide' ? 'active' : ''}
                    onClick={() => setColorMode('peptide')}
                  >
                    Peptide
                  </button>
                  <button
                    type="button"
                    className={colorMode === 'coverage' ? 'active' : ''}
                    onClick={() => setColorMode('coverage')}
                  >
                    Coverage
                  </button>
                  <button
                    type="button"
                    className={colorMode === 'uptake' ? 'active' : ''}
                    onClick={() => setColorMode('uptake')}
                  >
                    Uptake %D
                  </button>
                  {states.length >= 2 && (
                    <button
                      type="button"
                      className={colorMode === 'diff' ? 'active' : ''}
                      onClick={() => setColorMode('diff')}
                    >
                      Diff Δ%D
                    </button>
                  )}
                  {pfnetAvailable && (
                    <button
                      type="button"
                      className={colorMode === 'pfnet' ? 'active' : ''}
                      onClick={() => setColorMode('pfnet')}
                    >
                      PFNet
                    </button>
                  )}
                </div>
              </div>

              <div className="sv-tb-group">
                <label className="sv-check">
                  <input
                    type="checkbox"
                    checked={hideRejected}
                    onChange={(e) => setHideRejected(e.target.checked)}
                  />
                  <span>Hide Rej</span>
                </label>

                {colorMode !== 'peptide' && activePeptide && (
                  <label
                    className="sv-check"
                    title="Overlay sticks on the currently selected peptide in Peptide Explorer"
                  >
                    <input
                      type="checkbox"
                      checked={showActiveSticks}
                      onChange={(e) => setShowActiveSticks(e.target.checked)}
                    />
                    <span>Active Sticks</span>
                  </label>
                )}

                {/* Color Palette Customization Popover (right-aligned) */}
                <div className="sv-pal-wrap" ref={paletteWrapRef}>
                  <button
                    type="button"
                    className={paletteOpen ? 'btn-ghost active' : 'btn-ghost'}
                    onClick={() => setPaletteOpen((v) => !v)}
                    title="Customize 3D structure color palette and scale range"
                  >
                    <Palette size={12} />
                    <span>Palette</span>
                  </button>

                  {paletteOpen && (
                    <div
                      className="sv-pal-popover sv-pal-popover-right"
                      role="dialog"
                      aria-label="Structure color palette"
                    >
                      <div className="sv-pal-hdr">
                        <span>
                          {colorMode === 'peptide'
                            ? 'Peptide Highlight'
                            : colorMode === 'diff'
                            ? 'Multi-State Contrast'
                            : 'Single-State Palette'}
                        </span>
                        <button
                          type="button"
                          className="sv-pal-reset"
                          onClick={resetActiveModePalette}
                        >
                          Reset
                        </button>
                      </div>

                      {!activePaletteKey ? (
                        <div className="sv-pal-section">
                          <div className="sv-pal-row">
                            <span>Active Peptide</span>
                            <input
                              type="color"
                              className="sv-color-input"
                              value={
                                colorSettings.peptideAccent ||
                                (theme === 'dark' ? '#e5c07b' : '#d97706')
                              }
                              onChange={(e) =>
                                setColorSettings((prev) => ({
                                  ...prev,
                                  peptideAccent: e.target.value,
                                }))
                              }
                            />
                          </div>
                          <div className="sv-pal-swatches">
                            {PEPTIDE_SWATCHES.map((hex) => (
                              <button
                                key={hex}
                                type="button"
                                className={`sv-pal-swatch${
                                  (colorSettings.peptideAccent ||
                                    (theme === 'dark' ? '#e5c07b' : '#d97706')) === hex
                                    ? ' active'
                                    : ''
                                }`}
                                style={{ background: hex }}
                                onClick={() =>
                                  setColorSettings((prev) => ({ ...prev, peptideAccent: hex }))
                                }
                                aria-label={`Set highlight color ${hex}`}
                              />
                            ))}
                          </div>
                        </div>
                      ) : (
                        <>
                          <div className="sv-pal-grid">
                            {getPalettePresetsForMode(activePaletteKey).map((preset) => {
                              const activePresetId =
                                colorSettings.modes[activePaletteKey]?.presetId ||
                                DEFAULT_MODE_PRESET[activePaletteKey];
                              const isSelected = activePresetId === preset.id;
                              return (
                                <button
                                  key={preset.id}
                                  type="button"
                                  className={`sv-pal-preset${isSelected ? ' active' : ''}`}
                                  onClick={() =>
                                    updateActiveModePalette({
                                      presetId: preset.id,
                                    })
                                  }
                                >
                                  <span
                                    className="sv-pal-bar"
                                    style={{ background: stopsToGradientCss(preset.stops) }}
                                  />
                                  <span className="sv-pal-name">{preset.label}</span>
                                </button>
                              );
                            })}
                          </div>

                          <div className="sv-pal-section sv-pal-custom">
                            <div className="sv-pal-sub">Custom Ramp</div>
                            {(() => {
                              const curStops = resolveModeStops(activePaletteKey, colorSettings);
                              const curOv = colorSettings.modes[activePaletteKey];
                              const lowVal = curOv?.customLow || curStops[0][1];
                              const midVal =
                                curOv?.customMid ||
                                curStops[Math.floor(curStops.length / 2)][1];
                              const highVal =
                                curOv?.customHigh || curStops[curStops.length - 1][1];
                              return (
                                <div className="sv-pal-pickers">
                                  <label className="sv-pal-picker-item">
                                    <span>{colorMode === 'diff' ? 'Neg' : 'Low'}</span>
                                    <input
                                      type="color"
                                      className="sv-color-input"
                                      value={lowVal}
                                      onChange={(e) =>
                                        updateActiveModePalette({
                                          presetId: 'custom',
                                          customLow: e.target.value,
                                          customMid: midVal,
                                          customHigh: highVal,
                                        })
                                      }
                                    />
                                  </label>
                                  {colorMode === 'diff' && (
                                    <label className="sv-pal-picker-item">
                                      <span>Mid</span>
                                      <input
                                        type="color"
                                        className="sv-color-input"
                                        value={midVal}
                                        onChange={(e) =>
                                          updateActiveModePalette({
                                            presetId: 'custom',
                                            customLow: lowVal,
                                            customMid: e.target.value,
                                            customHigh: highVal,
                                          })
                                        }
                                      />
                                    </label>
                                  )}
                                  <label className="sv-pal-picker-item">
                                    <span>{colorMode === 'diff' ? 'Pos' : 'High'}</span>
                                    <input
                                      type="color"
                                      className="sv-color-input"
                                      value={highVal}
                                      onChange={(e) =>
                                        updateActiveModePalette({
                                          presetId: 'custom',
                                          customLow: lowVal,
                                          customMid: midVal,
                                          customHigh: e.target.value,
                                        })
                                      }
                                    />
                                  </label>
                                </div>
                              );
                            })()}
                          </div>

                          <div className="sv-pal-section sv-pal-custom">
                            <div className="sv-pal-sub">Scale Range (Auto if empty)</div>
                            {(() => {
                              const ov = colorSettings.modes[activePaletteKey];
                              const isConf = activePaletteKey === 'pfnet_conf';
                              const curMin = ov?.minVal;
                              const curMax = ov?.maxVal;
                              const parseBound = (raw: string): number | null => {
                                if (raw.trim() === '') return null;
                                const n = Number(raw);
                                return Number.isFinite(n) ? n : null;
                              };
                              return (
                                <div className="sv-pal-range-row">
                                  <label className="sv-pal-range-field">
                                    <span>Min</span>
                                    <input
                                      type="number"
                                      step={isConf ? '0.1' : 'any'}
                                      className="sv-range-input"
                                      placeholder={String(
                                        isConf || colorMode === 'pfnet'
                                          ? metrics.minVal.toFixed(1)
                                          : Math.round(metrics.minVal),
                                      )}
                                      value={curMin == null ? '' : String(curMin)}
                                      onChange={(e) =>
                                        updateActiveModePalette({
                                          minVal: parseBound(e.target.value),
                                        })
                                      }
                                    />
                                  </label>
                                  <label className="sv-pal-range-field">
                                    <span>Max</span>
                                    <input
                                      type="number"
                                      step={isConf ? '0.1' : 'any'}
                                      className="sv-range-input"
                                      placeholder={String(
                                        isConf || colorMode === 'pfnet'
                                          ? metrics.maxVal.toFixed(1)
                                          : Math.round(metrics.maxVal),
                                      )}
                                      value={curMax == null ? '' : String(curMax)}
                                      onChange={(e) =>
                                        updateActiveModePalette({
                                          maxVal: parseBound(e.target.value),
                                        })
                                      }
                                    />
                                  </label>
                                </div>
                              );
                            })()}
                          </div>

                          <div className="sv-pal-row sv-pal-footer-row">
                            <button
                              type="button"
                              className={
                                colorSettings.modes[activePaletteKey]?.reverse
                                  ? 'btn-ghost active'
                                  : 'btn-ghost'
                              }
                              onClick={() =>
                                updateActiveModePalette({
                                  reverse: !colorSettings.modes[activePaletteKey]?.reverse,
                                })
                              }
                            >
                              <ArrowLeftRight size={11} />
                              <span>Reverse</span>
                            </button>
                            <label className="sv-pal-picker-item">
                              <span>Uncovered</span>
                              <input
                                type="color"
                                className="sv-color-input"
                                value={
                                  colorSettings.uncoveredColor ||
                                  (whiteBg || theme === 'light' ? '#cbd2de' : '#525b6c')
                                }
                                onChange={(e) =>
                                  setColorSettings((prev) => ({
                                    ...prev,
                                    uncoveredColor: e.target.value,
                                  }))
                                }
                              />
                            </label>
                          </div>
                        </>
                      )}

                      {colorMode === 'peptide' && (
                        <div className="sv-pal-row sv-pal-footer-row">
                          <span>Other Residues</span>
                          <input
                            type="color"
                            className="sv-color-input"
                            value={
                              colorSettings.uncoveredColor ||
                              (whiteBg || theme === 'light' ? '#cbd2de' : '#525b6c')
                            }
                            onChange={(e) =>
                              setColorSettings((prev) => ({
                                ...prev,
                                uncoveredColor: e.target.value,
                              }))
                            }
                          />
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Interactive 3D Viewport */}
          <div className={`sv-stage${dragOver ? ' drag-over' : ''}`}>
            <div ref={containerRef} className="sv-canvas-host" />

            {/* Floating Top-Left Contextual Dock: Mode Options Pill + Viewport Controls Pill */}
            <div className="sv-stage-top-left">
              {colorMode === 'uptake' && states.length > 0 && (
                <div className="sv-float-pill">
                  <span className="sv-float-lbl">State</span>
                  <select
                    className="sv-select"
                    value={stateA}
                    onChange={(e) => setStateA(e.target.value)}
                    title="Protein state"
                  >
                    {states.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  {availableTimepoints.length > 0 && (
                    <>
                      <span className="sv-float-sep" />
                      <span className="sv-float-lbl">Time</span>
                      <div className="sv-time-stepper">
                        <button
                          type="button"
                          className="sv-step-btn"
                          onClick={() => stepTimepoint(-1)}
                          disabled={selectedTimeSec === timeOptions[0]}
                          title="Previous timepoint"
                        >
                          <ChevronLeft size={12} />
                        </button>
                        <select
                          className="sv-select sv-time-select"
                          value={selectedTimeSec == null ? '' : String(selectedTimeSec)}
                          onChange={(e) =>
                            setSelectedTimeSec(
                              e.target.value === 'avg' ? 'avg' : Number(e.target.value),
                            )
                          }
                          title="Deuteration timepoint (or average across all timepoints)"
                        >
                          <option value="avg">Avg</option>
                          {availableTimepoints.map((t) => (
                            <option key={t} value={String(t)}>
                              {formatTimepointShort(t)}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="sv-step-btn"
                          onClick={() => stepTimepoint(1)}
                          disabled={selectedTimeSec === timeOptions[timeOptions.length - 1]}
                          title="Next timepoint"
                        >
                          <ChevronRight size={12} />
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {colorMode === 'diff' && states.length >= 2 && (
                <div className="sv-float-pill">
                  <select
                    className="sv-select"
                    value={stateB}
                    onChange={(e) => setStateB(e.target.value)}
                    title="Perturbed state (B)"
                  >
                    {states.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  <span className="sv-minus">−</span>
                  <select
                    className="sv-select"
                    value={stateA}
                    onChange={(e) => setStateA(e.target.value)}
                    title="Reference state (A)"
                  >
                    {states.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                  {timeOptions.length > 0 && (
                    <>
                      <span className="sv-float-sep" />
                      <span className="sv-float-lbl">Time</span>
                      <div className="sv-time-stepper">
                        <button
                          type="button"
                          className="sv-step-btn"
                          onClick={() => stepTimepoint(-1)}
                          disabled={selectedTimeSec === timeOptions[0]}
                          title="Previous timepoint"
                        >
                          <ChevronLeft size={12} />
                        </button>
                        <select
                          className="sv-select sv-time-select"
                          value={selectedTimeSec == null ? '' : String(selectedTimeSec)}
                          onChange={(e) =>
                            setSelectedTimeSec(
                              e.target.value === 'avg' ? 'avg' : Number(e.target.value),
                            )
                          }
                          title="Exact shared timepoint, or Avg across each state's available timepoints"
                        >
                          <option value="avg">Avg</option>
                          {availableTimepoints.map((t) => (
                            <option key={t} value={String(t)}>
                              {formatTimepointShort(t)}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="sv-step-btn"
                          onClick={() => stepTimepoint(1)}
                          disabled={selectedTimeSec === timeOptions[timeOptions.length - 1]}
                          title="Next timepoint"
                        >
                          <ChevronRight size={12} />
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {colorMode === 'pfnet' && pfnetAvailable && (
                <div className="sv-float-pill">
                  <div className="seg" title="Switch PFNet 3D coloring between ΔG and prediction confidence">
                    <button
                      type="button"
                      className={pfnetField === 'dg' ? 'active' : ''}
                      onClick={() => setPfnetField('dg')}
                    >
                      ΔG
                    </button>
                    <button
                      type="button"
                      className={pfnetField === 'conf' ? 'active' : ''}
                      onClick={() => setPfnetField('conf')}
                    >
                      Conf.
                    </button>
                  </div>
                  <span className="sv-float-sep" />
                  <div
                    className="seg"
                    title="Single-residue resolution display: Mark (solid single-resolved, 0.65 opacity blocks), Single (only single-resolved), All (uniform opacity)"
                  >
                    <button
                      type="button"
                      className={pfnetResMode === 'mark' ? 'active' : ''}
                      onClick={() => setPfnetResMode('mark')}
                    >
                      Mark
                    </button>
                    <button
                      type="button"
                      className={pfnetResMode === 'single' ? 'active' : ''}
                      onClick={() => setPfnetResMode('single')}
                    >
                      Single
                    </button>
                    <button
                      type="button"
                      className={pfnetResMode === 'all' ? 'active' : ''}
                      onClick={() => setPfnetResMode('all')}
                    >
                      All
                    </button>
                  </div>
                </div>
              )}

              <div className="sv-float-pill sv-float-canvas-tools">
                <button
                  type="button"
                  className="sv-float-btn"
                  onClick={handleResetView}
                  title="Reset 3D camera rotation, pan, and zoom to the initial view"
                >
                  <RotateCcw size={12} />
                  <span>Reset</span>
                </button>
                <span className="sv-float-sep" />
                <button
                  type="button"
                  className={whiteBg ? 'sv-float-btn active' : 'sv-float-btn'}
                  onClick={() => setWhiteBg((v) => !v)}
                  title="Toggle white canvas background"
                >
                  <Sun size={12} />
                  <span>White</span>
                </button>
                <span className="sv-float-sep" />
                <button
                  type="button"
                  className="sv-float-btn sv-float-icon-only"
                  onClick={onRefreshGrid}
                  disabled={gridLoading}
                  title="Refresh HX-MS measurements"
                >
                  <RefreshCw size={12} className={gridLoading ? 'spin' : ''} />
                </button>
              </div>
            </div>

            {(!engineReady || busyMsg) && (
              <div className="sv-loading-overlay">
                {busyMsg || 'Initializing 3D viewer...'}
              </div>
            )}

            {/* Hover HUD (bottom-left) */}
            <div className="sv-hud-left">
              {hoveredRes ? (
                <div className="sv-hover-pill">
                  <strong>
                    {hoveredRes.resn} {hoveredRes.projResi}
                  </strong>
                  <span className="sv-hud-meta">
                    Chain {hoveredRes.chain}
                    {hoveredRes.projResi !== hoveredRes.structResi
                      ? ` (model ${hoveredRes.structResi})`
                      : ''}
                  </span>
                  {formatMetricValue(hoveredRes.projResi) && (
                    <span className="sv-hud-val">{formatMetricValue(hoveredRes.projResi)}</span>
                  )}
                  {colorMode === 'pfnet' && (() => {
                    const resInfo = resolutionMap.get(hoveredRes.projResi);
                    if (!resInfo) return null;
                    return resInfo.singleResolved ? (
                      <span className="sv-res-badge single">Single</span>
                    ) : (
                      <span className="sv-res-badge block">
                        Block {resInfo.blockStart}–{resInfo.blockEnd}
                      </span>
                    );
                  })()}
                  {colorMode !== 'coverage' && (() => {
                    const covList = metrics.peptidesByRes.get(hoveredRes.projResi) || [];
                    const uniqueCount = new Set(covList.map((p) => `${p.start}-${p.end}`)).size;
                    return <span className="sv-hud-meta">{uniqueCount} pep</span>;
                  })()}
                </div>
              ) : (
                <div className="sv-hint-pill">
                  Drag to rotate · Scroll to zoom · Click any residue to inspect covering peptides
                </div>
              )}
            </div>

            {/* Colorbar Legend (bottom-right) */}
            <div className="sv-legend-card">
              <div className="sv-legend-title">{metrics.legendTitle}</div>
              {colorMode === 'peptide' ? (
                <div className="sv-legend-swatches">
                  <span className="sv-swatch-item">
                    <i
                      className="sv-swatch"
                      style={{ background: metrics.legendStops[1]?.color }}
                    />
                    Active
                  </span>
                  <span className="sv-swatch-item">
                    <i
                      className="sv-swatch"
                      style={{ background: metrics.legendStops[0]?.color }}
                    />
                    Context
                  </span>
                </div>
              ) : (
                <>
                  <div
                    className="sv-legend-bar"
                    style={{ background: legendGradientCss }}
                  />
                  {colorMode === 'pfnet' &&
                  pfnetField === 'conf' &&
                  (colorSettings.modes.pfnet_conf?.presetId || DEFAULT_MODE_PRESET.pfnet_conf) ===
                    'af_conf' &&
                  metrics.minVal === 0 &&
                  metrics.maxVal === 1 ? (
                    <div className="sv-legend-ticks sv-legend-ticks-af">
                      <span style={{ left: '0%' }}>0.0</span>
                      <span style={{ left: '60%', transform: 'translateX(-50%)' }}>0.6</span>
                      <span style={{ left: '80%', transform: 'translateX(-50%)' }}>0.8</span>
                      <span style={{ right: '0%' }}>1.0</span>
                    </div>
                  ) : (
                    <div className="sv-legend-ticks">
                      <span>
                        {colorMode === 'diff'
                          ? `${metrics.minVal > 0 ? '+' : ''}${metrics.minVal.toFixed(0)}%`
                          : colorMode === 'uptake'
                          ? `${Math.round(metrics.minVal)}%`
                          : colorMode === 'coverage'
                          ? `${Math.round(metrics.minVal)}`
                          : metrics.minVal.toFixed(1)}
                      </span>
                      {colorMode === 'diff' && metrics.minVal < 0 && metrics.maxVal > 0 && (
                        <span>0%</span>
                      )}
                      <span>
                        {colorMode === 'diff'
                          ? `${metrics.maxVal > 0 ? '+' : ''}${metrics.maxVal.toFixed(0)}%`
                          : colorMode === 'uptake'
                          ? `${Math.round(metrics.maxVal)}%`
                          : colorMode === 'coverage'
                          ? `${Math.round(metrics.maxVal)}`
                          : metrics.maxVal.toFixed(1)}
                      </span>
                    </div>
                  )}
                  {colorMode === 'pfnet' && pfnetResMode !== 'all' && (
                    <div className="sv-legend-res-key">
                      <span className="sv-res-key-item">
                        <span className="sv-solid-bar" />
                        Single ({pfnetResolutionCounts.single})
                      </span>
                      {pfnetResMode === 'mark' && (
                        <span className="sv-res-key-item muted">
                          <span className="sv-block-bar" />
                          Block ({pfnetResolutionCounts.block})
                        </span>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Residue Click Inspector Drawer (top-right) */}
            {selectedRes && (
              <div className="sv-inspector">
                <div className="sv-insp-hdr">
                  <div>
                    <div className="sv-insp-title">
                      {selectedRes.resn} {selectedRes.projResi}
                    </div>
                    <div className="sv-insp-sub">
                      Chain {selectedRes.chain}
                      {selectedRes.projResi !== selectedRes.structResi
                        ? ` · Model #${selectedRes.structResi}`
                        : ''}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="sv-insp-close"
                    onClick={() => setSelectedRes(null)}
                    aria-label="Close residue inspector"
                  >
                    <X size={13} />
                  </button>
                </div>

                <div className="sv-insp-metrics">
                  <div className="sv-insp-kv">
                    <span>Coverage</span>
                    <strong>
                      {selectedResSummary ? `${selectedResSummary.uniqueCoverage} peptides` : '0 peptides'}
                    </strong>
                  </div>
                  {stateA && (
                    <div className="sv-insp-kv">
                      <span>
                        Uptake ({stateA} ·{' '}
                        {selectedTimeSec === 'avg' || selectedTimeSec == null
                          ? 'Avg'
                          : formatTimepointShort(selectedTimeSec)}
                        )
                      </span>
                      <strong>
                        {selectedResSummary?.uptakePct != null
                          ? `${selectedResSummary.uptakePct.toFixed(1)}% D`
                          : '—'}
                      </strong>
                    </div>
                  )}
                  {states.length >= 2 && stateA && stateB && stateA !== stateB && (
                    <div className="sv-insp-kv">
                      <span>
                        Diff ({stateB} − {stateA})
                      </span>
                      <strong>
                        {selectedResSummary?.diffPct != null
                          ? `${selectedResSummary.diffPct >= 0 ? '+' : ''}${selectedResSummary.diffPct.toFixed(1)} Δ%D`
                          : '—'}
                      </strong>
                    </div>
                  )}
                  {(() => {
                    const resInfo = resolutionMap.get(selectedRes.projResi);
                    if (!resInfo) return null;
                    return (
                      <div className="sv-insp-kv">
                        <span>Resolution</span>
                        {resInfo.singleResolved ? (
                          <span className="sv-res-badge single">Single-resolved</span>
                        ) : (
                          <span className="sv-res-badge block">
                            Block {resInfo.blockStart}–{resInfo.blockEnd} ({resInfo.blockSize} aa)
                          </span>
                        )}
                      </div>
                    );
                  })()}
                  {resolvedPfnet.dgKjMol?.[selectedRes.projResi - 1] != null && (
                    <>
                      <div className="sv-insp-kv">
                        <span>PFNet ΔG</span>
                        <strong>
                          {resolvedPfnet.dgKjMol[selectedRes.projResi - 1]!.toFixed(1)} kJ/mol
                        </strong>
                      </div>
                      {structData?.pfnet_confidence?.[selectedRes.projResi - 1] != null && (
                        <div className="sv-insp-kv">
                          <span>PFNet Conf.</span>
                          <strong>
                            {structData.pfnet_confidence[selectedRes.projResi - 1]!.toFixed(2)}
                          </strong>
                        </div>
                      )}
                      {resolvedPfnet.logPf?.[selectedRes.projResi - 1] != null && (
                        <div className="sv-insp-kv">
                          <span>PFNet log10(PF)</span>
                          <strong>
                            {resolvedPfnet.logPf[selectedRes.projResi - 1]!.toFixed(2)}
                          </strong>
                        </div>
                      )}
                    </>
                  )}
                </div>

                <div className="sv-insp-sec-title">
                  Covering Peptides ({selectedUniquePeptides.length})
                </div>
                {selectedUniquePeptides.length === 0 ? (
                  <div className="sv-insp-empty">No covering peptides at this residue.</div>
                ) : (
                  <div className="sv-insp-list">
                    {selectedUniquePeptides.map((pep) => {
                      const isActive = pep.peptide_id === activePeptideId;
                      const seqDisp =
                        pep.sequence.length > 13
                          ? `${pep.sequence.slice(0, 5)}...${pep.sequence.slice(-5)}`
                          : pep.sequence;
                      return (
                        <div
                          key={pep.peptide_id}
                          className={`sv-insp-pep${isActive ? ' active' : ''}`}
                        >
                          <button
                            type="button"
                            className="sv-insp-pep-main"
                            onClick={() => {
                              setColorMode('peptide');
                              onSelectPeptide(pep.peptide_id, false);
                            }}
                            title={`${pep.start}–${pep.end} ${pep.sequence} · Click to highlight on 3D structure`}
                          >
                            <span className="sv-insp-pep-range">
                              {pep.start}–{pep.end}
                            </span>
                            <span className="sv-insp-pep-seq">{seqDisp}</span>
                            <MiniUptakeSparkline
                              peptide={pep}
                              states={states}
                              stateColorMap={stateColorMap}
                              timeRange={gridData?.project_time_range ?? null}
                              d2oFraction={gridData?.d2o_fraction ?? 0.863}
                            />
                          </button>
                          <button
                            type="button"
                            className="sv-insp-pep-jump"
                            onClick={() => onSelectPeptide(pep.peptide_id, true)}
                            title="Open XIC & MS1 spectra for this peptide"
                          >
                            <ArrowUpRight size={12} />
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
};
