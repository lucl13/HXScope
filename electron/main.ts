import { app, BrowserWindow, dialog, ipcMain } from 'electron';
import * as fs from 'fs';
import * as http from 'http';
import * as net from 'net';
import * as path from 'path';
import { ChildProcess, spawn } from 'child_process';

let mainWindow: BrowserWindow | null = null;
let backendProc: ChildProcess | null = null;
let backendPort = 8765;

const DEV_URL = process.env.OPEN_HDE_DEV_URL;

function findFreePort(): Promise<number> {
  if (process.env.OPEN_HDE_PORT) {
    return Promise.resolve(parseInt(process.env.OPEN_HDE_PORT, 10));
  }
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 8765;
      srv.close(() => resolve(port));
    });
  });
}

function resolvePythonExecutable(): string {
  if (process.env.OPEN_HDE_PYTHON) {
    return process.env.OPEN_HDE_PYTHON;
  }
  const repoRoot = path.resolve(__dirname, '../..');
  const unixVenv = path.join(repoRoot, 'backend', '.venv', 'bin', 'python');
  const winVenv = path.join(repoRoot, 'backend', '.venv', 'Scripts', 'python.exe');
  if (fs.existsSync(unixVenv)) return unixVenv;
  if (fs.existsSync(winVenv)) return winVenv;
  return 'python3';
}

function waitForBackendReady(port: number, timeoutMs = 15000): Promise<void> {
  const start = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      const req = http.get(`http://127.0.0.1:${port}/api/health`, (res) => {
        res.resume();
        if (res.statusCode === 200) {
          resolve();
        } else if (Date.now() - start > timeoutMs) {
          reject(new Error(`Backend health returned ${res.statusCode}`));
        } else {
          setTimeout(poll, 200);
        }
      });
      req.on('error', () => {
        if (Date.now() - start > timeoutMs) {
          reject(new Error('Timed out waiting for OpenHDE Python backend'));
        } else {
          setTimeout(poll, 200);
        }
      });
    };
    poll();
  });
}

function startPythonBackend(port: number): void {
  const pythonBin = resolvePythonExecutable();
  const args = ['-m', 'open_hde.cli', 'serve', '--host', '127.0.0.1', '--port', String(port)];
  if (process.env.OPEN_HDE_PROJECT) {
    args.push('--project', process.env.OPEN_HDE_PROJECT);
  }
  backendProc = spawn(pythonBin, args, {
    stdio: 'inherit',
    env: { ...process.env, OPEN_HDE_PORT: String(port) },
  });
  backendProc.on('exit', (code) => {
    console.log(`Python backend exited with code ${code}`);
    backendProc = null;
  });
}

function registerIpcHandlers(): void {
  ipcMain.handle(
    'openhde:pick-files',
    async (
      _evt,
      options?: { title?: string; multiple?: boolean; extensions?: string[] },
    ): Promise<string[]> => {
      const properties: Array<'openFile' | 'multiSelections'> = ['openFile'];
      if (options?.multiple) properties.push('multiSelections');
      const filters =
        options?.extensions && options.extensions.length > 0
          ? [{ name: 'Matching Files', extensions: options.extensions }]
          : undefined;
      const result = await dialog.showOpenDialog({
        title: options?.title || 'Select Files',
        properties,
        filters,
      });
      return result.canceled ? [] : result.filePaths;
    },
  );

  ipcMain.handle(
    'openhde:pick-directory',
    async (_evt, options?: { title?: string }): Promise<string | null> => {
      const result = await dialog.showOpenDialog({
        title: options?.title || 'Select Directory',
        properties: ['openDirectory'],
      });
      return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0];
    },
  );
}

function createWindow(port: number): void {
  process.env.OPEN_HDE_PORT = String(port);
  mainWindow = new BrowserWindow({
    width: 1480,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    title: 'OpenHDE',
    backgroundColor: '#282c33',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  if (DEV_URL) {
    mainWindow.loadURL(DEV_URL);
  } else {
    mainWindow.loadURL(`http://127.0.0.1:${port}/`);
  }

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

app.whenReady().then(async () => {
  registerIpcHandlers();
  backendPort = await findFreePort();
  if (!process.env.OPEN_HDE_EXTERNAL_BACKEND) {
    startPythonBackend(backendPort);
    try {
      await waitForBackendReady(backendPort);
    } catch (err) {
      console.error(err);
    }
  }
  createWindow(backendPort);
});

app.on('window-all-closed', () => {
  if (backendProc) {
    backendProc.kill();
    backendProc = null;
  }
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
