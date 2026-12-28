import { createHash } from 'node:crypto';
import { open, rm } from 'node:fs/promises';
import { pipeline } from 'node:stream/promises';

export const releases = 'https://github.com/lucl13/HXScope/releases';
const feed = 'https://api.github.com/repos/lucl13/HXScope/releases?per_page=100';
const targets: Record<string, string> = {
  'darwin-arm64': 'arm64.dmg',
  'linux-x64': 'x86_64.AppImage',
  'win32-x64': 'x64-Setup.exe',
};

export type Update = {
  version: string;
  prerelease: boolean;
  name: string;
  url: string;
  size: number;
  digest: string;
};

type Release = {
  tag_name: string;
  draft: boolean;
  prerelease: boolean;
  assets: { name: string; size: number; state: string; digest?: string }[];
};

function newer(a: string, b: string) {
  const right = b.split('.').map(Number);
  const diff = a.split('.').map((n, i) => Number(n) - right[i]);
  return (diff.find(n => n !== 0) ?? 0) > 0;
}

export function selectUpdate(entries: Release[], current: string, platform: string): Update | undefined {
  const suffix = targets[platform];
  if (!suffix) throw Error('Unsupported platform');
  let result: Update | undefined;
  for (const entry of entries) {
    const version = /^(?:desktop-|v)(\d{1,8}\.\d{1,8}\.\d{1,8})$/.exec(entry.tag_name)?.[1];
    if (entry.draft || !version || !newer(version, result?.version ?? current)) continue;
    const name = 'HXScope-' + version + '-' + suffix;
    const asset = entry.assets.find(a => a.name === name && a.state === 'uploaded');
    if (!asset) continue;
    const digest = /^sha256:([0-9a-f]{64})$/.exec(asset.digest ?? '')?.[1];
    if (!digest || !Number.isSafeInteger(asset.size) || asset.size <= 0 || asset.size > 2 ** 31) {
      throw Error('Missing release integrity data');
    }
    const url = releases + '/download/' + entry.tag_name + '/' + name;
    result = { version, name, url, size: asset.size, digest, prerelease: entry.prerelease };
  }
  return result;
}

export async function latest(current: string) {
  const response = await fetch(feed, {
    headers: { 'User-Agent': 'HXScope/' + current }, redirect: 'error', signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw Error('Release check failed');
  return selectUpdate(await response.json() as Release[], current, process.platform + '-' + process.arch);
}

export async function download(update: Update, path: string, signal: AbortSignal, progress: (n: number) => void) {
  const response = await fetch(update.url, { signal: AbortSignal.any([signal, AbortSignal.timeout(1800000)]) });
  if (!response.ok || !response.body || !response.url.startsWith('https://')) throw Error('Download failed');
  const hash = createHash('sha256');
  let bytes = 0;
  let last = 0;
  async function* chunks() {
    const reader = response.body!.getReader();
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.length;
        if (bytes > update.size) throw Error('Unexpected installer size');
        hash.update(value);
        yield value;
        const percent = Math.floor(100 * bytes / update.size);
        if (percent !== last) progress(last = percent);
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  }
  const file = await open(path, 'wx', 0o600);
  try {
    await pipeline(chunks(), file.createWriteStream(), { signal });
    if (bytes !== update.size || hash.digest('hex') !== update.digest) throw Error('Invalid installer');
  } catch (error) {
    await file.close();
    await rm(path, { force: true });
    throw error;
  }
}
