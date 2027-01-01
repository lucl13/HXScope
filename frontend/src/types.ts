export type FileRole = 'reference' | 'deuterated' | 'fully_deuterated';
export type FitMode = 'unimodal' | 'nnls' | 'bimodal' | 'centroid';
export type ConfidenceLevel = 'high' | 'medium' | 'low' | 'excluded';

export interface PeptideStatusDot {
  file_id: number;
  label: string;
  role: FileRole;
  timepoint_sec: number;
  confidence: ConfidenceLevel;
  is_manual: boolean;
  r2: number;
  uptake_da: number | null;
}

export interface PfnetSummary {
  model_type: 'envelope' | 'centroid';
  ae_mean: number | null;
  ae_median: number | null;
  temperature_k: number | null;
  ph_read: number | null;
  d2o_saturation: number | null;
  n_covered_residues: number | null;
  n_high_conf_residues: number | null;
  created_at: string | null;
  input_stats?: {
    total_rows: number;
    unique_peptides: number;
    reference_rows: number;
    deuterated_rows: number;
    fd_rows: number;
  };
}

export interface PfnetEnvelopeOverlay {
  normalized: number[];
  intensities: number[];
  centroid_mz: number;
  uptake_da: number;
  ae: number | null;
  delta_d: number | null;
}

export interface PfnetCurvePoint {
  timepoint_sec: number;
  uptake_da: number;
}

export interface UptakeGridPoint {
  file_id: number;
  state: string;
  timepoint_sec: number;
  replicate: number;
  uptake_da: number | null;
  uptake_pct: number | null;
  confidence: ConfidenceLevel;
  is_manual: boolean;
  r2: number;
}

export interface UptakeGridPeptide {
  peptide_id: number;
  sequence: string;
  charge: number;
  start: number | null;
  end: number | null;
  max_exchangeable: number;
  peptide_qc: ConfidenceLevel;
  peptide_qc_manual: boolean;
  reviewed: boolean;
  pfnet_mean_ae?: number | null;
  pfnet_max_ae?: number | null;
  fd_by_group?: Record<string, number>;
  fd_uptake_da: number | null;
  fd_uptake_pct: number | null;
  points: UptakeGridPoint[];
  pfnet_curve: PfnetCurvePoint[];
}

export interface UptakeGridResponse {
  project_time_range: [number, number] | null;
  d2o_fraction: number;
  states: string[];
  has_pfnet: boolean;
  peptides: UptakeGridPeptide[];
}

export interface PeptideSummaryItem {
  peptide_id: number;
  sequence: string;
  charge: number;
  start: number | null;
  end: number | null;
  max_exchangeable: number;
  monoisotopic_mz: number;
  peptide_qc: ConfidenceLevel;
  peptide_qc_manual: boolean;
  reviewed: boolean;
  pfnet_mean_ae?: number | null;
  pfnet_max_ae?: number | null;
  statuses: PeptideStatusDot[];
}

export interface MSFileSpec {
  file_id: number;
  path: string;
  name: string;
  label: string;
  role: FileRole;
  state: string;
  timepoint_sec: number;
  replicate: number;
  reference_group: string;
  rt_min_start: number;
  rt_min_end: number;
  ms1_count: number;
  ms2_count: number;
  is_centroided: boolean;
  manual_count?: number;
  path_exists?: boolean;
  has_mobility?: boolean;
}

export interface PlotColorsConfig {
  states?: Record<string, string>;
  pfnet?: string | null;
  fit?: string | null;
  fd_line?: string | null;
}

export interface ProjectSummary {
  loaded: boolean;
  supports_recalculation_settings?: boolean;
  name?: string;
  project_dir: string | null;
  protein_name?: string | null;
  protein_sequence?: string;
  config?: {
    ppm_tolerance: number;
    d2o_fraction: number;
    nterm_fast_exchange: number;
    default_fit_mode: FitMode;
    ref_rt_search_half_width_min?: number;
    deut_rt_search_half_width_min?: number;
  };
  confidence_counts?: Record<string, number>;
  reviewed_count?: number;
  pfnet_available?: boolean;
  pfnet_root?: string | null;
  pfnet_summary?: PfnetSummary | null;
  plot_colors?: PlotColorsConfig | null;
  files?: MSFileSpec[];
  peptides?: PeptideSummaryItem[];
}

export interface MeasurementResult {
  mobility_window?: [number, number] | null;
  peptide_id: number;
  file_id: number;
  rt_start_min: number;
  rt_end_min: number;
  apex_rt_min: number;
  expected_rt_min: number | null;
  fit_mode: FitMode;
  masked_channels: number[];
  observed_centroid_mz: number;
  fitted_centroid_mz: number;
  uptake_da: number | null;
  uptake_pct: number | null;
  r2: number;
  cosine: number;
  snr: number;
  rt_delta_min: number | null;
  rt_iou: number | null;
  aliasing_ratio: number;
  confidence: ConfidenceLevel;
  is_manual: boolean;
  status_note: string;
}

export interface XicTrace {
  rts: number[];
  intensities: number[];
  ref_rts: number[];
  ref_intensities: number[];
}

export interface EnvelopeData {
  fit_mode: FitMode;
  isotope_mzs: number[];
  observed_intensities: number[];
  fitted_intensities: number[];
  residuals: number[];
  masked_channels: number[];
  observed_centroid_mz: number;
  fitted_centroid_mz: number;
  r2: number;
  cosine: number;
  raw_mz: number[];
  raw_intensity: number[];
  bimodal_low_d: number | null;
  bimodal_high_d: number | null;
  bimodal_high_fraction: number | null;
  pfnet?: PfnetEnvelopeOverlay | null;
}

export interface Mobilograms {
  axes: number[][];
  traces: Record<number, {
    axis: number; intensity: number[]; start: number; end: number;
    suggested?: [number, number] | null;
  }>;
}

export interface TimepointRowData {
  reference_file_id?: number | null;
  file: MSFileSpec;
  label: string;
  rt_range?: [number, number];
  cached_rt_range?: [number, number] | null;
  can_extend_rt?: boolean;
  ref_centroid_mz?: number;
  ref_apex_rt?: number | null;
  input_rt_min?: number | null;
  measurement: MeasurementResult;
  xic: XicTrace;
  envelope: EnvelopeData;
}

export interface RtExtensionResult {
  file_id: number;
  direction: 'left' | 'right';
  added_scans: number;
  cached_rt_range: [number, number] | null;
  reached_boundary: boolean;
  source_available: boolean;
  message?: string;
}

export interface ExtendRtFastPatchResponse {
  fast_patch: true;
  peptide_id: number;
  file_id: number;
  rt_range: [number, number] | null;
  cached_rt_range: [number, number] | null;
  can_extend_rt: boolean;
  xic: {
    rts: number[];
    intensities: number[];
  };
  rt_extension: RtExtensionResult;
}

export interface RawUptakePoint {
  file_id: number;
  file_name: string;
  state: string;
  timepoint_sec: number;
  replicate: number;
  role: FileRole;
  uptake_da: number | null;
  uptake_pct: number | null;
  confidence: ConfidenceLevel;
  is_manual: boolean;
  r2?: number | null;
}

export interface RawUptakeSummary {
  state: string;
  timepoint_sec: number;
  n_replicates: number;
  mean_da: number | null;
  sd_da: number | null;
  mean_pct: number | null;
  sd_pct: number | null;
}

export interface PeptideDetailResponse {
  peptide: {
    peptide_id: number;
    sequence: string;
    charge: number;
    start: number | null;
    end: number | null;
    max_exchangeable: number;
    monoisotopic_mz: number;
    natural_centroid_mz: number;
    qc_status?: ConfidenceLevel | null;
  };
  peptide_qc: ConfidenceLevel;
  peptide_qc_manual: boolean;
  reviewed: boolean;
  pfnet_mean_ae?: number | null;
  pfnet_max_ae?: number | null;
  pfnet_summary?: PfnetSummary | null;
  config: {
    d2o_fraction: number;
    ppm_tolerance: number;
  };
  shared_rt_range: [number, number];
  shared_mz_range: [number, number];
  rt_extension?: RtExtensionResult;
  project_time_range?: [number, number] | null;
  ref_centroid_mz: number;
  ref_apex_rt: number | null;
  input_rt_min: number | null;
  can_undo: boolean;
  fd_by_group?: Record<string, number>;
  fd_uptake_da: number | null;
  fd_uptake_pct: number | null;
  rows: TimepointRowData[];
  raw_uptake: {
    points: RawUptakePoint[];
    summaries: RawUptakeSummary[];
    pfnet_curve?: PfnetCurvePoint[];
  };
  confidence_counts: Record<string, number>;
}

export interface PreviewEvaluateResponse {
  preview: true;
  file_id: number;
  measurement: MeasurementResult;
  envelope: EnvelopeData;
  raw_uptake: {
    points: RawUptakePoint[];
    summaries: RawUptakeSummary[];
    pfnet_curve?: PfnetCurvePoint[];
  };
}

export interface RowPatchResponse {
  patch: true;
  peptide_id: number;
  file_id: number;
  measurement: MeasurementResult;
  envelope: EnvelopeData | null;
  updated_measurements?: Record<string, MeasurementResult>;
  reference_group?: string;
  group_ref_centroid_mz?: number | null;
  group_ref_apex_rt?: number | null;
  fd_by_group?: Record<string, number>;
  fd_uptake_da?: number | null;
  fd_uptake_pct?: number | null;
  peptide_qc: ConfidenceLevel;
  peptide_qc_manual: boolean;
  can_undo: boolean;
  raw_uptake: {
    points: RawUptakePoint[];
    summaries: RawUptakeSummary[];
  };
  confidence_counts: Record<string, number>;
}

export interface PeptideListPreviewResponse {
  path: string;
  file_name: string;
  columns: string[];
  sample_rows: Array<Record<string, string>>;
  total_rows: number;
  suggested_mapping: {
    sequence: string | null;
    start: string | null;
    end: string | null;
    charge: string | null;
    rt: string | null;
    protein: string | null;
  };
  suggested_rt_unit: 'min' | 'sec';
  sheet_names: string[];
  detected_delimiter: string | null;
}

export interface BrowseDirectoryResponse {
  current_dir: string;
  parent_dir: string | null;
  directories: Array<{ name: string; path: string; is_project: boolean }>;
  files: Array<{
    name: string;
    path: string;
    ext: string;
    size_mb: number;
    is_bundle?: boolean;
    format_label?: string | null;
  }>;
}

export interface WizardMSFileItem {
  path: string;
  name: string;
  role: FileRole;
  state: string;
  timepoint_sec: number;
  replicate: number;
  reference_group: string;
  format_label?: string | null;
}

export interface BuildJobStatus {
  job_id: string;
  status: 'queued' | 'running' | 'completed' | 'failed';
  stage: string;
  current: number;
  total: number;
  message: string;
  logs: string[];
  result: {
    project_dir: string;
    peptides_count: number;
    files_count: number;
    confidence_counts: Record<string, number>;
    resolved_rt_unit: string;
    warnings: string[];
  } | null;
  error: string | null;
}

export interface StructureChainInfo {
  id: string;
  residue_count: number;
  res_min: number;
  res_max: number;
  suggested_offset: number;
  match_fraction: number;
}

export interface StructureMeta {
  name: string;
  filename: string;
  format: 'pdb' | 'cif';
  source: string;
  chain: string;
  residue_offset: number;
  match_fraction: number;
  chains: StructureChainInfo[];
}

export interface StructureResponse {
  loaded: boolean;
  meta: StructureMeta | null;
  content: string | null;
  protein_sequence: string;
  pfnet_log_kex: Array<number | null> | null;
  pfnet_dg_kj_mol: Array<number | null> | null;
  pfnet_log_pf: Array<number | null> | null;
  pfnet_confidence: Array<number | null> | null;
  pfnet_sequence: string | null;
}

export type StructureColorMode = 'peptide' | 'coverage' | 'uptake' | 'diff' | 'pfnet';
export type StructureRepMode = 'cartoon' | 'surface' | 'cartoon_sticks';

export type McpClientId = 'claude_code' | 'claude_desktop' | 'codex' | 'cursor';

export interface McpClientInfo {
  id: McpClientId;
  label: string;
  subtitle: string;
  config_path: string;
  detected: boolean;
  connected: boolean;
  skill_installed?: boolean;
}

export interface McpActivityItem {
  timestamp: number;
  tool: string;
  mutating: boolean;
  summary: string;
  ok: boolean;
}

export interface QcProgress {
  state: 'running' | 'paused' | 'finished' | 'stopped';
  current: number;
  total: number;
  stage: string;
  label: string;
  evaluated: number;
  reused?: number;
  project_dir: string;
}

export interface AiEdit {
  label: string;
  pid: number;
  created: string;
  reason: string;
  applied: number | null;
  details: Array<{file_id: number | null; before: Record<string, unknown>; after: Record<string, unknown>}>;
}

export interface McpLive {
  qc_workers?: number;
  qc?: QcProgress | null;
  active_sessions: number;
  instance: string;
  focus: {
    id: string;
    preview_id?: string;
    project_dir: string;
    peptide_id: number;
    file_id: number | null;
    tab: 'detail' | 'grid' | 'structure';
  } | null;
  revision: number;
  enabled: boolean;
}

export interface McpStatusResponse extends McpLive {
  session_ttl_sec: number;
  token_path: string;
  endpoint_url: string;
  base_url: string;
  total_calls: number;
  tool_count: number;
  skill_name?: string;
  skill_available?: boolean;
  clients: McpClientInfo[];
  activity: McpActivityItem[];
  edits: AiEdit[];
  project_dir: string;
  config_snippet: Record<string, unknown>;
  claude_cli_command: string;
  http_config_snippet: Record<string, unknown>;
}
