export const alreadyOpen = 'Switched to the existing project window.';

export type Remote = {
  mode: 'ssh';
  host: string;
  sshPort?: number;
  backend: 'auto' | 'custom' | 'attach';
  port: number;
  python: string;
  source: string;
};

export type Target = { mode: 'local'; demo: boolean } | Remote;

export type DesktopSession = { dropping?: boolean; target?: Target; id?: string; error?: string; restored?: boolean; summary?: unknown };

export function parseAddress(input: string) {
  const match = /^(?:ssh\s+(?:-p\s*(\d+)\s+)?)?([^\s:]+)(?::(\d+))?$/.exec(input.trim());
  if (!match || (match[1] && match[3])) throw new Error('Enter an SSH alias or user@host.');
  return { host: match[2], sshPort: match[1] || match[3] ? Number(match[1] || match[3]) : undefined };
}

export function targetKey(t: Target) {
  return t.mode === 'local' ? 'local' : JSON.stringify([
    t.host, t.sshPort, t.backend, t.backend === 'attach' ? t.port : null,
    t.backend === 'custom' ? [t.python, t.source] : null,
  ]);
}

export function projectParts(path: string) {
  const windows = /^(?:[a-z]:[\\/]|\\\\)/i.test(path);
  const split = Math.max(path.lastIndexOf('/'), windows ? path.lastIndexOf('\\') : -1);
  const root = windows && split === 2 ? 3 : 1;
  return {
    absolute: windows || path.startsWith('/'),
    name: path.slice(split + 1).replace(/\.hdxproj$/i, ''),
    parent: path.slice(0, Math.max(root, split)),
  };
}

export type UpdateState =
  | { phase: 'idle' | 'checking' | 'current' | 'ready' | 'installing' | 'error' }
  | { phase: 'available'; version: string; prerelease: boolean }
  | { phase: 'downloading'; percent: number };

export type UpdateAction = 'check' | 'update' | 'later' | 'releases';
