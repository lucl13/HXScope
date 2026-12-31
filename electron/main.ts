import { applyPreferences, defaults, commands, type Command, type Patch } from './preferences';
import { UpdateController } from './update-controller';
import { cleanWindowsInstaller } from './install';
import { releases } from './updates';
import type { UpdateAction } from './target';
import { sshAliases } from './hosts';
import { app, BrowserWindow, dialog, Menu, MenuItem, protocol, session, shell } from 'electron';
import { existsSync, statSync, realpathSync, readFileSync, writeFileSync, renameSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { isAbsolute, join, normalize, posix, resolve } from 'node:path';
import { alreadyOpen, targetKey, type Target } from './target';
import { rememberedDirForSelection, resolveExistingDir } from './file-dialog';
import { restoreWindow, trackWindow } from './window-state';
import { bundledPython, Connection, startLocalPython } from './connection';

const home = 'hxscope://desktop/';
if (app.isPackaged && process.platform !== 'darwin') {
  if (!app.requestSingleInstanceLock()) app.exit();
  app.on('second-instance', () => {
    const win = BrowserWindow.getAllWindows()[0];
    if (win?.isMinimized()) win.restore();
    win?.show();
    win?.focus();
  });
}
protocol.registerSchemesAsPrivileged([{
  scheme: 'hxscope', privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true },
}]);

const mac = process.platform === 'darwin';
let preferences = defaults(mac);
const preferencePath = () => join(app.getPath('userData'), 'preferences.json');
let lastPickDir: string | undefined;

let quitting = false;
const workspaces = new Map<BrowserWindow, {
  connection: () => Connection | undefined;
  busy: () => boolean;
  idle: () => boolean;
  opening: () => string | undefined;
  imported: () => string | undefined;
  connecting: () => Connection | undefined;
  openProject: (conn: Connection, req: Request) => Promise<Response>;
  confirm: () => boolean;
  stop: () => Promise<void> | undefined;
}>();

const updates = new UpdateController(
  app.getVersion(),
  state => {
    for (const win of workspaces.keys()) {
      if (!win.isDestroyed()) win.webContents.send('hxscope:update-state', state);
    }
  },
  () => !quitting && [...workspaces.values()].every(w => w.idle()),
  () => app.quit(),
);

function checkUpdates() {
  if (!BrowserWindow.getAllWindows().length) createWindow();
  void updates.check(true);
}

function projectKey(target: Target, path?: string) {
  if (!path) return undefined;
  if (target.mode === 'ssh') return JSON.stringify([target.host, target.sshPort, posix.normalize(path)]);
  try { return 'local:' + realpathSync.native(path); }
  catch { return 'local:' + normalize(path); }
}

function focusExisting(source: BrowserWindow, key?: string, backendId?: string, target?: Target) {
  const attached = target?.mode === 'ssh' && target.backend === 'attach' ? targetKey(target) : undefined;
  if (!key && !backendId && !attached) return false;
  for (const [win, workspace] of workspaces) {
    if (win.isDestroyed()) continue;
    const active = workspace.connection();
    if (win === source && !key) continue;
    const sameProject = key && (workspace.imported() === key || workspace.opening() === key ||
      (active && projectKey(active.target, active.project) === key));
    const sameBackend = win !== source && [active, workspace.connecting()].some(conn => conn &&
      ((backendId && conn.backendId === backendId) || (attached && targetKey(conn.target) === attached)));
    if (!sameProject && !sameBackend) continue;
    if (win === source) return true;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
    return true;
  }
  return false;
}

function registerProtocol() {
  const base = app.isPackaged ? process.resourcesPath : app.getAppPath();
  const repo = resolve(base, '..');
  const ui = app.isPackaged ? join(app.getAppPath(), 'ui') : join(repo, 'frontend', 'dist');
  protocol.handle('hxscope', async req => {
    const url = new URL(req.url);
    if (!req.url.startsWith(home)) return new Response(null, { status: 403 });
    const id = url.pathname.split('/')[1];
    const owner = [...workspaces.values()].find(w => w.connection()?.id === id);
    const current = owner?.connection();
    const prefix = '/' + current?.id;
    if (current && url.pathname.startsWith(prefix + '/api/')) {
      if (url.pathname === prefix + '/api/project/open' && owner?.busy()) {
        return new Response('Wait for running tasks and edits to finish.', { status: 409 });
      }
      try {
        if (owner && url.pathname === prefix + '/api/project/open') return await owner.openProject(current, req);
        return await current.api(url.pathname.slice(prefix.length) + url.search, req);
      } catch {
        return new Response('Connection interrupted. Check the operation status before retrying.', { status: 502 });
      }
    }
    if (url.pathname !== '/' && !/^\/assets\/[\w.-]+\.(js|css)$/.test(url.pathname)) {
      return new Response(null, { status: 404 });
    }
    const file = url.pathname === '/' ? 'index.html' : url.pathname;
    return new Response(await readFile(join(ui, file)), { headers: {
      'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html',
      'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; worker-src 'self' blob:; object-src 'none'; frame-src 'none'; base-uri 'none'",
      'Cache-Control': 'no-store',
    } });
  });

}

function createWindow(drop?: string) {
  const { bounds, maximized } = restoreWindow();
  const win = new BrowserWindow({
    ...bounds, minWidth: Math.min(1024, bounds.width), minHeight: Math.min(680, bounds.height), title: 'HXScope',
    show: false,
    backgroundColor: '#23272e',
    autoHideMenuBar: true,
    ...(process.platform === 'darwin' ? {
      titleBarStyle: 'hidden' as const,
      titleBarOverlay: true,
      trafficLightPosition: { x: 13, y: 12 },
    } : {
      titleBarStyle: 'hidden' as const,
      titleBarOverlay: { color: '#252a32', symbolColor: '#dce1e8', height: 38 },
      icon: app.isPackaged && process.platform === 'linux' ? join(process.resourcesPath, '../hxscope.png') : undefined,
    }),
    webPreferences: {
      preload: join(__dirname, 'preload.js'), sandbox: true,
      contextIsolation: true, nodeIntegration: false,
    },
  });
  const ipcMain = win.webContents.ipc;
  const base = app.isPackaged ? process.resourcesPath : app.getAppPath();
  const repo = resolve(base, '..');
  const paths = {
    resources: base,
    cache: join(app.getPath('userData'), 'RuntimeCache'),
    python: app.isPackaged ? bundledPython(base)
      : process.env.HXSCOPE_PYTHON || join(repo, process.platform === 'win32' ? 'backend/.venv/Scripts/python.exe' : 'backend/.venv/bin/python'),
    source: app.isPackaged ? undefined : join(repo, 'backend'),
    demo: join(app.getPath('userData'), 'Demo.hdxproj'),
  };

  const local = { mode: 'local', demo: false } as const;
  let opening = projectKey(local, drop);
  let imported: { key: string; project: string } | undefined;
  let current: Connection | undefined;
  let pending: { connection: Connection; activating: boolean } | undefined;
  let warmPython: ReturnType<typeof startLocalPython> | undefined;
  let warmLocal: () => void;
  const activities = new Set<string>();

  function confirmClose(action: string) {
    if (!current || ![...activities].some(name => name !== 'settings')) return true;
    const attached = current.target.mode === 'ssh' && current.target.backend === 'attach';
    return dialog.showMessageBoxSync(win, {
      type: 'warning',
      message: 'A task is still running.',
      detail: attached ? 'The server will keep running after disconnection.'
        : 'Closing this workspace will stop the task. Its results may be incomplete.',
      buttons: ['Cancel', action], defaultId: 0, cancelId: 0,
    }) === 1;
  }

  function disconnect() {
    opening = imported = undefined;
    activities.clear();
    warmPython?.kill();
    warmPython = undefined;
    if (pending && pending.connection !== current) pending.connection.stop();
    const shutdown = current?.stop();
    pending = current = undefined;
    setImmediate(() => void updates.resume());
    return shutdown;
  }

  function closeWorkspace() {
    if (!confirmClose('Close Workspace')) return;
    showWelcome();
  }

  function showWelcome(error?: string) {
    win.webContents.send('hxscope:session', { error });
    disconnect();
    warmLocal();
  }

  warmLocal = () => {
    if (warmPython || current || pending) return;
    const child = warmPython = startLocalPython(paths);
    const clear = () => { if (warmPython === child) warmPython = undefined; };
    child.once('error', clear);
    child.once('close', clear);
  };
  warmLocal();

  ipcMain.on('hxscope:update', (event, action: UpdateAction | 'status') => {
    if (event.senderFrame !== win.webContents.mainFrame || event.senderFrame.url !== home) return;
    if (action === 'status') win.webContents.send('hxscope:update-state', updates.state);
    if (action === 'check') checkUpdates();
    if (action === 'later') updates.later();
    if (action === 'update' && app.isPackaged) void updates.update();
    if (action === 'releases') void shell.openExternal(releases);
  });
  ipcMain.on('hxscope:info', event => {
    if (pending) disconnect();
    warmLocal();
    event.returnValue = { target: current?.target, id: current?.id, dropping: !!drop };
  });
  ipcMain.on('hxscope:project', (event, id, path: string) => {
    if (current && current.id === id && event.sender === win.webContents) current.project = path;
  });
  ipcMain.on('hxscope:activity', (event, id, name: string, active: boolean) => {
    if (event.sender !== win.webContents || id !== current?.id) return;
    if (active) activities.add(name);
    else { activities.delete(name); void updates.resume(); }
  });
  ipcMain.on('hxscope:preferences', event => { event.returnValue = preferences; });
  ipcMain.on('hxscope:recording', (_, active) => win.webContents.setIgnoreMenuShortcuts(!!active));
  win.webContents.on('did-start-loading', () => win.webContents.setIgnoreMenuShortcuts(false));
  ipcMain.handle('hxscope:save-preferences', (event, patch: Patch) => {
    if (event.senderFrame?.url !== home) throw new Error('Invalid settings source.');
    const next = applyPreferences(preferences, patch, mac);
    const file = preferencePath();
    writeFileSync(file + '.tmp', JSON.stringify(next), { mode: 0o600 });
    renameSync(file + '.tmp', file);
    const enable = !preferences.autoCheck && next.autoCheck;
    preferences = next;
    if (patch.keys) installMenu();
    for (const other of workspaces.keys()) other.webContents.send('hxscope:preferences', preferences);
    if (enable) autoCheck();
  });
  ipcMain.handle('hxscope:aliases', () => preferences.showAliases ? sshAliases() : []);
  ipcMain.handle('hxscope:drop', (_, file: string) => {
    if (pending || opening) return 'A connection is already in progress.';
    if (typeof file !== 'string' || !isAbsolute(file)) return 'Drop a local file or project folder.';
    const info = statSync(file, { throwIfNoEntry: false });
    if (!info) return 'Cannot access the dropped file.';
    if (!(/\.hxms$/i.test(file) && info.isFile()) &&
        !(/\.hdxproj$/i.test(file) && info.isDirectory() && existsSync(join(file, 'project.sqlite')))) {
      return 'Drop a .hdxproj folder or .hxms file.';
    }
    if (focusExisting(win, projectKey(local, file))) return alreadyOpen;
    if (current?.target.mode === 'ssh' || current?.project || activities.size) {
      createWindow(file);
      return null;
    }
    return connect(local, file, true);
  });
  ipcMain.handle('hxscope:connect', (_, target: Target, project?: string) => connect(target, project));

  async function connect(target: Target, project?: string, dropped = false) {
    if (quitting || updates.state.phase === 'installing') return 'Restarting HXScope.';
    if (pending || opening) return 'A connection is already in progress.';
    if (current && !project) return 'Disconnect the current session first.';
    if (current && activities.size) return 'Wait for the current task to finish.';
    if (target.mode !== 'local' && target.mode !== 'ssh') return 'Unknown connection type.';
    if (target.mode === 'local' && target.demo && existsSync(join(paths.demo, 'project.sqlite'))) {
      project = paths.demo;
      target = { mode: 'local', demo: false };
    }
    const requested = project ?? (target.mode === 'local' && target.demo ? paths.demo : undefined);
    const key = projectKey(target, requested);
    if (focusExisting(win, key, undefined, target)) return alreadyOpen;
    const reuse = current && targetKey(current.target) === targetKey(target) ? current : undefined;
    const connection: Connection = reuse ?? new Connection(target, message => {
      if (pending?.connection === connection) connection.stop();
      if (current === connection) showWelcome(message);
    }, preferences.sshTimeout);
    opening = key;
    const attempt = { connection, activating: false };
    pending = attempt;
    try {
      if (!reuse) {
        if (target.mode === 'ssh') warmPython?.kill();
        const child = target.mode === 'local' ? warmPython : undefined;
        warmPython = undefined;
        await connection.start(paths, child, (message, snapshot) => {
          if (current === connection && message === 'Session restored') {
            activities.clear();
            win.webContents.send('hxscope:session', { target, id: connection.id, restored: true });
          } else if (pending === attempt || current === connection) win.webContents.send('hxscope:progress', message, snapshot);
        });
      }
      if (pending === attempt && focusExisting(win, undefined, connection.backendId)) {
        throw new Error(alreadyOpen);
      }
      let summary;
      const hxms = dropped && project && /\.hxms$/i.test(project);
      if (hxms && pending === attempt) {
        const result = await connection.api('/api/import/load-hxms', new Request('http://localhost/', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ hxms_path: project, auto_open: false }),
        }), 300000);
        const data = await result.json().catch(() => null);
        if (!result.ok || !data?.project_dir) throw new Error(data?.detail || 'Cannot load HXMS file.');
        project = data.project_dir;
      }
      if (project && pending === attempt) {
        const post = async (path: string) => {
          const result = await connection.api('/api/project/' + path, new Request('http://localhost/', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_dir: project }),
          }), 300000);
          const data = await result.json().catch(() => null);
          if (pending === attempt && result.status === 409 && focusExisting(win, undefined, data?.owner)) throw new Error(alreadyOpen);
          if (path === 'prepare' && result.status === 404 && data?.detail === 'Not Found') return null;
          if (!result.ok) throw new Error(data?.detail || 'Cannot open project. Check its path and permissions.\n' + project);
          return data;
        };
        if (reuse || (target.mode === 'ssh' && target.backend === 'attach')) {
          const prepared = await post('prepare');
          if (pending !== attempt) {
            if (prepared) await post('prepare/' + prepared.token + '/discard');
            return 'Connection cancelled.';
          }
          attempt.activating = true;
          win.webContents.send('hxscope:progress', 'Finishing…');
          summary = await post(prepared ? 'prepare/' + prepared.token + '/activate' : 'open');
        } else {
          summary = await post('open');
        }
      }
      if (pending !== attempt) return 'Connection cancelled.';
      activities.clear();
      if (!reuse) current?.stop();
      connection.project = summary?.project_dir ?? requested;
      imported = hxms && key && project ? { key, project } : undefined;
      current = connection;
      win.webContents.send('hxscope:session', { target, id: current.id, summary });
      return null;
    } catch (e) {
      if (!reuse) connection.stop();
      return pending === attempt ? String(e).replace(/^Error: /, '') : 'Connection cancelled.';
    } finally {
      if (pending === attempt) {
        pending = undefined;
        opening = undefined;
        void updates.resume();
      }
    }
  }
  ipcMain.on('hxscope:retry', () => current?.retry());
  ipcMain.handle('hxscope:cancel', () => {
    if (!pending || pending.activating) return false;
    if (pending.connection !== current) pending.connection.stop();
    pending = undefined;
    opening = undefined;
    warmLocal();
    void updates.resume();
    return true;
  });
  ipcMain.on('hxscope:disconnect', closeWorkspace);
  ipcMain.handle('hxscope:pick', async (_, directory: boolean, options = {} as {
    title?: string; multiple?: boolean; extensions?: string[]; defaultPath?: string;
  }) => {
    if (current?.target.mode !== 'local') throw new Error('Local picker unavailable.');
    const defaultPath = resolveExistingDir(options.defaultPath) ?? resolveExistingDir(lastPickDir);
    const result = await dialog.showOpenDialog(win, {
      title: options.title,
      ...(defaultPath ? { defaultPath } : {}),
      properties: directory ? ['openDirectory', 'createDirectory']
        : options.multiple ? ['openFile', 'multiSelections'] : ['openFile'],
      filters: options.extensions?.length ? [{ name: 'Matching files', extensions: options.extensions }] : undefined,
    });
    if (!result.canceled && result.filePaths.length > 0) {
      lastPickDir = rememberedDirForSelection(result.filePaths, directory) ?? lastPickDir;
    }
    return result.canceled ? [] : result.filePaths;
  });
  ipcMain.on('hxscope:new-window', () => createWindow());
  workspaces.set(win, {
    connection: () => current,
    opening: () => opening,
    imported: () => imported && current?.project === imported.project ? imported.key : undefined,
    connecting: () => pending?.connection,
    async openProject(conn, req) {
      const { project_dir: path } = await req.clone().json();
      if (conn !== current || pending || opening) return new Response('Workspace is busy.', { status: 409 });
      const key = projectKey(conn.target, path);
      if (focusExisting(win, key)) return new Response(alreadyOpen, { status: 409 });
      opening = key;
      try {
        const result = await conn.api('/api/project/open', req);
        if (result.status === 409) {
          const data = await result.clone().json().catch(() => null);
          if (focusExisting(win, undefined, data?.owner)) return new Response(alreadyOpen, { status: 409 });
        }
        if (result.ok) conn.project = path;
        return result;
      } finally {
        if (current === conn) opening = undefined;
      }
    },
    idle: () => !current && !pending && !opening && !activities.size,
    busy: () => activities.has('build') || activities.has('save') || activities.has('pfnet'),
    confirm: () => confirmClose('Quit HXScope'),
    stop: disconnect,
  });
  win.on('closed', () => {
    workspaces.delete(win);
    disconnect();
  });
  trackWindow(win);
  win.once('ready-to-show', () => {
    if (maximized) win.maximize();
    win.show();
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url === 'https://github.com/glasgowlab/PFNet') void shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('before-input-event', (event, input) => {
    if (input.meta && !input.shift && !input.alt && !input.control && input.key.toLowerCase() === 'r' && (pending || current)) {
      event.preventDefault();
    }
  });
  win.webContents.on('will-navigate', event => { if (event.url !== home) event.preventDefault(); });
  win.webContents.on('render-process-gone', () => {
    if (quitting) return;
    disconnect();
    win.loadURL(home);
  });
  win.on('close', event => {
    if (quitting) return;
    if (activities.has('settings')) {
      event.preventDefault();
      win.webContents.send('hxscope:command', 'dismiss-settings');
      return;
    }
    if (current || pending || activities.has('hosts')) {
      event.preventDefault();
      closeWorkspace();
    }
  });
  if (drop) win.webContents.once('did-finish-load', async () => {
    if (!drop || win.isDestroyed()) return;
    const file = drop;
    drop = opening = undefined;
    const error = await connect(local, file, true);
    if (!error || win.isDestroyed()) return;
    if (error === alreadyOpen) win.close();
    else showWelcome(error);
  });
  win.loadURL(home);
  return win;
}

function command(action: string) {
  const win = BrowserWindow.getFocusedWindow() || BrowserWindow.getAllWindows()[0] || createWindow();
  const send = () => win.webContents.send('hxscope:command', action);
  win.show();
  if (win.webContents.isLoading()) win.webContents.once('did-finish-load', send);
  else send();
}

function installMenu() {
  const item = (id: Command, click: () => void = () => command(id)) => ({
    label: commands[id][0], accelerator: preferences.keys[id] || undefined, click,
  });
  const updateItem = item('updates', checkUpdates);
  const settings = [item('settings'), item('shortcuts')];
  const menu = Menu.buildFromTemplate([
    ...(process.platform === 'darwin' ? [{ role: 'appMenu' as const }] : []),
    { label: 'File', submenu: [
      item('new'), item('window', () => createWindow()), item('open'), item('recent'),
      { label: 'Load .hxms File…', click: () => command('load-hxms') },
      { type: 'separator' },
      { label: 'Project Settings…', click: () => command('project-settings') },
      { label: 'Export HXMS / CSV…', click: () => command('export') },
      ...(mac ? [] : [{ type: 'separator' as const }, ...settings]),
      { type: 'separator' }, item('close', () => BrowserWindow.getFocusedWindow()?.close()),
      ...(process.platform === 'darwin' ? [] : [{ role: 'quit' as const }]),
    ] },
    { role: 'editMenu' },
    { label: 'View', submenu: [
      item('palette'),
      { type: 'separator' }, { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' },
      { type: 'separator' }, { role: 'togglefullscreen' }] },
    { role: 'windowMenu' },
    ...(process.platform === 'darwin' ? [] : [{ role: 'help' as const, submenu: [updateItem] }]),
  ]);
  if (mac) [updateItem, ...settings].forEach((entry, i) => menu.items[0].submenu?.insert(i + 1, new MenuItem(entry)));
  Menu.setApplicationMenu(menu);
}

function autoCheck() {
  if (preferences.autoCheck && app.isPackaged && process.env.HXSCOPE_NO_UPDATE_CHECK !== '1') void updates.check();
}

app.whenReady().then(() => {
  registerProtocol();
  if (app.isPackaged) void cleanWindowsInstaller().catch(() => {});
  try {
    preferences = applyPreferences(preferences, JSON.parse(readFileSync(preferencePath(), 'utf8')), mac);
  } catch { /* Use defaults on first launch or invalid settings. */ }
  installMenu();
  session.defaultSession.setPermissionRequestHandler((_wc, _permission, respond) => respond(false));
  createWindow();
  autoCheck();
  setInterval(autoCheck, 6 * 60 * 60 * 1000).unref();
  app.on('activate', () => {
    if (quitting) return;
    const win = BrowserWindow.getAllWindows()[0];
    if (win) win.show();
    else createWindow();
  });
});
app.on('before-quit', event => {
  if (quitting) return;
  const windows = [...workspaces.values()];
  if (!windows.every(w => w.confirm())) {
    event.preventDefault();
    return;
  }
  quitting = true;
  const stops = [...windows.map(w => w.stop()), updates.close()].filter(Boolean);
  if (stops.length) {
    event.preventDefault();
    void Promise.allSettled(stops).then(() => app.quit());
  }
});
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
