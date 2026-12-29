import { useEffect, useState } from 'react';
import { FolderOpen, X } from 'lucide-react';
import { desktopSession } from '../api';
import { alreadyOpen } from '../../../electron/target';

export function DropTarget() {
  const [hover, setHover] = useState(false);
  const [busy, setBusy] = useState(!!desktopSession.dropping);
  const [error, setError] = useState('');
  useEffect(() => {
    const files = (e: DragEvent) => e.dataTransfer?.types.includes('Files');
    const allowed = () => !busy && !document.querySelector('.modal-backdrop, .connecting');
    const over = (e: DragEvent) => {
      if (!files(e)) return;
      e.preventDefault();
      const open = allowed();
      e.dataTransfer!.dropEffect = open ? 'copy' : 'none';
      setHover(open);
    };
    const leave = (e: DragEvent) => { if (!e.relatedTarget) setHover(false); };
    const drop = async (e: DragEvent) => {
      setHover(false);
      if (!files(e)) return;
      e.preventDefault();
      if (!allowed()) return;
      const items = e.dataTransfer!.files;
      if (items.length !== 1) return setError('Drop one .hdxproj folder or .hxms file at a time.');
      setBusy(true);
      setError('');
      try {
        const message = await window.hxscope!.drop(items[0]);
        if (message && message !== alreadyOpen) setError(message);
      } catch {
        setError('Cannot open the local file. Check its path and permissions.');
      } finally { setBusy(false); }
    };
    window.addEventListener('dragover', over);
    window.addEventListener('dragleave', leave);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragover', over);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('drop', drop);
    };
  }, [busy]);
  if (busy || hover) return <div className={'local-drop' + (busy ? ' modal-backdrop' : '')} role="status">
    <span><FolderOpen size={20}/>{busy ? 'Opening locally…' : 'Open locally · .hdxproj or .hxms'}</span>
  </div>;
  if (!error) return null;
  return <aside className="drop-error" role="alert">{error}
    <button className="btn-ghost" aria-label="Dismiss" onClick={() => setError('')}><X size={15}/></button>
  </aside>;
}
