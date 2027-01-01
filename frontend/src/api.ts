import type { Preferences, Patch } from '../../electron/preferences';
import type { DesktopSession, Target, UpdateAction, UpdateState } from '../../electron/target';
import type {
  BrowseDirectoryResponse,
  BuildJobStatus,
  ConfidenceLevel,
  ExtendRtFastPatchResponse,
  FitMode,
  McpClientId,
  McpLive,
  Mobilograms,
  McpStatusResponse,
  PeptideDetailResponse,
  PeptideListPreviewResponse,
  PreviewEvaluateResponse,
  ProjectSummary,
  RowPatchResponse,
  StructureResponse,
  UptakeGridResponse,
  WizardMSFileItem,
} from './types';

declare global {
  interface Window {
    hxscope?: {
      initial: DesktopSession;
      drop: (file: File) => Promise<string | null>;
      preferences: Preferences;
      recording: (active: boolean) => void;
      savePreferences: (patch: Patch) => Promise<void>;
      onPreferences: (callback: (prefs: Preferences) => void) => () => void;
      update?: (action: UpdateAction) => void;
      onUpdate?: (callback: (state: UpdateState) => void) => () => void;
      onSession: (callback: (session: DesktopSession) => void) => () => void;
      newWindow?: () => void;
      onCommand?: (callback: (action: string) => void) => () => void;
      project?: (id: string, path: string) => void;
      retry?: () => void;
      cancel?: () => Promise<boolean>;
      connect?: (target: Target, project?: string) => Promise<string | null>;
      aliases?: () => Promise<string[]>;
      onProgress?: (callback: (message: string, summary?: ProjectSummary) => void) => () => void;
      disconnect?: () => void;
      activity?: (id: string | undefined, name: string, active: boolean) => void;
      pickFiles?: (options?: {
        title?: string;
        multiple?: boolean;
        extensions?: string[];
        defaultPath?: string;
      }) => Promise<string[]>;
      pickDirectory?: (options?: {
        title?: string;
        defaultPath?: string;
      }) => Promise<string | null>;
    };
  }
}

export let desktopSession: DesktopSession;
export let local: boolean;
export let pathLabel: string;
export let hostLabel: string;
let requests: AbortController;
let projectPath = '';
export function trackProject(path: string) {
  projectPath = path;
  if (desktopSession.id) window.hxscope?.project?.(desktopSession.id, path);
}

export function setDesktopSession(session: DesktopSession) {
  projectPath = '';
  requests?.abort();
  requests = new AbortController();
  desktopSession = session;
  const target = session.target;
  local = target?.mode === 'local';
  pathLabel = local ? 'Local' : 'Server';
  hostLabel = target?.mode === 'ssh' ? 'SSH: ' + target.host : local ? 'Local' : '';
}

setDesktopSession(window.hxscope?.initial ?? {});

function getBaseUrl(): string {
  return desktopSession.id ? '/' + desktopSession.id : '';
}

export type Task = BuildJobStatus & { name: string };
export const listTasks = () => jsonFetch<Task[]>('/api/jobs');
export type ReviewHistoryActor = 'human' | 'agent';
export interface ReviewHistoryDetail {
  file_id: number | null;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}
export interface ReviewHistoryEntry {
  id: number;
  label: string;
  created: string;
  applied: number;
  actor: ReviewHistoryActor;
  pid: number | null;
  reason: string | null;
  details: ReviewHistoryDetail[];
  reverted: boolean;
  is_revert: boolean;
  can_revert: boolean;
}
export type ReviewLog = {
  project_dir?: string;
  entries: ReviewHistoryEntry[];
  backups: string[];
};
export type HistoryQuery = { actor: 'all' | ReviewHistoryActor; offset: number };
export const historyPageSize = 100;
type HistoryStatus = { undo: boolean; redo: boolean; max_history?: number };
export type HistoryPage = ReviewLog & {
  counts: Record<HistoryQuery['actor'], number>;
  offset: number;
};
export type HistoryState = HistoryStatus & { log?: HistoryPage };

export async function projectHistory(query?: HistoryQuery): Promise<HistoryState> {
  const params = query
    ? `limit=${historyPageSize}&offset=${query.offset}&actor=${query.actor}`
    : 'summary=true';
  const data = await jsonFetch<HistoryStatus | (HistoryStatus & HistoryPage) | ReviewLog>(
    '/api/project/history?' + params,
  );
  if ('undo' in data) {
    const { undo, redo, max_history } = data;
    return { undo, redo, max_history, log: query && 'entries' in data ? data : undefined };
  }
  // Older SSH servers ignore the query and send the full history.
  const { entries } = data;
  const state: HistoryState = {
    undo: entries.some(e => e.applied === 1),
    redo: entries.some(e => e.applied === 0),
  };
  if (query) {
    const agent = entries.filter(e => e.actor === 'agent').length;
    const counts = { all: entries.length, agent, human: entries.length - agent };
    const filtered = entries.filter(e => query.actor === 'all' || e.actor === query.actor);
    const offset = query.offset < filtered.length ? query.offset : 0;
    state.log = { ...data, counts, offset, entries: filtered.slice(offset, offset + historyPageSize) };
  }
  return state;
}

export const setHistoryLimit = (max_history: number) =>
  jsonFetch<{ max_history: number }>('/api/project/history/limit', {
    method: 'PUT', body: JSON.stringify({ max_history }),
  });

export type SliceCacheSettings = {
  slice_cache_mb: number;
  default_mb: number;
  min_mb: number;
  max_mb: number;
  limit_bytes: number;
  limit_mb: number;
  used_bytes: number;
  base_entries: number;
  mobility_entries: number;
  cached_slices: number;
};

export const fetchSliceCache = () =>
  jsonFetch<SliceCacheSettings>('/api/project/cache');

export const setSliceCacheLimit = (slice_cache_mb: number) =>
  jsonFetch<SliceCacheSettings>('/api/project/cache', {
    method: 'PUT',
    body: JSON.stringify({ slice_cache_mb }),
  });

export const hasActiveProject = () => !!projectPath;
export class NoHistoryError extends Error {}
export const moveHistory = (direction: 'undo' | 'redo') =>
  jsonFetch<ProjectSummary>('/api/project/history/' + direction, { method: 'POST' });
export const revertHistoryEdit = (peptide_id: number, created: string, project_dir: string) =>
  jsonFetch<ProjectSummary>('/api/project/history/revert', {
    method: 'POST',
    body: JSON.stringify({ peptide_id, created, project_dir }),
  });

let writeQueue = Promise.resolve();
let writes = 0;
let failed = false;

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  if (writes && url === '/api/project/open') throw new Error('Wait for edits to finish saving.');
  const editing = init?.method && /^\/api\/(peptides\/|project\/(settings|history)|mcp\/revert)/.test(url)
    && !(url.endsWith('/evaluate') && JSON.parse(String(init.body)).commit === false);
  if (!editing) return sendJson<T>(url, init);
  const owner = desktopSession;
  if (!writes++) {
    failed = false;
    if (owner.id) window.hxscope?.activity?.(owner.id, 'save', true);
  }
  window.dispatchEvent(new CustomEvent('hxscope-save', { detail: 'Saving…' }));
  const result = writeQueue.then(() => {
    if (owner.id && owner !== desktopSession) throw new Error('Workspace closed.');
    return sendJson<T>(url, init);
  });
  writeQueue = result.then(() => {}, error => {
    if (!(error instanceof NoHistoryError)) failed = true;
  });
  try { return await result; }
  finally {
    if (!--writes && (!owner.id || owner === desktopSession)) {
      if (owner.id) window.hxscope?.activity?.(owner.id, 'save', false);
      window.dispatchEvent(new CustomEvent('hxscope-save', { detail: failed ? 'Save failed' : 'Saved' }));
    }
  }
}

async function sendJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${getBaseUrl()}${url}`, {
    signal: requests.signal,
    ...init,
    headers: { 'Content-Type': 'application/json',
      ...(projectPath && url !== '/api/project/open' ? { 'X-HXScope-Project': encodeURIComponent(projectPath) } : {}),
      ...(init?.headers || {}) },
  });
  if (!resp.ok) {
    const text = await resp.text();
    let detail = text;
    try {
      const data = JSON.parse(text);
      if (typeof data.detail === 'string') detail = data.detail;
    } catch { /* Plain HTTP error. */ }
    if (url.startsWith('/api/project/history/') && resp.status === 409 && detail === 'No edits available.') {
      throw new NoHistoryError(detail);
    }
    throw new Error('API ' + resp.status + ': ' + detail);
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

export function fetchPeptideDetail(peptideId: number, signal?: AbortSignal): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}`, signal ? { signal } : undefined);
}

export async function fetchMobilograms(peptideId: number, signal: AbortSignal, fileId?: number) {
  await writeQueue;
  const qs = fileId !== undefined ? `?file_id=${encodeURIComponent(String(fileId))}` : '';
  return jsonFetch<Mobilograms>(`/api/peptides/${peptideId}/mobilograms${qs}`, { signal });
}

export function fetchUptakeGrid(): Promise<UptakeGridResponse> {
  return jsonFetch<UptakeGridResponse>('/api/uptake-grid');
}

export function evaluateWindowPreview(
  peptideId: number,
  fileId: number,
  body: {
    mobility_window?: [number, number] | null;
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
    mobility_window?: [number, number] | null;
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
  default_fit_mode?: FitMode;
  ref_rt_search_half_width_min?: number;
  deut_rt_search_half_width_min?: number;
  files?: SampleMetadataUpdatePayload[];
}): Promise<ProjectSummary> {
  return jsonFetch<ProjectSummary>('/api/project/settings', {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

export function recalculateProject(body: {
  settings: Parameters<typeof updateProjectSettings>[0];
  preserve_manual: boolean;
  reextract_raw: boolean;
}): Promise<{ job_id: string; status: string }> {
  return jsonFetch<{ job_id: string; status: string }>('/api/project/recalculate', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function addProjectRuns(
  files: Array<{
    path: string;
    role: 'reference' | 'deuterated' | 'fully_deuterated';
    state: string;
    timepoint_sec: number;
    replicate: number;
    reference_group: string;
    name?: string;
  }>,
): Promise<{ job_id: string; status: string }> {
  return jsonFetch<{ job_id: string; status: string }>('/api/project/files/add', {
    method: 'POST',
    body: JSON.stringify({ files }),
  });
}

export function replaceProjectRun(
  fileId: number,
  body: {
    path: string;
    role?: 'reference' | 'deuterated' | 'fully_deuterated';
    state?: string;
    timepoint_sec?: number;
    replicate?: number;
    reference_group?: string;
    preserve_manual?: boolean;
  },
): Promise<{ job_id: string; status: string }> {
  return jsonFetch<{ job_id: string; status: string }>(`/api/project/files/${fileId}/replace`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function deleteProjectRun(fileId: number): Promise<ProjectSummary> {
  return jsonFetch<ProjectSummary>(`/api/project/files/${fileId}`, {
    method: 'DELETE',
  });
}

export function appendProjectPeptides(body: {
  sequences_text?: string;
  default_charges?: number[];
  peptide_list_path?: string;
}): Promise<{ job_id: string; status: string }> {
  return jsonFetch<{ job_id: string; status: string }>('/api/project/peptides/append', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function updateProjectColors(
  colors: import('./types').PlotColorsConfig,
): Promise<{ plot_colors: import('./types').PlotColorsConfig }> {
  return jsonFetch<{ plot_colors: import('./types').PlotColorsConfig }>('/api/project/colors', {
    method: 'PUT',
    body: JSON.stringify({
      states: colors.states || {},
      pfnet: colors.pfnet || null,
      fit: colors.fit || null,
      fd_line: colors.fd_line || null,
    }),
  });
}

export function resetAllPeptideRows(peptideId: number): Promise<PeptideDetailResponse> {
  return jsonFetch<PeptideDetailResponse>(`/api/peptides/${peptideId}/reset`, {
    method: 'POST',
  });
}

export function extendPeptideFileRt(
  peptideId: number,
  fileId: number,
  direction: 'left' | 'right',
  extendMin = 3.0,
  currentRtRange?: [number, number],
): Promise<PeptideDetailResponse | ExtendRtFastPatchResponse> {
  return jsonFetch<PeptideDetailResponse | ExtendRtFastPatchResponse>(
    `/api/peptides/${peptideId}/files/${fileId}/extend-rt`,
    {
      method: 'POST',
      body: JSON.stringify({
        direction,
        extend_min: extendMin,
        fast_patch: true,
        ...(currentRtRange ? { current_rt_range: currentRtRange } : {}),
      }),
    },
  );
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
  if (params.include_confidences) {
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
    body: JSON.stringify({ ...body, auto_open: false }),
  });
}

export async function uploadHxmsFile(
  file: File,
  projectName?: string,
): Promise<{ project_dir: string; peptides_count: number; files_count: number; measurements_count: number }> {
  const form = new FormData();
  form.append('file', file);
  form.append('auto_open', 'false');
  if (projectName?.trim()) form.append('project_name', projectName.trim());
  const resp = await fetch(`${getBaseUrl()}/api/import/upload-hxms`, {
    signal: requests.signal,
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
    signal: requests.signal,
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

export interface Baf2SqlStatus {
  available: boolean;
  via: 'baf2sql' | 'msconvert' | null;
  library_path: string | null;
  installable: boolean;
  platform: string;
  target_path: string;
  size_mb: number;
  reason: string | null;
}

export const fetchBaf2SqlStatus = () => jsonFetch<Baf2SqlStatus>('/api/import/baf2sql/status');

export const installBaf2Sql = (acceptedTerms: boolean) => jsonFetch<Baf2SqlStatus>('/api/import/baf2sql/install', {
  method: 'POST',
  body: JSON.stringify({ accepted_terms: acceptedTerms }),
});

export type ProjectProtein =
  | { fasta_path: string; protein_sequence?: never }
  | { protein_sequence: string; fasta_path?: never };

export function startProjectBuild(body: ProjectProtein & {
  project_name: string;
  output_dir: string;
  peptide_list_path: string;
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

export function fetchStructure(): Promise<StructureResponse> {
  return jsonFetch<StructureResponse>('/api/structure');
}

export async function uploadStructureFile(file: File): Promise<StructureResponse> {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch(`${getBaseUrl()}/api/structure/upload`, {
    signal: requests.signal,
    method: 'POST',
    body: form,
  });
  if (!resp.ok) {
    let msg = `Structure upload failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (data?.detail) msg = String(data.detail);
    } catch {
      const txt = await resp.text();
      if (txt) msg = txt;
    }
    throw new Error(msg);
  }
  return (await resp.json()) as StructureResponse;
}

export function loadStructurePath(path: string): Promise<StructureResponse> {
  return jsonFetch<StructureResponse>('/api/structure/load-path', {
    method: 'POST',
    body: JSON.stringify({ path }),
  });
}

export function fetchRemoteStructure(
  source: 'rcsb' | 'alphafold',
  identifier: string,
): Promise<StructureResponse> {
  return jsonFetch<StructureResponse>('/api/structure/fetch', {
    method: 'POST',
    body: JSON.stringify({ source, identifier }),
  });
}

export function updateStructureSettings(body: {
  chain?: string;
  residue_offset?: number;
}): Promise<StructureResponse> {
  return jsonFetch<StructureResponse>('/api/structure/settings', {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

export function deleteStructure(): Promise<StructureResponse> {
  return jsonFetch<StructureResponse>('/api/structure', {
    method: 'DELETE',
  });
}

export const fetchMcpPreview = (eventId: string) =>
  jsonFetch<Pick<PreviewEvaluateResponse, 'measurement' | 'envelope'>>(
    '/api/mcp/preview/' + encodeURIComponent(eventId), { cache: 'no-store' },
  );

export const fetchMcpLive = () => jsonFetch<McpLive>('/api/mcp/live');
export const setQcWorkers = (workers: number) =>
  jsonFetch<{ workers: number; effective: number }>('/api/mcp/scan-workers', {
    method: 'POST', body: JSON.stringify({ workers }),
  });

export function fetchMcpStatus(): Promise<McpStatusResponse> {
  return jsonFetch<McpStatusResponse>('/api/mcp/status');
}

export function toggleMcpServer(enabled: boolean): Promise<McpStatusResponse> {
  return jsonFetch<McpStatusResponse>('/api/mcp/toggle', {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  });
}

export function connectMcpClient(
  clientId: McpClientId,
  includeSkill = true,
): Promise<{ client_id: McpClientId; connected: boolean; config_path: string; status: McpStatusResponse }> {
  return jsonFetch('/api/mcp/connect', {
    method: 'POST',
    body: JSON.stringify({ client_id: clientId, include_skill: includeSkill }),
  });
}

export function disconnectMcpClient(
  clientId: McpClientId,
  removeSkill = false,
): Promise<{ client_id: McpClientId; connected: boolean; config_path: string; status: McpStatusResponse }> {
  return jsonFetch('/api/mcp/disconnect', {
    method: 'POST',
    body: JSON.stringify({ client_id: clientId, remove_skill: removeSkill }),
  });
}

export const controlQc = (action: 'pause' | 'resume' | 'stop') =>
  jsonFetch<NonNullable<McpLive['qc']>>('/api/mcp/qc/' + action, { method: 'POST' });

export const revertAiEdit = (peptide_id: number, created: string, project_dir: string) =>
  jsonFetch<McpStatusResponse>('/api/mcp/revert', {
    method: 'POST', body: JSON.stringify({ peptide_id, created, project_dir }),
  });
