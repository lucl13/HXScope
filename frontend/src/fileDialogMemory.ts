import { desktopSession } from './api';

const STORAGE_PREFIX = 'hxscope.lastDir:';

function storageKey(): string {
  const target = desktopSession.target;
  if (!target) return STORAGE_PREFIX + 'web';
  if (target.mode === 'local') return STORAGE_PREFIX + 'local';
  return STORAGE_PREFIX + 'ssh:' + target.host + (target.sshPort ? ':' + target.sshPort : '');
}

export function isTempUploadPath(path?: string | null): boolean {
  if (!path) return false;
  return /[\\/]hxscope-uploads-[\w-]+(?:[\\/]|$)/.test(path);
}

export function isPlaceholderOutputDir(path?: string | null): boolean {
  if (!path) return false;
  const trimmed = path.trim();
  return (
    /^~\/[^/\\]+\.hdxproj$/i.test(trimmed) ||
    /^\/tmp\/[^/\\]+\.hdxproj$/i.test(trimmed)
  );
}

export function stripTrailingSeparator(path: string): string {
  if (path === '/' || path === '\\' || /^[a-z]:[\\/]$/i.test(path)) return path;
  return path.replace(/[\\/]+$/, '');
}

export function parentDir(path?: string | null): string | undefined {
  if (!path) return undefined;
  const trimmed = path.trim();
  if (!trimmed || isTempUploadPath(trimmed)) return undefined;
  const cleaned = stripTrailingSeparator(trimmed);
  if (cleaned === '/' || cleaned === '~' || /^[a-z]:[\\/]$/i.test(cleaned)) {
    return cleaned;
  }
  const windows = /^(?:[a-z]:[\\/]|\\\\)/i.test(cleaned);
  const split = Math.max(cleaned.lastIndexOf('/'), windows ? cleaned.lastIndexOf('\\') : -1);
  if (split < 0) return undefined;
  if (split === 0) return cleaned[0];
  if (windows && split === 2 && cleaned[1] === ':') return cleaned.slice(0, 3);
  if (windows && cleaned.startsWith('\\\\') && split <= 2) return undefined;
  const result = cleaned.slice(0, split);
  return result || undefined;
}

export function joinPath(dir: string, name: string): string {
  const sep = dir.includes('\\') && !dir.includes('/') ? '\\' : '/';
  const base = stripTrailingSeparator(dir);
  if (base === '/' || base === '\\' || /^[a-z]:[\\/]$/i.test(base)) {
    return base + name;
  }
  return base + sep + name;
}

export function getLastDirectory(): string | undefined {
  try {
    const saved = window.localStorage.getItem(storageKey());
    if (!saved || !saved.trim() || isTempUploadPath(saved)) return undefined;
    return saved;
  } catch {
    return undefined;
  }
}

export function rememberDirectory(dir?: string | null): void {
  if (!dir) return;
  const trimmed = dir.trim();
  if (!trimmed || isTempUploadPath(trimmed)) return;
  const normalized = stripTrailingSeparator(trimmed);
  try {
    window.localStorage.setItem(storageKey(), normalized);
  } catch {
    // Ignore storage restrictions.
  }
}

export function rememberParentDirectory(path?: string | null): void {
  const parent = parentDir(path);
  if (parent) rememberDirectory(parent);
}

/**
 * VS Code-style default directory resolution:
 * prefers the target-scoped last-used directory persisted across sessions,
 * falling back to explicit context candidates (e.g. active project parent).
 */
export function resolveDefaultDirectory(
  fallbacks: Array<string | null | undefined> = [],
): string | undefined {
  const last = getLastDirectory();
  if (last) return last;
  for (const candidate of fallbacks) {
    if (!candidate) continue;
    const trimmed = candidate.trim();
    if (!trimmed || isTempUploadPath(trimmed)) continue;
    return stripTrailingSeparator(trimmed);
  }
  return undefined;
}
