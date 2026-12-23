import { contextBridge, ipcRenderer } from 'electron';

contextBridge.exposeInMainWorld('hxscope', {
  backendBaseUrl: `http://127.0.0.1:${process.env.HXSCOPE_PORT || '8765'}`,
  pickFiles: (options?: {
    title?: string;
    multiple?: boolean;
    extensions?: string[];
  }): Promise<string[]> => ipcRenderer.invoke('hxscope:pick-files', options),
  pickDirectory: (options?: { title?: string }): Promise<string | null> =>
    ipcRenderer.invoke('hxscope:pick-directory', options),
});
