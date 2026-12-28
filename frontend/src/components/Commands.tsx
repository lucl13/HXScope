import { useEffect, useRef, useState } from 'react';
import { commandKey, shortcut } from '../shortcuts';
import { desktopSession } from '../api';

const actions = [
  ['open', 'Open Project…', '⌘O'], ['recent', 'Open Recent…', '⌃R'],
  ['new', 'New Project…', '⌘N'], ['window', 'New Window', '⇧⌘N'],
  ['ssh', 'Connect to Host…', ''], ['demo', 'Explore the demo', ''],
  ['tasks', 'Background Tasks', ''], ['history', 'Edit History', ''],
  ['undo', 'Undo', '⌘Z'], ['redo', 'Redo', '⇧⌘Z'],
  ['updates', 'Check for Updates…', ''],
  ['grid', 'Toggle Uptake Grid', 'G'], ['close', 'Close Workspace', '⌘W'],
];

export function Commands() {
  const [shown, setShown] = useState(false);
  const [query, setQuery] = useState('');
  const [row, setRow] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const connected = !!desktopSession.id;
  const run = (id: string) => {
    const bridge = window.hxscope!;
    if (id === 'window') return bridge.newWindow?.();
    if (document.querySelector('.modal-backdrop:not(.command-overlay), .connecting')) return;
    if (id === 'palette') {
      setQuery(''); setRow(0); setShown(true); return;
    }
    setShown(false);
    if (id === 'updates') return bridge.update?.('check');
    if (id === 'close') return bridge.disconnect?.();
    window.setTimeout(() => window.dispatchEvent(new Event('hxscope-' + id)), 0);
  };
  useEffect(() => {
    const off = window.hxscope?.onCommand?.(run);
    const key = (e: KeyboardEvent) => {
      if (!commandKey(e)) return;
      const id = ({ o: 'open', n: e.shiftKey ? 'window' : 'new', p: e.shiftKey ? 'palette' : '' } as Record<string,string>)[e.key.toLowerCase()];
      if (id) { e.preventDefault(); run(id); }
    };
    window.addEventListener('keydown', key);
    return () => { off?.(); window.removeEventListener('keydown', key); };
  }, []);
  useEffect(() => { list.current?.children[row]?.scrollIntoView({ block: 'nearest' }); }, [row]);
  if (!shown) return null;
  const rows = actions.filter(([id, label]) => {
    if (['ssh','demo'].includes(id) && connected) return false;
    if (['tasks','close'].includes(id) && !connected) return false;
    if (id === 'undo' && !document.querySelector('[data-undo=true]')) return false;
    if (id === 'redo' && !document.querySelector('[data-redo=true]')) return false;
    if (['history','grid','undo','redo'].includes(id) && !document.querySelector('.pep-seq')) return false;
    return label.toLowerCase().includes(query.replace(/^>/, '').trim().toLowerCase());
  });
  return <div className="modal-backdrop recent-overlay command-overlay" onClick={() => setShown(false)}>
    <section role="dialog" aria-label="Command Palette" className="recent-panel" onClick={e => e.stopPropagation()}>
      <input autoFocus className="modal-input" value={query} placeholder="Type a command" aria-label="Command"
        onChange={e => { setQuery(e.target.value); setRow(0); }}
        onKeyDown={e => {
          if (e.key === 'Escape') setShown(false);
          if (!rows.length) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) run(rows[row][0]);
          if (['ArrowDown','ArrowUp'].includes(e.key)) {
            e.preventDefault();
            setRow((row + rows.length + (e.key === 'ArrowDown' ? 1 : -1)) % rows.length);
          }
        }}/>
      <div role="listbox" ref={list}>
        {rows.map(([id,label,keys],i) => <div role="option" key={id} aria-selected={row === i}
          className="recent-row" onMouseMove={() => setRow(i)} onClick={() => run(id)}>
          <span>{label}</span><span style={{marginLeft:'auto'}}>{shortcut(keys)}</span>
        </div>)}
        {!rows.length && <div className="recent-empty">No matching commands</div>}
      </div>
    </section>
  </div>;
}
