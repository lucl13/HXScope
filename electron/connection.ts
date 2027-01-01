import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { createHash, randomBytes, randomInt, randomUUID } from 'node:crypto';
import { createReadStream, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { request } from 'node:http';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { Readable } from 'node:stream';
import type { ReadableStream as NodeStream } from 'node:stream/web';
import { setTimeout as sleep } from 'node:timers/promises';

import { prepareRuntime, runtimeFor, systemTool } from './runtime';
import type { Target } from './target';

type Paths = { resources: string; cache: string; python: string; source?: string; demo: string };

const windows = process.platform === 'win32';

export function bundledPython(resources: string) {
  return join(resources, windows ? 'python/python.exe' : 'python/bin/python3.12');
}

function launchSSH(resources: string, args: string[]) {
  const helper = windows ? 'python/askpass.exe' : process.platform === 'linux' ? 'askpass-linux' : 'askpass';
  return spawn(systemTool('ssh'), args, {
    windowsHide: true,
    env: { ...process.env, DISPLAY: process.env.DISPLAY || ':0', SSH_ASKPASS: join(resources, helper), SSH_ASKPASS_REQUIRE: 'force' },
  });
}

export function startLocalPython(paths: Paths) {
  const args = ['-I', '-B', '-X', 'utf8', '-u', join(paths.resources, 'server.py'), '--local'];
  if (paths.source) args.push(paths.source);
  return spawn(paths.python, args, { cwd: homedir(), windowsHide: true });
}

function checkPort(port: number) {
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Use a port from 1 to 65535.');
}

function quote(value: string) {
  return "'" + value.replaceAll("'", "'\\''") + "'";
}

const loader = 'import sys,json;exec(json.loads(sys.stdin.readline()))';

function automaticCommand(resources: string) {
  const script = readFileSync(join(resources, 'bootstrap.sh'), 'utf8').replace(/\r\n/g, '\n');
  return 'exec /bin/sh -c ' + quote(script) + ' hxscope ' + quote(loader);
}

export function remoteFiles(paths: Paths, platform: string) {
  const base = paths.source || join(paths.resources, windows ? 'python/Lib/site-packages' : 'python/lib/python3.12/site-packages');
  const source = join(base, 'hxscope');
  const files: Record<string, string> = { 'server.py': readFileSync(join(paths.resources, 'server.py'), 'utf8').replace(/\r\n/g, '\n') };
  for (const name of readdirSync(source, { recursive: true, encoding: 'utf8' }).sort()) {
    if (name.endsWith('.py') || (name.startsWith('_skills') && name.endsWith('.md'))) files['hxscope/' + name.replaceAll('\\', '/')] = readFileSync(join(source, name), 'utf8').replace(/\r\n/g, '\n');
  }
  if (!['Linux-x86_64', 'Linux-aarch64', 'Darwin-arm64'].includes(platform)) throw new Error('Unsupported native server platform.');
  const library = '_native/' + platform + (platform === 'Darwin-arm64' ? '.dylib' : '.so');
  if (existsSync(join(source, library))) {
    files['hxscope/' + library] = readFileSync(join(source, library)).toString('base64');
    files['hxscope/NATIVE_NOTICE.txt'] = readFileSync(join(source, 'NATIVE_NOTICE.txt'), 'utf8');
  }
  const version = createHash('sha256').update(JSON.stringify(files)).digest('hex').slice(0, 24);
  return { files, version };
}

export function sshArgs(target: Extract<Target, {mode: 'ssh'}>, socket: string, port: number, resources = join(__dirname, '..'), timeout = 15) {
  if (!/^(?:[\w.][\w.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(target.host)) {
    throw new Error('Enter an SSH alias, hostname or user@host.');
  }
  checkPort(port);
  const args = ['-T', '-a', '-x', ...(windows ? [] : ['-S', 'none', '-o', 'ControlMaster=no']),
    '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=' + timeout,
    '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
    '-o', 'PermitLocalCommand=no', '-o', 'RemoteCommand=none',
    '-L', socket + ':127.0.0.1:' + port];
  if (process.env.HXSCOPE_SSH_CONFIG) args.push('-F', process.env.HXSCOPE_SSH_CONFIG);
  if (target.sshPort !== undefined) {
    checkPort(target.sshPort);
    args.push('-p', String(target.sshPort));
  }
  if (target.backend === 'attach') return [...args, '-N', '--', target.host];
  if (target.backend === 'auto') return [...args, '--', target.host, automaticCommand(resources)];
  const python = target.python.trim() || 'python3';
  if (!/^(?:\/|~\/|[\w.])[^`\r\n\0]*$/.test(python)) throw new Error('Enter a Python executable path.');
  const exe = python.startsWith('~/') ? '"$HOME"/' + quote(python.slice(2)) : quote(python);
  return [...args, '--', target.host, 'exec ' + exe + ' -B -u -c ' + quote(loader)];
}

export class Connection {
  readonly id = randomUUID();
  private readonly dir = mkdtempSync(join(windows ? tmpdir() : '/tmp', 'hxscope-'));
  private readonly socket = windows ? undefined : join(this.dir, 'api');
  private localPort = 0;
  private get forward() {
    return this.socket ?? '127.0.0.1:' + this.localPort;
  }
  private token = randomBytes(32).toString('hex');
  private child?: ChildProcessWithoutNullStreams;
  private diagnostics = '';
  private stopped = false;
  private readonly abort = new AbortController();
  private heartbeat?: NodeJS.Timeout;
  private repairing = false;
  private resume?: () => void;
  private remotePort = 0;
  private resources = '';
  project?: string;
  backendId?: string;
  private paths?: Paths;
  private ready = false;
  private progress?: (message: string, summary?: unknown) => void;

  constructor(readonly target: Target, private onLost: (message: string) => void, private readonly timeout = 15) {}

  async start(paths: Paths, warm?: ChildProcessWithoutNullStreams, progress?: (message: string, summary?: unknown) => void) {
    this.paths = paths;
    const t = this.target;
    const remote = t.mode === 'ssh';
    const attach = remote && t.backend === 'attach';
    const auto = remote && t.backend === 'auto';
    const port = attach ? t.port : randomInt(30000, 60000);
    this.remotePort = port;
    this.resources = paths.resources;
    this.progress = progress;
    const script = join(paths.resources, 'server.py');
    if (windows && remote) this.localPort = randomInt(30000, 60000);
    const child = this.child = remote
      ? launchSSH(paths.resources, sshArgs(t, this.forward, port, paths.resources, this.timeout))
      : warm ?? startLocalPython(paths);

    child.stderr.on('data', chunk => { this.diagnostics = (this.diagnostics + chunk).slice(-1800); });
    child.stdin.on('error', () => {});
    child.once('error', e => {
      this.diagnostics = remote && (e as NodeJS.ErrnoException).code === 'ENOENT'
        ? 'OpenSSH Client is missing. Install it to use Remote SSH.' : e.message;
    });
    child.once('close', () => {
      if (!this.stopped && this.child === child) {
        if (!this.ready && this.repairing) this.stop();
        else this.lost();
      }
    });
    let waiting = remote ? !attach : windows;
    const send = (data: unknown) => child.stdin.write(JSON.stringify(data) + '\n');
    const configure = () => send({
      token: this.token, port: remote ? port : 0, socket: remote ? undefined : this.socket,
      source: remote && !auto ? t.source.trim() : undefined,
      demo: !remote && t.demo ? paths.demo : undefined,
    });
    if (remote && !attach) {
      let bundle: ReturnType<typeof remoteFiles> | undefined;
      const lines = createInterface({ input: child.stdout });
      let runtime: ReturnType<typeof runtimeFor> | undefined;
      let phase = auto ? 'platform' : 'server';
      const fail = (error: Error) => {
        this.diagnostics = error.message;
        this.stop();
      };
      lines.on('line', async line => {
        if (this.stopped || !waiting) return;
        if (phase === 'server' && line === 'HXSCOPE_LISTENING') {
          waiting = false;
          lines.close();
          child.stdout.resume();
        } else if (auto && phase === 'platform' && line.startsWith('HXSCOPE_PLATFORM ')) {
          try {
            runtime = runtimeFor(paths.resources, line.slice('HXSCOPE_PLATFORM '.length));
            bundle = remoteFiles(paths, runtime.platform);
            phase = 'runtime';
            child.stdin.write(runtime.version + '\n');
          } catch (e) { fail(e as Error); }
        } else if (phase === 'runtime' && runtime && line === 'HXSCOPE_RUNTIME') {
          phase = 'prepare';
          let prepared;
          try {
            const resources = paths.source ? join(paths.resources, 'build/stage') : paths.resources;
            prepared = await prepareRuntime(runtime, resources, this.dir, paths.cache, this.abort.signal, progress);
          } catch (e) {
            if (!this.stopped) fail(e as Error);
            return;
          }
          if (this.stopped) return;
          phase = 'upload';
          const { archive, size, digest } = prepared;
          child.stdin.write(digest + ' ' + size + '\n');
          const stream = createReadStream(archive);
          let percent = -1;
          stream.on('data', () => {
            const next = Math.floor(100 * stream.bytesRead / size);
            if (next !== percent && !this.stopped) progress?.('Sending HXScope… ' + next + '%');
            percent = next;
          });
          child.once('close', () => stream.destroy());
          stream.on('error', fail).pipe(child.stdin, { end: false });
        } else if (phase === 'upload' && line === 'HXSCOPE_UNPACK') {
          progress?.('Installing HXScope…');
        } else if (bundle && ['runtime', 'upload'].includes(phase) && line === 'HXSCOPE_PYTHON') {
          phase = 'source';
          send(readFileSync(join(paths.resources, 'remote.py'), 'utf8'));
          send({ version: bundle.version, names: Object.keys(bundle.files) });
        } else if (bundle && phase === 'source' && line === 'HXSCOPE_SOURCE') {
          progress?.('Preparing HXScope…');
          send(bundle.files);
        } else if (bundle && phase === 'source' && line === 'HXSCOPE_READY') {
          phase = 'server';
          progress?.('Starting HXScope…');
          configure();
        }
      });
      if (!auto) {
        send(readFileSync(script, 'utf8'));
        configure();
      }
    } else if (windows && !remote) {
      const lines = createInterface({ input: child.stdout });
      lines.on('line', line => {
        const match = /^HXSCOPE_LOCAL (\d+)$/.exec(line);
        if (!match) return;
        this.localPort = Number(match[1]);
        waiting = false;
        lines.close();
        child.stdout.resume();
      });
      configure();
    } else {
      child.stdout.resume();
      if (!attach) configure();
    }
    const deadline = Date.now() + (auto ? 600000 : remote ? 120000 : 90000);
    while (!this.stopped && Date.now() < deadline) {
      if (!waiting && await this.healthy() && !this.stopped) {
        this.ready = true;
        this.monitor();
        return;
      }
      if (remote && !waiting && /open failed: (?:connect failed|administratively prohibited)/i.test(this.diagnostics)) break;
      await sleep(waiting ? 100 : remote ? 350 : 40);
    }
    throw new Error(this.failure());
  }

  private failure() {
    if (this.heartbeat && this.target.mode === 'ssh') {
      return 'Lost the HXScope connection to ' + this.target.host + '. Check the server and reconnect.';
    }
    const summary = this.target.mode === 'ssh'
      ? this.target.backend === 'attach' ? 'Check the SSH connection and the running HXScope port.'
        : 'Could not connect to ' + this.target.host + '.'
      : 'The local HXScope backend stopped.';
    return summary + '\n' + this.diagnostics.trim();
  }

  private async healthy() {
    try {
      const res = await this.api('/api/health', undefined, 3500);
      const info = await res.json();
      if (res.ok && typeof info.backend_id === 'string') this.backendId = info.backend_id;
      return res.ok && info.status === 'ok' && typeof info.project_loaded === 'boolean' && !!info.version;
    } catch { return false; }
  }

  private lost() {
    if (this.stopped || this.repairing) return;
    if (!this.ready || this.target.mode !== 'ssh') {
      this.onLost(this.failure());
      return;
    }
    this.repairing = true;
    clearTimeout(this.heartbeat);
    void this.reconnect().catch(() => {
      if (!this.stopped || !this.ready) this.onLost(this.failure());
    });
  }

  retry() {
    this.resume?.();
  }

  private async reconnect() {
    const t = this.target;
    if (t.mode !== 'ssh') return;
    const args = sshArgs({ ...t, backend: 'attach' }, this.forward, this.remotePort, this.resources, this.timeout);
    let refused = 0;
    for (let attempt = 1; !this.stopped; attempt++) {
      this.progress?.('Reconnecting to ' + t.host + '… (' + attempt + ')');
      const previous = this.child;
      this.child = undefined;
      previous?.kill();
      await sleep(Math.min(1000 * 2 ** (attempt - 1), 15000), undefined, { signal: this.abort.signal });
      if (this.stopped) return;
      if (this.socket) rmSync(this.socket, { force: true });
      const child = this.child = launchSSH(this.resources, args);
      child.stdout.resume();
      this.diagnostics = '';
      child.stderr.on('data', chunk => { this.diagnostics = (this.diagnostics + chunk).slice(-1800); });
      child.on('error', e => { this.diagnostics = e.message; });
      let closed = false;
      child.once('close', () => {
        closed = true;
        if (this.child === child) this.lost();
      });
      const until = Date.now() + 45000;
      while (!closed && !this.stopped && Date.now() < until) {
        if (await this.healthy() && !closed && !this.stopped) {
          let summary;
          try {
            const response = await this.api('/api/project', undefined, 30000);
            if (!response.ok) throw new Error('Cannot reload the SSH project.');
            summary = await response.json();
          } catch {
            if (closed || this.stopped) break;
            await sleep(500);
            continue;
          }
          if (closed || this.stopped) break;
          this.project = summary.project_dir ?? undefined;
          this.repairing = false;
          this.progress?.('', summary);
          this.monitor();
          return;
        }
        if (/open failed: (?:connect failed|administratively prohibited)/i.test(this.diagnostics)) break;
        await sleep(350);
      }
      if (this.stopped) return;
      refused = /connect failed: .*?(?:connection refused|connect call failed|ECONNREFUSED)/i.test(this.diagnostics) ? refused + 1 : 0;
      if (refused >= 3 && t.backend === 'auto' && this.paths) {
        child.kill();
        if (this.socket) rmSync(this.socket, { force: true });
        this.ready = false;
        this.diagnostics = '';
        this.token = randomBytes(32).toString('hex');
        this.progress?.('Reconnecting to ' + t.host + '… Restarting server');
        await this.start(this.paths, undefined, this.progress);
        if (this.project) {
          const result = await this.api('/api/project/open', new Request('http://localhost/', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_dir: this.project }),
          }), 300000);
          await result.body?.cancel();
          if (!result.ok) throw new Error('Cannot reopen the previous project.');
        }
        this.repairing = false;
        this.progress?.('Session restored');
        return;
      }
      if (attempt >= 12 || /Permission denied|Host key verification failed/i.test(this.diagnostics)) {
        child.kill();
        this.progress?.('Connection interrupted. Retry to resume the session.');
        await new Promise<void>(resolve => { this.resume = resolve; });
        this.resume = undefined;
        attempt = 0;
      }
    }
  }

  private monitor(failures = 0) {
    if (this.stopped) return;
    this.heartbeat = setTimeout(async () => {
      const count = await this.healthy() ? 0 : failures + 1;
      if (this.stopped || this.repairing) return;
      if (count >= 3) this.lost();
      else this.monitor(count);
    }, 15000);
  }

  api(path: string, input?: Request, timeout = 0): Promise<Response> {
    if (this.stopped) return Promise.reject(new Error('Disconnected'));
    const headers: Record<string, string> = {};
    if (this.target.mode !== 'ssh' || this.target.backend !== 'attach') headers['x-hxscope-session'] = this.token;
    const type = input?.headers.get('content-type');
    if (type) headers['content-type'] = type;
    const project = input?.headers.get('x-hxscope-project');
    if (project) headers['x-hxscope-project'] = project;
    return new Promise((resolve, reject) => {
      const endpoint = this.socket ? { socketPath: this.socket } : { host: '127.0.0.1', port: this.localPort };
      const req = request({ ...endpoint, path, method: input?.method, headers, agent: false }, res => {
        const status = res.statusCode ?? 502;
        const empty = [204, 205, 304].includes(status) || input?.method === 'HEAD';
        if (empty) res.resume();
        resolve(new Response(empty ? null : Readable.toWeb(res) as ReadableStream, {
          status, headers: {
            'Content-Type': res.headers['content-type'] || 'application/json',
            'Content-Disposition': res.headers['content-disposition'] || 'inline',
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
          },
        }));
      });
      req.on('error', reject);
      if (timeout) req.setTimeout(timeout, () => req.destroy(new Error('Backend timeout')));
      if (input?.body) Readable.fromWeb(input.body as NodeStream).on('error', e => req.destroy(e)).pipe(req);
      else req.end();
    });
  }

  stop() {
    if (this.stopped) return;
    const shutdown = this.ready && !this.repairing && this.target.mode === 'ssh' && this.target.backend !== 'attach'
      ? this.api('/_disconnect', new Request('http://localhost/', { method: 'POST' }), 1200).catch(() => null)
      : undefined;
    this.stopped = true;
    this.resume?.();
    this.abort.abort();
    clearTimeout(this.heartbeat);
    const child = this.child;
    const cleanup = () => {
      if (child) {
        child.stdin.end();
        if (this.target.mode === 'ssh') child.kill();
        setTimeout(() => child.kill('SIGKILL'), 4000).unref();
      }
      try { rmSync(this.dir, { recursive: true, force: true, maxRetries: 3 }); }
      catch { /* A cancelled transfer can still hold the archive open. */ }
    };
    if (shutdown) return shutdown.then(cleanup);
    cleanup();
  }
}
