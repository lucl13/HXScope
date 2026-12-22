import { contextBridge } from 'electron';

contextBridge.exposeInMainWorld('openHde', {
  backendBaseUrl: `http://127.0.0.1:${process.env.OPEN_HDE_PORT || '8765'}`,
});
