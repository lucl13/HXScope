export const STATE_PALETTE_DARK = [
  '#74ade8', // sky blue
  '#d19a66', // warm amber
  '#a1c181', // sage green
  '#e06c75', // coral red
  '#56b6c2', // cyan
  '#e5c07b', // soft gold
];

export const STATE_PALETTE_LIGHT = [
  '#2563eb', // crisp blue
  '#d97706', // amber orange
  '#2e7d32', // forest green
  '#c62828', // crimson
  '#00838f', // teal
  '#9a6700', // warm ochre
];

export function getCanonicalStates(states: Iterable<string>): string[] {
  const uniq = new Set<string>();
  for (const s of states) {
    if (s && s.trim()) uniq.add(s.trim());
  }
  return Array.from(uniq).sort((a, b) => a.localeCompare(b));
}

export function buildStateColorMap(
  canonicalStates: string[],
  theme: 'light' | 'dark',
): Map<string, string> {
  const palette = theme === 'light' ? STATE_PALETTE_LIGHT : STATE_PALETTE_DARK;
  const map = new Map<string, string>();
  canonicalStates.forEach((st, idx) => {
    map.set(st, palette[idx % palette.length]);
  });
  return map;
}

export function getDefaultSeriesColor(theme: 'light' | 'dark'): string {
  return theme === 'light' ? '#c86d1f' : '#d19a66';
}
