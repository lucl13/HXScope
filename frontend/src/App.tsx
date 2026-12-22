import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Download,
  FlaskConical,
  FolderOpen,
  Link2,
  Lock,
  Moon,
  Plus,
  RotateCcw,
  Sun,
  Undo2,
} from 'lucide-react';
import {
  commitWindowOverride,
  evaluateWindowPreview,
  fetchPeptideDetail,
  fetchProject,
  getExportCsvUrl,
  getExportHxmsUrl,
  openProject,
  resetAllPeptideRows,
  resetRowToAuto,
  setPeptideQc,
  setRowConfidence,
  syncRtAcrossPeptide,
  undoPeptideOverride,
} from './api';
import { ImportWizard } from './components/ImportWizard';
import { FilterMode, PeptideExplorer } from './components/PeptideExplorer';
import { ServerFileBrowser } from './components/ServerFileBrowser';
import { TimepointRowCard } from './components/TimepointRowCard';
import { UptakeCanvas } from './components/UptakeCanvas';
import type {
  ConfidenceLevel,
  FitMode,
  PeptideDetailResponse,
  ProjectSummary,
} from './types';

export default function App() {
  const [project, setProject] = useState<ProjectSummary | null>(null);
  const [detail, setDetail] = useState<PeptideDetailResponse | null>(null);
  const [activePeptideId, setActivePeptideId] = useState<number | null>(null);
  const [activeFileId, setActiveFileId] = useState<number | null>(null);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState<FilterMode>('all');
  const [uptakeUnit, setUptakeUnit] = useState<'da' | 'pct'>('da');
  const [timeScale, setTimeScale] = useState<'log' | 'linear'>('log');
  const [theme, setTheme] = useState<'light' | 'dark'>('dark');
  const [stateFilter, setStateFilter] = useState<string>('all');
  const [repFilter, setRepFilter] = useState<number | 'all'>('all');
  const [error, setError] = useState<string | null>(null);
  const [openModalVisible, setOpenModalVisible] = useState(false);
  const [wizardVisible, setWizardVisible] = useState(false);
  const [exportModalVisible, setExportModalVisible] = useState(false);
  const [hxmsProteinName, setHxmsProteinName] = useState('');
  const [hxmsProteinState, setHxmsProteinState] = useState('APO');
  const [hxmsTempK, setHxmsTempK] = useState('293.15');
  const [hxmsPh, setHxmsPh] = useState('6.17');
  const [hxmsD2o, setHxmsD2o] = useState('0.863');
  const [hxmsIncludeHigh, setHxmsIncludeHigh] = useState(true);
  const [hxmsIncludeMed, setHxmsIncludeMed] = useState(true);
  const [hxmsIncludeLow, setHxmsIncludeLow] = useState(false);
  const [hxmsRespectPepQc, setHxmsRespectPepQc] = useState(true);
  const [hxmsEnvSource, setHxmsEnvSource] = useState<'observed' | 'fitted'>('observed');
  const [projectPathInput, setProjectPathInput] = useState('');

  const previewTimerRef = useRef<number | null>(null);
  const previewInFlightRef = useRef(false);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const loadProjectSummary = useCallback(async (selectFirstIfUnset = true) => {
    try {
      setError(null);
      const proj = await fetchProject();
      setProject(proj);
      if (proj.loaded && proj.peptides && proj.peptides.length > 0 && selectFirstIfUnset) {
        setActivePeptideId((prev) => prev ?? proj.peptides![0].peptide_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    loadProjectSummary(true);
  }, [loadProjectSummary]);

  const loadPeptide = useCallback(async (peptideId: number) => {
    try {
      setError(null);
      const data = await fetchPeptideDetail(peptideId);
      setDetail(data);
      setActiveFileId((prev) => {
        if (prev !== null && data.rows.some((r) => r.file.file_id === prev)) {
          return prev;
        }
        const firstDeut = data.rows.find((r) => r.file.role === 'deuterated');
        return firstDeut ? firstDeut.file.file_id : (data.rows[0]?.file.file_id ?? null);
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    if (activePeptideId !== null) {
      loadPeptide(activePeptideId);
    }
  }, [activePeptideId, loadPeptide]);

  const applyUpdatedDetail = useCallback((updated: PeptideDetailResponse) => {
    setDetail(updated);
    setProject((prev) => {
      if (!prev || !prev.peptides) return prev;
      const pid = updated.peptide.peptide_id;
      return {
        ...prev,
        confidence_counts: updated.confidence_counts,
        peptides: prev.peptides.map((p) =>
          p.peptide_id !== pid
            ? p
            : {
                ...p,
                peptide_qc: updated.peptide_qc,
                peptide_qc_manual: updated.peptide_qc_manual,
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
        ),
      };
    });
  }, []);

  const handleUndo = useCallback(() => {
    if (!detail || !detail.can_undo) return;
    undoPeptideOverride(detail.peptide.peptide_id)
      .then(applyUpdatedDetail)
      .catch((err) => setError(String(err)));
  }, [detail, applyUpdatedDetail]);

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

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLSelectElement ||
        e.target instanceof HTMLTextAreaElement
      ) {
        return;
      }
      if (!project?.peptides || !detail) return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        handleUndo();
        return;
      }

      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const list = project.peptides;
        const idx = list.findIndex((p) => p.peptide_id === activePeptideId);
        if (idx < 0) return;
        const next = e.key === 'ArrowDown' ? Math.min(list.length - 1, idx + 1) : Math.max(0, idx - 1);
        setActivePeptideId(list[next].peptide_id);
      } else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const rows = detail.rows;
        const idx = rows.findIndex((r) => r.file.file_id === activeFileId);
        if (idx < 0) return;
        const next = e.key === 'ArrowRight' ? Math.min(rows.length - 1, idx + 1) : Math.max(0, idx - 1);
        setActiveFileId(rows[next].file.file_id);
      } else if (activePeptideId !== null && e.shiftKey) {
        const shiftMap: Record<string, ConfidenceLevel> = {
          Digit1: 'high',
          Digit2: 'medium',
          Digit3: 'low',
          Digit0: 'excluded',
        };
        if (shiftMap[e.code]) {
          e.preventDefault();
          handlePeptideQc(shiftMap[e.code]);
        }
      } else if (activePeptideId !== null && activeFileId !== null) {
        const keyMap: Record<string, ConfidenceLevel> = {
          '1': 'high',
          '2': 'medium',
          '3': 'low',
          '0': 'excluded',
        };
        if (keyMap[e.key]) {
          e.preventDefault();
          setRowConfidence(activePeptideId, activeFileId, keyMap[e.key])
            .then(applyUpdatedDetail)
            .catch((err) => setError(String(err)));
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [project, detail, activePeptideId, activeFileId, applyUpdatedDetail, handleUndo, handlePeptideQc]);

  const handleDragRt = useCallback(
    (fileId: number, rtStart: number, rtEnd: number, commit: boolean) => {
      if (!detail) return;
      const row = detail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      const pid = detail.peptide.peptide_id;

      setDetail((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          rows: prev.rows.map((r) =>
            r.file.file_id !== fileId
              ? r
              : {
                  ...r,
                  measurement: {
                    ...r.measurement,
                    rt_start_min: rtStart,
                    rt_end_min: rtEnd,
                  },
                },
          ),
        };
      });

      const payload = {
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
          .then(applyUpdatedDetail)
          .catch((err) => setError(String(err)));
        return;
      }

      if (previewTimerRef.current !== null) {
        window.clearTimeout(previewTimerRef.current);
      }
      previewTimerRef.current = window.setTimeout(async () => {
        if (previewInFlightRef.current) return;
        previewInFlightRef.current = true;
        try {
          const prevRes = await evaluateWindowPreview(pid, fileId, payload);
          setDetail((prev) => {
            if (!prev || prev.peptide.peptide_id !== pid) return prev;
            return {
              ...prev,
              raw_uptake: prevRes.raw_uptake,
              rows: prev.rows.map((r) =>
                r.file.file_id !== fileId
                  ? r
                  : {
                      ...r,
                      measurement: prevRes.measurement,
                      envelope: {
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
      }, 35);
    },
    [detail, applyUpdatedDetail],
  );

  const handleToggleMask = useCallback(
    (fileId: number, channelIdx: number) => {
      if (!detail) return;
      const row = detail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      const cur = row.measurement.masked_channels;
      const next = cur.includes(channelIdx)
        ? cur.filter((k) => k !== channelIdx)
        : [...cur, channelIdx].sort((a, b) => a - b);

      commitWindowOverride(detail.peptide.peptide_id, fileId, {
        rt_start_min: row.measurement.rt_start_min,
        rt_end_min: row.measurement.rt_end_min,
        fit_mode: row.measurement.fit_mode,
        masked_channels: next,
      })
        .then(applyUpdatedDetail)
        .catch((err) => setError(String(err)));
    },
    [detail, applyUpdatedDetail],
  );

  const handleChangeFitMode = useCallback(
    (fileId: number, mode: FitMode) => {
      if (!detail) return;
      const row = detail.rows.find((r) => r.file.file_id === fileId);
      if (!row) return;
      commitWindowOverride(detail.peptide.peptide_id, fileId, {
        rt_start_min: row.measurement.rt_start_min,
        rt_end_min: row.measurement.rt_end_min,
        fit_mode: mode,
        masked_channels: row.measurement.masked_channels,
      })
        .then(applyUpdatedDetail)
        .catch((err) => setError(String(err)));
    },
    [detail, applyUpdatedDetail],
  );

  const handleSetConfidence = useCallback(
    (fileId: number, conf: ConfidenceLevel) => {
      if (!detail) return;
      setRowConfidence(detail.peptide.peptide_id, fileId, conf)
        .then(applyUpdatedDetail)
        .catch((err) => setError(String(err)));
    },
    [detail, applyUpdatedDetail],
  );

  const handleResetRow = useCallback(
    (fileId: number) => {
      if (!detail) return;
      resetRowToAuto(detail.peptide.peptide_id, fileId)
        .then(applyUpdatedDetail)
        .catch((err) => setError(String(err)));
    },
    [detail, applyUpdatedDetail],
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
      .then(applyUpdatedDetail)
      .catch((err) => setError(String(err)));
  }, [detail, activeFileId, applyUpdatedDetail]);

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
      setProject(proj);
      setOpenModalVisible(false);
      setWizardVisible(false);
      if (proj.peptides && proj.peptides.length > 0) {
        setActivePeptideId(proj.peptides[0].peptide_id);
      } else {
        setActivePeptideId(null);
        setDetail(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const handleOpenProjectClick = useCallback(async () => {
    if (window.openHde?.pickDirectory) {
      const dir = await window.openHde.pickDirectory({ title: 'Open .hdxproj Directory' });
      if (dir) {
        await handleOpenProjectPath(dir);
      }
      return;
    }
    setOpenModalVisible(true);
  }, [handleOpenProjectPath]);

  const availableStates = useMemo(
    () => Array.from(new Set((detail?.rows || []).map((r) => r.file.state))),
    [detail],
  );
  const availableReps = useMemo(
    () => Array.from(new Set((detail?.rows || []).map((r) => r.file.replicate))).sort((a, b) => a - b),
    [detail],
  );
  const effectiveStateFilter =
    stateFilter !== 'all' && availableStates.includes(stateFilter) ? stateFilter : 'all';
  const effectiveRepFilter =
    repFilter !== 'all' && availableReps.includes(repFilter) ? repFilter : 'all';

  const visibleRows = useMemo(
    () =>
      (detail?.rows || []).filter(
        (r) =>
          (effectiveStateFilter === 'all' || r.file.state === effectiveStateFilter) &&
          (effectiveRepFilter === 'all' || r.file.replicate === effectiveRepFilter),
      ),
    [detail, effectiveStateFilter, effectiveRepFilter],
  );

  const visibleUptakePoints = useMemo(
    () =>
      (detail?.raw_uptake.points || []).filter(
        (p) =>
          (effectiveStateFilter === 'all' || p.state === effectiveStateFilter) &&
          (effectiveRepFilter === 'all' || p.replicate === effectiveRepFilter),
      ),
    [detail, effectiveStateFilter, effectiveRepFilter],
  );

  const openExportDialog = useCallback(() => {
    setHxmsProteinName(project?.protein_name || project?.name || 'PROTEIN');
    setHxmsD2o(String(project?.config?.d2o_fraction ?? 0.863));
    setExportModalVisible(true);
  }, [project]);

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
        include_confidences: hxmsConfs.length ? hxmsConfs : ['high', 'medium'],
        respect_peptide_qc: hxmsRespectPepQc,
        envelope_source: hxmsEnvSource,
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
    ],
  );

  const counts = project?.confidence_counts || {};
  const pepRange =
    detail && detail.peptide.start != null && detail.peptide.end != null
      ? `${detail.peptide.start}–${detail.peptide.end} · `
      : '';

  return (
    <div className="app-frame">
      {/* Top Application Bar */}
      <header className="titlebar">
        <div className="tb-left">
          <div className="app-logo">
            <span className="logo-mark">
              <FlaskConical size={14} strokeWidth={2.4} />
            </span>
            <span>OpenHDE</span>
          </div>
          <span className="tb-divider" />
          <span className="proj-chip" title={project?.project_dir || ''}>
            {project?.loaded ? `${project.name}.hdxproj` : 'No project open'}
          </span>
          <button className="btn-primary" onClick={() => setWizardVisible(true)}>
            <Plus size={13} />
            <span>New Project</span>
          </button>
          <button className="btn-ghost" onClick={handleOpenProjectClick}>
            <FolderOpen size={13} />
            <span>Open</span>
          </button>
        </div>

        <div className="tb-right">
          {project?.loaded && (
            <div className="summary-pills">
              <span className="sum-pill sum-high" title="High confidence measurements">
                <span className="sdot" />
                {counts.high || 0}
              </span>
              <span className="sum-pill sum-med" title="Medium confidence (review)">
                <span className="sdot" />
                {counts.medium || 0}
              </span>
              <span className="sum-pill sum-low" title="Low confidence measurements">
                <span className="sdot" />
                {counts.low || 0}
              </span>
            </div>
          )}
          <button
            className="btn-ghost"
            onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
            title="Switch between Zed One Dark and Zed One Light"
          >
            {theme === 'light' ? <Moon size={13} /> : <Sun size={13} />}
            <span>{theme === 'light' ? 'One Dark' : 'One Light'}</span>
          </button>
          {project?.loaded && (
            <button className="btn-primary" onClick={openExportDialog}>
              <Download size={13} />
              <span>Export HXMS</span>
            </button>
          )}
        </div>
      </header>

      {!project?.loaded ? (
        <div className="empty-state">
          <h2 style={{ margin: 0 }}>Welcome to OpenHDE</h2>
          <p style={{ color: 'var(--fg-muted)', maxWidth: 460, margin: 0 }}>
            Open an existing <code>.hdxproj</code> archive built from your Peptide List and{' '}
            <code>.mzXML</code> / <code>.mzML</code> files, or generate one with{' '}
            <code>open-hde demo</code>.
          </p>
          {error && <div className="error-banner">{error}</div>}
          <div style={{ display: 'flex', gap: 10 }}>
            <button className="btn-primary" onClick={() => setWizardVisible(true)}>
              <Plus size={14} />
              <span>New Project Wizard</span>
            </button>
            <button className="btn-ghost" onClick={handleOpenProjectClick}>
              <FolderOpen size={14} />
              <span>Open .hdxproj Directory</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="main-split">
          {/* Left Sidebar: VS Code Peptide Explorer */}
          <PeptideExplorer
            peptides={project.peptides || []}
            activePeptideId={activePeptideId}
            search={search}
            filter={filter}
            projectLabel={project.name || 'Peptide Pool'}
            onSearchChange={setSearch}
            onFilterChange={setFilter}
            onSelectPeptide={setActivePeptideId}
          />

          {/* Right Main Editor */}
          <main className="editor">
            <div className="tab-bar">
              <div className="tab-active">
                <span className="tab-name">
                  {detail ? `${pepRange}${detail.peptide.sequence}` : 'Select a peptide'}
                </span>
                {detail && (
                  <span className="tab-sub">
                    +{detail.peptide.charge} · max {detail.peptide.max_exchangeable} D · m/z{' '}
                    {detail.peptide.monoisotopic_mz.toFixed(2)}
                  </span>
                )}
              </div>
              <div className="tab-tools">
                {detail && (
                  <div
                    className="pep-qc-bar"
                    title="Peptide-level QC (Shift+1/2/3/0; click active locked status to revert to Auto)"
                  >
                    <span className="pep-qc-lbl">
                      Peptide QC
                      {detail.peptide_qc_manual ? (
                        <Lock size={10} strokeWidth={2.4} />
                      ) : (
                        <span className="pep-qc-auto">Auto</span>
                      )}
                    </span>
                    <div className="pep-qc-btns">
                      {(
                        [
                          ['high', 'High'],
                          ['medium', 'Med'],
                          ['low', 'Low'],
                          ['excluded', 'Rej'],
                        ] as [ConfidenceLevel, string][]
                      ).map(([level, label]) => (
                        <button
                          key={level}
                          className={`cbtn cbtn-${level}${
                            detail.peptide_qc === level ? ' active' : ''
                          }`}
                          onClick={() => handlePeptideQc(level)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                <button
                  className="btn-ghost"
                  onClick={handleUndo}
                  disabled={!detail || !detail.can_undo}
                  title="Undo last manual edit (Ctrl/Cmd+Z)"
                >
                  <Undo2 size={13} />
                  <span>Undo</span>
                </button>
                <button
                  className="btn-ghost"
                  onClick={handleSyncRt}
                  disabled={!detail || activeFileId === null}
                  title="Apply the active timepoint RT window to all timepoints of this peptide"
                >
                  <Link2 size={13} />
                  <span>Sync RT</span>
                </button>
                <button
                  className="btn-ghost"
                  onClick={handleResetPeptide}
                  disabled={!detail}
                  title="Reset all timepoints of this peptide to automated results"
                >
                  <RotateCcw size={13} />
                  <span>Reset All</span>
                </button>
              </div>
            </div>

            <div className="doc-scroll">
              {error && <div className="error-banner">{error}</div>}

              {detail && (
                <>
                  {/* TOP: Full-Width Raw Deuterium Uptake Card */}
                  <section className="card">
                    <div className="card-hdr">
                      <div className="card-title-grp">
                        <span className="card-title">Raw Deuterium Uptake</span>
                        <span className="card-sub">
                          Raw points · no kinetic curve fit · click any point to focus row
                        </span>
                      </div>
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
                        maxExchangeable={detail.peptide.max_exchangeable}
                        d2oFraction={detail.config.d2o_fraction}
                        fdUptakeDa={detail.fd_uptake_da}
                        fdUptakePct={detail.fd_uptake_pct}
                        activeFileId={activeFileId}
                        unit={uptakeUnit}
                        scale={timeScale}
                        theme={theme}
                        onSelectFile={setActiveFileId}
                      />
                    </div>
                  </section>

                  {/* Optional State / Replicate Filter Bar for multi-state or multi-replicate projects */}
                  {(availableStates.length > 1 || availableReps.length > 1) && (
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
                  )}

                  {/* BOTTOM: 3-Column Header + Strictly Aligned Timepoint Cards */}
                  <div className="three-col-hdr">
                    <div className="col-hdr-box">
                      <span className="card-title">1. Chromatogram (XIC) · RT (min)</span>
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
                          Drag RT
                        </span>
                        <span>Scroll zoom · Dbl-click reset</span>
                      </div>
                    </div>

                    <div className="col-hdr-box">
                      <span className="card-title">2. MS1 Envelope &amp; Fit · m/z</span>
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
                        <span>Click mask · Scroll zoom</span>
                      </div>
                    </div>

                    <div className="col-hdr-box">
                      <span className="card-title">3. Timepoint Status</span>
                      <div className="legend-row">
                        <span>Metrics · Fit Mode · Override</span>
                      </div>
                    </div>
                  </div>

                  <section className="tp-list">
                    {visibleRows.map((row) => (
                      <TimepointRowCard
                        key={row.file.file_id}
                        row={row}
                        isActive={row.file.file_id === activeFileId}
                        rtRange={row.rt_range ?? detail.shared_rt_range}
                        mzRange={detail.shared_mz_range}
                        refCentroidMz={row.ref_centroid_mz ?? detail.ref_centroid_mz}
                        refApexRt={row.ref_apex_rt !== undefined ? row.ref_apex_rt : detail.ref_apex_rt}
                        inputRtMin={row.input_rt_min !== undefined ? row.input_rt_min : detail.input_rt_min}
                        theme={theme}
                        onFocus={() => setActiveFileId(row.file.file_id)}
                        onDragRt={(s, e, commit) =>
                          handleDragRt(row.file.file_id, s, e, commit)
                        }
                        onToggleMask={(ch) => handleToggleMask(row.file.file_id, ch)}
                        onChangeFitMode={(mode) => handleChangeFitMode(row.file.file_id, mode)}
                        onSetConfidence={(conf) => handleSetConfidence(row.file.file_id, conf)}
                        onResetRow={() => handleResetRow(row.file.file_id)}
                      />
                    ))}
                  </section>
                </>
              )}
            </div>
          </main>
        </div>
      )}

      {/* Open Project Browser Dialog */}
      {openModalVisible && (
        <ServerFileBrowser
          title="Open .hdxproj Project"
          mode="project"
          initialDirectory={projectPathInput || undefined}
          onSelect={([dir]) => {
            setProjectPathInput(dir);
            handleOpenProjectPath(dir);
          }}
          onClose={() => setOpenModalVisible(false)}
        />
      )}

      {/* 4-Step Visual Import Wizard */}
      {wizardVisible && (
        <ImportWizard
          onClose={() => setWizardVisible(false)}
          onProjectBuilt={(dir) => handleOpenProjectPath(dir)}
        />
      )}

      {/* Export HXMS / CSV Modal */}
      {exportModalVisible && (
        <div className="modal-backdrop" onClick={() => setExportModalVisible(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <h3 style={{ margin: '0 0 6px 0', fontSize: 15 }}>Export HXMS v1.0</h3>
            <p style={{ margin: '0 0 14px 0', fontSize: 12, color: 'var(--fg-muted)' }}>
              Exports curated active RT windows, manual peak masks, and QC selections in standard
              HXMS format (compatible with PIGEON-FEATHER and PFNet).
            </p>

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
                <a
                  className="btn-primary"
                  href={hxmsDownloadUrl}
                  download
                  onClick={() => setExportModalVisible(false)}
                >
                  <Download size={13} />
                  <span>Download .hxms</span>
                </a>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
