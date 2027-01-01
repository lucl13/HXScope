import { stageNative } from './stage-native.mjs';
import { packager } from '@electron/packager';
import { Resvg } from '@resvg/resvg-js';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { version } = require('./package.json');
const electronVersion = require('electron/package.json').version;
const run = (program, ...args) => execFileSync(program, args, { stdio: 'inherit' });
if (process.platform !== 'darwin' || process.arch !== 'arm64') throw Error('Build on an Apple Silicon Mac.');

function artifact(name, url, hash) {
  const file = 'build/' + name;
  if (!existsSync(file)) run('curl', '-fL', '--retry', '3', url, '-o', file);
  if (createHash('sha256').update(readFileSync(file)).digest('hex') !== hash) {
    throw Error('Checksum mismatch for ' + file);
  }
  return file;
}

mkdirSync('build', { recursive: true });
const archive = artifact('py.tar.gz',
  'https://github.com/astral-sh/python-build-standalone/releases/download/20251209/cpython-3.12.12%2B20251209-aarch64-apple-darwin-install_only_stripped.tar.gz',
  '7e162bf77f6c2ecd7602960162c1b867eb61ac348863546e66db632b5731a5ea');
const zip = 'electron-v' + electronVersion + '-darwin-arm64.zip';
artifact(zip, 'https://github.com/electron/electron/releases/download/v' + electronVersion + '/' + zip,
  require('electron/checksums.json')[zip]);

const stage = 'build/stage';
rmSync(stage, { recursive: true, force: true });
mkdirSync(stage + '/app', { recursive: true });
run('tar', 'xzf', archive, '-C', stage);
const python = stage + '/python/bin/python3.12';
const packages = stage + '/python/lib/python3.12/site-packages';
run('uv', 'pip', 'install', '--python', python, '--target', packages, '--only-binary=:all:', '--link-mode', 'copy',
  '-r', 'requirements-macos.txt');
cpSync('../backend/hxscope', packages + '/hxscope', {
  recursive: true, filter: path => !/__pycache__|_native|_frontend_dist|libbaf2sql_c\.so|baf2sql_c\.dll/.test(path),
});
stageNative(packages, 'darwin');
cpSync('../.agents/skills/hxscope-auto-qc', packages + '/hxscope/_skills/hxscope-auto-qc', { recursive: true });
// Keep startup bytecode and the analyzed demo inside the signed bundle.
run(python, '-I', '-c', `
import sys, uvicorn
from hxscope.api.app import app
from hxscope.io.ms_reader import _ms_vocabulary
from hxscope.demo import create_demo_project
_ms_vocabulary()
create_demo_project(sys.argv[1])
`, stage + '/Demo.hdxproj');
cpSync('dist', stage + '/app/dist', { recursive: true });
cpSync('../frontend/dist', stage + '/app/ui', { recursive: true });
writeFileSync(stage + '/app/package.json', JSON.stringify({ name: 'HXScope', version, main: 'dist/main.js' }));

const svg = readFileSync('../site/public/favicon.svg', 'utf8');
const icons = stage + '/HXScope.iconset';
mkdirSync(icons);
for (const size of [16, 32, 128, 256, 512]) {
  for (const scale of [1, 2]) {
    const image = new Resvg(svg, { fitTo: { mode: 'width', value: size * scale }, font: { defaultFontFamily: 'Arial' } });
    const name = 'icon_' + size + 'x' + size + (scale === 2 ? '@2x' : '') + '.png';
    writeFileSync(icons + '/' + name, image.render().asPng());
  }
}
run('iconutil', '-c', 'icns', icons);
const [out] = await packager({
  dir: stage + '/app', out: stage + '/out', name: 'HXScope', appBundleId: 'org.hxscope.desktop',
  icon: stage + '/HXScope.icns', arch: 'arm64', platform: 'darwin', asar: true, prune: false,
  electronVersion, electronZipDir: resolve('build'), osxSign: false,
  extraResource: ['server.py', 'remote.py', 'bootstrap.sh', 'runtime-lock.json', 'requirements-macos.txt', 'askpass', '../LICENSE', stage + '/Demo.hdxproj'].map(item => resolve(item)),
});
const bundle = out + '/HXScope.app';
const resources = bundle + '/Contents/Resources';
// Packager's extraResource rewrites relative Python symlinks to build-machine paths.
cpSync(stage + '/python', resources + '/python', { recursive: true, verbatimSymlinks: true, preserveTimestamps: true });
renameSync(out + '/LICENSE', resources + '/LICENSE.electron');
renameSync(out + '/LICENSES.chromium.html', resources + '/LICENSES.chromium.html');
rmSync(out + '/version');
run('codesign', '--force', '--deep', '--sign', '-', bundle);
run('codesign', '--verify', '--deep', '--strict', bundle);
mkdirSync('release', { recursive: true });
symlinkSync('/Applications', out + '/Applications');
const dmg = 'release/HXScope-' + version + '-arm64.dmg';
run('hdiutil', 'create', '-ov', '-volname', 'HXScope', '-srcfolder', out, '-format', 'UDZO', dmg);
run('hdiutil', 'verify', dmg);
