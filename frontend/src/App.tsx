import { MobilityProvider, cacheMobilograms, clearMobilogramCache } from './components/Mobilogram';
import { SpectrumDivider, SpectrumLayout } from './components/SpectrumLayout';
import { matchKey, shortcut, usePreferences } from './shortcuts';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Box,
  ChevronsDownUp,
  Circle,
  CircleCheck,
  Download,
  Eye,
  EyeOff,
  FileText,
  FilterX,
  FolderOpen,
  Grid3X3,
  History,
  Info,
  Link2,
  Lock,
  Moon,
  Palette,
  Plug,
  Plus,
  Redo2,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Sun,
  Undo2,
  Upload,
} from 'lucide-react';
import {
  clearPfnetPrediction,
  commitWindowOverride,
  desktopSession,
  evaluateWindowPreview,
  extendPeptideFileRt,
  NoHistoryError,
  moveHistory,
  revertHistoryEdit,
  type ReviewHistoryEntry,
  type HistoryQuery,
  trackProject,
  fetchJobStatus,
  fetchMcpLive,
  setQcWorkers,
  controlQc,
  fetchMcpStatus,
  fetchMobilograms,
  fetchPeptideDetail,
  fetchProject,
  fetchUptakeGrid,
  getExportCsvUrl,
  getExportHxmsUrl,
  hostLabel,
  loadHxmsFromPath,
  local,
  pathLabel,
  openProject,
  resetAllPeptideRows,
  resetRowToAuto,
  runPfnetPrediction,
  setPeptideQc,
  setPeptideReviewed,
  setRowConfidence,
  syncMaskAcrossPeptide,
  syncRtAcrossPeptide,
  undoPeptideOverride,
  updateProjectColors,
  uploadHxmsFile,
} from './api';
import { ColorSettingsPopover } from './components/ColorSettingsPopover';
import { ImportWizard } from './components/ImportWizard';
import { FileMenu } from './components/FileMenu';
import { mcpLabels } from './mcpLabels';
import { HistoryModal } from './components/HistoryModal';
import { McpModal } from './components/McpModal';
import { FilterMode, PeptideExplorer } from './components/PeptideExplorer';
import { ProjectSettingsModal } from './components/ProjectSettingsModal';
import { lastView, useHistoryState, useView, WorkspaceBar } from './components/Workspace';
import { alreadyOpen } from '../../electron/target';
import { RecentButton, rememberProject } from './components/Recent';
import { SettingsButton, useDesktopActivity } from './components/Desktop';
import { ServerFileBrowser } from './components/ServerFileBrowser';
import { StructureViewerView } from './components/StructureViewerView';
import { McpRtPreview } from './components/McpRtPreview';
import { TimepointRowCard } from './components/TimepointRowCard';
import { UptakeCanvas } from './components/UptakeCanvas';
import { UptakeGridView } from './components/UptakeGridView';
import {
  parentDir,
  rememberParentDirectory,
  resolveDefaultDirectory,
} from './fileDialogMemory';
import { getCanonicalStates } from './stateColors';
import type {
  ConfidenceLevel,
  FitMode,
  McpStatusResponse,
  McpLive,
  PeptideDetailResponse,
  PlotColorsConfig,
  ProjectSummary,
  RowPatchResponse,
  UptakeGridResponse,
} from './types';

// Keep older servers with group-specific percentages aligned with the plotted FD mean.
function withMeanFd<T extends { uptake_da: number | null; uptake_pct: number | null }>(
  sample: T, fd: number | null | undefined,
): T {
  if (!fd || fd <= 0 || sample.uptake_da === null) return sample;
  const pct = 100 * sample.uptake_da / fd;
  return pct === sample.uptake_pct ? sample : { ...sample, uptake_pct: pct };
}

const HXMS_EXTENSIONS = ['.hxms'];

const peptideQcOptions = [
  { level: 'high', label: 'High', key: '1' },
  { level: 'medium', label: 'Medium', key: '2' },
  { level: 'low', label: 'Low', key: '3' },
  { level: 'excluded', label: 'Rejected', key: '0' },
] as const;

function PlotHelp({ plot, children }: { plot: 'Uptake' | 'XIC' | 'Mobilogram' | 'Envelope'; children: React.ReactNode }) {
  const id = React.useId();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', dismiss);
    return () => window.removeEventListener('keydown', dismiss);
  }, [open]);

  return (
    <span className="plot-help" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      <button
        type="button"
        aria-label={`${plot} controls`}
        aria-describedby={id}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
      >
        <Info size={14} aria-hidden="true" />
      </button>
      <span id={id} role="tooltip" hidden={!open} className={plot === 'Envelope' ? 'align-end' : undefined}>
        {children}
        {plot !== 'Uptake' && (
          <span>Scroll to zoom. Shift + scroll scales the Y-axis. Double-click to reset zoom.</span>
        )}
      </span>
    </span>
  );
}

export default function App({ websiteDemo = false, initialProject }: { websiteDemo?: boolean; initialProject?: ProjectSummary }) {
  const pfnetKey = hostLabel ? 'hxscope_pfnet_root:' + hostLabel : 'hxscope_pfnet_root';
  const [project, setProject] = useState<ProjectSummary | null>(initialProject ?? null);
  const [visibleDetail, setDetail] = useState<PeptideDetailResponse | null>(null);
  const [activePeptideId, setActivePeptideId] = useState<number | null>(null);
  const detail = visibleDetail?.peptide.peptide_id === activePeptideId ? visibleDetail : null;
  const [activeFileId, setActiveFileId] = useState<number | null>(null);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<FilterMode>('all');
  const [uptakeUnit, setUptakeUnit] = useState<'da' | 'pct'>('da');
  const [timeScale, setTimeScale] = useState<'log' | 'linear'>('log');
  const { theme: preferredTheme, keys, qcWorkers } = usePreferences();
  const [browserTheme, setTheme] = useState<'light' | 'dark'>('dark');
  const theme = window.hxscope ? preferredTheme : browserTheme;
  const [stateFilter, setStateFilter] = useState<string>('all');
  const [repFilter, setRepFilter] = useState<number | 'all'>('all');
  const [error, setError] = useState<string | null>(null);
  const [openModalVisible, setOpenModalVisible] = useState(false);
  const [hxmsModalVisible, setHxmsModalVisible] = useState(false);
  const [hxmsBrowserVisible, setHxmsBrowserVisible] = useState(false);
  const [hxmsPathInput, setHxmsPathInput] = useState('');
  const [hxmsOutDirInput, setHxmsOutDirInput] = useState('');
  const [hxmsLoading, setHxmsLoading] = useState(false);
  const [hxmsLoadError, setHxmsLoadError] = useState<string | null>(null);
  const [minimized, setMinimized] = useState(false);
  const [wizardVisible, setWizardVisible] = useState(false);
  const [exportModalVisible, setExportModalVisible] = useState(false);
  const [hxmsProteinName, setHxmsProteinName] = useState('');
  const [hxmsProteinState, setHxmsProteinState] = useState('APO');
  const [hxmsTempK, setHxmsTempK] = useState('293.15');
  const [hxmsPh, setHxmsPh] = useState('6.17');
  const [hxmsD2o, setHxmsD2o] = useState('0.863');
  const [hxmsIncludeHigh, setHxmsIncludeHigh] = useState(true);
  const [hxmsIncludeMed, setHxmsIncludeMed] = useState(true);
  const [hxmsIncludeLow, setHxmsIncludeLow] = useState(true);
  const [hxmsRespectPepQc, setHxmsRespectPepQc] = useState(true);
  const [hxmsEnvSource, setHxmsEnvSource] = useState<'observed' | 'fitted'>('observed');
  const [hxmsMatchMode, setHxmsMatchMode] = useState<'fine' | 'centroid' | 'none'>('fine');
  const [showPfnet, setShowPfnet] = useState(true);
  const [pfnetModalVisible, setPfnetModalVisible] = useState(false);
  const runLabels = useMemo(() => mcpLabels(project?.files), [project?.files]);
  const [mcpModalVisible, setMcpModalVisible] = useState(false);
  const [historyQuery, setHistoryQuery] = useState<HistoryQuery>();
  const [mcpStatus, setMcpStatus] = useState<McpStatusResponse | null>(null);
  const lastMcpLive = useRef<McpLive>();
  const workerSync = useRef<{ key: string; retryAt: number }>();
  const [mcpLive, setMcpLive] = useState<McpLive>();
  const [followMcp, setFollowMcp] = useState(true);
  const [mcpFocus, setMcpFocus] = useState<McpLive['focus']>(null);
  const [rtPreview, setRtPreview] = useState<McpLive['focus']>(null);
  const [gridFocus, setGridFocus] = useState<string>();
  const [explorerKey, setExplorerKey] = useState(0);
  const [settingsModalVisible, setSettingsModalVisible] = useState(false);
  const [colorPopoverVisible, setColorPopoverVisible] = useState(false);
  const colorBtnRef = useRef<HTMLButtonElement | null>(null);
  const [plotColors, setPlotColors] = useState<PlotColorsConfig>({});
  const colorSaveTimerRef = useRef<number | null>(null);
  const [sidebarWidth, setSidebarWidth] = useState(264);
  const [compact, setCompact] = useState(() => {
    try { return localStorage.getItem('hxscope.compact') === 'true'; }
    catch { return false; }
  });
  const [resizingSidebar, setResizingSidebar] = useState(false);
  const [mainTab, setMainTab] = useState<'detail' | 'grid' | 'structure'>('detail');
  const compactDetail = compact && mainTab === 'detail';
  useView(project?.project_dir, activePeptideId, mainTab === 'grid');
  const [gridData, setGridData] = useState<UptakeGridResponse | null>(null);
  const [gridLoading, setGridLoading] = useState(false);
  const [filteredPeptideIds, setFilteredPeptideIds] = useState<number[]>([]);
  const syncFilteredPeptideIds = useCallback((ids: number[]) => {
    setFilteredPeptideIds(prev =>
      prev.length === ids.length && prev.every((id, i) => id === ids[i]) ? prev : ids,
    );
  }, []);
  const gridDirtyRef = useRef(true);
  const gridScrollPosRef = useRef(0);
  const gridScrollElRef = useRef<HTMLDivElement | null>(null);
  const pendingFocus = useRef<{ pid: number; fid: number } | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const [extendingRtByRow, setExtendingRtByRow] = useState<Record<string, 'left' | 'right'>>({});
  const extendingRtRef = useRef<Record<string, 'left' | 'right'>>({});
  const [rtBoundaryReached, setRtBoundaryReached] = useState<
    Record<string, { left?: boolean; right?: boolean }>
  >({});
  const [localRowRtRange, setLocalRowRtRange] = useState<Record<string, [number, number]>>({});
  const localRowRtRangeRef = useRef<Record<string, [number, number]>>({});
  const [pfnetModelType, setPfnetModelType] = useState<'envelope' | 'centroid'>('envelope');
  const [pfnetRootInput, setPfnetRootInput] = useState<string>(() => {
    try {
      return window.localStorage.getItem(pfnetKey) || '';
    } catch {
      return '';
    }
  });
  const [pfnetJobStatus, setPfnetJobStatus] = useState<{
    running: boolean;
    message: string;
    error: string | null;
  }>({ running: false, message: '', error: null });
  const [projectPathInput, setProjectPathInput] = useState('');
  useDesktopActivity('analysis', hxmsLoading);
  useDesktopActivity('pfnet', pfnetJobStatus.running);
  useEffect(() => {
    if (project?.loaded && project.project_dir) {
      trackProject(project.project_dir);
      rememberProject(project.project_dir);
    }
    setExtendingRtByRow({});
    extendingRtRef.current = {};
    setRtBoundaryReached({});
    localRowRtRangeRef.current = {};
    setLocalRowRtRange({});
  }, [project?.loaded, project?.project_dir]);

  const previewTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (previewTimerRef.current !== null) window.clearTimeout(previewTimerRef.current);
    if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
  }, []);
  const previewInFlightRef = useRef(false);
  const detailRef = useRef<PeptideDetailResponse | null>(null);
  detailRef.current = detail;
  const rowEditSeqRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const loadUptakeGrid = useCallback(async (force = false) => {
    if (!force && !gridDirtyRef.current) return;
    setGridLoading(true);
    try {
      const data = await fetchUptakeGrid();
      setGridData({
        ...data,
        peptides: data.peptides.map((pep) => ({
          ...pep, points: pep.points.map((p) => withMeanFd(p, pep.fd_uptake_da)),
        })),
      });
      gridDirtyRef.current = false;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGridLoading(false);
    }
  }, []);

  const loadProjectSummary = useCallback(async (selectFirstIfUnset = true) => {
    try {
      setError(null);
      const proj = await fetchProject();
      setProject(proj);
      gridDirtyRef.current = true;
      if (proj.loaded && proj.peptides && proj.peptides.length > 0 && selectFirstIfUnset) {
        const restored = lastView(proj);
        setActivePeptideId(prev => prev ?? restored.peptide);
        setMainTab(restored.grid ? 'grid' : 'detail');
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    if (initialProject) {
      const restored = lastView(initialProject);
      setActivePeptideId(restored.peptide);
      setMainTab(restored.grid ? 'grid' : 'detail');
    }
    else void loadProjectSummary(true);
  }, [loadProjectSummary, initialProject]);

  const [rowScroll, requestRowScroll] = useState<{ fid: number } | null>(null);
  const scrollToFileRow = useCallback((fid: number) => requestRowScroll({ fid }), []);
  React.useLayoutEffect(() => {
    if (!rowScroll || mainTab !== 'detail' || detail?.peptide.peptide_id !== activePeptideId) return;
    const el = document.querySelector(`[data-file-id="${rowScroll.fid}"]`);
    if (el) {
      const live = lastMcpLive.current?.qc?.state === 'running';
      el.scrollIntoView({ behavior: 'auto', block: live ? 'nearest' : 'center' });
    }
    requestRowScroll(null);
  }, [rowScroll, detail, activePeptideId, mainTab]);

  const selection = useRef(activePeptideId);
  selection.current = activePeptideId;
  const reading = useRef<AbortController>();
  const prefetchCacheRef = useRef<Map<number, { data: PeptideDetailResponse; projectDir: string }>>(new Map());
  const prefetchInFlightRef = useRef<
    Map<number, { controller: AbortController; promise: Promise<PeptideDetailResponse | null>; projectDir: string }>
  >(new Map());
  const prefetchQueueRef = useRef<number[]>([]);
  const currentProjectDirRef = useRef<string>(project?.project_dir ?? '');

  const resetPrefetchPipeline = useCallback(() => {
    prefetchCacheRef.current.clear();
    clearMobilogramCache();
    prefetchQueueRef.current = [];
    for (const entry of prefetchInFlightRef.current.values()) {
      entry.controller.abort();
    }
    prefetchInFlightRef.current.clear();
  }, []);

  if (currentProjectDirRef.current !== (project?.project_dir ?? '')) {
    currentProjectDirRef.current = project?.project_dir ?? '';
    prefetchCacheRef.current.clear();
    clearMobilogramCache();
    prefetchQueueRef.current = [];
    for (const entry of prefetchInFlightRef.current.values()) {
      entry.controller.abort();
    }
    prefetchInFlightRef.current.clear();
  }
  useEffect(() => () => {
    reading.current?.abort();
    for (const entry of prefetchInFlightRef.current.values()) {
      entry.controller.abort();
    }
    prefetchInFlightRef.current.clear();
  }, []);

  const loadPeptide = useCallback(async (peptideId: number, force = false) => {
    if (selection.current !== peptideId) return;
    reading.current?.abort();
    const request = reading.current = new AbortController();
    const applyLoaded = (data: PeptideDetailResponse) => {
      setDetail(data);
      const pendingFid = pendingFocus.current?.pid === peptideId ? pendingFocus.current.fid : null;
      pendingFocus.current = null;
      if (pendingFid !== null && data.rows.some((r) => r.file.file_id === pendingFid)) {
        setActiveFileId(pendingFid);
        scrollToFileRow(pendingFid);
      } else {
        setActiveFileId((prev) => {
          if (prev !== null && data.rows.some((r) => r.file.file_id === prev)) {
            return prev;
          }
          const firstDeut = data.rows.find((r) => r.file.role === 'deuterated');
          return firstDeut ? firstDeut.file.file_id : (data.rows[0]?.file.file_id ?? null);
        });
      }
    };
    try {
      setError(null);
      if (!force) {
        const cached = prefetchCacheRef.current.get(peptideId);
        if (cached && cached.projectDir === currentProjectDirRef.current) {
          // Promote in LRU while retaining in-flight sliding-window prefetches uninterrupted.
          prefetchCacheRef.current.delete(peptideId);
          prefetchCacheRef.current.set(peptideId, cached);
          applyLoaded(cached.data);
          return;
        }
        const inFlight = prefetchInFlightRef.current.get(peptideId);
        if (inFlight && inFlight.projectDir === currentProjectDirRef.current) {
          const joined = await inFlight.promise;
          if (request.signal.aborted || selection.current !== peptideId) return;
          if (joined) {
            applyLoaded(joined);
            return;
          }
        }
      } else {
        resetPrefetchPipeline();
      }
      const data = await fetchPeptideDetail(peptideId, request.signal);
      if (request.signal.aborted || selection.current !== peptideId) return;
      prefetchCacheRef.current.set(peptideId, { data, projectDir: currentProjectDirRef.current });
      if (prefetchCacheRef.current.size > 48) {
        const oldest = prefetchCacheRef.current.keys().next().value;
        if (oldest !== undefined) prefetchCacheRef.current.delete(oldest);
      }
      applyLoaded(data);
    } catch (err) {
      if (!request.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    }
  }, [scrollToFileRow, resetPrefetchPipeline]);

  useEffect(() => {
    if (activePeptideId !== null) {
      loadPeptide(activePeptideId);
    }
  }, [activePeptideId, loadPeptide, project?.project_dir]);

  // Sliding-window prefetch pipeline (+1..+5, -1) that keeps in-window requests alive across rapid J/K jumps.
  useEffect(() => {
    if (mainTab !== 'detail' || !detail || activePeptideId === null || detail.peptide.peptide_id !== activePeptideId) {
      return;
    }
    const projDir = currentProjectDirRef.current;
    const projectHasMobility = Boolean(project?.files?.some((f) => f.has_mobility));
    const ids = filteredPeptideIds.length > 0
      ? filteredPeptideIds
      : (project?.peptides?.map((p) => p.peptide_id) ?? []);
    const idx = ids.indexOf(activePeptideId);
    if (idx < 0) return;

    const windowIds = [
      ids[idx + 1],
      ids[idx + 2],
      ids[idx + 3],
      ids[idx + 4],
      ids[idx + 5],
      ids[idx - 1],
    ].filter((id): id is number => id !== undefined);
    const windowSet = new Set<number>(windowIds);
    windowSet.add(activePeptideId);

    // Abort only stale prefetches that have fallen outside the active sliding window.
    for (const [fid, entry] of Array.from(prefetchInFlightRef.current.entries())) {
      if (!windowSet.has(fid) || entry.projectDir !== projDir) {
        entry.controller.abort();
        prefetchInFlightRef.current.delete(fid);
      }
    }

    prefetchQueueRef.current = windowIds.filter(
      (id) => !prefetchCacheRef.current.has(id) && !prefetchInFlightRef.current.has(id),
    );

    const pump = () => {
      while (prefetchInFlightRef.current.size < 2 && prefetchQueueRef.current.length > 0) {
        const nextId = prefetchQueueRef.current.shift()!;
        if (
          currentProjectDirRef.current !== projDir ||
          prefetchCacheRef.current.has(nextId) ||
          prefetchInFlightRef.current.has(nextId)
        ) {
          continue;
        }
        const controller = new AbortController();
        const promise = (async (): Promise<PeptideDetailResponse | null> => {
          try {
            const [prefetched, mob] = await Promise.all([
              fetchPeptideDetail(nextId, controller.signal),
              projectHasMobility
                ? fetchMobilograms(nextId, controller.signal).catch(() => null)
                : Promise.resolve(null),
            ]);
            if (controller.signal.aborted || currentProjectDirRef.current !== projDir) return null;
            prefetchCacheRef.current.delete(nextId);
            prefetchCacheRef.current.set(nextId, { data: prefetched, projectDir: projDir });
            if (mob) {
              cacheMobilograms(projDir, prefetched, mob);
            }
            if (prefetchCacheRef.current.size > 48) {
              const oldest = prefetchCacheRef.current.keys().next().value;
              if (oldest !== undefined) prefetchCacheRef.current.delete(oldest);
            }
            return prefetched;
          } catch {
            return null;
          } finally {
            if (prefetchInFlightRef.current.get(nextId)?.controller === controller) {
              prefetchInFlightRef.current.delete(nextId);
            }
            if (currentProjectDirRef.current === projDir) {
              pump();
            }
          }
        })();
        prefetchInFlightRef.current.set(nextId, { controller, promise, projectDir: projDir });
      }
    };

    const raf = window.requestAnimationFrame(pump);
    return () => {
      window.cancelAnimationFrame(raf);
    };
  }, [mainTab, detail, activePeptideId, filteredPeptideIds, project?.peptides, project?.files]);

  useEffect(() => {
    if ((mainTab === 'grid' || mainTab === 'structure') && project?.loaded) {
      loadUptakeGrid(false);
      if (mainTab === 'grid') {
        window.requestAnimationFrame(() => {
          if (gridScrollElRef.current) {
            gridScrollElRef.current.scrollTop = gridScrollPosRef.current;
          }
        });
      }
    }
  }, [mainTab, project?.loaded, project?.pfnet_summary, project?.name, loadUptakeGrid]);

  useEffect(() => window.hxscope?.onProgress?.((_, summary) => {
    if (!summary) return;
    if (summary.project_dir !== project?.project_dir) {
      window.dispatchEvent(new CustomEvent('hxscope-opened', { detail: summary }));
      return;
    }
    setError(null);
    setProject(summary);
    gridDirtyRef.current = true;
    if (selection.current !== null) void loadPeptide(selection.current, true);
    if (mainTab === 'grid' || mainTab === 'structure') void loadUptakeGrid(true);
  }), [project?.project_dir, mainTab, loadPeptide, loadUptakeGrid]);

  const applyUpdatedDetail = useCallback((updated: PeptideDetailResponse) => {
    resetPrefetchPipeline();
    if (updated.peptide.peptide_id === selection.current) setDetail(updated);
    gridDirtyRef.current = true;
    setProject((prev) => {
      if (!prev || !prev.peptides) return prev;
      const pid = updated.peptide.peptide_id;
      const nextPeptides = prev.peptides.map((p) =>
        p.peptide_id !== pid
          ? p
          : {
              ...p,
              peptide_qc: updated.peptide_qc,
              peptide_qc_manual: updated.peptide_qc_manual,
              reviewed: updated.reviewed,
              pfnet_mean_ae:
                updated.pfnet_mean_ae !== undefined ? updated.pfnet_mean_ae : p.pfnet_mean_ae,
              pfnet_max_ae:
                updated.pfnet_max_ae !== undefined ? updated.pfnet_max_ae : p.pfnet_max_ae,
              statuses: updated.rows.map((r) => ({
                file_id: r.file.file_id,
                label: r.label,
                role: r.file.role,
                timepoint_sec: r.file.timepoint_sec,
                confidence: r.measurement.confidence,
                is_manual: r.measurement.is_manual,
                r2: r.measurement.r2,
                uptake_da: r.measurement.uptake_da,
              })),
            },
      );
      return {
        ...prev,
        confidence_counts: updated.confidence_counts,
        reviewed_count: nextPeptides.filter((p) => p.reviewed).length,
        peptides: nextPeptides,
      };
    });
  }, []);

  const applyDetailOrPatch = useCallback(
    (
      resp: PeptideDetailResponse | RowPatchResponse,
      expected?: { key: string; seq: number },
    ) => {
      if (expected && rowEditSeqRef.current.get(expected.key) !== expected.seq) {
        return;
      }
      if (!('patch' in resp)) {
        applyUpdatedDetail(resp);
        return;
      }
      gridDirtyRef.current = true;
      const cascadedMap = resp.updated_measurements;
      setDetail((prev) => {
        if (!prev || prev.peptide.peptide_id !== resp.peptide_id) return prev;
        return {
          ...prev,
          peptide_qc: resp.peptide_qc,
          peptide_qc_manual: resp.peptide_qc_manual,
          can_undo: resp.can_undo,
          fd_by_group: resp.fd_by_group ?? prev.fd_by_group,
          fd_uptake_da:
            resp.fd_uptake_da !== undefined ? resp.fd_uptake_da : prev.fd_uptake_da,
          fd_uptake_pct:
            resp.fd_uptake_pct !== undefined ? resp.fd_uptake_pct : prev.fd_uptake_pct,
          confidence_counts: resp.confidence_counts,
          raw_uptake: {
            ...prev.raw_uptake,
            points: resp.raw_uptake.points,
            summaries: resp.raw_uptake.summaries,
          },
          rows: prev.rows.map((r) => {
            const isTarget = r.file.file_id === resp.file_id;
            const cascadedM = cascadedMap ? cascadedMap[String(r.file.file_id)] : undefined;
            const sameRefGroup =
              resp.reference_group !== undefined &&
              r.file.reference_group === resp.reference_group;
            if (!isTarget && !cascadedM && !sameRefGroup) return r;
            return {
              ...r,
              ref_centroid_mz:
                sameRefGroup && resp.group_ref_centroid_mz != null
                  ? resp.group_ref_centroid_mz
                  : r.ref_centroid_mz,
              ref_apex_rt:
                sameRefGroup && resp.group_ref_apex_rt !== undefined
                  ? resp.group_ref_apex_rt
                  : r.ref_apex_rt,
              measurement: isTarget ? resp.measurement : (cascadedM ?? r.measurement),
              envelope:
                isTarget && resp.envelope
                  ? {
                      ...resp.envelope,
                      raw_mz: r.envelope.raw_mz,
                      raw_intensity: r.envelope.raw_intensity,
                    }
                  : r.envelope,
            };
          }),
        };
      });
      setProject((prev) => {
        if (!prev || !prev.peptides) return prev;
        const nextPeptides = prev.peptides.map((p) =>
          p.peptide_id !== resp.peptide_id
            ? p
            : {
                ...p,
                peptide_qc: resp.peptide_qc,
                peptide_qc_manual: resp.peptide_qc_manual,
                statuses: p.statuses.map((st) => {
                  const mUpd =
                    st.file_id === resp.file_id
                      ? resp.measurement
                      : cascadedMap?.[String(st.file_id)];
                  if (!mUpd) return st;
                  return {
                    ...st,
                    confidence: mUpd.confidence,
                    is_manual: mUpd.is_manual,
                    r2: mUpd.r2,
                    uptake_da: mUpd.uptake_da,
                  };
                }),
              },
        );
        return {
          ...prev,
          confidence_counts: resp.confidence_counts,
          peptides: nextPeptides,
        };
      });
    },
    [applyUpdatedDetail],
  );

  const review = useHistoryState(project?.project_dir, mcpLive?.revision, websiteDemo, historyQuery);
  const openHistoryModal = useCallback(() => {
    setHistoryQuery({ actor: 'all', offset: 0 });
  }, []);

  useEffect(() => {
    const onOpenHistory = () => openHistoryModal();
    window.addEventListener('hxscope-history', onOpenHistory);
    return () => window.removeEventListener('hxscope-history', onOpenHistory);
  }, [openHistoryModal]);

  const historyMove = useCallback(async (direction: 'undo' | 'redo') => {
    try {
      if (!review[direction]) return;
      const summary = await moveHistory(direction);
      setProject(summary);
      gridDirtyRef.current = true;
      resetPrefetchPipeline();
      if (selection.current !== null) await loadPeptide(selection.current, true);
      if (mainTab === 'grid' || mainTab === 'structure') await loadUptakeGrid(true);
      showToast(direction === 'undo' ? 'Edit undone' : 'Edit restored');
    } catch (e) {
      if (!(e instanceof NoHistoryError)) setError(String(e));
    }
  }, [loadPeptide, loadUptakeGrid, mainTab, review.undo, review.redo]);

  const handleRevertHistoryEntry = useCallback(
    async (entry: ReviewHistoryEntry, projectDir: string) => {
      if (entry.pid === null) return;
      const summary = await revertHistoryEdit(entry.pid, entry.created, projectDir);
      setProject(summary);
      gridDirtyRef.current = true;
      resetPrefetchPipeline();
      if (selection.current !== null) await loadPeptide(selection.current, true);
      if (mainTab === 'grid' || mainTab === 'structure') await loadUptakeGrid(true);
      showToast(entry.actor === 'agent' ? 'Agent edit reverted' : 'Edit reverted');
    },
    [loadPeptide, loadUptakeGrid, mainTab],
  );

  const handleUndo = useCallback(() => {
    if (!websiteDemo) return void historyMove('undo');
    if (!detail || !detail.can_undo) return;
    undoPeptideOverride(detail.peptide.peptide_id)
      .then(applyUpdatedDetail)
      .catch((err) => setError(String(err)));
  }, [websiteDemo, detail, applyUpdatedDetail, historyMove]);

  const handlePeptideQc = useCallback(
    (level: ConfidenceLevel) => {
      if (!detail) return;
      const next: ConfidenceLevel | null =
        detail.peptide_qc_manual && detail.peptide_qc === level ? null : level;
      setPeptideQc(detail.peptide.peptide_id, next)
        .then(applyUpdatedDetail)
        .catch((err) => setError(String(err)));
    },
    [detail, applyUpdatedDetail],
  );

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToastMsg(null);
      toastTimerRef.current = null;
    }, 1800);
  }, []);

  useEffect(() => {
    if (websiteDemo) return;
    let alive = true;
    let busy = false;
    let nextStatus = 0;
    let nextPoll = 0;
    const pollMcp = async () => {
      if (busy || document.visibilityState !== 'visible' || performance.now() < nextPoll) return;
      const qcRunning = lastMcpLive.current?.qc?.state === 'running';
      const hasSession = (lastMcpLive.current?.active_sessions ?? 0) > 0;
      nextPoll = performance.now() + (qcRunning ? 100 : (mcpModalVisible || hasSession) ? 475 : 1500);
      busy = true;
      try {
        const full = mcpModalVisible && Date.now() >= nextStatus;
        const status = full ? await fetchMcpStatus() : null;
        const st = status ?? await fetchMcpLive();
        if (!alive) return;
        // A restored SSH tunnel can point to a newly started backend.
        const syncKey = st.instance + '/' + qcWorkers;
        if (desktopSession.id && (workerSync.current?.key !== syncKey || Date.now() >= workerSync.current.retryAt)) {
          const firstAttempt = workerSync.current?.key !== syncKey;
          workerSync.current = { key: syncKey, retryAt: Infinity };
          if (st.qc_workers === undefined) {
            if (qcWorkers !== 4) showToast('Update the HXScope backend to set QC worker processes.');
          } else if (st.qc_workers !== qcWorkers) {
            void setQcWorkers(qcWorkers).catch(() => {
              if (workerSync.current?.key !== syncKey) return;
              workerSync.current.retryAt = Date.now() + 5000;
              if (alive && firstAttempt) showToast('Could not apply QC worker settings. Retrying…');
            });
          }
        }
        if (status) {
          setMcpStatus(status);
          nextStatus = Date.now() + 2500;
        }
        const prev = lastMcpLive.current;
        lastMcpLive.current = st;
        if (prev?.revision !== st.revision || prev?.instance !== st.instance ||
            prev?.enabled !== st.enabled || prev?.active_sessions !== st.active_sessions ||
            JSON.stringify(prev?.qc) !== JSON.stringify(st.qc)) setMcpLive(st);
        if (!followMcp || !st.focus || st.focus.id !== prev?.focus?.id) {
          setRtPreview(null);
          setMcpFocus(followMcp && (prev || st.focus?.preview_id) ? st.focus : null);
        }
        if (!prev) return;
        if (prev.instance !== st.instance || st.revision !== prev.revision) {
          const proj = await fetchProject();
          if (!alive) return;
          setProject(proj);
          gridDirtyRef.current = true;
          resetPrefetchPipeline();
          if (proj.project_dir !== project?.project_dir) {
            setDetail(null);
            setGridData(null);
            setActivePeptideId(proj.peptides?.[0]?.peptide_id ?? null);
          } else {
            if (selection.current !== null) void loadPeptide(selection.current);
            if (mainTab !== 'detail') void loadUptakeGrid(true);
          }
          if (st.qc?.state !== 'running') showToast('MCP · Project updated');
        }
      } catch {
        // Retry after a transient disconnect.
      } finally {
        busy = false;
      }
    };
    void pollMcp();
    const timer = window.setInterval(pollMcp, 125);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [websiteDemo, mcpModalVisible, followMcp, mainTab, project?.project_dir, loadPeptide, loadUptakeGrid, showToast, qcWorkers]);

  useEffect(() => {
    if (!mcpFocus || !followMcp || mcpFocus.project_dir !== project?.project_dir) return;
    const { peptide_id: pid, file_id: fid, tab } = mcpFocus;
    if (!filteredPeptideIds.includes(pid)) {
      setSearch('');
      setFilter('all');
      setExplorerKey(key => key + 1);
    }
    setRtPreview(mcpFocus.preview_id ? mcpFocus : null);
    setGridFocus(tab === 'grid' ? mcpFocus.id : undefined);
    setMainTab(tab);
    setActivePeptideId(pid);
    pendingFocus.current = null;
    if (fid !== null) {
      setStateFilter('all');
      setRepFilter('all');
      if (selection.current !== pid || detailRef.current?.peptide.peptide_id !== pid) pendingFocus.current = { pid, fid };
      else {
        setActiveFileId(fid);
        if (tab === 'detail') scrollToFileRow(fid);
      }
    }
    setMcpFocus(null);
  }, [mcpFocus, followMcp, project?.project_dir, filteredPeptideIds, scrollToFileRow]);

  useEffect(() => {
    if (!rtPreview) return;
    if (!followMcp || mainTab !== 'detail' || rtPreview.project_dir !== project?.project_dir ||
        rtPreview.peptide_id !== activePeptideId || (detail && rtPreview.file_id !== activeFileId)) {
      setRtPreview(null);
    }
  }, [rtPreview, followMcp, mainTab, project?.project_dir, activePeptideId, activeFileId, detail]);

  const handleStartSidebarResize = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      const startX = e.clientX;
      const startW = sidebarWidth;
      setResizingSidebar(true);
      const onMove = (mv: MouseEvent) => {
        const nextW = Math.max(228, Math.min(460, startW + (mv.clientX - startX)));
        setSidebarWidth(nextW);
      };
      const onUp = () => {
        setResizingSidebar(false);
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
      };
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    },
    [sidebarWidth],
  );

  const hasMobility = Boolean(project?.files?.some(file => file.has_mobility));
  const [draggingRt, setDraggingRt] = useState(false);
  useEffect(() => setDraggingRt(false), [activePeptideId, project?.project_dir]);
  const availableStates = useMemo(
    () => Array.from(new Set((detail?.rows || []).filter(r => r.file.role !== 'fully_deuterated').map(r => r.file.state))),
    [detail],
  );
  const sharedControls = useMemo(() => new Set((detail?.rows || [])
    .filter(r => r.file.role === 'fully_deuterated' && !availableStates.includes(r.file.state))
    .map(r => r.file.file_id)), [detail, availableStates]);
  const availableReps = useMemo(
    () => Array.from(new Set((detail?.rows || []).filter(r => !sharedControls.has(r.file.file_id)).map(r => r.file.replicate))).sort((a, b) => a - b),
    [detail, sharedControls],
  );
  const effectiveStateFilter =
    stateFilter !== 'all' && availableStates.includes(stateFilter) ? stateFilter : 'all';
  const effectiveRepFilter =
    repFilter !== 'all' && availableReps.includes(repFilter) ? repFilter : 'all';

  const visibleRows = useMemo(
    () =>
      (detail?.rows || []).filter(
        (r) =>
          sharedControls.has(r.file.file_id) ||
          ((effectiveStateFilter === 'all' || r.file.state === effectiveStateFilter) &&
           (effectiveRepFilter === 'all' || r.file.replicate === effectiveRepFilter)),
      ).map((r) => {
        if (r.file.role !== 'deuterated') return r;
        const measurement = withMeanFd(r.measurement, detail?.fd_uptake_da);
        return measurement === r.measurement ? r : { ...r, measurement };
      }),
    [detail, sharedControls, effectiveStateFilter, effectiveRepFilter],
  );

  React.useLayoutEffect(() => {
    if (detail && !visibleRows.some(row => row.file.file_id === activeFileId)) {
      setActiveFileId(visibleRows[0]?.file.file_id ?? null);
    }
  }, [detail, visibleRows, activeFileId]);

  const openSpectrum = (pid: number, fid?: number) => {
    setMainTab('detail');
    setActivePeptideId(pid);
    pendingFocus.current = null;
    if (fid === undefined) return;
    const file = project?.files?.find(f => f.file_id === fid);
    if (!sharedControls.has(fid)) {
      if (file?.state !== stateFilter) setStateFilter('all');
      if (file?.replicate !== repFilter) setRepFilter('all');
    }
    if (detail?.peptide.peptide_id === pid) {
      setActiveFileId(fid);
      scrollToFileRow(fid);
    } else {
      pendingFocus.current = { pid, fid };
    }
  };

  const handleToggleReviewed = useCallback(() => {
    if (!detail) return;
    const nextState = !detail.reviewed;
    setPeptideReviewed(detail.peptide.peptide_id, nextState)
      .then((updated) => {
        applyUpdatedDetail(updated);
        showToast(nextState ? 'Marked Reviewed' : 'Cleared Reviewed');
      })
      .catch((err) => setError(String(err)));
  }, [detail, applyUpdatedDetail, showToast]);

  // Filters and sort order can change while a review is being saved.
  const reviewScope = useRef({ ids: filteredPeptideIds, peptides: project?.peptides });
  React.useLayoutEffect(() => {
    reviewScope.current = { ids: filteredPeptideIds, peptides: project?.peptides };
  }, [filteredPeptideIds, project?.peptides]);

  const handleMarkReviewedAndNext = useCallback(async () => {
    if (!detail || !filteredPeptideIds.length) return;
    const pid = detail.peptide.peptide_id;
    const markCurrent = filteredPeptideIds.includes(pid);
    if (markCurrent) {
      try {
        applyUpdatedDetail(await setPeptideReviewed(pid, true));
      } catch (err) {
        setError(String(err));
        return;
      }
    }
    if (selection.current !== pid) return;
    const { ids, peptides } = reviewScope.current;
    if (!peptides) return;
    const reviewed = new Set(peptides.filter(p => p.reviewed).map(p => p.peptide_id));
    if (markCurrent) {
      reviewed.add(pid);
      showToast(`Reviewed · ${reviewed.size}/${peptides.length}`);
    }
    const start = ids.indexOf(pid) + 1;
    for (let i = 0; i < ids.length; i++) {
      const next = ids[(start + i) % ids.length];
      if (!reviewed.has(next)) {
        setActivePeptideId(next);
        break;
      }
    }
  }, [detail, filteredPeptideIds, applyUpdatedDetail, showToast]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLSelectElement ||
        e.target instanceof HTMLTextAreaElement
      ) {
        return;
      }
      if (document.querySelector('.modal-backdrop, .row-options-panel')) return;
      if (rtPreview) {
        if (e.key === 'Escape') setRtPreview(null);
        return;
      }
      if (!project?.peptides) return;

      if ((e.target as HTMLElement)?.isContentEditable) return;
      const action = !window.hxscope && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z'
        ? (e.shiftKey ? 'redo' : 'undo') : matchKey(e, keys);
      if (!action) return;
      if (action === 'undo' || action === 'redo') {
        e.preventDefault();
        if (action === 'redo' && !websiteDemo) void historyMove('redo');
        else handleUndo();
      } else if (action === 'grid') {
        e.preventDefault();
        setMainTab(prev => prev === 'grid' ? 'detail' : 'grid');
      } else if (['down', 'up', 'previous', 'next'].includes(action)) {
        e.preventDefault();
        const ids = filteredPeptideIds;
        if (!ids.length) return;
        const forward = action === 'down' || action === 'next';
        setActivePeptideId(current => {
          const idx = current === null ? -1 : ids.indexOf(current);
          if (idx < 0) return ids[forward ? 0 : ids.length - 1];
          return ids[idx + (forward ? 1 : -1)] ?? current;
        });
      } else if (!detail) {
        return;
      } else if (action === 'review' || action === 'toggle') {
        e.preventDefault();
        if (action === 'review') void handleMarkReviewedAndNext();
        else if (filteredPeptideIds.includes(detail.peptide.peptide_id)) handleToggleReviewed();
      } else if (action === 'right' || action === 'left') {
        e.preventDefault();
        const rows = visibleRows;
        const idx = rows.findIndex(r => r.file.file_id === activeFileId);
        if (idx < 0) return;
        const next = action === 'right' ? Math.min(rows.length - 1, idx + 1) : Math.max(0, idx - 1);
        setActiveFileId(rows[next].file.file_id);
        if (mainTab === 'detail') scrollToFileRow(rows[next].file.file_id);
      } else if (activePeptideId !== null) {
        const qc = peptideQcOptions.find(({ key }) => action === 'peptide' + key || action === 'row' + key);
        if (!qc) return;
        e.preventDefault();
        if (action.startsWith('peptide')) handlePeptideQc(qc.level);
        else if (activeFileId !== null) {
          setRowConfidence(activePeptideId, activeFileId, qc.level)
            .then(res => applyDetailOrPatch(res))
            .catch(err => setError(String(err)));
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    keys,
    rtPreview,
    project,
    detail,
    activePeptideId,
    activeFileId,
    applyDetailOrPatch,
    handleUndo,
    historyMove,
    handlePeptideQc,
    handleToggleReviewed,
    handleMarkReviewedAndNext,
    filteredPeptideIds,
    visibleRows,
    mainTab,
    scrollToFileRow,
  ]);

  const handleExtendRt = useCallback(
    (fileId: number, direction: 'left' | 'right') => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const pid = curDetail.peptide.peptide_id;
      const key = `${pid}:${fileId}`;
      if (extendingRtRef.current[key]) return;
      extendingRtRef.current = { ...extendingRtRef.current, [key]: direction };
      setExtendingRtByRow(extendingRtRef.current);

      const curRow = curDetail.rows.find((r) => r.file.file_id === fileId);
      const curRange =
        localRowRtRangeRef.current[key] ??
        curRow?.rt_range ??
        curDetail.shared_rt_range;

      extendPeptideFileRt(pid, fileId, direction, 3.0, curRange)
        .then((res) => {
          const ext = res.rt_extension;
          let viewRange: [number, number] | null = null;
          if ('fast_patch' in res) {
            viewRange = res.rt_range;
            if (viewRange) {
              const nextRanges = { ...localRowRtRangeRef.current, [key]: viewRange };
              localRowRtRangeRef.current = nextRanges;
              setLocalRowRtRange(nextRanges);
            }
            setDetail((prev) => {
              if (!prev || prev.peptide.peptide_id !== res.peptide_id) return prev;
              return {
                ...prev,
                rows: prev.rows.map((r) =>
                  r.file.file_id !== res.file_id
                    ? r
                    : {
                        ...r,
                        rt_range: res.rt_range ?? r.rt_range,
                        cached_rt_range: res.cached_rt_range,
                        can_extend_rt: res.can_extend_rt,
                        xic: {
                          ...r.xic,
                          rts: res.xic.rts,
                          intensities: res.xic.intensities,
                        },
                      },
                ),
              };
            });
          } else {
            const updatedRow = res.rows.find((r) => r.file.file_id === fileId);
            viewRange = updatedRow?.rt_range ?? null;
            if (viewRange) {
              const nextRanges = { ...localRowRtRangeRef.current, [key]: viewRange };
              localRowRtRangeRef.current = nextRanges;
              setLocalRowRtRange(nextRanges);
            }
            applyDetailOrPatch(res);
          }

          if (ext?.reached_boundary) {
            setRtBoundaryReached((prev) => ({
              ...prev,
              [key]: { ...prev[key], [direction]: true },
            }));
          }
          if (ext) {
            const viewText = viewRange
              ? `${viewRange[0].toFixed(2)}–${viewRange[1].toFixed(2)}m`
              : '';
            if (!ext.source_available) {
              showToast(ext.message || 'Original MS file unavailable; showing cached range');
            } else if (ext.added_scans > 0) {
              showToast(
                ext.reached_boundary
                  ? `Cached to file boundary (${viewText})`
                  : `Cached +3m ${direction === 'left' ? 'earlier' : 'later'} (${viewText})`,
              );
            } else if (ext.reached_boundary && viewRange) {
              showToast(
                direction === 'left'
                  ? `Reached start of MS gradient (${viewRange[0].toFixed(2)}m)`
                  : `Reached end of MS gradient (${viewRange[1].toFixed(2)}m)`,
              );
            } else if (viewText) {
              showToast(`RT view ${viewText}`);
            }
          }
        })
        .catch((err) => setError(String(err)))
        .finally(() => {
          const next = { ...extendingRtRef.current };
          delete next[key];
          extendingRtRef.current = next;
          setExtendingRtByRow(next);
        });
    },
    [applyDetailOrPatch, showToast],
  );

  const handleDragWindow = useCallback(
    (
      fileId: number,
      rtStart: number,
      rtEnd: number,
      commit: boolean,
      extendDir?: 'left' | 'right' | null,
      mobilityWindow?: [number, number] | null,
    ) => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const row = curDetail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      const pid = curDetail.peptide.peptide_id;

      const editingMobility = mobilityWindow !== undefined;
      const key = `${pid}:${fileId}`;
      const seq = (rowEditSeqRef.current.get(key) ?? 0) + 1;
      rowEditSeqRef.current.set(key, seq);
      setDraggingRt(!editingMobility && !commit);
      setDetail((prev) => {
        if (!prev || prev.peptide.peptide_id !== pid) return prev;
        return {
          ...prev,
          rows: prev.rows.map((r) =>
            r.file.file_id !== fileId
              ? r
              : {
                  ...r,
                  measurement: {
                    ...r.measurement,
                    ...(editingMobility ? { mobility_window: mobilityWindow } : {}),
                    rt_start_min: rtStart,
                    rt_end_min: rtEnd,
                  },
                },
          ),
        };
      });

      const payload = {
        mobility_window: mobilityWindow,
        rt_start_min: rtStart,
        rt_end_min: rtEnd,
        fit_mode: row.measurement.fit_mode,
        masked_channels: row.measurement.masked_channels,
      };

      if (commit) {
        if (previewTimerRef.current !== null) {
          window.clearTimeout(previewTimerRef.current);
          previewTimerRef.current = null;
        }
        commitWindowOverride(pid, fileId, payload)
          .then((res) => {
            applyDetailOrPatch(res, { key, seq });
            if (extendDir) {
              handleExtendRt(fileId, extendDir);
            }
          })
          .catch(async err => {
            if (selection.current !== pid || seq !== rowEditSeqRef.current.get(key)) return;
            await loadPeptide(pid);
            setError(String(err));
          });
        return;
      }

      if (previewTimerRef.current !== null) {
        window.clearTimeout(previewTimerRef.current);
      }
      const preview = async () => {
        if (selection.current !== pid || seq !== rowEditSeqRef.current.get(key)) return;
        if (previewInFlightRef.current) {
          previewTimerRef.current = window.setTimeout(preview, 40);
          return;
        }
        previewInFlightRef.current = true;
        try {
          const prevRes = await evaluateWindowPreview(pid, fileId, payload);
          if (seq !== rowEditSeqRef.current.get(key)) return;
          setDetail((prev) => {
            if (!prev || prev.peptide.peptide_id !== pid) return prev;
            return {
              ...prev,
              raw_uptake: {
                ...prev.raw_uptake,
                points: prevRes.raw_uptake.points,
                summaries: prevRes.raw_uptake.summaries,
              },
              rows: prev.rows.map((r) =>
                r.file.file_id !== fileId
                  ? r
                  : {
                      ...r,
                      measurement: prevRes.measurement,
                      envelope: editingMobility ? prevRes.envelope : {
                        ...prevRes.envelope,
                        raw_mz: r.envelope.raw_mz,
                        raw_intensity: r.envelope.raw_intensity,
                      },
                    },
              ),
            };
          });
        } catch {
          // Ignore transient drag preview errors
        } finally {
          previewInFlightRef.current = false;
        }
      };
      previewTimerRef.current = window.setTimeout(preview, editingMobility ? 65 : 35);
    },
    [applyDetailOrPatch, handleExtendRt, loadPeptide],
  );

  const handleToggleMask = useCallback(
    (fileId: number, channelIdx: number) => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const row = curDetail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      const pid = curDetail.peptide.peptide_id;
      const cur = row.measurement.masked_channels;
      const next = cur.includes(channelIdx)
        ? cur.filter((k) => k !== channelIdx)
        : [...cur, channelIdx].sort((a, b) => a - b);

      // Immediate 0ms optimistic UI update so masking feels instantaneous even on rapid multi-clicks
      const nextRows = curDetail.rows.map((r) =>
        r.file.file_id !== fileId
          ? r
          : {
              ...r,
              measurement: {
                ...r.measurement,
                masked_channels: next,
                is_manual: true,
              },
              envelope: {
                ...r.envelope,
                masked_channels: next,
              },
            },
      );
      const optimisticDetail: PeptideDetailResponse = {
        ...curDetail,
        rows: nextRows,
      };
      detailRef.current = optimisticDetail;
      setDetail(optimisticDetail);

      const key = `${pid}:${fileId}`;
      const seq = (rowEditSeqRef.current.get(key) ?? 0) + 1;
      rowEditSeqRef.current.set(key, seq);

      commitWindowOverride(pid, fileId, {
        rt_start_min: row.measurement.rt_start_min,
        rt_end_min: row.measurement.rt_end_min,
        fit_mode: row.measurement.fit_mode,
        masked_channels: next,
      })
        .then((res) => applyDetailOrPatch(res, { key, seq }))
        .catch((err) => setError(String(err)));
    },
    [applyDetailOrPatch],
  );

  const handleChangeFitMode = useCallback(
    (fileId: number, mode: FitMode) => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const row = curDetail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      const pid = curDetail.peptide.peptide_id;
      const key = `${pid}:${fileId}`;
      const seq = (rowEditSeqRef.current.get(key) ?? 0) + 1;
      rowEditSeqRef.current.set(key, seq);
      commitWindowOverride(pid, fileId, {
        rt_start_min: row.measurement.rt_start_min,
        rt_end_min: row.measurement.rt_end_min,
        fit_mode: mode,
        masked_channels: row.measurement.masked_channels,
      })
        .then((res) => applyDetailOrPatch(res, { key, seq }))
        .catch((err) => setError(String(err)));
    },
    [applyDetailOrPatch],
  );

  const handleSetConfidence = useCallback(
    (fileId: number, conf: ConfidenceLevel) => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const pid = curDetail.peptide.peptide_id;
      // Instant optimistic confidence button switch
      const optimisticDetail: PeptideDetailResponse = {
        ...curDetail,
        rows: curDetail.rows.map((r) =>
          r.file.file_id !== fileId
            ? r
            : {
                ...r,
                measurement: {
                  ...r.measurement,
                  confidence: conf,
                  is_manual: true,
                },
              },
        ),
      };
      detailRef.current = optimisticDetail;
      setDetail(optimisticDetail);

      const key = `${pid}:${fileId}`;
      const seq = (rowEditSeqRef.current.get(key) ?? 0) + 1;
      rowEditSeqRef.current.set(key, seq);
      setRowConfidence(pid, fileId, conf)
        .then((res) => applyDetailOrPatch(res, { key, seq }))
        .catch((err) => setError(String(err)));
    },
    [applyDetailOrPatch],
  );

  const handleResetRow = useCallback(
    (fileId: number) => {
      const curDetail = detailRef.current;
      if (!curDetail) return;
      const key = `${curDetail.peptide.peptide_id}:${fileId}`;
      resetRowToAuto(curDetail.peptide.peptide_id, fileId)
        .then((res) => {
          if (localRowRtRangeRef.current[key]) {
            const next = { ...localRowRtRangeRef.current };
            delete next[key];
            localRowRtRangeRef.current = next;
            setLocalRowRtRange(next);
          }
          applyUpdatedDetail(res);
        })
        .catch((err) => setError(String(err)));
    },
    [applyUpdatedDetail],
  );

  const handleSyncRt = useCallback(() => {
    if (!detail || activeFileId === null) return;
    const activeRow = detail.rows.find((r) => r.file.file_id === activeFileId);
    if (!activeRow) return;
    syncRtAcrossPeptide(
      detail.peptide.peptide_id,
      activeRow.measurement.rt_start_min,
      activeRow.measurement.rt_end_min,
      activeRow.file.reference_group,
    )
      .then((updated) => {
        applyUpdatedDetail(updated);
        showToast(`Synced RT (${activeRow.file.reference_group})`);
      })
      .catch((err) => setError(String(err)));
  }, [detail, activeFileId, applyUpdatedDetail, showToast]);

  const handleSyncMask = useCallback(() => {
    if (!detail || activeFileId === null) return;
    const activeRow = detail.rows.find((r) => r.file.file_id === activeFileId);
    if (!activeRow) return;
    syncMaskAcrossPeptide(
      detail.peptide.peptide_id,
      activeRow.measurement.masked_channels,
      activeRow.file.reference_group,
      activeRow.file.role === 'reference',
    )
      .then((updated) => {
        applyUpdatedDetail(updated);
        showToast(`Synced Mask (${activeRow.file.reference_group})`);
      })
      .catch((err) => setError(String(err)));
  }, [detail, activeFileId, applyUpdatedDetail, showToast]);

  const handleResetPeptide = useCallback(() => {
    if (!detail) return;
    resetAllPeptideRows(detail.peptide.peptide_id)
      .then(applyUpdatedDetail)
      .catch((err) => setError(String(err)));
  }, [detail, applyUpdatedDetail]);

  const handleOpenProjectPath = useCallback(async (pathStr: string) => {
    if (!pathStr.trim()) return;
    try {
      setError(null);
      const proj = await openProject(pathStr.trim());
      reading.current?.abort();
      setDetail(null);
      if (proj.project_dir) trackProject(proj.project_dir);
      if (window.hxscope) {
        window.dispatchEvent(new CustomEvent('hxscope-opened', { detail: proj }));
        return;
      }
      setProject(proj);
      gridDirtyRef.current = true;
      setGridData(null);
      gridScrollPosRef.current = 0;
      setOpenModalVisible(false);
      setWizardVisible(false);
      if (proj.peptides && proj.peptides.length > 0) {
        setActivePeptideId(proj.peptides[0].peptide_id);
      } else {
        setActivePeptideId(null);
        setDetail(null);
      }
    } catch (err) {
      setOpenModalVisible(false);
      if (err instanceof Error && err.message.endsWith(alreadyOpen)) return;
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const handleOpenProjectClick = useCallback(async () => {
    const defaultPath = resolveDefaultDirectory([
      projectPathInput,
      parentDir(project?.project_dir),
    ]);
    if (local && window.hxscope?.pickDirectory) {
      const dir = await window.hxscope.pickDirectory({
        title: 'Open .hdxproj Directory',
        defaultPath,
      });
      if (dir) {
        rememberParentDirectory(dir);
        await handleOpenProjectPath(dir);
      }
      return;
    }
    setOpenModalVisible(true);
  }, [handleOpenProjectPath, project?.project_dir, projectPathInput]);

  useEffect(() => {
    if (!desktopSession.id) return;
    const actions: Record<string, () => void> = {
      new: () => { setMinimized(false); setWizardVisible(true); },
      open: () => void handleOpenProjectClick(),
      'load-hxms': () => { setHxmsLoadError(null); setHxmsModalVisible(true); },
      'project-settings': () => { if (project?.loaded) setSettingsModalVisible(true); },
      export: () => {
        if (!project?.loaded) return;
        setHxmsProteinName(project.protein_name || project.name || 'PROTEIN');
        setHxmsD2o(String(project.config?.d2o_fraction ?? 0.863));
        setExportModalVisible(true);
      },
      grid: () => setMainTab(prev => prev === 'detail' ? 'grid' : 'detail'),
      undo: () => void historyMove('undo'),
      redo: () => void historyMove('redo'),
    };
    for (const [id, fn] of Object.entries(actions)) window.addEventListener('hxscope-' + id, fn);
    const start = sessionStorage.getItem('hxscope.start');
    if (start && project) {
      sessionStorage.removeItem('hxscope.start');
      window.dispatchEvent(new Event(start));
    }
    return () => {
      for (const [id, fn] of Object.entries(actions)) window.removeEventListener('hxscope-' + id, fn);
    };
  }, [project, handleOpenProjectClick, historyMove]);

  const handleLoadHxmsByPath = useCallback(
    async (hxmsPath: string) => {
      if (!hxmsPath.trim()) return;
      setHxmsLoading(true);
      setHxmsLoadError(null);
      try {
        const res = await loadHxmsFromPath({
          hxms_path: hxmsPath.trim(),
          output_dir: hxmsOutDirInput.trim() || undefined,
        });
        rememberParentDirectory(hxmsPath.trim());
        setHxmsModalVisible(false);
        setHxmsBrowserVisible(false);
        await handleOpenProjectPath(res.project_dir);
      } catch (err) {
        setHxmsLoadError(err instanceof Error ? err.message : String(err));
      } finally {
        setHxmsLoading(false);
      }
    },
    [hxmsOutDirInput, handleOpenProjectPath],
  );

  const handleUploadHxms = useCallback(
    async (file: File) => {
      setHxmsLoading(true);
      setHxmsLoadError(null);
      try {
        const res = await uploadHxmsFile(file);
        setHxmsModalVisible(false);
        await handleOpenProjectPath(res.project_dir);
      } catch (err) {
        setHxmsLoadError(err instanceof Error ? err.message : String(err));
      } finally {
        setHxmsLoading(false);
      }
    },
    [handleOpenProjectPath],
  );

  const projectStates = useMemo(
    () =>
      getCanonicalStates(
        (project?.files || [])
          .filter((f) => f.role === 'deuterated')
          .map((f) => f.state),
      ),
    [project?.files],
  );

  const visibleUptakePoints = useMemo(
    () =>
      (detail?.raw_uptake.points || []).filter(
        (p) =>
          (effectiveStateFilter === 'all' || p.state === effectiveStateFilter) &&
          (effectiveRepFilter === 'all' || p.replicate === effectiveRepFilter),
      ).map((p) => {
        return p.role === 'deuterated' ? withMeanFd(p, detail?.fd_uptake_da) : p;
      }),
    [detail, effectiveStateFilter, effectiveRepFilter],
  );

  const openExportDialog = useCallback(() => {
    setHxmsProteinName(project?.protein_name || project?.name || 'PROTEIN');
    setHxmsD2o(String(project?.config?.d2o_fraction ?? 0.863));
    setExportModalVisible(true);
  }, [project]);

  const openPfnetDialog = useCallback(() => {
    setHxmsProteinName(project?.protein_name || project?.name || 'PROTEIN');
    setHxmsD2o(String(project?.config?.d2o_fraction ?? 0.863));
    setPfnetRootInput((prev) => prev || project?.pfnet_root || '');
    setPfnetJobStatus((prev) => ({ ...prev, error: null }));
    setPfnetModalVisible(true);
  }, [project]);

  const handleLaunchPfnet = useCallback(async () => {
    if (!project?.loaded) return;
    setPfnetJobStatus({ running: true, message: 'Submitting PFNet job...', error: null });
    try {
      const confs: ConfidenceLevel[] = [];
      if (hxmsIncludeHigh) confs.push('high');
      if (hxmsIncludeMed) confs.push('medium');
      if (hxmsIncludeLow) confs.push('low');
      const trimmedPfnetRoot = pfnetRootInput.trim();
      try {
        if (trimmedPfnetRoot) {
          window.localStorage.setItem(pfnetKey, trimmedPfnetRoot);
        } else {
          window.localStorage.removeItem(pfnetKey);
        }
      } catch {
        // Ignore storage restrictions
      }
      const owner = desktopSession;
      const { job_id } = await runPfnetPrediction({
        protein_name: hxmsProteinName.trim() || undefined,
        protein_state: hxmsProteinState.trim() || 'APO',
        temperature_k: Number.isFinite(Number(hxmsTempK)) ? Number(hxmsTempK) : 293.15,
        ph_read: Number.isFinite(Number(hxmsPh)) ? Number(hxmsPh) : 6.17,
        d2o_saturation: Number.isFinite(Number(hxmsD2o)) ? Number(hxmsD2o) : undefined,
        include_confidences: confs.length ? confs : ['high', 'medium', 'low'],
        respect_peptide_qc: hxmsRespectPepQc,
        model_type: pfnetModelType,
        pfnet_root: trimmedPfnetRoot || undefined,
      });

      const poll = async () => {
        if (owner !== desktopSession) return;
        const st = await fetchJobStatus(job_id).catch(err => {
          if (owner === desktopSession) {
            if (owner.target?.mode === 'ssh' && !String(err).includes('API 404')) {
              setPfnetJobStatus({ running: true, message: 'Waiting for the server…', error: null });
              window.setTimeout(poll, 2000);
            } else {
              setPfnetJobStatus({ running: false, message: '', error: String(err) });
            }
          }
          return null;
        });
        if (!st || owner !== desktopSession) return;
        if (st.status === 'completed') {
          setPfnetJobStatus({ running: false, message: 'PFNet prediction complete', error: null });
          setShowPfnet(true);
          await loadProjectSummary(false);
          if (activePeptideId !== null) {
            await loadPeptide(activePeptideId);
          }
          setPfnetModalVisible(false);
        } else if (st.status === 'failed') {
          setPfnetJobStatus({
            running: false,
            message: '',
            error: st.error || st.message || 'PFNet prediction failed',
          });
        } else {
          setPfnetJobStatus({ running: true, message: st.message || 'Running PFNet...', error: null });
          window.setTimeout(poll, 700);
        }
      };
      window.setTimeout(poll, 500);
    } catch (err) {
      setPfnetJobStatus({
        running: false,
        message: '',
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }, [
    project,
    hxmsProteinName,
    hxmsProteinState,
    hxmsTempK,
    hxmsPh,
    hxmsD2o,
    hxmsIncludeHigh,
    hxmsIncludeMed,
    hxmsIncludeLow,
    hxmsRespectPepQc,
    pfnetModelType,
    pfnetRootInput,
    loadProjectSummary,
    loadPeptide,
    activePeptideId,
  ]);

  const handleClearPfnet = useCallback(async () => {
    try {
      await clearPfnetPrediction();
      await loadProjectSummary(false);
      if (activePeptideId !== null) {
        await loadPeptide(activePeptideId);
      }
      setPfnetModalVisible(false);
    } catch (err) {
      setError(String(err));
    }
  }, [loadProjectSummary, loadPeptide, activePeptideId]);

  const hxmsConfs = useMemo(() => {
    const out: string[] = [];
    if (hxmsIncludeHigh) out.push('high');
    if (hxmsIncludeMed) out.push('medium');
    if (hxmsIncludeLow) out.push('low');
    return out;
  }, [hxmsIncludeHigh, hxmsIncludeMed, hxmsIncludeLow]);

  const hxmsDownloadUrl = useMemo(
    () =>
      getExportHxmsUrl({
        protein_name: hxmsProteinName.trim() || undefined,
        protein_state: hxmsProteinState.trim() || 'APO',
        temperature_k: Number.isFinite(Number(hxmsTempK)) ? Number(hxmsTempK) : 293.15,
        ph_read: Number.isFinite(Number(hxmsPh)) ? Number(hxmsPh) : 6.17,
        d2o_saturation: Number.isFinite(Number(hxmsD2o)) ? Number(hxmsD2o) : undefined,
        include_confidences: hxmsConfs,
        respect_peptide_qc: hxmsRespectPepQc,
        envelope_source: hxmsEnvSource,
        match_mode: hxmsMatchMode,
      }),
    [
      hxmsProteinName,
      hxmsProteinState,
      hxmsTempK,
      hxmsPh,
      hxmsD2o,
      hxmsConfs,
      hxmsRespectPepQc,
      hxmsEnvSource,
      hxmsMatchMode,
    ],
  );

  const counts = project?.confidence_counts || {};

  useEffect(() => {
    setPlotColors(project?.plot_colors || {});
  }, [project?.project_dir, project?.plot_colors]);

  const handleChangePlotColors = useCallback(
    (next: PlotColorsConfig) => {
      setPlotColors(next);
      if (websiteDemo || !project?.loaded) return;
      if (colorSaveTimerRef.current !== null) {
        window.clearTimeout(colorSaveTimerRef.current);
      }
      colorSaveTimerRef.current = window.setTimeout(() => {
        colorSaveTimerRef.current = null;
        void updateProjectColors(next).catch(() => {
          // Keep optimistic local colors if transient network error occurs
        });
      }, 220);
    },
    [websiteDemo, project?.loaded],
  );
  const groupFilters = (availableStates.length > 1 || availableReps.length > 1) && (
    <div className="group-filter-bar">
      {availableStates.length > 1 && (
        <div className="seg">
          <button
            className={effectiveStateFilter === 'all' ? 'active' : ''}
            onClick={() => setStateFilter('all')}
          >
            All States
          </button>
          {availableStates.map((st) => (
            <button
              key={st}
              className={effectiveStateFilter === st ? 'active' : ''}
              onClick={() => setStateFilter(st)}
            >
              {st}
            </button>
          ))}
        </div>
      )}
      {availableReps.length > 1 && (
        <div className="seg">
          <button
            className={effectiveRepFilter === 'all' ? 'active' : ''}
            onClick={() => setRepFilter('all')}
          >
            All Reps
          </button>
          {availableReps.map((rep) => (
            <button
              key={rep}
              className={effectiveRepFilter === rep ? 'active' : ''}
              onClick={() => setRepFilter(rep)}
            >
              Rep {rep}
            </button>
          ))}
        </div>
      )}
    </div>
  );

  const pepRange =
    detail && detail.peptide.start != null && detail.peptide.end != null
      ? `${detail.peptide.start}–${detail.peptide.end} · `
      : '';

  return (
    <div className="app-frame">
      {/* Top VS Code Titlebar */}
      <header className="titlebar">
        <div className="tb-left">
          <div className="app-logo">
            <span className="logo-hx">HX</span>
            <span className="logo-scope">Scope</span>
          </div>
          <FileMenu
            projectLoaded={Boolean(project?.loaded)}
            desktop={Boolean(window.hxscope)}
            websiteDemo={websiteDemo}
            onNew={() => { setMinimized(false); setWizardVisible(true); }}
            onOpen={() => void handleOpenProjectClick()}
            onRecent={() => window.dispatchEvent(new Event('hxscope-recent'))}
            onLoadHxms={() => {
              setHxmsLoadError(null);
              setHxmsModalVisible(true);
            }}
            onProjectSettings={() => setSettingsModalVisible(true)}
            onExport={openExportDialog}
            onNewWindow={window.hxscope?.newWindow}
            onCloseWorkspace={window.hxscope?.disconnect}
          />
        </div>

        <div className="tb-center">
          <span className="titlebar-project" title={project?.project_dir || ''}>
            {project?.loaded ? `${project.name}.hdxproj` : 'No project open'}
          </span>
        </div>

        <div className="tb-right">
          {!websiteDemo && (
            <button
              className={mcpModalVisible ? 'btn-ghost active' : 'btn-ghost compact-action'}
              aria-label="MCP AI Connection"
              onClick={() => setMcpModalVisible(true)}
              title={
                mcpLive?.enabled
                  ? 'Connect Claude, Codex, or Cursor to HXScope via MCP (Running)'
                  : 'Connect Claude, Codex, or Cursor to HXScope via MCP (Paused)'
              }
            >
              <span className={`mcp-tb-dot${mcpLive?.enabled ? ' on' : ''}`} />
              <Plug size={12} />
              <span>
                MCP
                {mcpLive && mcpLive.active_sessions > 0
                  ? ` · ${mcpLive.active_sessions}`
                  : ''}
              </span>
            </button>
          )}
          {project?.loaded && (
            <button
              ref={colorBtnRef}
              className={colorPopoverVisible ? 'btn-ghost active' : 'btn-ghost compact-action'}
              aria-label="Plot Colors"
              onClick={() => setColorPopoverVisible((v) => !v)}
              title="Customize state and overlay colors with live preview"
            >
              <Palette size={12} />
              <span>Colors</span>
            </button>
          )}
          {project?.loaded && (
            <button
              type="button"
              className="btn-ghost compact-toggle"
              aria-label="Compact"
              aria-pressed={compact}
              disabled={mainTab !== 'detail'}
              title={mainTab !== 'detail' ? 'Compact layout is available in the Peptide view'
                : compact ? 'Restore standard spacing' : 'Show more timepoints on screen'}
              onClick={() => {
                setCompact(!compact);
                try { localStorage.setItem('hxscope.compact', String(!compact)); }
                catch { /* Session only. */ }
              }}
            >
              <ChevronsDownUp size={12} />
              <span>Compact</span>
            </button>
          )}
          {project?.loaded && (
            <button
              className="btn-ghost compact-action"
              aria-label="Project Settings"
              onClick={() => setSettingsModalVisible(true)}
              title="Edit project parameters, protein sequence, and actual sample timepoints"
            >
              <SlidersHorizontal size={12} />
              <span>Project</span>
            </button>
          )}
          {project?.loaded && (
            <button
              className={
                project.pfnet_summary && showPfnet ? 'pfnet-toggle' : 'btn-ghost'
              }
              onClick={openPfnetDialog}
              disabled={websiteDemo}
              title={
                websiteDemo
                  ? 'PFNet requires the installed app and a configured model environment'
                  : project.pfnet_available
                  ? 'Open PFNet options, overlay controls, and prediction settings'
                  : 'Open PFNet options (PFNet environment not detected)'
              }
            >
              <Sparkles size={12} />
              <span>PFNet</span>
            </button>
          )}
          {project?.loaded && (
            <button className="btn-primary tb-export-btn" onClick={openExportDialog} title="Export HXMS / CSV">
              <Download size={12} />
              <span>Export</span>
            </button>
          )}
          {window.hxscope ? <SettingsButton/> : <button
            className="btn-ghost compact-action"
            aria-label={theme === 'light' ? 'One Dark' : 'One Light'}
            onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
            title="Switch between Zed One Dark and Zed One Light"
          >
            {theme === 'light' ? <Moon size={13} /> : <Sun size={13} />}
          </button>}
        </div>
      </header>

      {mcpLive?.qc && mcpLive.qc.project_dir === project?.project_dir &&
        ['running', 'paused'].includes(mcpLive.qc.state) && (
        <section className="qc-progress" aria-label="AI QC progress">
          <strong>AI QC · {mcpLive.qc.state === 'running' ? 'Running' : 'Paused'}</strong>
          <progress value={mcpLive.qc.current} max={mcpLive.qc.total} />
          <span>{mcpLive.qc.current} / {mcpLive.qc.total}</span>
          <span className="qc-target">{runLabels.summary(mcpLive.qc.label)}</span>
          <span>{mcpLive.qc.stage} · {mcpLive.qc.evaluated} fits{mcpLive.qc.reused ? ` · ${mcpLive.qc.reused} reused` : ''}</span>
          <button className="btn-ghost" onClick={() => void controlQc(mcpLive.qc?.state === 'running' ? 'pause' : 'resume')
            .catch(e => showToast(String(e)))}>{mcpLive.qc.state === 'running' ? 'Pause' : 'Resume'}</button>
          <button className="btn-ghost" onClick={() => void controlQc('stop').catch(e => showToast(String(e)))}>Stop</button>
        </section>
      )}

      {hostLabel && !project && !error ? null : !project?.loaded ? (
        <div className="empty-state">
          {!hostLabel && <>
            <h2 style={{ margin: 0 }}>Welcome to HXScope</h2>
            <p style={{ color: 'var(--fg-muted)', maxWidth: 460, margin: 0 }}>
              Open an existing <code>.hdxproj</code> directory or generate one with <code>hxscope demo</code>.
            </p>
          </>}
          {error && <div className="error-banner">{error}</div>}
          <div style={{ display: 'flex', gap: 10 }}>
            <button className="btn-primary" onClick={() => { setMinimized(false); setWizardVisible(true); }}>
              <Plus size={14} />
              <span>{hostLabel ? 'New Project' : 'New Project Wizard'}</span>
            </button>
            <button className="btn-ghost" onClick={handleOpenProjectClick}>
              <FolderOpen size={14} />
              <span>{hostLabel ? 'Open Project' : 'Open .hdxproj Directory'}</span>
            </button>
            {hostLabel && <RecentButton/>}
            {!hostLabel && <button
              className="btn-ghost"
              onClick={() => {
                setHxmsLoadError(null);
                setHxmsModalVisible(true);
              }}
            >
              <FileText size={14} />
              <span>Load .hxms File</span>
            </button>}
          </div>
        </div>
      ) : (
        <div className={`main-split${compactDetail ? ' compact' : ''}`}>
          {/* Left Sidebar: VS Code Peptide Explorer */}
          <PeptideExplorer
            key={explorerKey}
            peptides={project.peptides || []}
            files={project.files || []}
            hasPfnet={Boolean(project.pfnet_summary)}
            widthPx={sidebarWidth}
            compact={compactDetail}
            activePeptideId={activePeptideId}
            search={search}
            filter={filter}
            projectLabel={project.name || 'Peptide Pool'}
            onSearchChange={setSearch}
            onFilterChange={setFilter}
            onFilteredIdsChange={syncFilteredPeptideIds}
            activeFileId={activeFileId}
            onSelectSpectrum={openSpectrum}
            onSelectPeptide={(pid) => {
              setActivePeptideId(pid);
              setMainTab((prev) => (prev === 'structure' ? 'structure' : 'detail'));
            }}
          />
          <div
            className={`sidebar-resizer${resizingSidebar ? ' dragging' : ''}`}
            onMouseDown={handleStartSidebarResize}
            title="Drag to resize Peptide Explorer"
          />

          {/* Right Main Editor */}
          <main className="editor">
            <div className="tab-bar">
              <div className="tab-strip">
                <button
                  type="button"
                  className={`tab-item tab-item-peptide${mainTab === 'detail' ? ' active' : ''}`}
                  onClick={() => setMainTab('detail')}
                  title={
                    detail
                      ? `${pepRange}${detail.peptide.sequence} (+${detail.peptide.charge} · max ${detail.peptide.max_exchangeable} D · m/z ${detail.peptide.monoisotopic_mz.toFixed(2)}) · Toggle grid (${shortcut(keys.grid)})`
                      : `Single-peptide spectrum curation view (${shortcut(keys.grid)} to toggle)`
                  }
                >
                  <span className="tab-name">
                    {detail
                      ? `${pepRange}${
                          detail.peptide.sequence.length > 15
                            ? `${detail.peptide.sequence.slice(0, 6)}...${detail.peptide.sequence.slice(-6)}`
                            : detail.peptide.sequence
                        }`
                      : 'Select a peptide'}
                  </span>
                </button>
                <button
                  type="button"
                  className={`tab-item tab-item-grid${mainTab === 'grid' ? ' active' : ''}`}
                  onClick={() => setMainTab('grid')}
                  title={`Side-by-side uptake grid across all peptides (${shortcut(keys.grid)})`}
                >
                  <Grid3X3 size={13} />
                  <span>Uptake Grid</span>
                </button>
                <button
                  type="button"
                  className={`tab-item tab-item-structure${mainTab === 'structure' ? ' active' : ''}`}
                  onClick={() => setMainTab('structure')}
                  title="Interactive 3D protein structure viewer with HX-MS mapping"
                >
                  <Box size={13} />
                  <span>Structure</span>
                </button>
              </div>
              {mainTab === 'detail' && (
                <div className="tab-tools">
                  {detail && (
                    <>
                      <div
                        className="pep-qc-bar"
                        role="group"
                        aria-label={detail.peptide_qc_manual ? 'Manual peptide QC' : 'Automatic peptide QC'}
                      >
                        <span
                          className="pep-qc-lbl"
                          title={detail.peptide_qc_manual ? 'Manual peptide QC' : 'Automatic peptide QC'}
                        >
                          {detail.peptide_qc_manual && <Lock size={11} />}
                          QC
                        </span>
                        {peptideQcOptions.map(({ level, label, key }) => {
                          const active = detail.peptide_qc === level;
                          const hint = active && detail.peptide_qc_manual
                            ? 'Click to restore automatic QC'
                            : 'Click to set manually';
                          return (
                            <button
                              key={level}
                              className={`cbtn cbtn-${level}${active ? ' active' : ''}`}
                              aria-label={label}
                              aria-pressed={active}
                              title={`${label} (${shortcut(keys[`peptide${key}`])}) · ${hint}`}
                              onClick={() => handlePeptideQc(level)}
                            >
                              {label[0]}
                            </button>
                          );
                        })}
                      </div>
                      <button
                        className="btn-ghost btn-reviewed"
                        aria-label="Reviewed"
                        aria-pressed={detail.reviewed}
                        onClick={handleToggleReviewed}
                        title={`Toggle reviewed (${shortcut(keys.toggle)}). Press ${shortcut(keys.review)} to mark reviewed and advance.`}
                      >
                        {detail.reviewed ? <CircleCheck size={14} /> : <Circle size={14} />}
                        <span>Reviewed</span>
                      </button>
                      <span className="tool-divider" />
                    </>
                  )}
                  <button
                    className="btn-ghost"
                    onClick={handleUndo}
                    disabled={desktopSession.id ? !review.undo : !detail || !detail.can_undo}
                    aria-label="Undo"
                    title={`Undo last manual edit (${shortcut(keys.undo)})`}
                  >
                    <Undo2 size={14} />
                  </button>
                  <button
                    className="btn-ghost"
                    onClick={handleSyncRt}
                    disabled={!detail || activeFileId === null}
                    aria-label="Sync RT"
                    title="Apply the active timepoint RT window to all timepoints in the same group"
                  >
                    <Link2 size={14} />
                    <span>Sync RT</span>
                  </button>
                  <button
                    className="btn-ghost"
                    onClick={handleSyncMask}
                    disabled={!detail || activeFileId === null}
                    aria-label="Sync Mask"
                    title="Apply the active timepoint masked isotope channels to all timepoints in the same group"
                  >
                    <FilterX size={14} />
                    <span>Sync Mask</span>
                  </button>
                  <button
                    className="btn-ghost btn-reset-peptide"
                    onClick={handleResetPeptide}
                    disabled={!detail}
                    aria-label="Reset All"
                    title="Reset all timepoints of this peptide to automated results"
                  >
                    <RotateCcw size={14} />
                    <span>Reset All</span>
                  </button>
                </div>
              )}
            </div>

            {mainTab === 'structure' ? (
              <div className="sv-pane">
                <StructureViewerView
                  projectDir={project.project_dir}
                  projectName={project.name || 'hxscope'}
                  proteinSequence={project.protein_sequence || ''}
                  ntermFastExchange={project.config?.nterm_fast_exchange ?? 1}
                  projectStates={projectStates}
                  plotColors={plotColors}
                  peptides={project.peptides || []}
                  activePeptideId={activePeptideId}
                  gridData={gridData}
                  gridLoading={gridLoading}
                  hasPfnet={Boolean(project.pfnet_summary)}
                  pfnetSummary={project.pfnet_summary ?? null}
                  theme={theme}
                  websiteDemo={websiteDemo}
                  onRefreshGrid={() => void loadUptakeGrid(true)}
                  onSelectPeptide={(pid, openDetailTab) => {
                    setActivePeptideId(pid);
                    if (openDetailTab) setMainTab('detail');
                  }}
                  onToast={showToast}
                />
              </div>
            ) : mainTab === 'grid' ? (
              <div className="ug-pane">
                {error && <div className="error-banner" style={{ margin: '10px 18px 0 18px' }}>{error}</div>}
                <UptakeGridView
                  focusId={gridFocus}
                  gridData={gridData}
                  projectStates={projectStates}
                  plotColors={plotColors}
                  loading={gridLoading}
                  visiblePeptideIds={filteredPeptideIds}
                  activePeptideId={activePeptideId}
                  unit={uptakeUnit}
                  scale={timeScale}
                  showPfnet={showPfnet}
                  theme={theme}
                  projectName={project.name || 'hxscope'}
                  onChangeUnit={setUptakeUnit}
                  onChangeScale={setTimeScale}
                  onRefresh={() => loadUptakeGrid(true)}
                  scrollRef={gridScrollElRef}
                  onScroll={(top) => {
                    gridScrollPosRef.current = top;
                  }}
                  onSelectPeptide={openSpectrum}
                />
              </div>
            ) : (
            <MobilityProvider project={hasMobility ? project.project_dir : null} detail={detail} dragging={draggingRt}>
            <SpectrumLayout mobility={hasMobility} compactUnit={compact ? uptakeUnit : null}>
              {error && <div className="error-banner">{error}</div>}

              {detail && (
                <>
                  {/* TOP: Full-Width Raw Deuterium Uptake Card */}
                  <section className="card">
                    <div className="card-hdr">
                      <div className="card-title-grp">
                        <span className="card-title">{compact ? 'Uptake' : 'Raw Deuterium Uptake'} <span className="time-unit">· {compact ? 's' : 'Time (s)'}</span></span>
                        <PlotHelp plot="Uptake">
                          Click a point to select its timepoint. No kinetic curve is fitted.
                        </PlotHelp>
                        {!compact && <span className="card-sub">Raw points</span>}
                      </div>
                      {compact && groupFilters}
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <div className="seg">
                          <button
                            className={timeScale === 'log' ? 'active' : ''}
                            onClick={() => setTimeScale('log')}
                          >
                            Log10
                          </button>
                          <button
                            className={timeScale === 'linear' ? 'active' : ''}
                            onClick={() => setTimeScale('linear')}
                          >
                            Linear
                          </button>
                        </div>
                        <div className="seg">
                          <button
                            className={uptakeUnit === 'da' ? 'active' : ''}
                            onClick={() => setUptakeUnit('da')}
                          >
                            #D
                          </button>
                          <button
                            className={uptakeUnit === 'pct' ? 'active' : ''}
                            onClick={() => setUptakeUnit('pct')}
                          >
                            %D
                          </button>
                        </div>
                      </div>
                    </div>
                    <div className="uptake-full">
                      <UptakeCanvas
                        points={visibleUptakePoints}
                        projectStates={projectStates}
                        plotColors={plotColors}
                        pfnetCurve={detail.raw_uptake.pfnet_curve}
                        showPfnet={showPfnet}
                        projectTimeRange={detail.project_time_range ?? null}
                        maxExchangeable={detail.peptide.max_exchangeable}
                        d2oFraction={detail.config.d2o_fraction}
                        fdUptakeDa={detail.fd_uptake_da}
                        activeFileId={activeFileId}
                        unit={uptakeUnit}
                        scale={timeScale}
                        theme={theme}
                        onSelectFile={setActiveFileId}
                        onJumpToFile={(fid) => {
                          setActiveFileId(fid);
                          scrollToFileRow(fid);
                        }}
                      />
                    </div>
                  </section>

                  {!compact && groupFilters}

                  <div className="three-col-hdr">
                    <div className="col-hdr-box">
                      <div className="card-title-grp">
                        <span className="card-title">{compact ? 'XIC' : <>1. <span className="plot-name">Chromatogram (XIC)</span><span className="plot-short-name">XIC</span> · RT (min)</>}</span>
                        <PlotHelp plot="XIC">
                          Drag the RT window to move it or drag either edge to resize it.
                        </PlotHelp>
                      </div>
                      <div className="legend-row">
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--fg)' }} />
                          Sample
                        </span>
                        <span>
                          <span
                            className="lg-swatch"
                            style={{ borderTop: '2px dashed var(--fg-muted)' }}
                          />
                          0s Ref
                        </span>
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--accent)' }} />
                          RT window
                        </span>
                      </div>
                    </div>

                    {hasMobility && <div className="col-hdr-box mobility-hdr">
                      <div className="card-title-grp">
                        <span className="card-title">{!compact && '2. '}Mobilogram · 1/K₀</span>
                        <PlotHelp plot="Mobilogram">
                          Drag to select, move or resize the 1/K₀ window. Shift-drag to replace it.
                          Release to refit. Double-click resets this row’s zoom. Approximate reader scale.
                        </PlotHelp>
                      </div>
                      <div className="legend-row">
                        <span><span className="lg-swatch" style={{ background: 'var(--fg)' }} />Sample</span>
                        <span><span className="lg-swatch" style={{ borderTop: '2px dashed var(--fg-muted)' }} />0s Ref</span>
                        <span><span className="lg-swatch" style={{ background: 'var(--accent)' }} />Window</span>
                      </div>
                    </div>}

                    <div className="col-hdr-box">
                      <div className="card-title-grp">
                        <span className="card-title">{compact ? 'Envelope' : <>{hasMobility ? 3 : 2}. <span className="plot-name">MS1 Envelope &amp; Fit</span><span className="plot-short-name">Envelope</span> · m/z</>}</span>
                        <PlotHelp plot="Envelope">
                          Click a peak to mask or unmask it.
                        </PlotHelp>
                      </div>
                      <div className="legend-row">
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--fg)' }} />
                          Observed
                        </span>
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--accent)' }} />
                          Fitted
                        </span>
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--orange)' }} />
                          Centroid
                        </span>
                        <span>
                          <span className="lg-swatch" style={{ background: 'var(--red)' }} />
                          Excess
                        </span>
                        {project?.pfnet_summary && showPfnet && (
                          <span style={{ color: 'var(--purple)' }}>
                            <span
                              className="lg-swatch"
                              style={{ borderTop: '2px dashed var(--purple)' }}
                            />
                            PFNet
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="col-hdr-box">
                      <span className="card-title">{compact ? 'QC' : `${hasMobility ? 4 : 3}. Timepoint Status`} <span className="time-unit">(s)</span></span>
                    </div>
                    <SpectrumDivider header />
                  </div>

                  <section className="tp-list">
                    {visibleRows.map((row) => {
                      const rowKey = `${detail.peptide.peptide_id}:${row.file.file_id}`;
                      const baseRange = row.rt_range ?? detail.shared_rt_range;
                      const effRtRange: [number, number] = localRowRtRange[rowKey] ?? baseRange;
                      const reached = rtBoundaryReached[rowKey];
                      const cached = row.cached_rt_range;
                      const hasXic = row.xic.rts.length > 0;
                      const hasHiddenLeft = Boolean(cached && cached[0] < effRtRange[0] - 0.05);
                      const hasHiddenRight = Boolean(cached && cached[1] > effRtRange[1] + 0.05);
                      const canExtendLeft =
                        hasXic &&
                        (hasHiddenLeft ||
                          (!reached?.left &&
                            Boolean(row.can_extend_rt) &&
                            (cached ? cached[0] > 0.05 : effRtRange[0] > 0.05)));
                      const canExtendRight =
                        hasXic &&
                        (hasHiddenRight || (!reached?.right && Boolean(row.can_extend_rt)));
                      return (
                      <div key={row.file.file_id} data-file-id={row.file.file_id}>
                      {rtPreview && rtPreview.peptide_id === detail.peptide.peptide_id &&
                        rtPreview.file_id === row.file.file_id && rtPreview.project_dir === project.project_dir ? (
                        <McpRtPreview key={rtPreview.id} eventId={rtPreview.id} row={row}
                          runLabel={runLabels.fileLabel(row.file.file_id)}
                          mzRange={detail.shared_mz_range}
                          refCentroidMz={row.ref_centroid_mz ?? detail.ref_centroid_mz}
                          showPfnet={showPfnet} theme={theme} plotColors={plotColors}
                          onDismiss={() => setRtPreview(null)} />
                      ) : (
                      <TimepointRowCard
                        row={row}
                        isActive={row.file.file_id === activeFileId}
                        rtRange={effRtRange}
                        mzRange={detail.shared_mz_range}
                        refCentroidMz={row.ref_centroid_mz ?? detail.ref_centroid_mz}
                        refApexRt={row.ref_apex_rt !== undefined ? row.ref_apex_rt : detail.ref_apex_rt}
                        inputRtMin={row.input_rt_min !== undefined ? row.input_rt_min : detail.input_rt_min}
                        showPfnet={showPfnet}
                        plotColors={plotColors}
                        canExtendLeft={canExtendLeft}
                        canExtendRight={canExtendRight}
                        extendingDir={extendingRtByRow[rowKey] ?? null}
                        theme={theme}
                        onFocus={() => setActiveFileId(row.file.file_id)}
                        onDragRt={(s, e, commit, extendDir) =>
                          handleDragWindow(row.file.file_id, s, e, commit, extendDir)
                        }
                        onDragMobility={(window, commit) =>
                          handleDragWindow(row.file.file_id, row.measurement.rt_start_min, row.measurement.rt_end_min, commit, null, window)
                        }
                        onToggleMask={(ch) => handleToggleMask(row.file.file_id, ch)}
                        onChangeFitMode={(mode) => handleChangeFitMode(row.file.file_id, mode)}
                        onSetConfidence={(conf) => handleSetConfidence(row.file.file_id, conf)}
                        onResetRow={() => handleResetRow(row.file.file_id)}
                      />)}
                      </div>
                    );})}
                  </section>
                </>
              )}
            </SpectrumLayout>
            </MobilityProvider>
            )}
          </main>
        </div>
      )}

      {/* Open Project Browser Dialog */}
      {openModalVisible && (
        <ServerFileBrowser
          title="Open .hdxproj Project"
          mode="project"
          initialDirectory={resolveDefaultDirectory([
            projectPathInput,
            parentDir(project?.project_dir),
          ])}
          onSelect={([dir]) => {
            const parent = parentDir(dir);
            if (parent) {
              setProjectPathInput(parent);
              rememberParentDirectory(dir);
            }
            handleOpenProjectPath(dir);
          }}
          onClose={() => setOpenModalVisible(false)}
        />
      )}

      {/* Load .hxms Modal */}
      {hxmsModalVisible && (
        <div className="modal-backdrop">
          <div className="modal-box" role="dialog" aria-modal="true" aria-label="Load HXMS File">
            <h3 style={{ margin: '0 0 6px 0', fontSize: 15 }}>Load HXMS File</h3>
            <p style={{ margin: '0 0 14px 0', fontSize: 12, color: 'var(--fg-muted)' }}>
              Opens any standard <code>.hxms</code> file directly in HXScope with raw uptake,
              isotopic envelopes, QC controls, PFNet overlay, and HXMS re-export (XIC traces are
              omitted).
            </p>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <label className="export-field">
                <span>{pathLabel} .hxms File Path</span>
                <div style={{ display: 'flex', gap: 6 }}>
                  <input
                    className="search-input"
                    style={{ paddingLeft: 10, flex: 1 }}
                    placeholder="/path/to/data.hxms"
                    value={hxmsPathInput}
                    onChange={(e) => setHxmsPathInput(e.target.value)}
                    disabled={hxmsLoading}
                  />
                  <button
                    className="btn-ghost"
                    onClick={async () => {
                      if (!local || !window.hxscope?.pickFiles) return setHxmsBrowserVisible(true);
                      const [file] = await window.hxscope.pickFiles({
                        title: 'Open HXMS',
                        extensions: ['hxms'],
                        defaultPath: resolveDefaultDirectory([
                          parentDir(hxmsPathInput),
                          parentDir(project?.project_dir),
                        ]),
                      });
                      if (file) {
                        rememberParentDirectory(file);
                        setHxmsPathInput(file);
                      }
                    }}
                    disabled={hxmsLoading}
                  >
                    <FolderOpen size={13} />
                    <span>Browse</span>
                  </button>
                </div>
              </label>

              <label className="export-field">
                <span>{pathLabel} .hdxproj Path (optional — defaults to temporary bundle)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  placeholder="Optional persistent /path/to/my_hxms.hdxproj"
                  value={hxmsOutDirInput}
                  onChange={(e) => setHxmsOutDirInput(e.target.value)}
                  disabled={hxmsLoading}
                />
              </label>

              {!local && (<div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '9px 10px',
                  borderRadius: 7,
                  border: '1px dashed var(--border-strong)',
                  background: 'var(--surface-2)',
                }}
              >
                <span style={{ fontSize: 12, color: 'var(--fg-secondary)' }}>
                  Or upload a local <code>.hxms</code> file to the server
                </span>
                <label className="btn-ghost" style={{ cursor: 'pointer' }}>
                  <Upload size={13} />
                  <span>Upload .hxms</span>
                  <input
                    type="file"
                    accept=".hxms,.txt"
                    style={{ display: 'none' }}
                    disabled={hxmsLoading}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) handleUploadHxms(f);
                      e.target.value = '';
                    }}
                  />
                </label>
              </div>)}
            </div>

            {hxmsLoadError && (
              <div className="error-banner" style={{ marginTop: 12 }}>
                {hxmsLoadError}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
              <button
                className="btn-ghost"
                onClick={() => setHxmsModalVisible(false)}
                disabled={hxmsLoading}
              >
                Close
              </button>
              <button
                className="btn-primary"
                onClick={() => handleLoadHxmsByPath(hxmsPathInput)}
                disabled={hxmsLoading || !hxmsPathInput.trim()}
              >
                <FileText size={13} />
                <span>{hxmsLoading ? 'Loading HXMS...' : 'Load HXMS'}</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {hxmsBrowserVisible && (
        <ServerFileBrowser
          title="Select .hxms File"
          mode="file"
          extensions={HXMS_EXTENSIONS}
          initialDirectory={resolveDefaultDirectory([
            parentDir(hxmsPathInput),
            parentDir(project?.project_dir),
          ])}
          onSelect={([filePath]) => {
            if (filePath) {
              rememberParentDirectory(filePath);
              setHxmsPathInput(filePath);
            }
            setHxmsBrowserVisible(false);
          }}
          onClose={() => setHxmsBrowserVisible(false)}
        />
      )}

      {/* 4-Step Visual Import Wizard */}
      {desktopSession.id ? (
        <WorkspaceBar
          review={review}
          project={project}
          move={historyMove}
          open={handleOpenProjectPath}
          onOpenHistory={openHistoryModal}
        />
      ) : project?.loaded ? (
        <footer className="workspace-bar" data-undo={review.undo} data-redo={review.redo}>
          <span className="status-qc" title="Measurement confidence counts (High / Medium / Low)">
            <span className="status-qc-item high"><span className="sdot" />{counts.high || 0}</span>
            <span className="status-qc-item med"><span className="sdot" />{counts.medium || 0}</span>
            <span className="status-qc-item low"><span className="sdot" />{counts.low || 0}</span>
          </span>
          <span className="status-sep" />
          <span>{project.reviewed_count || 0}/{project.peptides?.length ?? 0} reviewed</span>
          {!websiteDemo && (
            <>
              <span className="status-sep" />
              <span className={review.status === 'Save failed' ? 'save-error' : ''} role="status">
                {review.status}
              </span>
              <button type="button" onClick={openHistoryModal}>
                <History size={12} /> History
              </button>
              <button
                type="button"
                disabled={!review.redo}
                onClick={() => void historyMove('redo')}
                title={`Redo (${shortcut(keys.redo)})`}
              >
                <Redo2 size={12} /> Redo
              </button>
            </>
          )}
          <span style={{ flex: 1 }} />
          <span className="status-meta">{project.name}.hdxproj</span>
        </footer>
      ) : null}
      {wizardVisible && (
        <ImportWizard
          minimized={minimized}
          minimize={desktopSession.id ? () => setMinimized(true) : undefined}
          projectDir={project?.project_dir}
          onClose={() => setWizardVisible(false)}
          onProjectBuilt={(dir) => handleOpenProjectPath(dir)}
        />
      )}

      {/* Floating Live Plot Colors Popover */}
      {colorPopoverVisible && project?.loaded && (
        <ColorSettingsPopover
          states={projectStates}
          theme={theme}
          colors={plotColors}
          anchorRef={colorBtnRef}
          persisted={!websiteDemo}
          onChange={handleChangePlotColors}
          onClose={() => setColorPopoverVisible(false)}
        />
      )}

      {/* Project Settings & Sample Table Modal */}
      {settingsModalVisible && project?.loaded && (
        <ProjectSettingsModal
          project={project}
          onSaved={(updated) => {
            setProject(updated);
            gridDirtyRef.current = true;
            if (mainTab === 'grid') void loadUptakeGrid(true);
            if (activePeptideId !== null) {
              loadPeptide(activePeptideId);
            }
          }}
          onClose={() => setSettingsModalVisible(false)}
        />
      )}

      {/* Run PFNet Prediction Modal */}
      {pfnetModalVisible && (
        <div className="modal-backdrop">
          <div className="modal-box" role="dialog" aria-modal="true" aria-label="PFNet Prediction">
            {desktopSession.id && pfnetJobStatus.running && <button className="btn-ghost" onClick={() => setPfnetModalVisible(false)}>Run in Background</button>}
            <h3 style={{ margin: '0 0 6px 0', fontSize: 15 }}>PFNet Prediction &amp; QC Overlay</h3>
            <p style={{ margin: '0 0 12px 0', fontSize: 12, color: 'var(--fg-muted)' }}>
              Runs native PFNet on your current curated data, persists residue-level log(kex)
              predictions in this project, and overlays reconstructed isotopic envelopes (dashed
              purple) + uptake curves directly in the QC view.
            </p>

            {project?.pfnet_summary && (
              <div
                style={{
                  marginBottom: 12,
                  padding: '8px 10px',
                  borderRadius: 7,
                  border: '1px solid var(--purple-border)',
                  background: 'var(--purple-soft)',
                  fontSize: 11.5,
                  color: 'var(--fg)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 10,
                }}
              >
                <div>
                  <strong>Last run:</strong> {project.pfnet_summary.model_type} model · Mean AE{' '}
                  <strong>{project.pfnet_summary.ae_mean?.toFixed(3) ?? 'N/A'}</strong> · Median AE{' '}
                  <strong>{project.pfnet_summary.ae_median?.toFixed(3) ?? 'N/A'}</strong> ·{' '}
                  {project.pfnet_summary.n_high_conf_residues ?? 0}/
                  {project.pfnet_summary.n_covered_residues ?? 0} high-confidence residues
                </div>
                <button
                  type="button"
                  className={`pfnet-toggle${showPfnet ? '' : ' off'}`}
                  onClick={() => setShowPfnet((v) => !v)}
                  disabled={pfnetJobStatus.running}
                  style={{ flexShrink: 0 }}
                >
                  {showPfnet ? <Eye size={12} /> : <EyeOff size={12} />}
                  <span>{showPfnet ? 'Overlay On' : 'Overlay Off'}</span>
                </button>
              </div>
            )}

            <div className="export-grid">
              <label className="export-field">
                <span>Protein Name</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsProteinName}
                  onChange={(e) => setHxmsProteinName(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
              <label className="export-field">
                <span>Protein State</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsProteinState}
                  onChange={(e) => setHxmsProteinState(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
              <label className="export-field">
                <span>Temperature (K)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsTempK}
                  onChange={(e) => setHxmsTempK(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
              <label className="export-field">
                <span>pH (Read)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsPh}
                  onChange={(e) => setHxmsPh(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
              <label className="export-field">
                <span>D2O Saturation</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsD2o}
                  onChange={(e) => setHxmsD2o(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
              <label className="export-field">
                <span>PFNet Model</span>
                <select
                  className="mode-select"
                  value={pfnetModelType}
                  onChange={(e) => setPfnetModelType(e.target.value as 'envelope' | 'centroid')}
                  disabled={pfnetJobStatus.running}
                >
                  <option value="envelope">Envelope (Recommended)</option>
                  <option value="centroid">Centroid</option>
                </select>
              </label>
              <label className="export-field" style={{ gridColumn: '1 / -1' }}>
                <span>{pathLabel} PFNet Directory (optional)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  placeholder="Auto-detected via HXSCOPE_PFNET_ROOT or ~/PFNet (e.g. /path/to/PFNet)"
                  value={pfnetRootInput}
                  onChange={(e) => setPfnetRootInput(e.target.value)}
                  disabled={pfnetJobStatus.running}
                />
              </label>
            </div>

            {!project?.pfnet_available && !pfnetRootInput.trim() && (
              <div
                style={{
                  marginTop: 10,
                  padding: '8px 10px',
                  borderRadius: 6,
                  border: '1px solid var(--border-subtle)',
                  background: 'var(--surface-2)',
                  fontSize: 11.5,
                  color: 'var(--fg-muted)',
                  lineHeight: 1.5,
                }}
              >
                Optional PFNet environment not detected. Install{' '}
                <a
                  href="https://github.com/glasgowlab/PFNet"
                  target="_blank"
                  rel="noreferrer"
                  style={{ color: 'var(--accent)', textDecoration: 'underline' }}
                >
                  glasgowlab/PFNet
                </a>{' '}
                (<code>git clone https://github.com/glasgowlab/PFNet &amp;&amp; cd PFNet &amp;&amp; pixi install</code>),
                then set <code>HXSCOPE_PFNET_ROOT</code> or enter the PFNet folder above.
              </div>
            )}

            <div className="export-checks">
              <span className="export-checks-lbl">Input Timepoint QC:</span>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeHigh}
                  onChange={(e) => setHxmsIncludeHigh(e.target.checked)}
                  disabled={pfnetJobStatus.running}
                />
                <span>High</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeMed}
                  onChange={(e) => setHxmsIncludeMed(e.target.checked)}
                  disabled={pfnetJobStatus.running}
                />
                <span>Medium</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeLow}
                  onChange={(e) => setHxmsIncludeLow(e.target.checked)}
                  disabled={pfnetJobStatus.running}
                />
                <span>Low</span>
              </label>
            </div>

            <div className="export-checks" style={{ marginTop: 6 }}>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsRespectPepQc}
                  onChange={(e) => setHxmsRespectPepQc(e.target.checked)}
                  disabled={pfnetJobStatus.running}
                />
                <span>Exclude Rejected (Rej) peptides</span>
              </label>
            </div>

            {pfnetJobStatus.running && (
              <div
                style={{
                  marginTop: 12,
                  padding: '8px 10px',
                  borderRadius: 6,
                  background: 'var(--surface-3)',
                  fontSize: 12,
                  color: 'var(--accent)',
                }}
              >
                {pfnetJobStatus.message}
              </div>
            )}

            {pfnetJobStatus.error && (
              <div className="error-banner" style={{ marginTop: 12 }}>
                {pfnetJobStatus.error}
              </div>
            )}

            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                marginTop: 18,
              }}
            >
              {project?.pfnet_summary ? (
                <button
                  className="btn-ghost"
                  onClick={handleClearPfnet}
                  disabled={pfnetJobStatus.running}
                >
                  Clear Overlay
                </button>
              ) : (
                <span />
              )}
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  className="btn-ghost"
                  onClick={() => setPfnetModalVisible(false)}
                  disabled={pfnetJobStatus.running}
                >
                  Close
                </button>
                <button
                  className="btn-primary"
                  onClick={handleLaunchPfnet}
                  disabled={
                    pfnetJobStatus.running ||
                    (!project?.pfnet_available && !pfnetRootInput.trim())
                  }
                >
                  <Sparkles size={13} />
                  <span>
                    {pfnetJobStatus.running
                      ? 'Running PFNet...'
                      : project?.pfnet_summary
                        ? 'Re-run PFNet'
                        : 'Run PFNet'}
                  </span>
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Export HXMS / CSV Modal */}
      {exportModalVisible && (
        <div className="modal-backdrop">
          <div className="modal-box" role="dialog" aria-modal="true" aria-label="Export HXMS">
            <h3 style={{ margin: '0 0 6px 0', fontSize: 15 }}>Export HXMS v1.0{hostLabel && ' · Download locally'}</h3>
            <p style={{ margin: '0 0 14px 0', fontSize: 12, color: 'var(--fg-muted)' }}>
              HXMS excludes rejected references and timepoints. CSV includes all measurements.
            </p>
            {hostLabel && !project?.protein_sequence?.trim() && (
              <p className="error-banner">
                Add the protein sequence in Settings before exporting HXMS to reopen the file later.
                CSV export is available without a sequence.
              </p>
            )}

            <div className="export-grid">
              <label className="export-field">
                <span>Protein Name</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsProteinName}
                  onChange={(e) => setHxmsProteinName(e.target.value)}
                />
              </label>
              <label className="export-field">
                <span>Protein State</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsProteinState}
                  onChange={(e) => setHxmsProteinState(e.target.value)}
                />
              </label>
              <label className="export-field">
                <span>Temperature (K)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsTempK}
                  onChange={(e) => setHxmsTempK(e.target.value)}
                />
              </label>
              <label className="export-field">
                <span>pH (Read)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsPh}
                  onChange={(e) => setHxmsPh(e.target.value)}
                />
              </label>
              <label className="export-field">
                <span>D2O Saturation</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={hxmsD2o}
                  onChange={(e) => setHxmsD2o(e.target.value)}
                />
              </label>
              <label className="export-field">
                <span>Envelope Source</span>
                <select
                  className="mode-select"
                  value={hxmsEnvSource}
                  onChange={(e) => setHxmsEnvSource(e.target.value as 'observed' | 'fitted')}
                >
                  <option value="observed">Observed (masked &amp; normalized)</option>
                  <option value="fitted">Fitted model envelope</option>
                </select>
              </label>
            </div>

            <label className="export-field" style={{ marginTop: 10 }}>
              <span>MATCH Section (Raw m/z Spectra)</span>
              <select
                className="mode-select"
                value={hxmsMatchMode}
                onChange={(e) =>
                  setHxmsMatchMode(e.target.value as 'fine' | 'centroid' | 'none')
                }
              >
                <option value="fine">Uncentroided fine profile (mz:int;... per peak)</option>
                <option value="centroid">Centroided peaks (mz:int per peak)</option>
                <option value="none">Omit MATCH section</option>
              </select>
            </label>

            <div className="export-checks">
              <span className="export-checks-lbl">Include Timepoint QC:</span>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeHigh}
                  onChange={(e) => setHxmsIncludeHigh(e.target.checked)}
                />
                <span>High</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeMed}
                  onChange={(e) => setHxmsIncludeMed(e.target.checked)}
                />
                <span>Medium</span>
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsIncludeLow}
                  onChange={(e) => setHxmsIncludeLow(e.target.checked)}
                />
                <span>Low</span>
              </label>
            </div>

            <div className="export-checks" style={{ marginTop: 6 }}>
              <label>
                <input
                  type="checkbox"
                  checked={hxmsRespectPepQc}
                  onChange={(e) => setHxmsRespectPepQc(e.target.checked)}
                />
                <span>Exclude Rejected (Rej) peptides</span>
              </label>
            </div>

            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                marginTop: 18,
              }}
            >
              <a className="btn-ghost" href={getExportCsvUrl()} download>
                <Download size={13} />
                <span>Download CSV</span>
              </a>
              <div style={{ display: 'flex', gap: 8 }}>
                <button className="btn-ghost" onClick={() => setExportModalVisible(false)}>
                  Close
                </button>
                {hxmsConfs.length ? (
                  <a className="btn-primary" href={hxmsDownloadUrl} download onClick={() => setExportModalVisible(false)}>
                    <Download size={13} />
                    <span>Download .hxms</span>
                  </a>
                ) : (
                  <button className="btn-primary" disabled title="Select at least one timepoint QC level">
                    <Download size={13} />
                    <span>Download .hxms</span>
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
      {!websiteDemo && historyQuery && (
        <HistoryModal
          query={historyQuery}
          onQuery={setHistoryQuery}
          pending={review.pending}
          log={review.log}
          error={review.error}
          undo={review.undo}
          redo={review.redo}
          qcActive={['running', 'paused'].includes(mcpLive?.qc?.state ?? '')}
          projectDir={project?.project_dir}
          runLabels={runLabels}
          onMove={historyMove}
          onRevertEntry={handleRevertHistoryEntry}
          onJump={(pid, fid, projectDir) => {
            if (projectDir !== project?.project_dir) return;
            setHistoryQuery(undefined);
            setRtPreview(null);
            setMainTab('detail');
            if (!filteredPeptideIds.includes(pid)) {
              setSearch('');
              setFilter('all');
              setExplorerKey(k => k + 1);
            }
            setStateFilter('all');
            setRepFilter('all');
            setActivePeptideId(pid);
            if (fid === null) return;
            if (selection.current === pid && detailRef.current?.peptide.peptide_id === pid) {
              setActiveFileId(fid);
              scrollToFileRow(fid);
            } else pendingFocus.current = { pid, fid };
          }}
          onClose={() => setHistoryQuery(undefined)}
        />
      )}
      {!websiteDemo && (
        <McpModal
          visible={mcpModalVisible}
          runLabels={runLabels}
          status={mcpStatus}
          follow={followMcp}
          onFollowChange={setFollowMcp}
          onOpenHistory={() => {
            setMcpModalVisible(false);
            openHistoryModal();
          }}
          onStatusChange={setMcpStatus}
          onClose={() => setMcpModalVisible(false)}
          onToast={showToast}
        />
      )}
      {toastMsg && (
        <div className="toast-pill" role="status" aria-live="polite">
          <span className="toast-dot" />
          <span>{toastMsg}</span>
        </div>
      )}
    </div>
  );
}
