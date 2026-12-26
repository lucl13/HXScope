import type {
  BrowseDirectoryResponse,
  BuildJobStatus,
  ConfidenceLevel,
  FitMode,
  PeptideDetailResponse,
  PeptideListPreviewResponse,
  PreviewEvaluateResponse,
  ProjectSummary,
  RowPatchResponse,
  UptakeGridResponse,
  WizardMSFileItem,
} from './types';

declare global {
  interface Window {
    hxscope?: {
      backendBaseUrl?: string;
      pickFiles?: (options?: {
        title?: string;
        multiple?: boolean;
        extensions?: string[];
      }) => Promise<string[]>;
      pickDirectory?: (options?: { title?: string }) => Promise<string | null>;
    };
  }
}

function getBaseUrl(): string {
  if (typeof window !== 'undefined' && window.hxscope?.backendBaseUrl) {
    return window.hxscope.backendBaseUrl.replace(/\/$/, '');
  }
  return '';
}

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${getBaseUrl()}${url}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  });
  if (!resp.ok) {
    const text = await resp.text();
    throw new Error(`API ${resp.status}: ${text}`);
  }
  return (await resp.json()) as T;
}

export function fetchProject(): Promise<ProjectSummary> {
  return jsonFetch<ProjectSummary>('/api/project');
}

export function openProject(projectDir: string): Promise<ProjectSummary> {
  return jsonFetch<ProjectSummary>('/api/project/open', {
    method: 'POST',
    body: JSON.stringify({ project_dir: projectDir }),
  });
}

export function fetchPeptideDetail(peptideId: number): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}`);
}

export function fetchUptakeGrid(): Promise<UptakeGridResponse> {
  return jsonFetch<UptakeGridResponse>('/api/uptake-grid');
}

export function evaluateWindowPreview(
  peptideId: number,
  fileId: number,
  body: {
    rt_start_min: number;
    rt_end_min: number;
    fit_mode: FitMode;
    masked_channels: number[];
  },
): Promise<PreviewEvaluateResponse> {
  return jsonFetch<PreviewEvaluateResponse>(
    `/api/peptides/${peptideId}/files/${fileId}/evaluate`,
    {
      method: 'POST',
      body: JSON.stringify({ ...body, commit: false }),
    },
  );
}

export function commitWindowOverride(
  peptideId: number,
  fileId: number,
  body: {
    rt_start_min: number;
    rt_end_min: number;
    fit_mode: FitMode;
    masked_channels: number[];
    confidence_override?: ConfidenceLevel | null;
  },
): Promise<PeptideDetailResponse | RowPatchResponse> {
  return jsonFetch<PeptideDetailResponse | RowPatchResponse>(
    `/api/peptides/${peptideId}/files/${fileId}/evaluate`,
    {
      method: 'POST',
      body: JSON.stringify({ ...body, commit: true, fast_patch: true }),
    },
  );
}

export function setRowConfidence(
  peptideId: number,
  fileId: number,
  confidence: ConfidenceLevel,
): Promise<PeptideDetailResponse | RowPatchResponse> {
  return jsonFetch<PeptideDetailResponse | RowPatchResponse>(
    `/api/peptides/${peptideId}/files/${fileId}/confidence`,
    {
      method: 'POST',
      body: JSON.stringify({ confidence, fast_patch: true }),
    },
  );
}

export function resetRowToAuto(
  peptideId: number,
  fileId: number,
): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(
    `/api/peptides/${peptideId}/files/${fileId}/reset`,
    { method: 'POST' },
  );
}

export function syncRtAcrossPeptide(
  peptideId: number,
  rtStartMin: number,
  rtEndMin: number,
  referenceGroup?: string,
): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/sync-rt`, {
    method: 'POST',
    body: JSON.stringify({
      rt_start_min: rtStartMin,
      rt_end_min: rtEndMin,
      reference_group: referenceGroup ?? null,
    }),
  });
}

export function syncMaskAcrossPeptide(
  peptideId: number,
  maskedChannels: number[],
  referenceGroup?: string,
  includeReference = false,
): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/sync-mask`, {
    method: 'POST',
    body: JSON.stringify({
      masked_channels: maskedChannels,
      reference_group: referenceGroup ?? null,
      include_reference: includeReference,
    }),
  });
}

export function setPeptideReviewed(
  peptideId: number,
  reviewed: boolean,
): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/reviewed`, {
    method: 'POST',
    body: JSON.stringify({ reviewed }),
  });
}

export interface SampleMetadataUpdatePayload {
  file_id: number;
  role: 'reference' | 'deuterated' | 'fully_deuterated';
  state: string;
  timepoint_sec: number;
  replicate: number;
  reference_group: string;
}

export function updateProjectSettings(body: {
  name?: string;
  protein_name?: string;
  protein_sequence?: string;
  d2o_fraction?: number;
  ppm_tolerance?: number;
  nterm_fast_exchange?: number;
  files?: SampleMetadataUpdatePayload[];
}): Promise<ProjectSummary> {
  return jsonFetch<ProjectSummary>('/api/project/settings', {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

export function resetAllPeptideRows(peptideId: number): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/reset`, {
    method: 'POST',
  });
}

export function undoPeptideOverride(peptideId: number): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/undo`, {
    method: 'POST',
  });
}

export function setPeptideQc(
  peptideId: number,
  confidence: ConfidenceLevel | null,
): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/qc`, {
    method: 'POST',
    body: JSON.stringify({ confidence }),
  });
}

export function getExportCsvUrl(): string {
  return `${getBaseUrl()}/api/export/csv`;
}

export interface HxmsExportParams {
  protein_name?: string;
  protein_state?: string;
  temperature_k?: number;
  ph_read?: number;
  d2o_saturation?: number;
  include_confidences?: string[];
  respect_peptide_qc?: boolean;
  envelope_source?: 'observed' | 'fitted';
  match_mode?: 'fine' | 'centroid' | 'none';
}

export function getExportHxmsUrl(params: HxmsExportParams = {}): string {
  const qs = new URLSearchParams();
  if (params.protein_name) qs.set('protein_name', params.protein_name);
  if (params.protein_state) qs.set('protein_state', params.protein_state);
  if (params.temperature_k !== undefined) qs.set('temperature_k', String(params.temperature_k));
  if (params.ph_read !== undefined) qs.set('ph_read', String(params.ph_read));
  if (params.d2o_saturation !== undefined) qs.set('d2o_saturation', String(params.d2o_saturation));
  if (params.include_confidences && params.include_confidences.length > 0) {
    qs.set('include_confidences', params.include_confidences.join(','));
  }
  if (params.respect_peptide_qc !== undefined) {
    qs.set('respect_peptide_qc', String(params.respect_peptide_qc));
  }
  if (params.envelope_source) qs.set('envelope_source', params.envelope_source);
  if (params.match_mode) qs.set('match_mode', params.match_mode);
  const query = qs.toString();
  return `${getBaseUrl()}/api/export/hxms${query ? `?${query}` : ''}`;
}

export function runPfnetPrediction(body: {
  protein_name?: string;
  protein_state?: string;
  temperature_k?: number;
  ph_read?: number;
  d2o_saturation?: number;
  include_confidences?: ConfidenceLevel[];
  respect_peptide_qc?: boolean;
  model_type?: 'envelope' | 'centroid';
  pfnet_root?: string;
}): Promise<{ job_id: string; status: string }> {
  return jsonFetch<{ job_id: string; status: string }>('/api/pfnet/run', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function clearPfnetPrediction(): Promise<{ cleared: boolean }> {
  return jsonFetch<{ cleared: boolean }>('/api/pfnet', { method: 'DELETE' });
}

export function loadHxmsFromPath(body: {
  hxms_path: string;
  output_dir?: string;
  project_name?: string;
}): Promise<{ project_dir: string; peptides_count: number; files_count: number; measurements_count: number }> {
  return jsonFetch('/api/import/load-hxms', {
    method: 'POST',
    body: JSON.stringify({ ...body, auto_open: true }),
  });
}

export async function uploadHxmsFile(
  file: File,
  projectName?: string,
): Promise<{ project_dir: string; peptides_count: number; files_count: number; measurements_count: number }> {
  const form = new FormData();
  form.append('file', file);
  if (projectName?.trim()) form.append('project_name', projectName.trim());
  const resp = await fetch(`${getBaseUrl()}/api/import/upload-hxms`, {
    method: 'POST',
    body: form,
  });
  if (!resp.ok) {
    throw new Error(`Load HXMS failed (${resp.status}): ${await resp.text()}`);
  }
  return await resp.json();
}

export async function uploadPeptideFile(
  file: File,
  options?: { sheet_name?: string; delimiter?: string },
): Promise<PeptideListPreviewResponse> {
  const form = new FormData();
  form.append('file', file);
  if (options?.sheet_name) form.append('sheet_name', options.sheet_name);
  if (options?.delimiter) form.append('delimiter', options.delimiter);
  const resp = await fetch(`${getBaseUrl()}/api/import/upload-peptides`, {
    method: 'POST',
    body: form,
  });
  if (!resp.ok) {
    throw new Error(`Upload failed (${resp.status}): ${await resp.text()}`);
  }
  return (await resp.json()) as PeptideListPreviewResponse;
}

export function previewPeptidePath(body: {
  path: string;
  sheet_name?: string | null;
  delimiter?: string | null;
  max_rows?: number;
}): Promise<PeptideListPreviewResponse> {
  return jsonFetch<PeptideListPreviewResponse>('/api/import/preview-peptides', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function browseServerDirectory(body: {
  directory?: string | null;
  extensions?: string[];
}): Promise<BrowseDirectoryResponse> {
  return jsonFetch<BrowseDirectoryResponse>('/api/import/browse', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function suggestMsMetadata(paths: string[]): Promise<{ files: WizardMSFileItem[] }> {
  return jsonFetch<{ files: WizardMSFileItem[] }>('/api/import/suggest-ms-metadata', {
    method: 'POST',
    body: JSON.stringify({ paths }),
  });
}

export function startProjectBuild(body: {
  project_name: string;
  output_dir: string;
  peptide_list_path: string;
  fasta_path?: string | null;
  column_mapping: {
    sequence: string;
    start?: string | null;
    end?: string | null;
    charge?: string | null;
    rt?: string | null;
    protein?: string | null;
    rt_unit: 'auto' | 'min' | 'sec';
    default_charges: number[];
    duplicate_policy: 'keep_first' | 'average_rt' | 'keep_all';
    sheet_name?: string | null;
    delimiter?: string | null;
  };
  files: WizardMSFileItem[];
  config: {
    ppm_tolerance: number;
    d2o_fraction: number;
    nterm_fast_exchange: number;
    ref_rt_search_half_width_min: number;
    deut_rt_search_half_width_min: number;
    default_fit_mode: FitMode;
  };
  auto_open?: boolean;
}): Promise<BuildJobStatus> {
  return jsonFetch<BuildJobStatus>('/api/import/build', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function fetchJobStatus(jobId: string): Promise<BuildJobStatus> {
  return jsonFetch<BuildJobStatus>(`/api/jobs/${jobId}`);
}
