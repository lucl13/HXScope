import { useEffect, useRef, useState } from 'react';
import { matchKey, shortcut, usePreferences } from '../shortcuts';
import { desktopSession } from '../api';
import { commands, type Command } from '../../../electron/preferences';

const actions: Command[] = ['open', 'recent', 'new', 'window', 'ssh', 'demo', 'tasks', 'history',
  'undo', 'redo', 'settings', 'shortcuts', 'updates', 'grid', 'close'];

export function Commands() {
  const { keys } = usePreferences();
  const [shown, setShown] = useState(false);
  const [query, setQuery] = useState('');
  const [row, setRow] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const connected = !!desktopSession.id;
  const run = (id: string) => {
    const bridge = window.hxscope!;
    if (document.querySelector('.modal-backdrop:not(.command-overlay), .connecting')) return;
    if (id === 'palette') {
      setQuery(''); setRow(0); setShown(true); return;
    }
    setShown(false);
    if (id === 'window') return bridge.newWindow?.();
    if (id === 'updates') return bridge.update?.('check');
    if (id === 'close') return bridge.disconnect?.();
    window.setTimeout(() => window.dispatchEvent(new Event('hxscope-' + id)), 0);
  };
  useEffect(() => {
    const off = window.hxscope?.onCommand?.(run);
    const openPalette = () => run('palette');
    const key = (e: KeyboardEvent) => {
      const id = matchKey(e, keys);
      if (!id || (id !== 'palette' && !actions.includes(id)) || ['undo','redo','grid'].includes(id)) return;
      if (document.querySelector('.modal-backdrop, .connecting')) return;
      if (!e.ctrlKey && !e.metaKey && (e.target as HTMLElement)?.closest?.('input, textarea, select, [contenteditable]')) return;
      e.preventDefault();
      if (!e.repeat) run(id);
    };
    window.addEventListener('hxscope-palette', openPalette);
    window.addEventListener('keydown', key);
    return () => {
      off?.();
      window.removeEventListener('hxscope-palette', openPalette);
      window.removeEventListener('keydown', key);
    };
  }, [keys]);
  useEffect(() => { list.current?.children[row]?.scrollIntoView({ block: 'nearest' }); }, [row]);
  if (!shown) return null;
  const rows = actions.filter(id => {
    const label = commands[id][0];
    if (['ssh','demo'].includes(id) && connected) return false;
    if (['tasks','close'].includes(id) && !connected) return false;
    if (id === 'undo' && !document.querySelector('[data-undo=true]')) return false;
    if (id === 'redo' && !document.querySelector('[data-redo=true]')) return false;
    if (['history','grid','undo','redo'].includes(id) && !document.querySelector('.pep-seq')) return false;
    return label.toLowerCase().includes(query.replace(/^>/, '').trim().toLowerCase());
  });
  return <div className="modal-backdrop recent-overlay command-overlay" onMouseDown={e => { if (e.target === e.currentTarget) setShown(false); }}>
    <section role="dialog" aria-label="Command Palette" className="recent-panel">
      <input autoFocus className="modal-input" value={query} placeholder="Type a command" aria-label="Command"
        onChange={e => { setQuery(e.target.value); setRow(0); }}
        onKeyDown={e => {
          if (e.key === 'Escape') setShown(false);
          if (!rows.length) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing && rows[row]) run(rows[row]);
          if (['ArrowDown','ArrowUp'].includes(e.key)) {
            e.preventDefault();
            setRow((row + rows.length + (e.key === 'ArrowDown' ? 1 : -1)) % rows.length);
          }
        }}/>
      <div role="listbox" ref={list}>
        {rows.map((id,i) => <div role="option" key={id} aria-selected={row === i}
          className="recent-row" onMouseMove={() => setRow(i)} onClick={() => run(id)}>
          <span>{commands[id][0]}</span><span style={{marginLeft:'auto'}}>{shortcut(keys[id])}</span>
        </div>)}
        {!rows.length && <div className="recent-empty">No matching commands</div>}
      </div>
    </section>
  </div>;
}
