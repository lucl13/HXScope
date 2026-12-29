import { statSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, normalize } from 'node:path';

const windowsRoot = /^(?:[a-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+[\\/]?)$/i;

function isRootPath(p: string): boolean {
  return p === '/' || p === '\\' || windowsRoot.test(p);
}

function expandHome(input: string, home: string): string {
  const trimmed = input.trim();
  if (trimmed === '~') return home;
  if (trimmed.startsWith('~/') || trimmed.startsWith('~\\')) {
    return join(home, trimmed.slice(2));
  }
  return trimmed;
}

/**
 * Resolves a candidate file or directory path to the nearest existing directory
 * suitable for Electron's `dialog.showOpenDialog({ defaultPath })`.
 * If the candidate does not exist and walking up reaches the filesystem root
 * (when the input itself was not root), returns `undefined` so the OS default is used.
 */
export function resolveExistingDir(input?: string | null, home = homedir()): string | undefined {
  if (!input || !input.trim()) return undefined;
  const expanded = normalize(expandHome(input, home));
  const startedAtRoot = isRootPath(expanded);
  let candidate = expanded;

  for (let depth = 0; depth < 64; depth++) {
    try {
      const info = statSync(candidate);
      if (info.isDirectory()) {
        if (!startedAtRoot && isRootPath(candidate)) return undefined;
        return candidate;
      }
      if (info.isFile()) {
        const parent = dirname(candidate);
        if (!startedAtRoot && isRootPath(parent)) return undefined;
        return parent;
      }
    } catch {
      // Directory/file does not exist yet; walk up to the nearest existing parent.
    }
    const parent = dirname(candidate);
    if (parent === candidate) break;
    candidate = parent;
  }
  return undefined;
}

/**
 * Returns the directory that should be remembered after a native file/folder pick.
 * For files, `.hdxproj` project bundles, or `.d` acquisition bundles, remembers the parent directory.
 */
export function rememberedDirForSelection(paths: string[], directory: boolean): string | undefined {
  const first = paths[0];
  if (!first) return undefined;
  if (directory && !/\.(?:hdxproj|d)$/i.test(first)) {
    return first;
  }
  return dirname(first);
}
