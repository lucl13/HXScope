import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream, readFileSync } from 'node:fs';
import { mkdir, readdir, rename, rm, stat } from 'node:fs/promises';
import { basename, join } from 'node:path';
import { promisify } from 'node:util';

const run = promisify(execFile);
export function systemTool(tool: 'ssh' | 'tar' | 'curl') {
  if (process.platform !== 'win32') return '/usr/bin/' + tool;
  return join(process.env.SystemRoot || 'C:\\Windows', 'System32', tool === 'ssh' ? 'OpenSSH' : '', tool + '.exe');
}

type Files = Record<string, string>;

async function sha256(file: string) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
}

export function runtimeFor(resources: string, platform: string) {
  const locks: Record<string, Files> = JSON.parse(readFileSync(join(resources, 'runtime-lock.json'), 'utf8'));
  const mac = platform === 'Darwin-arm64';
  if (!Object.hasOwn(locks, platform)) {
    throw new Error('Unsupported server: ' + platform + '. Use Advanced SSH settings.');
  }
  const files = locks[platform];
  const spec = mac ? readFileSync(join(resources, 'requirements-macos.txt'), 'utf8') : JSON.stringify(files);
  const version = createHash('sha256').update('cp312-20251209-' + platform + spec).digest('hex').slice(0, 24);
  return { version, files, mac, platform, keep: new Set(Object.values(locks).flatMap(Object.values)) };
}

export async function prepareRuntime(
  runtime: ReturnType<typeof runtimeFor>, resources: string, dir: string, cache: string,
  signal: AbortSignal, progress?: (message: string) => void,
) {
  const archive = join(dir, 'runtime.tar');
  const options = { signal, windowsHide: true, env: { ...process.env, COPYFILE_DISABLE: '1' } };
  if ((runtime.mac && process.platform === 'darwin' && process.arch === 'arm64') ||
      (runtime.platform === 'Linux-x86_64' && process.platform === 'linux' && process.arch === 'x64')) {
    progress?.('Preparing the server runtime…');
    await run(systemTool('tar'), ['-czf', archive, '--exclude=__pycache__', '--exclude=hxscope',
      '-C', resources, 'python'], options);
  } else {
    await mkdir(cache, { recursive: true, mode: 0o700 });
    for (const entry of await readdir(cache, { withFileTypes: true })) {
      if (!entry.isDirectory() || !/^[a-f0-9]{64}$/.test(entry.name) || runtime.keep.has(entry.name)) continue;
      const path = join(cache, entry.name);
      const info = await stat(path).catch(() => null);
      if (info && Date.now() - info.mtimeMs > 30 * 86400000) {
        await rm(path, { recursive: true, force: true }).catch(() => undefined);
      }
    }
    const queue = Object.entries(runtime.files);
    const total = queue.length;
    const files: string[] = [];
    const worker = async () => {
      while (queue.length) {
        signal.throwIfAborted();
        const [url, digest] = queue.pop()!;
        const name = url.endsWith('.tar.gz') ? 'cpython.tar.gz' : basename(url);
        const file = join(cache, digest, name);
        if (await sha256(file).catch(() => '') !== digest) {
          const temp = join(dir, digest);
          await run(systemTool('curl'), ['-q', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
            '--connect-timeout', '20', '--retry', '2', '--output', temp, url], { signal, windowsHide: true });
          if (await sha256(temp) !== digest) throw new Error('Checksum mismatch for ' + name);
          await mkdir(join(cache, digest), { recursive: true, mode: 0o700 });
          await rename(temp, file);
        }
        files.push(digest + '/' + name);
        progress?.('Preparing server files… ' + files.length + '/' + total);
      }
    };
    progress?.('Preparing server files…');
    await Promise.all(Array.from({ length: 4 }, worker));
    await run(systemTool('tar'), ['-cf', archive, '-C', cache, ...files], options);
  }
  return { archive, size: (await stat(archive)).size, digest: await sha256(archive) };
}
