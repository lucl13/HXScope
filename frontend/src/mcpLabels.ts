import type { MSFileSpec } from './types';

/** Resolve saved MCP file references using the same duplicate suffixes as the spectra. */
export function mcpLabels(files: MSFileSpec[] = []) {
  const labels = new Map<number, string>();
  for (const file of files) {
    const prefix = file.state + ' · ';
    const label = file.label.startsWith(prefix) ? file.label.slice(prefix.length) : file.label;
    const timepoint = file.role === 'deuterated'
      ? file.timepoint_sec + 's' + (label.match(/ #\d+$/)?.[0] ?? '')
      : label;
    labels.set(file.file_id, [file.state, timepoint].filter(Boolean).join(' '));
  }

  const fileLabel = (id: number) => labels.get(id) ?? 'Unavailable run';
  const summary = (text: string) =>
    text.replace(/(^| · )F(\d+)(?= · |$)/g, (_, prefix, id) => prefix + fileLabel(Number(id)));
  return { fileLabel, summary };
}
