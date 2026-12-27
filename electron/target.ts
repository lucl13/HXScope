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

export type DesktopSession = { target?: Target; id?: string; error?: string; restored?: boolean; summary?: unknown };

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
