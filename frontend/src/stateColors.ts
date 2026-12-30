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

export interface ColorPreset {
  id: string;
  label: string;
  colors: string[];
}

export const COLOR_PRESETS: ColorPreset[] = [
  {
    id: 'default',
    label: 'Default',
    colors: [],
  },
  {
    id: 'okabe_ito',
    label: 'Okabe-Ito',
    colors: ['#0072b2', '#e69f00', '#009e73', '#d55e00', '#cc79a7', '#56b4e9'],
  },
  {
    id: 'nature',
    label: 'Nature',
    colors: ['#3c5488', '#e64b35', '#00a087', '#4dbbd5', '#f39b7f', '#8491b4'],
  },
  {
    id: 'classic',
    label: 'Classic',
    colors: ['#6b7280', '#dc2626', '#2563eb', '#16a34a', '#d97706', '#7c3aed'],
  },
];

export const QUICK_SWATCHES = [
  '#2563eb',
  '#74ade8',
  '#dc2626',
  '#e64b35',
  '#d97706',
  '#009e73',
  '#2e7d32',
  '#7c3aed',
  '#c678dd',
  '#6b7280',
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
  customStates?: Record<string, string> | null,
): Map<string, string> {
  const map = new Map<string, string>();
  if (canonicalStates.length === 2) {
    const twoState =
      theme === 'light'
        ? ['#2563eb', '#2e7d32']
        : ['#74ade8', '#a1c181'];
    canonicalStates.forEach((st, idx) => map.set(st, twoState[idx]));
  } else {
    const palette = theme === 'light' ? STATE_PALETTE_LIGHT : STATE_PALETTE_DARK;
    canonicalStates.forEach((st, idx) => {
      map.set(st, palette[idx % palette.length]);
    });
  }
  if (customStates) {
    for (const st of canonicalStates) {
      const override = customStates[st];
      if (override && /^#[0-9a-fA-F]{6}$/.test(override)) {
        map.set(st, override);
      }
    }
  }
  return map;
}

export function getDefaultSeriesColor(theme: 'light' | 'dark'): string {
  return theme === 'light' ? '#c86d1f' : '#d19a66';
}

export function getDefaultPfnetColor(theme: 'light' | 'dark'): string {
  return theme === 'light' ? '#a449ab' : '#c678dd';
}

export function getDefaultFitColor(theme: 'light' | 'dark'): string {
  return theme === 'light' ? '#4a74d6' : '#74ade8';
}

export function getDefaultFdLineColor(theme: 'light' | 'dark'): string {
  return theme === 'light' ? '#646873' : '#878a98';
}
