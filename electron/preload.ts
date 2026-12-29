import type { Preferences, Patch } from './preferences';
import { contextBridge, ipcRenderer, webUtils } from 'electron';
import type { DesktopSession, Target, UpdateAction, UpdateState } from './target';

if (location.href === 'hxscope://desktop/') {
  const initial: DesktopSession = ipcRenderer.sendSync('hxscope:info');
  contextBridge.exposeInMainWorld('hxscope', {
    initial,
    drop: (file: File) => ipcRenderer.invoke('hxscope:drop', webUtils.getPathForFile(file)),
    preferences: ipcRenderer.sendSync('hxscope:preferences'),
    savePreferences: (patch: Patch) => ipcRenderer.invoke('hxscope:save-preferences', patch),
    recording: (active: boolean) => ipcRenderer.send('hxscope:recording', active),
    onPreferences: (callback: (prefs: Preferences) => void) => {
      const handler = (_: Electron.IpcRendererEvent, prefs: Preferences) => callback(prefs);
      ipcRenderer.on('hxscope:preferences', handler);
      return () => ipcRenderer.removeListener('hxscope:preferences', handler);
    },
    update: (action: UpdateAction) => ipcRenderer.send('hxscope:update', action),
    onUpdate: (callback: (state: UpdateState) => void) => {
      const handler = (_: Electron.IpcRendererEvent, state: UpdateState) => callback(state);
      ipcRenderer.on('hxscope:update-state', handler);
      ipcRenderer.send('hxscope:update', 'status');
      return () => ipcRenderer.removeListener('hxscope:update-state', handler);
    },
    onSession: (callback: (session: DesktopSession) => void) => {
      const handler = (_: Electron.IpcRendererEvent, session: DesktopSession) => callback(session);
      ipcRenderer.on('hxscope:session', handler);
      return () => ipcRenderer.removeListener('hxscope:session', handler);
    },
    aliases: () => ipcRenderer.invoke('hxscope:aliases'),
    onProgress: (callback: (message: string, summary?: unknown) => void) => {
      const handler = (_: Electron.IpcRendererEvent, message: string, summary?: unknown) => callback(message, summary);
      ipcRenderer.on('hxscope:progress', handler);
      return () => ipcRenderer.removeListener('hxscope:progress', handler);
    },
    newWindow: () => ipcRenderer.send('hxscope:new-window'),
    onCommand: (callback: (action: string) => void) => {
      const handler = (_: Electron.IpcRendererEvent, action: string) => callback(action);
      ipcRenderer.on('hxscope:command', handler);
      return () => ipcRenderer.removeListener('hxscope:command', handler);
    },
    connect: (options: Target, project?: string) => ipcRenderer.invoke('hxscope:connect', options, project),
    project: (id: string, path: string) => ipcRenderer.send('hxscope:project', id, path),
    retry: () => ipcRenderer.send('hxscope:retry'),
    cancel: () => ipcRenderer.invoke('hxscope:cancel'),
    disconnect: () => ipcRenderer.send('hxscope:disconnect'),
    activity: (id: string | undefined, name: string, active: boolean) => ipcRenderer.send('hxscope:activity', id, name, active),
    pickFiles: (options?: unknown) => ipcRenderer.invoke('hxscope:pick', false, options),
    pickDirectory: async (options?: unknown) =>
      (await ipcRenderer.invoke('hxscope:pick', true, options))[0] ?? null,
  });
}
