export interface CanvasPalette {
  fg: string;
  muted: string;
  border: string;
  accent: string;
  green: string;
  orange: string;
  red: string;
  redSoft: string;
  purple: string;
  surface: string;
  surface2: string;
  orangeGlow: string;
  fillTop: string;
  fillBot: string;
  envFillTop: string;
  envFillBot: string;
  bandFill: string;
  bgPanel: string;
}

let cachedTheme: string | null = null;
let cachedPalette: CanvasPalette | null = null;

export function getCanvasPalette(theme: 'light' | 'dark'): CanvasPalette {
  if (cachedTheme === theme && cachedPalette) {
    return cachedPalette;
  }
  const style = getComputedStyle(document.documentElement);
  const v = (name: string, fallback: string) => style.getPropertyValue(name).trim() || fallback;
  cachedTheme = theme;
  cachedPalette = {
    fg: v('--fg', '#dce0e5'),
    muted: v('--fg-muted', '#878a98'),
    border: v('--border', '#3c424e'),
    accent: v('--accent', '#74ade8'),
    green: v('--green', '#a1c181'),
    orange: v('--orange', '#d19a66'),
    red: v('--red', '#d07277'),
    redSoft: v('--red-soft', 'rgba(208, 114, 119, 0.16)'),
    purple: v('--purple', '#c678dd'),
    surface: v('--surface', '#2f343e'),
    surface2: v('--surface-2', '#282c33'),
    orangeGlow: v('--orange-glow', 'rgba(209, 154, 102, 0.22)'),
    fillTop: v('--accent-fill-top', 'rgba(116, 173, 232, 0.28)'),
    fillBot: v('--accent-fill-bot', 'rgba(116, 173, 232, 0.03)'),
    envFillTop: v('--accent-fill-top', 'rgba(116, 173, 232, 0.24)'),
    envFillBot: v('--accent-fill-bot', 'rgba(116, 173, 232, 0.02)'),
    bandFill: v('--accent-band', 'rgba(116, 173, 232, 0.08)'),
    bgPanel: v('--bg-panel', '#282c33'),
  };
  return cachedPalette;
}
