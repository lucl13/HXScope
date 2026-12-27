import { app, screen, type BrowserWindow, type Rectangle } from 'electron';
import { readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const file = () => join(app.getPath('userData'), 'window-state.json');

function fit(bounds: Rectangle) {
  const area = screen.getDisplayMatching(bounds).workArea;
  const width = Math.min(area.width, Math.max(1024, bounds.width));
  const height = Math.min(area.height, Math.max(680, bounds.height));
  return {
    width, height,
    x: Math.max(area.x, Math.min(bounds.x, area.x + area.width - width)),
    y: Math.max(area.y, Math.min(bounds.y, area.y + area.height - height)),
  };
}

export function restoreWindow() {
  try {
    const { x, y, width, height, maximized } = JSON.parse(readFileSync(file(), 'utf8'));
    if ([x, y, width, height].every(Number.isSafeInteger) && width > 0 && height > 0) {
      return { bounds: fit({ x, y, width, height }), maximized: maximized === true };
    }
  } catch { /* First launch or invalid settings. */ }
  const area = screen.getPrimaryDisplay().workArea;
  return { bounds: { width: Math.min(1480, area.width), height: Math.min(920, area.height) }, maximized: false };
}

export function trackWindow(win: BrowserWindow) {
  let timer: NodeJS.Timeout | undefined;
  function save() {
    clearTimeout(timer);
    if (win.isDestroyed() || win.isFullScreen() || win.isMinimized()) return;
    try {
      const state = { ...win.getNormalBounds(), maximized: win.isMaximized() };
      writeFileSync(file() + '.tmp', JSON.stringify(state), { mode: 0o600 });
      renameSync(file() + '.tmp', file());
    } catch { /* Window preferences are optional. */ }
  }
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(save, 250);
  };
  win.on('resize', schedule);
  win.on('move', schedule);
  win.on('maximize', schedule);
  win.on('unmaximize', schedule);
  win.on('close', save);
  win.on('closed', () => clearTimeout(timer));
}
