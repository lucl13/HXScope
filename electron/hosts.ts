import { glob, readFile, realpath, stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

export async function sshAliases(config = process.env.HXSCOPE_SSH_CONFIG || join(homedir(), '.ssh/config')) {
  const aliases = new Set<string>();
  const visited = new Set<string>();
  const base = join(homedir(), '.ssh');

  async function read(file: string, depth: number) {
    if (depth > 16 || visited.size >= 256) return;
    const path = await realpath(file).catch(() => '');
    if (!path || visited.has(path)) return;
    visited.add(path);
    const info = await stat(path).catch(() => null);
    if (!info?.isFile() || info.size > 2 ** 20) return;
    const text = await readFile(path, 'utf8').catch(() => '');
    for (const line of text.split(/\r?\n/)) {
      const match = /^\s*(Host|Include)[\s=]+(.+)/i.exec(line);
      if (!match) continue;
      const tokens = match[2].match(/"[^"]*"|'[^']*'|[^\s#]+|#.*/g) ?? [];
      for (const token of tokens) {
        if (token.startsWith('#')) break;
        const name = token.replace(/^["']|["']$/g, '');
        if (match[1].toLowerCase() === 'host') {
          if (/^[\w][\w.-]*$/.test(name)) aliases.add(name);
          continue;
        }
        // Relative user includes always start at ~/.ssh, even when nested.
        const pattern = resolve(base, name.replace(/^~\//, homedir() + '/'));
        const paths: string[] = [];
        try {
          for await (const child of glob(pattern)) {
            paths.push(child);
            if (paths.length === 256) break;
          }
        } catch { continue; }
        for (const child of paths.sort()) await read(child, depth + 1);
      }
    }
  }
  await read(config, 0);
  return [...aliases];
}
