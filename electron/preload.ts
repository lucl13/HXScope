import { contextBridge, ipcRenderer } from 'electron';

contextBridge.exposeInMainWorld('openHde', {
  backendBaseUrl: `http://127.0.0.1:${process.env.OPEN_HDE_PORT || '8765'}`,
  pickFiles: (options?: {
    title?: string;
    multiple?: boolean;
    extensions?: string[];
  }): Promise<string[]> => ipcRenderer.invoke('openhde:pick-files', options),
  pickDirectory: (options?: { title?: string }): Promise<string | null> =>
    ipcRenderer.invoke('openhde:pick-directory', options),
});
