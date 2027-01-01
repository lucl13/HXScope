import { copyFileSync, mkdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

export function stageNative(packages, platform) {
  const files = ['Darwin-arm64.dylib', 'Linux-x86_64.so', 'Linux-aarch64.so'];
  if (platform === 'win32') files.push('Windows-AMD64.dll');
  const dest = join(packages, 'hxscope', '_native');
  mkdirSync(dest, { recursive: true });
  for (const file of files) {
    const path = join('../backend/hxscope/_native', file);
    if (!statSync(path, { throwIfNoEntry: false })?.size) {
      throw new Error('Missing native library ' + file + '. See backend/native/README.md.');
    }
    copyFileSync(path, join(dest, file));
  }
}
