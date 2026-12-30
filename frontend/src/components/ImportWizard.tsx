import { getPreferences } from '../shortcuts';
import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  FileSpreadsheet,
  FolderOpen,
  LoaderCircle,
  Play,
  Plus,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import {
  type Baf2SqlStatus,
  type ProjectProtein,
  fetchBaf2SqlStatus,
  fetchJobStatus,
  hostLabel,
  installBaf2Sql,
  local,
  pathLabel,
  previewPeptidePath,
  startProjectBuild,
  suggestMsMetadata,
  uploadPeptideFile,
} from '../api';
import type {
  BuildJobStatus,
  FileRole,
  FitMode,
  PeptideListPreviewResponse,
  WizardMSFileItem,
} from '../types';
import { BrowserMode, ServerFileBrowser } from './ServerFileBrowser';
import { useDesktopActivity } from './Desktop';
import {
  isPlaceholderOutputDir,
  joinPath,
  parentDir,
  rememberDirectory,
  rememberParentDirectory,
  resolveDefaultDirectory,
} from '../fileDialogMemory';

interface ImportWizardProps {
  onClose: () => void;
  minimized?: boolean;
  minimize?: () => void;
  projectDir?: string | null;
  onProjectBuilt: (projectDir: string) => void;
}

type StepIdx = 1 | 2 | 3 | 4;

export const ImportWizard: React.FC<ImportWizardProps> = ({
  onClose,
  onProjectBuilt,
  minimized,
  minimize,
  projectDir,
}) => {
  const prefs = getPreferences();
  const [step, setStep] = useState<StepIdx>(1);
  const [error, setError] = useState<string | null>(null);

  // Step 1: Project & Global Analysis Config
  const defaultProjectName = hostLabel ? 'New_HXMS_Project' : 'New_HDX_Project';
  const [projectName, setProjectName] = useState(defaultProjectName);
  const [outputDir, setOutputDir] = useState(() => {
    const baseDir = resolveDefaultDirectory([parentDir(projectDir)]);
    if (baseDir) return joinPath(baseDir, defaultProjectName + '.hdxproj');
    return hostLabel ? `~/${defaultProjectName}.hdxproj` : `/tmp/${defaultProjectName}.hdxproj`;
  });
  const [fastaPath, setFastaPath] = useState('');
  const [pasteSequence, setPasteSequence] = useState(false);
  const [sequenceText, setSequenceText] = useState('');
  const validSequence = useMemo(() => {
    const residues = sequenceText.trim().replace(/^>[^\r\n]*/, '').replace(/\s/g, '');
    return /^[a-z]+\*?$/i.test(residues);
  }, [sequenceText]);
  const protein: ProjectProtein | null = pasteSequence
    ? (validSequence ? { protein_sequence: sequenceText.trim() } : null)
    : (fastaPath.trim() ? { fasta_path: fastaPath.trim() } : null);
  const [ppmTolerance, setPpmTolerance] = useState(prefs.ppmTolerance);
  const [d2oFraction, setD2oFraction] = useState(prefs.d2oFraction);
  const [ntermFastExchange, setNtermFastExchange] = useState(prefs.ntermFastExchange);
  const [refRtWindow, setRefRtWindow] = useState(prefs.refRtWindow);
  const [deutRtWindow, setDeutRtWindow] = useState(prefs.deutRtWindow);
  const [defaultFitMode, setDefaultFitMode] = useState<FitMode>(prefs.fit);

  // Step 2: Arbitrary Peptide List & Interactive Column Mapping
  const [pepPreview, setPepPreview] = useState<PeptideListPreviewResponse | null>(null);
  const [pepPathInput, setPepPathInput] = useState('');
  const [delimiter, setDelimiter] = useState<string>('auto');
  const [sheetName, setSheetName] = useState<string>('');
  const [colSeq, setColSeq] = useState<string>('');
  const [colStart, setColStart] = useState<string>('');
  const [colEnd, setColEnd] = useState<string>('');
  const [colCharge, setColCharge] = useState<string>('');
  const [colRt, setColRt] = useState<string>('');
  const [rtUnit, setRtUnit] = useState<'auto' | 'min' | 'sec'>('auto');
  const [defaultChargesText, setDefaultChargesText] = useState('1, 2, 3');
  const [duplicatePolicy, setDuplicatePolicy] = useState<'keep_first' | 'average_rt' | 'keep_all'>(
    'keep_first',
  );
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Step 3: MS Run File Assignment (.mzML / .mzXML / .raw / .d)
  const [msFiles, setMsFiles] = useState<WizardMSFileItem[]>([]);
  const [manualMsPath, setManualMsPath] = useState('');
  const hasBaf = msFiles.some((file) => file.format_label === 'Bruker BAF (.d)');
  const [bafStatus, setBafStatus] = useState<Baf2SqlStatus | null>(null);
  const [bafError, setBafError] = useState<string | null>(null);
  const [bafAccepted, setBafAccepted] = useState(false);
  const [bafInstalling, setBafInstalling] = useState(false);
  const [bafRefresh, setBafRefresh] = useState(0);
  useDesktopActivity('Install Bruker BAF Support', bafInstalling);

  useEffect(() => {
    if (!hasBaf || step !== 3) return;
    let live = true;
    setBafStatus(null);
    setBafError(null);
    setBafAccepted(false);
    fetchBaf2SqlStatus().then(
      (status) => { if (live) setBafStatus(status); },
      (err) => { if (live) setBafError(String(err)); },
    );
    return () => { live = false; };
  }, [hasBaf, step, bafRefresh]);

  const handleInstallBaf = async () => {
    if (!bafAccepted || bafInstalling) return;
    setBafInstalling(true);
    setBafError(null);
    try {
      setBafStatus(await installBaf2Sql(bafAccepted));
      setBafStatus(await fetchBaf2SqlStatus());
    } catch (err) {
      setBafError(err instanceof Error ? err.message : String(err));
    } finally {
      setBafInstalling(false);
    }
  };

  // Step 4: Background Build Job
  const [job, setJob] = useState<BuildJobStatus | null>(null);
  const building = (!job && step === 4) || job?.status === 'queued' || job?.status === 'running';
  useDesktopActivity('build', building);

  // Reusable Server File Browser Modal
  const [browserCfg, setBrowserCfg] = useState<{
    title: string;
    mode: BrowserMode;
    extensions?: string[];
    initialDirectory?: string;
    onSelect: (paths: string[]) => void;
  } | null>(null);

  const applyPreview = (prev: PeptideListPreviewResponse) => {
    setPepPreview(prev);
    setPepPathInput(prev.path);
    setColSeq(prev.suggested_mapping.sequence || prev.columns[0] || '');
    setColStart(prev.suggested_mapping.start || '');
    setColEnd(prev.suggested_mapping.end || '');
    setColCharge(prev.suggested_mapping.charge || '');
    setColRt(prev.suggested_mapping.rt || '');
    setRtUnit(prev.suggested_rt_unit || 'auto');
    if (prev.sheet_names.length > 0 && !sheetName) {
      setSheetName(prev.sheet_names[0]);
    }
  };

  const handleUploadPeptides = async (file: File) => {
    setError(null);
    try {
      const prev = await uploadPeptideFile(file, {
        delimiter: delimiter === 'auto' ? undefined : delimiter,
      });
      applyPreview(prev);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleLoadPeptidePath = async (
    path: string,
    opts?: { sheet?: string; delim?: string },
  ) => {
    if (!path.trim()) return;
    setError(null);
    try {
      const prev = await previewPeptidePath({
        path: path.trim(),
        sheet_name: opts?.sheet ?? (sheetName || null),
        delimiter: opts?.delim ?? (delimiter === 'auto' ? null : delimiter),
        max_rows: 12,
      });
      applyPreview(prev);
      rememberParentDirectory(prev.path);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAddMsPaths = async (paths: string[]) => {
    if (paths.length === 0) return;
    setError(null);
    try {
      const existing = new Set(msFiles.map((f) => f.path));
      const novel = paths.filter((p) => !existing.has(p));
      if (novel.length === 0) return;
      const res = await suggestMsMetadata(novel);
      setMsFiles((prev) => [...prev, ...res.files]);
      rememberParentDirectory(novel[novel.length - 1]);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const updateMsFile = (idx: number, patch: Partial<WizardMSFileItem>) => {
    setMsFiles((prev) => prev.map((item, i) => (i === idx ? { ...item, ...patch } : item)));
  };

  const removeMsFile = (idx: number) => {
    setMsFiles((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleStartBuild = async () => {
    if (!protein) {
      setStep(1);
      setError('Provide the full protein sequence to build a project.');
      return;
    }
    if (!pepPreview || !colSeq) {
      setError('Please load a peptide list and map the Sequence column first.');
      return;
    }
    if (msFiles.length === 0) {
      setError('Please add at least one MS run (.mzML, .mzXML, .raw, or .d).');
      return;
    }
    setError(null);
    setJob(null);
    setStep(4);

    const parsedCharges = defaultChargesText
      .split(/[,\s]+/)
      .map((s) => parseInt(s, 10))
      .filter((n) => Number.isFinite(n) && n >= 1 && n <= 20);

    try {
      const started = await startProjectBuild({
        project_name: projectName.trim() || 'HXMS_Project',
        output_dir: outputDir.trim(),
        peptide_list_path: pepPreview.path,
        ...protein,
        column_mapping: {
          sequence: colSeq,
          start: colStart || null,
          end: colEnd || null,
          charge: colCharge || null,
          rt: colRt || null,
          rt_unit: rtUnit,
          default_charges: parsedCharges.length ? parsedCharges : [1, 2, 3],
          duplicate_policy: duplicatePolicy,
          sheet_name: sheetName || null,
          delimiter: delimiter === 'auto' ? null : delimiter,
        },
        files: msFiles,
        config: {
          ppm_tolerance: ppmTolerance,
          d2o_fraction: d2oFraction,
          nterm_fast_exchange: ntermFastExchange,
          ref_rt_search_half_width_min: refRtWindow,
          deut_rt_search_half_width_min: deutRtWindow,
          default_fit_mode: defaultFitMode,
        },
        auto_open: false,
      });
      setJob(started);
    } catch (err) {
      setStep(1);
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  // Poll build job progress while running
  useEffect(() => {
    if (!job || (job.status !== 'running' && job.status !== 'queued')) return;
    const timer = window.setInterval(async () => {
      try {
        const next = await fetchJobStatus(job.job_id);
        setJob(next);
      } catch {
        // Retry next tick
      }
    }, 450);
    return () => window.clearInterval(timer);
  }, [job]);

  const mappedRoleByColumn = useMemo(() => {
    const map: Record<string, string> = {};
    if (colSeq) map[colSeq] = 'SEQ';
    if (colStart) map[colStart] = 'START';
    if (colEnd) map[colEnd] = 'END';
    if (colCharge) map[colCharge] = 'Z';
    if (colRt) map[colRt] = 'RT';
    return map;
  }, [colSeq, colStart, colEnd, colCharge, colRt]);

  const customOutputParent = isPlaceholderOutputDir(outputDir) ? undefined : parentDir(outputDir);

  const pickWithNativeOrServer = async (cfg: {
    title: string;
    mode: BrowserMode;
    extensions?: string[];
    allowBundles?: boolean;
    defaultDirCandidates?: Array<string | null | undefined>;
    onSelect: (paths: string[]) => void;
  }) => {
    const defaultPath = resolveDefaultDirectory([
      ...(cfg.defaultDirCandidates ?? []),
      customOutputParent,
      parentDir(projectDir),
    ]);
    if (local && cfg.mode === 'directory' && window.hxscope?.pickDirectory) {
      const dir = await window.hxscope.pickDirectory({ title: cfg.title, defaultPath });
      if (dir) {
        rememberDirectory(dir);
        cfg.onSelect([dir]);
      }
      return;
    }
    if (
      local &&
      !cfg.allowBundles &&
      (cfg.mode === 'file' || cfg.mode === 'files') &&
      window.hxscope?.pickFiles
    ) {
      const picked = await window.hxscope.pickFiles({
        title: cfg.title,
        multiple: cfg.mode === 'files',
        extensions: cfg.extensions?.map((e) => e.replace(/^\./, '')),
        defaultPath,
      });
      if (picked.length > 0) {
        rememberParentDirectory(picked[0]);
        cfg.onSelect(picked);
      }
      return;
    }
    setBrowserCfg({
      title: cfg.title,
      mode: cfg.mode,
      extensions: cfg.extensions,
      initialDirectory: defaultPath,
      onSelect: (paths) => {
        if (paths.length > 0) {
          if (cfg.mode === 'directory') rememberDirectory(paths[0]);
          else rememberParentDirectory(paths[0]);
        }
        cfg.onSelect(paths);
      },
    });
  };

  const progressPct =
    job && job.total > 0
      ? Math.min(100, Math.round((job.current / job.total) * 100))
      : 0;

  if (minimized) return null;
  return (
    <>
    <div className="modal-backdrop">
      <div className="wizard-modal" role="dialog" aria-modal="true" aria-label="New HX-MS Project Wizard">
        {/* Header */}
        <div className="wiz-hdr">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <FileSpreadsheet size={16} style={{ color: 'var(--accent)' }} />
            <span style={{ fontWeight: 700, fontSize: 14 }}>New HX-MS Project Wizard{hostLabel && ' · ' + hostLabel}</span>
          </div>
          <button
            className="icon-close"
            type="button"
            disabled={building || bafInstalling}
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </div>

        {/* Stepper */}
        <div className="wiz-steps">
          {(
            [
              [1, '1. Project & Settings'],
              [2, '2. Peptide List & Columns'],
              [3, '3. MS Runs (.mzML/.mzXML/.raw/.d)'],
              [4, '4. Build & Analyze'],
            ] as const
          ).map(([idx, label]) => (
            <button
              key={idx}
              type="button"
              className={`wiz-step-pill${step === idx ? ' active' : step > idx ? ' done' : ''}`}
              disabled={building || bafInstalling || idx === 4 || (idx > 1 && !protein)}
              onClick={() => idx < 4 && setStep(idx)}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Body */}
        <div className="wiz-body">
          {error && <div className="error-banner">{error}</div>}

          {/* STEP 1 */}
          {step === 1 && (
            <div className="wiz-grid">
              <div className="wiz-field">
                <label>Project Name</label>
                <input
                  className="modal-input"
                  value={projectName}
                  onChange={(e) => {
                    const name = e.target.value;
                    setProjectName(name);
                    const previous = projectName.replace(/[^A-Za-z0-9._-]/g, '_') || 'HXMS_Project';
                    const prevLeaf = previous + '.hdxproj';
                    const safe = name.replace(/[^A-Za-z0-9._-]/g, '_') || 'HXMS_Project';
                    const outParent = parentDir(outputDir);
                    if (
                      outParent &&
                      (outputDir === joinPath(outParent, prevLeaf) ||
                        outputDir.endsWith('/' + prevLeaf) ||
                        outputDir.endsWith('\\' + prevLeaf))
                    ) {
                      setOutputDir(joinPath(outParent, safe + '.hdxproj'));
                    }
                  }}
                />
              </div>

              <div className="wiz-field">
                <label>{pathLabel} Output .hdxproj Directory</label>
                <div className="path-row">
                  <input
                    className="modal-input"
                    value={outputDir}
                    onChange={(e) => setOutputDir(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() =>
                      pickWithNativeOrServer({
                        title: 'Select Output Parent Directory',
                        mode: 'directory',
                        defaultDirCandidates: [customOutputParent],
                        onSelect: ([dir]) => {
                          const safe = projectName.replace(/[^A-Za-z0-9._-]/g, '_') || 'HXMS_Project';
                          setOutputDir(joinPath(dir, safe + '.hdxproj'));
                        },
                      })
                    }
                  >
                    <FolderOpen size={13} />
                    <span>Browse</span>
                  </button>
                </div>
              </div>

              <div className="wiz-field wiz-span-2">
                <div className="path-row">
                  <label htmlFor="wizard-protein">Full Protein Sequence (Required)</label>
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => {
                      setPasteSequence(!pasteSequence);
                      setError(null);
                    }}
                  >
                    {pasteSequence ? 'Use FASTA file' : 'Paste sequence'}
                  </button>
                </div>
                {pasteSequence ? (
                  <>
                    <textarea
                      id="wizard-protein"
                      className="modal-input settings-seq-area"
                      required
                      rows={3}
                      spellCheck={false}
                      value={sequenceText}
                      onChange={(e) => setSequenceText(e.target.value)}
                      placeholder="Paste the full amino acid sequence or one FASTA record"
                    />
                    {sequenceText.trim() && !validSequence && (
                      <div role="alert" className="error-banner">
                        Enter one full protein sequence using single-letter amino acid codes.
                      </div>
                    )}
                  </>
                ) : (
                  <div className="path-row">
                    <input
                      id="wizard-protein"
                      required
                      className="modal-input"
                      value={fastaPath}
                      onChange={(e) => setFastaPath(e.target.value)}
                      placeholder="Path to the full protein FASTA file"
                    />
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() =>
                        pickWithNativeOrServer({
                          title: 'Select FASTA File',
                          mode: 'file',
                          extensions: ['.fasta', '.fa', '.faa', '.txt'],
                          defaultDirCandidates: [parentDir(fastaPath)],
                          onSelect: ([p]) => setFastaPath(p),
                        })
                      }
                    >
                      <FolderOpen size={13} />
                      <span>Browse</span>
                    </button>
                  </div>
                )}
              </div>

              <div className="wiz-field">
                <label>Mass Tolerance (ppm)</label>
                <input
                  className="modal-input"
                  type="number"
                  step="1"
                  value={ppmTolerance}
                  onChange={(e) => setPpmTolerance(Number(e.target.value))}
                />
              </div>

              <div className="wiz-field">
                <label>D2O Saturation Fraction (0.0 – 1.0)</label>
                <input
                  className="modal-input"
                  type="number"
                  step="0.01"
                  min="0.1"
                  max="1.0"
                  value={d2oFraction}
                  onChange={(e) => setD2oFraction(Number(e.target.value))}
                />
              </div>

              <div className="wiz-field">
                <label>Fast-Exchanging N-term Residues</label>
                <input
                  className="modal-input"
                  type="number"
                  min="0"
                  max="4"
                  value={ntermFastExchange}
                  onChange={(e) => setNtermFastExchange(Number(e.target.value))}
                />
              </div>

              <div className="wiz-field">
                <label>Default Envelope Fit Mode</label>
                <select
                  className="modal-input"
                  value={defaultFitMode}
                  onChange={(e) => setDefaultFitMode(e.target.value as FitMode)}
                >
                  <option value="unimodal">Unimodal (EX2 Binomial)</option>
                  <option value="nnls">NNLS Deconvolution</option>
                  <option value="bimodal">Bimodal (EX1 Two-State)</option>
                  <option value="centroid">Direct Centroid</option>
                </select>
              </div>

              <div className="wiz-field">
                <label>Reference RT Search Half-Width (min)</label>
                <input
                  className="modal-input"
                  type="number"
                  step="0.1"
                  value={refRtWindow}
                  onChange={(e) => setRefRtWindow(Number(e.target.value))}
                />
              </div>

              <div className="wiz-field">
                <label>Deuterated RT Search Half-Width (min)</label>
                <input
                  className="modal-input"
                  type="number"
                  step="0.1"
                  value={deutRtWindow}
                  onChange={(e) => setDeutRtWindow(Number(e.target.value))}
                />
              </div>
            </div>
          )}

          {/* STEP 2: Flexible Peptide List & Interactive Column Mapper */}
          {step === 2 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="upload-bar">
                {local && window.hxscope?.pickFiles ? (
                  <button
                    type="button"
                    className="btn-primary"
                    onClick={() =>
                      pickWithNativeOrServer({
                        title: 'Select Peptide List File',
                        mode: 'file',
                        extensions: ['.csv', '.tsv', '.txt', '.xlsx', '.xls'],
                        defaultDirCandidates: [parentDir(pepPathInput), parentDir(fastaPath)],
                        onSelect: ([p]) => handleLoadPeptidePath(p),
                      })
                    }
                  >
                    <FolderOpen size={13} />
                    <span>Choose CSV / TSV / Excel</span>
                  </button>
                ) : (
                  <>
                    <input
                      ref={fileInputRef}
                      type="file"
                      accept=".csv,.tsv,.txt,.xlsx,.xls"
                      style={{ display: 'none' }}
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (f) handleUploadPeptides(f);
                        e.target.value = '';
                      }}
                    />
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      <Upload size={13} />
                      <span>{local ? 'Choose CSV / TSV / Excel' : 'Upload local table to server'}</span>
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() =>
                        pickWithNativeOrServer({
                          title: 'Select Peptide List File',
                          mode: 'file',
                          extensions: ['.csv', '.tsv', '.txt', '.xlsx', '.xls'],
                          defaultDirCandidates: [parentDir(pepPathInput), parentDir(fastaPath)],
                          onSelect: ([p]) => handleLoadPeptidePath(p),
                        })
                      }
                    >
                      <FolderOpen size={13} />
                      <span>Browse {pathLabel} File</span>
                    </button>
                  </>
                )}
                <input
                  className="modal-input"
                  style={{ flex: 1, padding: '5px 9px' }}
                  value={pepPathInput}
                  onChange={(e) => setPepPathInput(e.target.value)}
                  placeholder={'Or paste a ' + pathLabel.toLowerCase() + ' path to a peptide table…'}
                />
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => handleLoadPeptidePath(pepPathInput)}
                >
                  Load
                </button>
              </div>

              {pepPreview && (
                <>
                  <div className="mapper-grid">
                    <div className="wiz-field">
                      <label>Sequence * (Required)</label>
                      <select
                        className="modal-input"
                        value={colSeq}
                        onChange={(e) => setColSeq(e.target.value)}
                      >
                        <option value="">-- Select Column --</option>
                        {pepPreview.columns.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>Start (Optional)</label>
                      <select
                        className="modal-input"
                        value={colStart}
                        onChange={(e) => setColStart(e.target.value)}
                      >
                        <option value="">(Auto from protein sequence)</option>
                        {pepPreview.columns.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>End (Optional)</label>
                      <select
                        className="modal-input"
                        value={colEnd}
                        onChange={(e) => setColEnd(e.target.value)}
                      >
                        <option value="">(Auto from protein sequence)</option>
                        {pepPreview.columns.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>Charge (Optional)</label>
                      <select
                        className="modal-input"
                        value={colCharge}
                        onChange={(e) => setColCharge(e.target.value)}
                      >
                        <option value="">(None / Use Defaults)</option>
                        {pepPreview.columns.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>RT (Optional)</label>
                      <select
                        className="modal-input"
                        value={colRt}
                        onChange={(e) => setColRt(e.target.value)}
                      >
                        <option value="">(None / Auto Search)</option>
                        {pepPreview.columns.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>RT Unit</label>
                      <select
                        className="modal-input"
                        value={rtUnit}
                        onChange={(e) => setRtUnit(e.target.value as 'auto' | 'min' | 'sec')}
                      >
                        <option value="auto">Auto ({pepPreview.suggested_rt_unit})</option>
                        <option value="min">Minutes</option>
                        <option value="sec">Seconds</option>
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>Delimiter</label>
                      <select
                        className="modal-input"
                        value={delimiter}
                        onChange={(e) => {
                          const d = e.target.value;
                          setDelimiter(d);
                          handleLoadPeptidePath(pepPreview.path, { delim: d === 'auto' ? undefined : d });
                        }}
                      >
                        <option value="auto">Auto</option>
                        <option value=",">Comma (,)</option>
                        <option value="\t">Tab (\t)</option>
                        <option value=";">Semicolon (;)</option>
                        <option value=" ">Whitespace</option>
                      </select>
                    </div>

                    <div className="wiz-field">
                      <label>Duplicate Policy</label>
                      <select
                        className="modal-input"
                        value={duplicatePolicy}
                        onChange={(e) =>
                          setDuplicatePolicy(
                            e.target.value as 'keep_first' | 'average_rt' | 'keep_all',
                          )
                        }
                      >
                        <option value="keep_first">Keep First</option>
                        <option value="average_rt">Average RT</option>
                        <option value="keep_all">Keep All</option>
                      </select>
                    </div>

                    {!colCharge && (
                      <div className="wiz-field">
                        <label>Default Charges (when Charge unmapped)</label>
                        <input
                          className="modal-input"
                          value={defaultChargesText}
                          onChange={(e) => setDefaultChargesText(e.target.value)}
                        />
                      </div>
                    )}

                    {pepPreview.sheet_names.length > 1 && (
                      <div className="wiz-field">
                        <label>Excel Sheet</label>
                        <select
                          className="modal-input"
                          value={sheetName}
                          onChange={(e) => {
                            setSheetName(e.target.value);
                            handleLoadPeptidePath(pepPreview.path, { sheet: e.target.value });
                          }}
                        >
                          {pepPreview.sheet_names.map((s) => (
                            <option key={s} value={s}>
                              {s}
                            </option>
                          ))}
                        </select>
                      </div>
                    )}
                  </div>

                  {/* Preview Table */}
                  <div className="preview-table-wrap">
                    <div className="preview-meta">
                      <span>
                        Previewing {pepPreview.sample_rows.length} of {pepPreview.total_rows} rows (
                        {pepPreview.file_name})
                      </span>
                    </div>
                    <table className="wiz-table">
                      <thead>
                        <tr>
                          {pepPreview.columns.map((c) => {
                            const role = mappedRoleByColumn[c];
                            return (
                              <th key={c}>
                                <span>{c}</span>
                                {role && <span className="col-role-tag">{role}</span>}
                              </th>
                            );
                          })}
                        </tr>
                      </thead>
                      <tbody>
                        {pepPreview.sample_rows.slice(0, 8).map((row, rIdx) => (
                          <tr key={rIdx}>
                            {pepPreview.columns.map((c) => (
                              <td key={c}>{row[c]}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          )}

          {/* STEP 3: MS Runs (.mzML, .mzXML, .raw, .d) */}
          {step === 3 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="upload-bar">
                <button
                  type="button"
                  className="btn-primary"
                  onClick={() =>
                    pickWithNativeOrServer({
                      title: 'Select MS Runs (.mzML, .mzXML, .raw, .d)',
                      mode: 'files',
                      extensions: ['.mzXML', '.mzML', '.raw', '.d'],
                      allowBundles: true,
                      defaultDirCandidates: [
                        parentDir(msFiles[msFiles.length - 1]?.path),
                        parentDir(pepPathInput),
                        parentDir(fastaPath),
                      ],
                      onSelect: handleAddMsPaths,
                    })
                  }
                >
                  <Plus size={13} />
                  <span>Add {pathLabel} MS Runs</span>
                </button>
                <input
                  className="modal-input"
                  style={{ flex: 1, padding: '5px 9px' }}
                  value={manualMsPath}
                  onChange={(e) => setManualMsPath(e.target.value)}
                  placeholder="Or paste an .mzML / .mzXML / .raw / .d path and click Add..."
                />
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => {
                    if (manualMsPath.trim()) {
                      handleAddMsPaths([manualMsPath.trim()]);
                      setManualMsPath('');
                    }
                  }}
                >
                  Add
                </button>
              </div>

              {hasBaf && (!bafStatus?.available || bafError) && (
                <div className="baf-support-notice" aria-busy={bafInstalling}>
                  <strong>Bruker Q-TOF BAF support</strong>
                  {!bafStatus && !bafError && <p role="status">Checking support on the active backend host…</p>}
                  {bafStatus && !bafStatus.available && (
                    <>
                      <p>Backend: {hostLabel || 'Server'} · {bafStatus.platform}</p>
                      {bafStatus.installable ? (
                        <>
                          <p>
                            Reading <code>analysis.baf</code> requires Bruker's baf2sql library
                            (~{bafStatus.size_mb.toFixed(0)} MB), provided via{' '}
                            <a href="https://github.com/gtluu/pyBaf2Sql/tree/b9fdcca8e78693245af304a8561f5abf8e18e95c"
                              target="_blank" rel="noreferrer">gtluu/pyBaf2Sql</a> and subject to Bruker's license terms.
                            Installation runs on this backend host.
                          </p>
                          <label className="baf-support-consent">
                            <input type="checkbox" checked={bafAccepted} disabled={bafInstalling}
                              onChange={(e) => setBafAccepted(e.target.checked)} />
                            I acknowledge this source and accept Bruker's license terms for baf2sql.
                          </label>
                          <button type="button" className="btn-primary" disabled={!bafAccepted || bafInstalling}
                            onClick={handleInstallBaf}>
                            {bafInstalling && <LoaderCircle size={13} className="baf-support-spinner" />}
                            {bafInstalling ? 'Downloading, verifying and installing…' : 'Install Bruker BAF Support'}
                          </button>
                        </>
                      ) : <p>{bafStatus.reason}</p>}
                    </>
                  )}
                  {bafError && <p role="alert" className="baf-support-error">{bafError}</p>}
                  <button type="button" className="btn-ghost" disabled={bafInstalling}
                    onClick={() => setBafRefresh((value) => value + 1)}>Refresh BAF support status</button>
                </div>
              )}

              <div className="preview-table-wrap" style={{ maxHeight: 350 }}>
                <table className="wiz-table">
                  <thead>
                    <tr>
                      <th>File</th>
                      <th>Role</th>
                      <th>State</th>
                      <th>Timepoint (sec)</th>
                      <th>Rep</th>
                      <th>Ref Group</th>
                      <th style={{ width: 34 }} />
                    </tr>
                  </thead>
                  <tbody>
                    {msFiles.length === 0 ? (
                      <tr>
                        <td colSpan={7} style={{ textAlign: 'center', padding: 24, color: 'var(--fg-muted)' }}>
                          No MS runs added yet. Add at least one Non-Deuterated Reference and your Deuterated runs (.mzML, .mzXML, Thermo .raw, Bruker .d, or Agilent .d).
                        </td>
                      </tr>
                    ) : (
                      msFiles.map((f, idx) => (
                        <tr key={f.path}>
                          <td title={f.path} style={{ maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            <span>{f.name}</span>
                            {f.format_label && (
                              <span
                                className="proj-tag"
                                style={{ marginLeft: 6, fontSize: 10, padding: '1px 5px' }}
                              >
                                {f.format_label}
                              </span>
                            )}
                          </td>
                          <td>
                            <select
                              className="table-input"
                              value={f.role}
                              onChange={(e) => {
                                const role = e.target.value as FileRole;
                                updateMsFile(idx, {
                                  role,
                                  timepoint_sec:
                                    role === 'reference'
                                      ? 0
                                      : role === 'fully_deuterated'
                                        ? -1
                                        : Math.max(10, f.timepoint_sec || 60),
                                });
                              }}
                            >
                              <option value="reference">Reference (0s / MSMS)</option>
                              <option value="deuterated">Deuterated</option>
                              <option value="fully_deuterated">Fully Deuterated (FD)</option>
                            </select>
                          </td>
                          <td>
                            <input
                              className="table-input"
                              style={{ width: 76 }}
                              value={f.state}
                              onChange={(e) => updateMsFile(idx, { state: e.target.value })}
                            />
                          </td>
                          <td>
                            <input
                              className="table-input"
                              style={{ width: 82 }}
                              type="number"
                              disabled={f.role !== 'deuterated'}
                              value={f.role === 'deuterated' ? f.timepoint_sec : 0}
                              onChange={(e) =>
                                updateMsFile(idx, { timepoint_sec: Number(e.target.value) })
                              }
                            />
                          </td>
                          <td>
                            <input
                              className="table-input"
                              style={{ width: 48 }}
                              type="number"
                              min={1}
                              value={f.replicate}
                              onChange={(e) =>
                                updateMsFile(idx, { replicate: Math.max(1, Number(e.target.value)) })
                              }
                            />
                          </td>
                          <td>
                            <input
                              className="table-input"
                              style={{ width: 78 }}
                              value={f.reference_group}
                              onChange={(e) =>
                                updateMsFile(idx, { reference_group: e.target.value })
                              }
                            />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="icon-close"
                              onClick={() => removeMsFile(idx)}
                              title="Remove file"
                            >
                              <Trash2 size={13} />
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* STEP 4: Live Build Progress */}
          {step === 4 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div className="progress-card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontWeight: 700, fontSize: 13 }}>
                    {job?.status === 'completed'
                      ? 'Project Ready'
                      : job?.status === 'failed'
                        ? 'Build Failed'
                        : job?.message || 'Preparing build...'}
                  </span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>
                    {progressPct}%
                  </span>
                </div>
                <div className="progress-track">
                  <div
                    className={`progress-fill${job?.status === 'failed' ? ' error' : job?.status === 'completed' ? ' done' : ''}`}
                    style={{ width: `${job?.status === 'completed' ? 100 : Math.max(4, progressPct)}%` }}
                  />
                </div>
              </div>

              {job?.error && <div className="error-banner">{job.error}</div>}

              {job?.result && (
                <div className="summary-box">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, color: 'var(--green)' }}>
                    <CheckCircle2 size={16} />
                    <span>Successfully built {job.result.project_dir}</span>
                  </div>
                  <div style={{ display: 'flex', gap: 16, fontFamily: 'var(--font-mono)', fontSize: 12 }}>
                    <span>Peptides: {job.result.peptides_count}</span>
                    <span>Files: {job.result.files_count}</span>
                    <span>High: {job.result.confidence_counts.high || 0}</span>
                    <span>Med: {job.result.confidence_counts.medium || 0}</span>
                    <span>Low: {job.result.confidence_counts.low || 0}</span>
                  </div>
                </div>
              )}

              <div className="log-box">
                {(job?.logs || ['Waiting for worker...']).map((line, i) => (
                  <div key={i}>{line}</div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="wiz-ftr">
          <div>
            {step > 1 && step < 4 && (
              <button type="button" className="btn-ghost" disabled={bafInstalling} onClick={() => setStep((s) => (s - 1) as StepIdx)}>
                <ChevronLeft size={13} />
                <span>Back</span>
              </button>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            {step < 4 && (
              <button type="button" className="btn-ghost" disabled={bafInstalling} onClick={onClose}>
                Cancel
              </button>
            )}
            {step === 1 && (
              <button type="button" className="btn-primary" disabled={!protein} onClick={() => setStep(2)}>
                <span>Next: Peptide List</span>
                <ChevronRight size={13} />
              </button>
            )}
            {step === 2 && (
              <button
                type="button"
                className="btn-primary"
                disabled={!pepPreview || !colSeq}
                onClick={() => setStep(3)}
              >
                <span>Next: MS Files</span>
                <ChevronRight size={13} />
              </button>
            )}
            {step === 3 && (
              <button
                type="button"
                className="btn-primary"
                disabled={!protein || msFiles.length === 0 || bafInstalling}
                onClick={handleStartBuild}
              >
                <Play size={13} />
                <span>Build Project</span>
              </button>
            )}
            {building && job && minimize && <button className="btn-ghost" onClick={minimize}>Run in Background</button>}
            {step === 4 && job?.status === 'completed' && job.result && (
              <button
                type="button"
                className="btn-primary"
                onClick={() => onProjectBuilt(job.result!.project_dir)}
              >
                <span>Open in Analysis View</span>
                <ChevronRight size={13} />
              </button>
            )}
            {step === 4 && job?.status === 'failed' && (
              <button type="button" className="btn-ghost" onClick={() => setStep(3)}>
                Back to Edit
              </button>
            )}
          </div>
        </div>
      </div>
    </div>

      {browserCfg && (
        <ServerFileBrowser
          title={browserCfg.title}
          mode={browserCfg.mode}
          extensions={browserCfg.extensions}
          initialDirectory={browserCfg.initialDirectory}
          onSelect={(paths) => {
            const cb = browserCfg.onSelect;
            setBrowserCfg(null);
            cb(paths);
          }}
          onClose={() => setBrowserCfg(null)}
        />
      )}
    </>
  );
};
