import { execFile, spawn } from 'node:child_process';
import { chmod, lstat, mkdir, mkdtemp, realpath, rm, rmdir, unlink } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { promisify } from 'node:util';
import { download, type Update } from './updates';

const run = promisify(execFile);

export async function installPath() {
  if (process.platform === 'darwin') {
    const bundle = resolve(process.execPath, '../../..');
    if (!bundle.endsWith('.app') || bundle.startsWith('/Volumes/') || bundle.includes('/AppTranslocation/')) {
      throw Error('Move HXScope to Applications before updating.');
    }
    return bundle;
  }
  if (process.platform === 'linux') {
    const image = process.env.APPIMAGE;
    if (!image || !isAbsolute(image) || !/\.AppImage$/i.test(image)) throw Error('Run HXScope from its AppImage.');
    const path = await realpath(image);
    if (!(await lstat(path)).isFile() || !/\.AppImage$/i.test(path)) throw Error('Invalid AppImage');
    return path;
  }
  const dir = dirname(process.execPath);
  if (basename(process.execPath) !== 'HXScope.exe' || !(await lstat(join(dir, 'Uninstall.exe'))).isFile()) {
    throw Error('Run the installed copy of HXScope.');
  }
  return dir;
}

export async function extractMac(image: string, folder: string, version: string) {
  const mount = join(folder, 'mount');
  await mkdir(mount);
  await run('/usr/bin/hdiutil', ['attach', image, '-nobrowse', '-noautoopen', '-readonly', '-mountpoint', mount]);
  const staged = join(folder, 'HXScope.app');
  try {
    await run('/usr/bin/ditto', [join(mount, 'HXScope.app'), staged]);
  } finally {
    await run('/usr/bin/hdiutil', ['detach', mount]);
  }
  const plist = join(staged, 'Contents/Info.plist');
  for (const [key, value] of [['CFBundleIdentifier', 'org.hxscope.desktop'], ['CFBundleShortVersionString', version]]) {
    const { stdout } = await run('/usr/bin/plutil', ['-extract', key, 'raw', '-o', '-', plist]);
    if (stdout.trim() !== value) throw Error('Unexpected application bundle');
  }
  await run('/usr/bin/codesign', ['--verify', '--deep', '--strict', staged]);
  await rm(image);
  return staged;
}

// The helper waits until Electron has released the executable and its single-instance lock.
export const unixInstall = `
parent=$1 target=$2 staged=$3 folder=$4 platform=$5
while kill -0 "$parent" 2>/dev/null; do /bin/sleep 0.2; done
backup="$folder/previous"
launch() {
  if [ "$platform" = darwin ]; then
    /usr/bin/open -n "$target"
  else
    unset APPIMAGE APPDIR ARGV0 OWD
    "$target" </dev/null >/dev/null 2>&1 &
    pid=$!
    /bin/sleep 1
    kill -0 "$pid" 2>/dev/null || wait "$pid"
  fi
}
if /bin/mv "$target" "$backup"; then
  if [ -e "$staged" ] && /bin/mv "$staged" "$target" && launch; then
    /bin/rm -r "$backup"
    /bin/rmdir "$folder"
    exit 0
  fi
  if [ -e "$target" ]; then /bin/mv "$target" "$staged" || exit 1; fi
  /bin/mv "$backup" "$target" || exit 1
  if [ -e "$staged" ]; then /bin/rm -r "$staged"; fi
  /bin/rmdir "$folder"
fi
launch
`;

export async function cleanWindowsInstaller() {
  const name = process.env.HXSCOPE_UPDATE_FOLDER;
  delete process.env.HXSCOPE_UPDATE_FOLDER;
  if (process.platform !== 'win32' || !name || !/^\.hxscope-update-[a-zA-Z0-9]{6}$/.test(name)) return;
  const dir = join(await installPath(), name);
  if (!(await lstat(dir)).isDirectory()) return;
  for (let attempt = 0; attempt < 20; attempt++) {
    try {
      await unlink(join(dir, 'Setup.exe'));
      await rmdir(dir);
      return;
    } catch {
      await new Promise(resolve => setTimeout(resolve, 500));
    }
  }
}

export async function prepare(update: Update, signal: AbortSignal, progress: (n: number) => void) {
  const target = await installPath();
  const windows = process.platform === 'win32';
  const folder = await mkdtemp(join(windows ? target : dirname(target), '.hxscope-update-'));
  const file = join(folder, windows ? 'Setup.exe' : update.name);
  const discard = () => rm(folder, { recursive: true, force: true, maxRetries: 3 });
  try {
    await download(update, file, signal, progress);
    const staged = process.platform === 'darwin' ? await extractMac(file, folder, update.version) : file;
    if (process.platform === 'linux') await chmod(staged, 0o755);
    signal.throwIfAborted();
    const install = () => {
      const parent = String(process.pid);
      const options = { detached: true, stdio: 'ignore' as const, windowsHide: true, cwd: dirname(target) };
      const child = windows
        // NSIS requires /D last, without quotes even when the path contains spaces.
        ? spawn(file, ['/S', '/HXUPDATE=' + parent, '/D=' + target], {
            ...options, argv0: '"' + file + '"', windowsVerbatimArguments: true,
            env: { ...process.env, HXSCOPE_UPDATE_FOLDER: basename(folder) },
          })
        : spawn('/bin/sh', ['-c', unixInstall, 'hxscope', parent, target, staged, folder, process.platform], options);
      child.unref();
      return new Promise<void>((resolve, reject) => {
        child.once('spawn', () => resolve());
        child.once('error', reject);
      });
    };
    return { install, discard };
  } catch (error) {
    await discard();
    throw error;
  }
}
