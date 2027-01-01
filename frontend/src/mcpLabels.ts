import type { MSFileSpec } from './types';

/** Resolve saved MCP file references using the same duplicate suffixes as the spectra. */
export function mcpLabels(files: MSFileSpec[] = []) {
  const labels = new Map<number, string>();
  const states = new Set(files.filter(f => f.role !== 'fully_deuterated').map(f => f.state));
  for (const file of files) {
    const prefix = file.state + ' · ';
    const label = file.label.startsWith(prefix) ? file.label.slice(prefix.length) : file.label;
    const timepoint = file.role === 'deuterated'
      ? file.timepoint_sec + 's' + (label.match(/ #\d+$/)?.[0] ?? '')
      : label;
    const shared = file.role === 'fully_deuterated' && !states.has(file.state);
    labels.set(file.file_id, shared ? timepoint : [file.state, timepoint].filter(Boolean).join(' '));
  }

  const fileLabel = (id: number) => labels.get(id) ?? 'Unavailable run';
  const summary = (text: string) =>
    text.replace(/(^| · )F(\d+)(?= · |$)/g, (_, prefix, id) => prefix + fileLabel(Number(id)));
  return { fileLabel, summary };
}
