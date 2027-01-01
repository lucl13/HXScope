import { stageNative } from './stage-native.mjs';
import { packager } from '@electron/packager';
import { Resvg } from '@resvg/resvg-js';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, closeSync, cpSync, existsSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync, writeSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';

const require = createRequire(import.meta.url);
const { version } = require('./package.json');
const electronVersion = require('electron/package.json').version;
const platform = process.argv[2];
const windows = platform === 'win32';
if (!windows && platform !== 'linux') throw Error('Expected linux or win32');
const stage = resolve('build', platform + '-x64');
const release = resolve('release');
const run = (program, ...args) => execFileSync(program, args, { stdio: 'inherit' });

function artifact(name, url, digest) {
  const file = resolve('build', name);
  if (!existsSync(file)) {
    run('curl', '-fsSL', '--retry', '3', '-H', 'Accept: application/octet-stream', url, '-o', file + '.tmp');
    verify(file + '.tmp');
    renameSync(file + '.tmp', file);
  } else verify(file);
  return file;

  function verify(path) {
    if (createHash('sha256').update(readFileSync(path)).digest('hex') !== digest) {
      throw Error('Checksum mismatch for ' + path);
    }
  }
}

function icon(size) {
  const svg = readFileSync('../site/public/favicon.svg', 'utf8');
  return new Resvg(svg, { fitTo: { mode: 'width', value: size }, font: { defaultFontFamily: 'Arial' } }).render().asPng();
}

function appImage(out) {
  const runtime = artifact('runtime-x86_64',
    'https://api.github.com/repos/AppImage/type2-runtime/releases/assets/657374641',
    '617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46');
  writeFileSync(join(out, 'hxscope.png'), icon(256));
  symlinkSync('hxscope.png', join(out, '.DirIcon'));
  writeFileSync(join(out, 'hxscope.desktop'), `[Desktop Entry]
Type=Application
Name=HXScope
Comment=HX-MS analysis and review
Exec=HXScope
Icon=hxscope
Terminal=false
Categories=Science;Biology;
`);
  writeFileSync(join(out, 'AppRun'), `#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec "$PWD/HXScope" "$@"
`, { mode: 0o755 });
  const file = join(release, 'HXScope-' + version + '-x86_64.AppImage');
  const header = readFileSync(runtime);
  run('mksquashfs', out, file + '.tmp', '-noappend', '-all-root', '-no-xattrs', '-no-progress',
    '-comp', 'zstd', '-b', '1M', '-offset', String(header.length));
  const fd = openSync(file + '.tmp', 'r+');
  try { writeSync(fd, header, 0, header.length, 0); } finally { closeSync(fd); }
  chmodSync(file + '.tmp', 0o755);
  renameSync(file + '.tmp', file);
  console.log(file);
}

function windowsIcon() {
  const sizes = [16, 32, 48, 64, 128, 256];
  const header = Buffer.alloc(6 + sizes.length * 16);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(sizes.length, 4);
  let offset = header.length;
  const images = sizes.map((size, index) => {
    const png = icon(size);
    const pos = 6 + 16 * index;
    header[pos] = header[pos + 1] = size % 256;
    header.writeUInt16LE(1, pos + 4);
    header.writeUInt16LE(32, pos + 6);
    header.writeUInt32LE(png.length, pos + 8);
    header.writeUInt32LE(offset, pos + 12);
    offset += png.length;
    return png;
  });
  const path = join(stage, 'HXScope.ico');
  writeFileSync(path, Buffer.concat([header, ...images]));
  return path;
}

function installer(out, resources, ico) {
  // Use pip's relocatable console launcher so OpenSSH can invoke askpass without a shell.
  run('uv', 'run', '--no-project', '--python', '3.12', 'python', '-I', '-c', String.raw`
from pathlib import Path
import io, sys, zipfile
root = Path(sys.argv[1]) / 'python'
launcher = root / 'Lib/site-packages/pip/_vendor/distlib/t64.exe'
exe = root / 'askpass.exe'
archive = io.BytesIO()
with zipfile.ZipFile(archive, 'w') as z:
    z.write('askpass.py', '__main__.py')
exe.write_bytes(launcher.read_bytes() + b'#!<launcher_dir>\\python.exe -I -B\n' + archive.getvalue())
`, resources);
  const manifest = join(stage, 'remove.nsh');
  const lines = [];
  function scan(dir) {
    for (const entry of readdirSync(join(out, dir), { withFileTypes: true })) {
      const name = join(dir, entry.name);
      if (entry.isDirectory()) scan(name);
      const path = name.replaceAll('/', '\\').replaceAll('$', '$$$$');
      lines.push((entry.isDirectory() ? 'RMDir' : 'Delete') + ' "$INSTDIR\\' + path + '"');
    }
  }
  scan('');
  writeFileSync(manifest, lines.join('\n') + '\n');
  const file = join(release, 'HXScope-' + version + '-x64-Setup.exe');
  const args = { SOURCE: out, OUTPUT: file + '.tmp', ICONFILE: ico, VERSION: version, MANIFEST: manifest };
  const flag = process.platform === 'win32' ? '/' : '-';
  run('makensis', flag + 'V2', ...Object.entries(args).map(([key, value]) => flag + 'D' + key + '=' + value), 'installer.nsi');
  renameSync(file + '.tmp', file);
  console.log(file);
}

mkdirSync(release, { recursive: true });
rmSync(stage, { recursive: true, force: true });
const app = join(stage, 'app');
mkdirSync(app, { recursive: true });
const zip = 'electron-v' + electronVersion + '-' + platform + '-x64.zip';
artifact(zip, 'https://github.com/electron/electron/releases/download/v' + electronVersion + '/' + zip,
  require('electron/checksums.json')[zip]);
const [url, hash] = windows ? [
  'https://github.com/astral-sh/python-build-standalone/releases/download/20251209/cpython-3.12.12%2B20251209-x86_64-pc-windows-msvc-install_only_stripped.tar.gz',
  '9ca7b9ab3d2a923504c1e5d36ab4e83ffb328269fd3e1407d71d42c9ea2278d2',
] : Object.entries(require('./runtime-lock.json')['Linux-x86_64']).find(([name]) => name.endsWith('.tar.gz'));
const archive = artifact(windows ? 'py-win.tar.gz' : 'py-linux.tar.gz', url, hash);
const ico = windows ? windowsIcon() : undefined;
cpSync('dist', join(app, 'dist'), { recursive: true });
cpSync('../frontend/dist', join(app, 'ui'), { recursive: true });
writeFileSync(join(app, 'package.json'), JSON.stringify({ name: 'HXScope', version, main: 'dist/main.js' }));
const [out] = await packager({
  dir: app, out: join(stage, 'out'), name: 'HXScope', arch: 'x64', platform, icon: ico, asar: true, prune: false,
  electronVersion, electronZipDir: resolve('build'),
});
const resources = join(out, 'resources');
for (const file of ['server.py', 'remote.py', 'bootstrap.sh', 'runtime-lock.json', 'requirements-macos.txt', ...(windows ? [] : ['askpass-linux', 'askpass.py'])]) {
  cpSync(file, join(resources, file));
}
cpSync('../LICENSE', join(resources, 'LICENSE'));
run('tar', '-xzf', archive, '-C', resources);
const packages = join(resources, windows ? 'python/Lib/site-packages' : 'python/lib/python3.12/site-packages');
run('uv', 'pip', 'install', '--python-version', '3.12', '--python-platform', windows ? 'x86_64-pc-windows-msvc' : 'x86_64-manylinux_2_17',
  '--target', packages, '--only-binary=:all:', '--link-mode', 'copy', '-r', windows ? 'requirements-windows.txt' : 'requirements-linux.txt');
// uv's command wrappers refer to the build host. Only Python imports are used.
for (const name of ['bin', 'Scripts', '.lock']) rmSync(join(packages, name), { recursive: true, force: true });
cpSync('../backend/hxscope', join(packages, 'hxscope'), {
  recursive: true, filter: path => !/__pycache__|_native|_frontend_dist|libbaf2sql_c\.so|baf2sql_c\.dll/.test(path),
});
stageNative(packages, platform);
cpSync('../.agents/skills/hxscope-auto-qc', packages + '/hxscope/_skills/hxscope-auto-qc', { recursive: true });
const demo = join(resources, 'Demo.hdxproj');
const generate = 'import sys;sys.path.insert(0,sys.argv[1]);from hxscope.demo import create_demo_project;create_demo_project(sys.argv[2])';
if (process.platform === platform && process.arch === 'x64') {
  run(join(resources, windows ? 'python/python.exe' : 'python/bin/python3.12'), '-I', '-B', '-c', generate, packages, demo);
} else {
  run('uv', 'run', '--no-project', '--python', '3.12', '--with-requirements', 'requirements-macos.txt',
    'python', '-I', '-B', '-c', generate, resolve('../backend'), demo);
}
if (windows) installer(out, resources, ico);
else appImage(out);
