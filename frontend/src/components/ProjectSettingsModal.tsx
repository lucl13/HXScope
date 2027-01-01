import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  FilePlus2,
  FolderOpen,
  History,
  Plus,
  RefreshCw,
  Replace,
  Save,
  Trash2,
  X,
} from 'lucide-react';
import {
  SampleMetadataUpdatePayload,
  addProjectRuns,
  appendProjectPeptides,
  deleteProjectRun,
  fetchJobStatus,
  fetchProject,
  recalculateProject,
  replaceProjectRun,
  suggestMsMetadata,
  updateProjectSettings,
} from '../api';
import { ServerFileBrowser } from './ServerFileBrowser';
import { HistoryLimitSetting } from './HistoryLimitSetting';
import { SliceCacheSetting } from './SliceCacheSetting';
import type { FileRole, FitMode, ProjectSummary, WizardMSFileItem } from '../types';

interface ProjectSettingsModalProps {
  project: ProjectSummary;
  onSaved: (updated: ProjectSummary) => void;
  onClose: () => void;
}

type SettingsTab = 'params' | 'runs' | 'peptides' | 'history';

interface EditableSampleRow {
  file_id: number;
  name: string;
  path: string;
  role: FileRole;
  state: string;
  timepoint_sec: string;
  replicate: string;
  reference_group: string;
  rt_span: string;
  manual_count: number;
  path_exists: boolean;
}

interface ActiveJobState {
  label: string;
  current: number;
  total: number;
  message: string;
}

function mapFilesToRows(project: ProjectSummary): EditableSampleRow[] {
  return (project.files || []).map((f) => ({
    file_id: f.file_id,
    name: f.name,
    path: f.path,
    role: f.role,
    state: f.state,
    timepoint_sec:
      f.role === 'reference'
        ? '0'
        : f.role === 'fully_deuterated'
          ? '-1'
          : String(f.timepoint_sec),
    replicate: String(f.replicate),
    reference_group: f.reference_group,
    rt_span:
      f.rt_min_end > f.rt_min_start
        ? `${f.rt_min_start.toFixed(1)}–${f.rt_min_end.toFixed(1)}m`
        : '—',
    manual_count: f.manual_count ?? 0,
    path_exists: f.path_exists !== false,
  }));
}

export const ProjectSettingsModal: React.FC<ProjectSettingsModalProps> = ({
  project,
  onSaved,
  onClose,
}) => {
  const [activeTab, setActiveTab] = useState<SettingsTab>('params');

  // Project-level metadata & analysis config
  const [name, setName] = useState(project.name || '');
  const [proteinName, setProteinName] = useState(project.protein_name || '');
  const [proteinSequence, setProteinSequence] = useState(project.protein_sequence || '');
  const [d2oFraction, setD2oFraction] = useState(
    String(project.config?.d2o_fraction ?? 0.863),
  );
  const [ppmTolerance, setPpmTolerance] = useState(
    String(project.config?.ppm_tolerance ?? 10.0),
  );
  const [ntermFastExchange, setNtermFastExchange] = useState<number>(
    project.config?.nterm_fast_exchange ?? 1,
  );
  const [defaultFitMode, setDefaultFitMode] = useState<FitMode>(
    project.config?.default_fit_mode ?? 'unimodal',
  );
  const [refRtWindow, setRefRtWindow] = useState(
    String(project.config?.ref_rt_search_half_width_min ?? 1.5),
  );
  const [deutRtWindow, setDeutRtWindow] = useState(
    String(project.config?.deut_rt_search_half_width_min ?? 1.0),
  );

  // Recalculate options
  const [preserveManual, setPreserveManual] = useState(true);
  const [reextractRaw, setReextractRaw] = useState(false);

  // Existing MS runs & staged new MS runs
  const [rows, setRows] = useState<EditableSampleRow[]>(() => mapFilesToRows(project));
  const [stagedRuns, setStagedRuns] = useState<WizardMSFileItem[]>([]);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  // Append peptides state
  const [pepSource, setPepSource] = useState<'paste' | 'file'>('paste');
  const [pepText, setPepText] = useState('');
  const [pepChargesText, setPepChargesText] = useState('1, 2, 3');
  const [pepFilePath, setPepFilePath] = useState('');

  // Shared browser modal & async status
  const [browserCfg, setBrowserCfg] = useState<{
    title: string;
    mode: 'file' | 'files';
    extensions: string[];
    onSelect: (paths: string[]) => void;
  } | null>(null);

  const [saving, setSaving] = useState(false);
  const [activeJob, setActiveJob] = useState<ActiveJobState | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setRows(mapFilesToRows(project));
  }, [project]);

  const busy = saving || activeJob !== null;

  const missingFiles = useMemo(
    () => rows.filter((r) => !r.path_exists),
    [rows],
  );

  const totalManualLocks = useMemo(
    () => rows.reduce((acc, r) => acc + r.manual_count, 0),
    [rows],
  );

  const initialBrowseDir = useMemo(() => {
    const firstPath = rows[0]?.path;
    if (!firstPath) return undefined;
    const idx = Math.max(firstPath.lastIndexOf('/'), firstPath.lastIndexOf('\\'));
    return idx > 0 ? firstPath.slice(0, idx) : undefined;
  }, [rows]);

  const updateRow = (idx: number, patch: Partial<EditableSampleRow>) => {
    setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  };

  const updateStagedRun = (idx: number, patch: Partial<WizardMSFileItem>) => {
    setStagedRuns((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  };

  const pollJobUntilDone = useCallback(
    async (
      jobId: string,
      label: string,
      onComplete: (result: Record<string, unknown> | null) => Promise<void>,
    ) => {
      setActiveJob({ label, current: 0, total: 1, message: 'Starting...' });
      const tick = async () => {
        try {
          const st = await fetchJobStatus(jobId);
          if (st.status === 'completed') {
            setActiveJob(null);
            await onComplete((st.result as Record<string, unknown> | null) ?? null);
          } else if (st.status === 'failed') {
            setActiveJob(null);
            setErr(st.error || st.message || `${label} failed.`);
          } else {
            setActiveJob({
              label,
              current: st.current || 0,
              total: Math.max(1, st.total || 1),
              message: st.message || `${label}...`,
            });
            window.setTimeout(tick, 450);
          }
        } catch (e) {
          setActiveJob(null);
          setErr(e instanceof Error ? e.message : String(e));
        }
      };
      window.setTimeout(tick, 300);
    },
    [],
  );

  const buildValidatedSettingsPayload = () => {
    const d2oNum = Number(d2oFraction);
    const ppmNum = Number(ppmTolerance);
    const refW = Number(refRtWindow);
    const deutW = Number(deutRtWindow);
    if (!Number.isFinite(d2oNum) || d2oNum < 0.01 || d2oNum > 1.0) {
      throw new Error('D2O Fraction must be between 0.01 and 1.00.');
    }
    if (!Number.isFinite(ppmNum) || ppmNum < 0.5 || ppmNum > 100.0) {
      throw new Error('ppm Tolerance must be between 0.5 and 100.0.');
    }
    if (!Number.isFinite(refW) || refW < 0.1 || refW > 15.0) {
      throw new Error('Ref RT Window must be between 0.1 and 15.0 min.');
    }
    if (!Number.isFinite(deutW) || deutW < 0.1 || deutW > 15.0) {
      throw new Error('Deut RT Window must be between 0.1 and 15.0 min.');
    }

    const filesPayload: SampleMetadataUpdatePayload[] = rows.map((r) => {
      const tVal =
        r.role === 'reference'
          ? 0
          : r.role === 'fully_deuterated'
            ? -1
            : Number(r.timepoint_sec);
      if (r.role === 'deuterated' && (!Number.isFinite(tVal) || tVal <= 0)) {
        throw new Error(`Invalid deuterated timepoint (sec) for ${r.name}.`);
      }
      const repVal = Math.max(1, Math.round(Number(r.replicate) || 1));
      return {
        file_id: r.file_id,
        role: r.role,
        state: r.state.trim() || 'default',
        timepoint_sec: tVal,
        replicate: repVal,
        reference_group: r.reference_group.trim() || r.state.trim() || 'default',
      };
    });

    return {
      name: name.trim() || undefined,
      protein_name: proteinName.trim(),
      protein_sequence: proteinSequence.trim(),
      d2o_fraction: d2oNum,
      ppm_tolerance: ppmNum,
      nterm_fast_exchange: ntermFastExchange,
      default_fit_mode: defaultFitMode,
      ref_rt_search_half_width_min: refW,
      deut_rt_search_half_width_min: deutW,
      files: filesPayload,
    };
  };

  const handleSave = async () => {
    setSaving(true);
    setErr(null);
    setNotice(null);
    try {
      const payload = buildValidatedSettingsPayload();
      const updated = await updateProjectSettings(payload);
      onSaved(updated);
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const handleRecalculate = async () => {
    setErr(null);
    setNotice(null);
    setSaving(true);
    try {
      const settings = buildValidatedSettingsPayload();
      if (!project.supports_recalculation_settings) {
        // Older attached servers ignore settings sent with a recalculation.
        onSaved(await updateProjectSettings(settings));
      }
      const started = await recalculateProject({
        settings,
        preserve_manual: preserveManual,
        reextract_raw: reextractRaw,
      });
      await pollJobUntilDone(started.job_id, 'Recalculating project', async (res) => {
        const refreshed = await fetchProject();
        onSaved(refreshed);
        const kept = typeof res?.preserved_manual_rows === 'number' ? res.preserved_manual_rows : 0;
        const message = preserveManual
          ? `Recalculation complete (${kept} manual override(s) preserved).`
          : 'Recalculation complete (all rows reset to fresh automated fits).';
        const count = Number(res?.unanchored_cached_references ?? 0);
        setNotice(count > 0
          ? `${message} Reference fits without an input or cached RT: ${count}. Re-extract from the original files to check MS2 evidence.`
          : message);
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const handlePickNewRuns = () => {
    setBrowserCfg({
      title: 'Select MS Runs to Add (.mzML, .mzXML, .raw, .d)',
      mode: 'files',
      extensions: ['.mzXML', '.mzML', '.raw', '.d'],
      onSelect: async (paths) => {
        setBrowserCfg(null);
        setErr(null);
        setNotice(null);
        try {
          const existingPaths = new Set([
            ...rows.map((r) => r.path),
            ...stagedRuns.map((s) => s.path),
          ]);
          const novel = paths.filter((p) => !existingPaths.has(p));
          if (novel.length === 0) {
            setNotice('All selected MS runs are already in this project.');
            return;
          }
          const suggested = await suggestMsMetadata(novel);
          setStagedRuns((prev) => [...prev, ...suggested.files]);
        } catch (e) {
          setErr(e instanceof Error ? e.message : String(e));
        }
      },
    });
  };

  const handleImportStagedRuns = async () => {
    if (stagedRuns.length === 0) return;
    setErr(null);
    setNotice(null);
    try {
      const started = await addProjectRuns(
        stagedRuns.map((r) => ({
          path: r.path,
          role: r.role,
          state: r.state.trim() || 'Apo',
          timepoint_sec:
            r.role === 'reference' ? 0 : r.role === 'fully_deuterated' ? -1 : Number(r.timepoint_sec) || 60,
          replicate: Math.max(1, Math.round(Number(r.replicate) || 1)),
          reference_group: r.reference_group.trim() || r.state.trim() || 'default',
          name: r.name,
        })),
      );
      const count = stagedRuns.length;
      await pollJobUntilDone(started.job_id, `Importing ${count} new MS run(s)`, async () => {
        setStagedRuns([]);
        const refreshed = await fetchProject();
        onSaved(refreshed);
        setNotice(`Added ${count} new MS run(s) while preserving all existing manual overrides.`);
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const handleReplaceRun = (row: EditableSampleRow) => {
    setBrowserCfg({
      title: `Replace MS Run: ${row.name}`,
      mode: 'file',
      extensions: ['.mzXML', '.mzML', '.raw', '.d'],
      onSelect: async (paths) => {
        setBrowserCfg(null);
        const picked = paths[0];
        if (!picked) return;
        setErr(null);
        setNotice(null);
        try {
          const started = await replaceProjectRun(row.file_id, {
            path: picked,
            role: row.role,
            state: row.state.trim() || 'default',
            timepoint_sec:
              row.role === 'reference'
                ? 0
                : row.role === 'fully_deuterated'
                  ? -1
                  : Number(row.timepoint_sec) || 60,
            replicate: Math.max(1, Math.round(Number(row.replicate) || 1)),
            reference_group: row.reference_group.trim() || row.state.trim() || 'default',
            preserve_manual: false,
          });
          await pollJobUntilDone(started.job_id, `Replacing ${row.name}`, async () => {
            const refreshed = await fetchProject();
            onSaved(refreshed);
            setNotice(`Replaced ${row.name} and refreshed linked uptake values.`);
          });
        } catch (e) {
          setErr(e instanceof Error ? e.message : String(e));
        }
      },
    });
  };

  const handleDeleteRun = async (fileId: number, fileName: string) => {
    setSaving(true);
    setErr(null);
    setNotice(null);
    try {
      const updated = await deleteProjectRun(fileId);
      setConfirmDeleteId(null);
      onSaved(updated);
      setNotice(`Removed MS run ${fileName}.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const handleAppendPeptides = async () => {
    setErr(null);
    setNotice(null);
    const parsedCharges = pepChargesText
      .split(/[,\s]+/)
      .map((s) => parseInt(s, 10))
      .filter((n) => Number.isFinite(n) && n >= 1 && n <= 20);

    try {
      const body =
        pepSource === 'file'
          ? {
              peptide_list_path: pepFilePath.trim(),
              default_charges: parsedCharges.length ? parsedCharges : [1, 2, 3],
            }
          : {
              sequences_text: pepText,
              default_charges: parsedCharges.length ? parsedCharges : [1, 2, 3],
            };
      const started = await appendProjectPeptides(body);
      await pollJobUntilDone(started.job_id, 'Extracting new peptides', async (res) => {
        const refreshed = await fetchProject();
        onSaved(refreshed);
        const added = typeof res?.added_peptides === 'number' ? res.added_peptides : 0;
        const skipped = typeof res?.skipped_duplicates === 'number' ? res.skipped_duplicates : 0;
        setPepText('');
        setPepFilePath('');
        setNotice(
          `Added ${added} new peptide target(s)${skipped > 0 ? ` (${skipped} duplicate(s) skipped)` : ''}. Existing manual overrides preserved.`,
        );
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const progressPct = activeJob
    ? Math.min(100, Math.round((activeJob.current / Math.max(1, activeJob.total)) * 100))
    : 0;

  return (
    <div className="modal-backdrop">
      <div className="modal-box modal-box-wide" role="dialog" aria-modal="true" aria-label="Project Settings">
        <div className="modal-hdr-row">
          <div>
            <h3 style={{ margin: '0 0 4px 0', fontSize: 15 }}>Project Settings &amp; Data Management</h3>
            <p style={{ margin: 0, fontSize: 12, color: 'var(--fg-muted)' }}>
              Edit project-level analysis parameters, recalculate fits, or incrementally add/replace/remove
              MS runs and peptides without losing manual curation overrides.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost"
            onClick={onClose}
            disabled={busy}
            style={{ padding: '4px 6px' }}
          >
            <X size={14} />
          </button>
        </div>

        {/* Section tabs */}
        <div className="settings-tabs">
          <button
            type="button"
            className={`settings-tab-btn${activeTab === 'params' ? ' active' : ''}`}
            onClick={() => setActiveTab('params')}
            disabled={busy}
          >
            <RefreshCw size={12} />
            <span>Parameters &amp; Recalculate</span>
          </button>
          <button
            type="button"
            className={`settings-tab-btn${activeTab === 'runs' ? ' active' : ''}`}
            onClick={() => setActiveTab('runs')}
            disabled={busy}
          >
            <FolderOpen size={12} />
            <span>MS Runs ({rows.length})</span>
          </button>
          <button
            type="button"
            className={`settings-tab-btn${activeTab === 'peptides' ? ' active' : ''}`}
            onClick={() => setActiveTab('peptides')}
            disabled={busy}
          >
            <FilePlus2 size={12} />
            <span>Add Peptides ({project.peptides?.length ?? 0})</span>
          </button>
          <button type="button" className={`settings-tab-btn${activeTab === 'history' ? ' active' : ''}`}
            onClick={() => setActiveTab('history')} disabled={busy}>
            <History size={12} />
            <span>History &amp; Cache</span>
          </button>
        </div>

        {activeTab === 'history' && (
          <div>
            <HistoryLimitSetting />
            <SliceCacheSetting />
          </div>
        )}

        {/* TAB 1: Project-Level Parameters & Recalculate */}
        {activeTab === 'params' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="settings-meta-grid">
              <label className="export-field">
                <span>Project Name</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="export-field">
                <span>Protein Name</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={proteinName}
                  onChange={(e) => setProteinName(e.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="export-field">
                <span>D2O Fraction</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={d2oFraction}
                  onChange={(e) => setD2oFraction(e.target.value)}
                  disabled={busy}
                />
              </label>
              <label
                className="export-field"
                title="Number of fast-exchanging N-terminal residues excluded from theoretical maxD (default 1)"
              >
                <span>N-term Ignore</span>
                <select
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={ntermFastExchange}
                  onChange={(e) => setNtermFastExchange(Number(e.target.value))}
                  disabled={busy}
                >
                  <option value={0}>0 (None)</option>
                  <option value={1}>1 (N-term)</option>
                  <option value={2}>2 (N-term + res 2)</option>
                </select>
              </label>
              <label className="export-field">
                <span>ppm Tolerance</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={ppmTolerance}
                  onChange={(e) => setPpmTolerance(e.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="export-field">
                <span>Default Fit Mode</span>
                <select
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={defaultFitMode}
                  onChange={(e) => setDefaultFitMode(e.target.value as FitMode)}
                  disabled={busy}
                >
                  <option value="unimodal">Unimodal</option>
                  <option value="nnls">NNLS</option>
                  <option value="bimodal">Bimodal (EX1)</option>
                  <option value="centroid">Centroid</option>
                </select>
              </label>
              <label className="export-field">
                <span>Ref RT Window (±min)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={refRtWindow}
                  onChange={(e) => setRefRtWindow(e.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="export-field">
                <span>Deut RT Window (±min)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={deutRtWindow}
                  onChange={(e) => setDeutRtWindow(e.target.value)}
                  disabled={busy}
                />
              </label>
            </div>

            <label className="export-field">
              <span>
                Protein Sequence (FASTA single-letter · {proteinSequence.replace(/\s+/g, '').length} aa)
              </span>
              <textarea
                className="search-input settings-seq-area"
                rows={2}
                value={proteinSequence}
                onChange={(e) => setProteinSequence(e.target.value)}
                disabled={busy}
              />
            </label>

            <div className="settings-recalc-card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 12.5 }}>Recalculate Project</div>
                  <div style={{ fontSize: 11.5, color: 'var(--fg-muted)', marginTop: 2 }}>
                    Re-run automated peak finding, envelope fitting, and QC across all peptides using the
                    project-level parameters above.
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={handleRecalculate}
                  disabled={busy || (reextractRaw && missingFiles.length > 0)}
                >
                  <RefreshCw size={13} />
                  <span>Save &amp; Recalculate</span>
                </button>
              </div>

              <label className="settings-check-row">
                <input
                  type="checkbox"
                  checked={preserveManual}
                  onChange={(e) => setPreserveManual(e.target.checked)}
                  disabled={busy}
                />
                <span>
                  Preserve manual overrides ({totalManualLocks} locked row(s), peptide QC locks, and Reviewed flags)
                </span>
              </label>

              <label className="settings-check-row">
                <input
                  type="checkbox"
                  checked={reextractRaw}
                  onChange={(e) => setReextractRaw(e.target.checked)}
                  disabled={busy}
                />
                <span>
                  Re-extract from original MS files (needed after changing ppm tolerance; unchecked uses fast cached slices)
                </span>
              </label>

              {!project.supports_recalculation_settings && (
                <div className="settings-warn">
                  This server saves settings separately. Update it to roll back changes if recalculation fails.
                </div>
              )}
              {reextractRaw && missingFiles.length > 0 && (
                <div className="settings-warn" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <AlertTriangle size={14} style={{ flexShrink: 0 }} />
                  <span>
                    {missingFiles.length} original MS file(s) not found at their stored path (e.g.{' '}
                    <code>{missingFiles[0].name}</code>). Switch to <strong>MS Runs</strong> and click{' '}
                    <strong>Replace</strong> to relocate them first, or uncheck re-extract to recalculate from
                    cached slices.
                  </span>
                </div>
              )}
            </div>
          </div>
        )}

        {/* TAB 2: MS Runs (Add / Replace / Delete / Edit Metadata) */}
        {activeTab === 'runs' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10, minHeight: 0, flex: 1 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
              <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--fg-muted)' }}>
                MS SAMPLES &amp; ACTUAL LABELING TIMES ({rows.length} files)
              </div>
              <button
                type="button"
                className="btn-primary"
                onClick={handlePickNewRuns}
                disabled={busy}
              >
                <Plus size={13} />
                <span>Add MS Runs</span>
              </button>
            </div>

            {stagedRuns.length > 0 && (
              <div className="settings-recalc-card" style={{ gap: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontWeight: 700, fontSize: 12 }}>
                    New MS Runs to Import ({stagedRuns.length})
                  </span>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() => setStagedRuns([])}
                      disabled={busy}
                    >
                      Clear
                    </button>
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={handleImportStagedRuns}
                      disabled={busy}
                    >
                      <Plus size={13} />
                      <span>Import {stagedRuns.length} Run(s)</span>
                    </button>
                  </div>
                </div>
                <div className="settings-table-wrap" style={{ maxHeight: 160, minHeight: 80 }}>
                  <table className="settings-table">
                    <thead>
                      <tr>
                        <th>New Run</th>
                        <th style={{ width: 124 }}>Role</th>
                        <th style={{ width: 84 }}>State</th>
                        <th style={{ width: 96 }}>Time (s)</th>
                        <th style={{ width: 58 }}>Rep</th>
                        <th style={{ width: 94 }}>Ref Group</th>
                        <th style={{ width: 34 }} />
                      </tr>
                    </thead>
                    <tbody>
                      {stagedRuns.map((s, idx) => (
                        <tr key={s.path}>
                          <td className="st-file-cell" title={s.path}>
                            {s.name}
                            {s.format_label && (
                              <span className="proj-tag" style={{ marginLeft: 6, fontSize: 10 }}>
                                {s.format_label}
                              </span>
                            )}
                          </td>
                          <td>
                            <select
                              className="st-input"
                              value={s.role}
                              disabled={busy}
                              onChange={(e) => {
                                const role = e.target.value as FileRole;
                                updateStagedRun(idx, {
                                  role,
                                  timepoint_sec:
                                    role === 'reference'
                                      ? 0
                                      : role === 'fully_deuterated'
                                        ? -1
                                        : Math.max(10, s.timepoint_sec || 60),
                                });
                              }}
                            >
                              <option value="reference">0s Ref</option>
                              <option value="deuterated">Deuterated</option>
                              <option value="fully_deuterated">FD (MaxD)</option>
                            </select>
                          </td>
                          <td>
                            <input
                              className="st-input"
                              value={s.state}
                              disabled={busy}
                              onChange={(e) => updateStagedRun(idx, { state: e.target.value })}
                            />
                          </td>
                          <td>
                            <input
                              className="st-input st-mono"
                              type="number"
                              step="any"
                              value={s.role === 'reference' ? '0' : s.role === 'fully_deuterated' ? '' : String(s.timepoint_sec)}
                              placeholder={s.role === 'fully_deuterated' ? 'inf' : 'sec'}
                              disabled={busy || s.role !== 'deuterated'}
                              onChange={(e) =>
                                updateStagedRun(idx, { timepoint_sec: Number(e.target.value) || 0 })
                              }
                            />
                          </td>
                          <td>
                            <input
                              className="st-input st-mono"
                              type="number"
                              min={1}
                              value={String(s.replicate)}
                              disabled={busy}
                              onChange={(e) =>
                                updateStagedRun(idx, { replicate: Math.max(1, Number(e.target.value) || 1) })
                              }
                            />
                          </td>
                          <td>
                            <input
                              className="st-input"
                              value={s.reference_group}
                              disabled={busy}
                              onChange={(e) =>
                                updateStagedRun(idx, { reference_group: e.target.value })
                              }
                            />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn-ghost"
                              style={{ padding: '2px 5px' }}
                              disabled={busy}
                              onClick={() =>
                                setStagedRuns((prev) => prev.filter((_, i) => i !== idx))
                              }
                              title="Remove from queue"
                            >
                              <X size={12} />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            <div className="settings-table-wrap">
              <table className="settings-table">
                <thead>
                  <tr>
                    <th>Filename</th>
                    <th style={{ width: 122 }}>Role</th>
                    <th style={{ width: 84 }}>State</th>
                    <th style={{ width: 96 }}>Time (s)</th>
                    <th style={{ width: 58 }}>Rep</th>
                    <th style={{ width: 92 }}>Ref Group</th>
                    <th style={{ width: 88 }}>RT Span</th>
                    <th style={{ width: 126 }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r, idx) => (
                    <tr key={r.file_id}>
                      <td className="st-file-cell" title={r.path}>
                        <span>{r.name}</span>
                        {r.manual_count > 0 && (
                          <span className="st-lock-pill" title={`${r.manual_count} manually locked row(s)`}>
                            {r.manual_count} locked
                          </span>
                        )}
                        {!r.path_exists && (
                          <span className="st-missing-pill" title={`Missing on disk: ${r.path}`}>
                            missing
                          </span>
                        )}
                      </td>
                      <td>
                        <select
                          className="st-input"
                          value={r.role}
                          disabled={busy}
                          onChange={(e) => {
                            const nextRole = e.target.value as FileRole;
                            updateRow(idx, {
                              role: nextRole,
                              timepoint_sec:
                                nextRole === 'reference'
                                  ? '0'
                                  : nextRole === 'fully_deuterated'
                                    ? '-1'
                                    : r.timepoint_sec === '0' || r.timepoint_sec === '-1'
                                      ? '30'
                                      : r.timepoint_sec,
                            });
                          }}
                        >
                          <option value="reference">0s Ref</option>
                          <option value="deuterated">Deuterated</option>
                          <option value="fully_deuterated">FD (MaxD)</option>
                        </select>
                      </td>
                      <td>
                        <input
                          className="st-input"
                          value={r.state}
                          disabled={busy}
                          onChange={(e) => updateRow(idx, { state: e.target.value })}
                        />
                      </td>
                      <td>
                        <input
                          className="st-input st-mono"
                          type="number"
                          step="any"
                          value={r.role === 'reference' ? '0' : r.role === 'fully_deuterated' ? '' : r.timepoint_sec}
                          placeholder={r.role === 'fully_deuterated' ? 'inf' : 'sec'}
                          disabled={busy || r.role !== 'deuterated'}
                          onChange={(e) => updateRow(idx, { timepoint_sec: e.target.value })}
                        />
                      </td>
                      <td>
                        <input
                          className="st-input st-mono"
                          type="number"
                          min={1}
                          value={r.replicate}
                          disabled={busy}
                          onChange={(e) => updateRow(idx, { replicate: e.target.value })}
                        />
                      </td>
                      <td>
                        <input
                          className="st-input"
                          value={r.reference_group}
                          disabled={busy}
                          onChange={(e) => updateRow(idx, { reference_group: e.target.value })}
                        />
                      </td>
                      <td className="st-rt-cell">{r.rt_span}</td>
                      <td>
                        <div className="st-actions">
                          <button
                            type="button"
                            className="mini-reset"
                            disabled={busy}
                            onClick={() => handleReplaceRun(r)}
                            title="Replace MS file or relocate moved source path"
                          >
                            <Replace size={11} style={{ marginRight: 3, verticalAlign: -1 }} />
                            Replace
                          </button>
                          {confirmDeleteId === r.file_id ? (
                            <>
                              <button
                                type="button"
                                className="mini-reset"
                                style={{ color: 'var(--red, #e06c75)', borderColor: 'rgba(224,108,117,0.45)' }}
                                disabled={busy}
                                onClick={() => handleDeleteRun(r.file_id, r.name)}
                              >
                                Confirm
                              </button>
                              <button
                                type="button"
                                className="mini-reset"
                                disabled={busy}
                                onClick={() => setConfirmDeleteId(null)}
                              >
                                No
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="mini-reset"
                              disabled={busy || rows.length <= 1}
                              onClick={() => setConfirmDeleteId(r.file_id)}
                              title={
                                rows.length <= 1
                                  ? 'Cannot delete the last remaining MS run'
                                  : `Delete ${r.name}${r.manual_count > 0 ? ` (${r.manual_count} manual lock(s))` : ''}`
                              }
                            >
                              <Trash2 size={11} />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* TAB 3: Append New Peptides */}
        {activeTab === 'peptides' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ fontSize: 12, color: 'var(--fg-muted)', lineHeight: 1.5 }}>
              Add new peptide targets to this project without re-analyzing existing peptides or losing any
              manual overrides. HXScope extracts only the new peptides from each original MS acquisition and
              automatically skips existing (sequence, charge) duplicates.
            </div>

            {missingFiles.length > 0 && (
              <div className="settings-warn" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <AlertTriangle size={14} style={{ flexShrink: 0 }} />
                <span>
                  {missingFiles.length} original MS acquisition(s) are missing at their saved path (e.g.{' '}
                  <code>{missingFiles[0].name}</code>). Use <strong>Replace</strong> in the{' '}
                  <strong>MS Runs</strong> tab to relocate them before appending new peptides.
                </span>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8 }}>
              <button
                type="button"
                className={`settings-tab-btn${pepSource === 'paste' ? ' active' : ''}`}
                onClick={() => setPepSource('paste')}
                disabled={busy}
              >
                Paste Sequences
              </button>
              <button
                type="button"
                className={`settings-tab-btn${pepSource === 'file' ? ' active' : ''}`}
                onClick={() => setPepSource('file')}
                disabled={busy}
              >
                From Peptide List File
              </button>
            </div>

            {pepSource === 'paste' ? (
              <label className="export-field">
                <span>
                  Peptides (one per line: <code>SEQUENCE</code>, <code>SEQUENCE, charge</code>, or{' '}
                  <code>SEQUENCE, charge, rt_min</code>)
                </span>
                <textarea
                  className="search-input settings-seq-area"
                  rows={5}
                  placeholder={'VHVDGVTYT, 2, 4.8\nTYTFSNPEEAKK, 2\nGSHMTQVHVDGV'}
                  value={pepText}
                  onChange={(e) => setPepText(e.target.value)}
                  disabled={busy}
                />
              </label>
            ) : (
              <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end' }}>
                <label className="export-field" style={{ flex: 1 }}>
                  <span>Peptide List File (CSV / TSV / TXT / XLSX)</span>
                  <input
                    className="search-input"
                    style={{ paddingLeft: 10 }}
                    placeholder="/path/to/additional_peptides.csv"
                    value={pepFilePath}
                    onChange={(e) => setPepFilePath(e.target.value)}
                    disabled={busy}
                  />
                </label>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={busy}
                  onClick={() =>
                    setBrowserCfg({
                      title: 'Select Peptide List File',
                      mode: 'file',
                      extensions: ['.csv', '.tsv', '.txt', '.xlsx', '.xls'],
                      onSelect: (paths) => {
                        setBrowserCfg(null);
                        if (paths[0]) setPepFilePath(paths[0]);
                      },
                    })
                  }
                >
                  Browse...
                </button>
              </div>
            )}

            <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 12 }}>
              <label className="export-field" style={{ width: 220 }}>
                <span>Default Charges (when omitted)</span>
                <input
                  className="search-input"
                  style={{ paddingLeft: 10 }}
                  value={pepChargesText}
                  onChange={(e) => setPepChargesText(e.target.value)}
                  disabled={busy}
                />
              </label>
              <button
                type="button"
                className="btn-primary"
                onClick={handleAppendPeptides}
                disabled={
                  busy ||
                  missingFiles.length > 0 ||
                  (pepSource === 'paste' ? !pepText.trim() : !pepFilePath.trim())
                }
              >
                <FilePlus2 size={13} />
                <span>Extract &amp; Append Peptides</span>
              </button>
            </div>
          </div>
        )}

        {/* Active background job progress */}
        {activeJob && (
          <div className="settings-job-bar">
            <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 600 }}>
              <span>{activeJob.label}</span>
              <span>{progressPct}%</span>
            </div>
            <div className="settings-job-track">
              <div className="settings-job-fill" style={{ width: `${progressPct}%` }} />
            </div>
            <div style={{ fontSize: 11.5, color: 'var(--fg-muted)' }}>{activeJob.message}</div>
          </div>
        )}

        {notice && <div className="settings-notice">{notice}</div>}
        {err && <div className="error-banner">{err}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
          <button type="button" className="btn-ghost" onClick={onClose} disabled={busy}>
            Close
          </button>
          {(activeTab === 'params' || activeTab === 'runs') && (
            <button
              type="button"
              className="btn-primary"
              onClick={handleSave}
              disabled={busy}
            >
              <Save size={13} />
              <span>{saving ? 'Saving...' : 'Save Changes'}</span>
            </button>
          )}
        </div>
      </div>

      {browserCfg && (
        <ServerFileBrowser
          title={browserCfg.title}
          mode={browserCfg.mode}
          extensions={browserCfg.extensions}
          initialDirectory={initialBrowseDir}
          onSelect={browserCfg.onSelect}
          onClose={() => setBrowserCfg(null)}
        />
      )}
    </div>
  );
};
