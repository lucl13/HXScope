import { useEffect, useRef, useState } from 'react';
import { History, LoaderCircle, Pin, PinOff, X } from 'lucide-react';
import { alreadyOpen, projectParts, targetKey, type Target } from '../../../electron/target';
import { shortcut } from '../shortcuts';
import { desktopSession } from '../api';

const key = 'hxscope.projects.recent';
type Item = { path: string; target: Target; pinned?: boolean };

function read(): Item[] {
  try {
    const saved: Item[] = JSON.parse(localStorage.getItem(key) || '[]');
    return saved.sort((a,b) => Number(!!b?.pinned) - Number(!!a?.pinned)).filter(i => typeof i?.path === 'string' && projectParts(i.path).absolute &&
      (i.target?.mode === 'local' || (i.target?.mode === 'ssh' && typeof i.target.host === 'string')));
  } catch { return []; }
}

function updateRecent(change: (latest: Item[]) => Item[]) {
  const write = () => {
    const items = change(read()).sort((a,b) => Number(!!b.pinned) - Number(!!a.pinned));
    try { localStorage.setItem(key, JSON.stringify(items.slice(0, 50))); }
    catch { return; }
    window.dispatchEvent(new Event('recent-changed'));
  };
  if (navigator.locks) void navigator.locks.request(key, write).catch(() => {});
  else write();
}

function subscribeRecent(refresh: () => void) {
  const onStorage = (e: StorageEvent) => {
    if (!e.key || e.key === key) refresh();
  };
  window.addEventListener('storage', onStorage);
  window.addEventListener('recent-changed', refresh);
  return () => {
    window.removeEventListener('storage', onStorage);
    window.removeEventListener('recent-changed', refresh);
  };
}

function identity(item: Item) {
  return JSON.stringify([targetKey(item.target), item.path]);
}

export function rememberProject(path: string) {
  const target = desktopSession.target;
  if (!target || /[\\/]hxscope-uploads-[\w-]+[\\/]/.test(path)) return;
  const item: Item = { path, target: target.mode === 'local' ? { mode: 'local', demo: false } : target };
  updateRecent(prior => {
    const id = identity(item);
    item.pinned = prior.find(other => identity(other) === id)?.pinned;
    return [item, ...prior.filter(other => identity(other) !== id)];
  });
}

export function WelcomeRecent() {
  const [items, setItems] = useState(read);
  useEffect(() => subscribeRecent(() => setItems(read())), []);
  if (!items.length) return null;
  return <div className="welcome-recent">
    <h4>Recent</h4>
    {items.slice(0,5).map(item => <button key={identity(item)} title={item.path}
      onClick={() => window.dispatchEvent(new CustomEvent('open-recent-item', { detail: item }))}>
      {item.pinned && <Pin size={12}/>}
      <strong>{projectParts(item.path).name}</strong>
      <small>{location(item)}</small>
    </button>)}
  </div>;
}

export function RecentButton({ welcome = false }: { welcome?: boolean }) {
  return <button className={welcome ? 'launch-action' : 'btn-ghost'} aria-label="Open Recent"
    title={`Open Recent (${shortcut('⌃R')})`} onClick={() => window.dispatchEvent(new Event('hxscope-recent'))}>
    <History size={welcome ? 19 : 14}/><span>Open Recent</span>{welcome && <small>{shortcut('⌃R')}</small>}
  </button>;
}

function location(item: Item) {
  const t = item.target;
  return t.mode === 'local' ? 'Local' : 'SSH: ' + t.host + (t.sshPort ? ':' + t.sshPort : '');
}

export function ProjectPicker() {
  const [items, setItems] = useState<Item[] | null>(null);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<string>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [recovery, setRecovery] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const opening = useRef<symbol | null>(null);
  const bridge = window.hxscope!;
  useEffect(() => subscribeRecent(() => {
    const latest = read();
    setItems(current => current && latest);
  }), []);

  useEffect(() => {
    const show = () => {
      if (document.querySelector('.modal-backdrop, .connecting') || opening.current) return;
      setItems(read());
      setSelected(undefined);
      setQuery('');
      setError('');
    };
    const shortcut = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.key.toLowerCase() === 'r') {
        e.preventDefault();
        show();
      }
    };
    const quick = (event: Event) => {
      setQuery(''); setSelected(undefined); setItems(read());
      void choose((event as CustomEvent<Item>).detail);
    };
    window.addEventListener('open-recent-item', quick);
    const progress = bridge.onProgress?.(message => {
      if (message.startsWith('Reconnecting') || message.startsWith('Connection interrupted') || !message) setRecovery(message);
      else if (opening.current) setBusy(message);
    });
    window.addEventListener('hxscope-recent', show);
    window.addEventListener('keydown', shortcut);
    return () => {
      window.removeEventListener('open-recent-item', quick);
      progress?.();
      window.removeEventListener('hxscope-recent', show);
      window.removeEventListener('keydown', shortcut);
    };
  }, [bridge]);

  const words = query.toLowerCase().trim().split(/\s+/);
  const rows = (items ?? []).filter(i => {
    const text = (i.path + ' ' + location(i)).toLowerCase();
    return words.every(word => text.includes(word));
  });
  const active = Math.max(0, rows.findIndex(item => identity(item) === selected));
  useEffect(() => {
    document.getElementById('project-' + active)?.scrollIntoView({ block: 'nearest' });
  }, [active, query]);

  async function close() {
    const attempt = opening.current;
    if (attempt && (!await bridge.cancel?.() || opening.current !== attempt)) return;
    opening.current = null;
    setBusy('');
    setItems(null);
  }

  async function choose(item: Item) {
    if (opening.current) return;
    const attempt = Symbol();
    opening.current = attempt;
    setError('');
    setBusy(item.target.mode === 'ssh' ? 'Connecting to ' + item.target.host + '…' : 'Opening project…');
    try {
      const message = await bridge.connect!(item.target, item.path);
      if (opening.current !== attempt) return;
      if (message === alreadyOpen) setItems(null);
      else if (message) setError(message);
    } catch (err) {
      if (opening.current === attempt) setError(String(err));
    } finally {
      if (opening.current === attempt) {
        opening.current = null;
        setBusy('');
        input.current?.focus();
      }
    }
  }

  function remove(item: Item) {
    updateRecent(latest => latest.filter(i => identity(i) !== identity(item)));
    const next = rows[active + 1] ?? rows[active - 1];
    setSelected(next && identity(next));
    setError('');
    input.current?.focus();
  }

  if (recovery) return <div className="modal-backdrop recent-overlay">
    <div className="recent-panel"><div className="connecting" role="status">
      {recovery.startsWith('Reconnecting') && <LoaderCircle size={16}/>}{recovery}
      {recovery.startsWith('Connection interrupted') && <button className="btn-primary" onClick={() => bridge.retry?.()}>Retry</button>}
      <button className="btn-ghost" onClick={() => bridge.disconnect?.()}>Disconnect</button>
    </div></div>
  </div>;
  if (!items) return null;
  return <div className="modal-backdrop recent-overlay" onMouseDown={e => {
    if (e.target === e.currentTarget && !opening.current) close();
  }} onKeyDown={e => {
    if (e.key === 'Escape') close();
    if (busy || !rows.length || e.target !== input.current) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setSelected(identity(rows[(active + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length]));
    }
    if (e.key === 'Enter' && !e.nativeEvent.isComposing) void choose(rows[active]);
  }}>
    <section className="recent-panel" role="dialog" aria-modal="true" aria-label="Open Recent">
      {busy ? <div className="connecting" role="status"><LoaderCircle size={16}/>{busy}
        {busy !== 'Finishing…' && <button className="btn-ghost" onClick={close}>Cancel</button>}
      </div> : <>
        <input autoFocus ref={input} className="modal-input" role="combobox" aria-label="Search recent projects"
          aria-expanded aria-controls="project-list" aria-activedescendant={rows.length ? 'project-' + active : undefined}
          placeholder="Select a project to open" autoComplete="off" spellCheck={false}
          value={query} onChange={e => { setQuery(e.target.value); setSelected(undefined); setError(''); }}/>
        <div role="listbox" id="project-list" aria-label="Recent projects">
          {rows.map((item, idx) => {
            const { name, parent } = projectParts(item.path);
            return <div key={identity(item)} id={'project-' + idx} role="option" aria-selected={active === idx}
              className="recent-row" title={item.path} onMouseMove={() => setSelected(identity(item))}
              onClick={() => choose(item)}>
              <strong>{name}</strong>
              <span>[{location(item)}]</span>
              <small><bdi dir="ltr">{parent}</bdi></small>
              <button className="icon-close" style={item.pinned ? {opacity:1} : undefined}
                aria-label={item.pinned ? 'Unpin project' : 'Pin project'} onClick={e => {
                  e.stopPropagation();
                  updateRecent(latest => latest.map(i => identity(i) === identity(item)
                    ? { ...i, pinned: !item.pinned } : i));
                  setSelected(identity(item)); input.current?.focus();
                }}>{item.pinned ? <PinOff size={14}/> : <Pin size={14}/>}</button>
              <button className="icon-close" title="Remove from Recent" aria-label="Remove from Recent"
                onClick={e => { e.stopPropagation(); remove(item); }}><X size={15}/></button>
            </div>;
          })}
          {!rows.length && <div className="recent-empty">{items.length ? 'No matching projects' : 'No recent projects'}</div>}
        </div>
        {!!items.length && <button className="btn-ghost clear-history" onClick={() => {
          updateRecent(latest => latest.filter(i => i.pinned)); setSelected(undefined); setQuery(''); setError('');
        }}>Clear Recent History</button>}
        {error && <div className="error-banner" role="alert">{error}</div>}
      </>}
    </section>
  </div>;
}
