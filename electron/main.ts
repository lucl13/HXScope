import { app, BrowserWindow } from 'electron';
import * as path from 'path';
import { spawn, ChildProcess } from 'child_process';

let mainWindow: BrowserWindow | null = null;
let backendProc: ChildProcess | null = null;

const BACKEND_PORT = process.env.OPEN_HDE_PORT || '8765';
const DEV_URL = process.env.OPEN_HDE_DEV_URL;

function startPythonBackend() {
  const pythonBin = process.env.OPEN_HDE_PYTHON || 'python3';
  backendProc = spawn(
    pythonBin,
    ['-m', 'open_hde.cli', 'serve', '--host', '127.0.0.1', '--port', BACKEND_PORT],
    { stdio: 'inherit' },
  );
  backendProc.on('exit', (code) => {
    console.log(`Python backend exited with code ${code}`);
    backendProc = null;
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    title: 'OpenHDE',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  if (DEV_URL) {
    mainWindow.loadURL(DEV_URL);
  } else {
    mainWindow.loadFile(path.join(__dirname, '../../frontend/dist/index.html'));
  }

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

app.whenReady().then(() => {
  if (!process.env.OPEN_HDE_EXTERNAL_BACKEND) {
    startPythonBackend();
  }
  createWindow();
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
