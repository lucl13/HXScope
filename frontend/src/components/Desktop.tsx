import { shortcut, usePreferences } from '../shortcuts';
import { useEffect, useState } from 'react';
import { ArrowLeft, ArrowRight, ChevronDown, FlaskConical, Laptop, LoaderCircle, Power, Server, Settings, Settings2, X } from 'lucide-react';
import { alreadyOpen, parseAddress, type Remote, type Target } from '../../../electron/target';
import { desktopSession } from '../api';
import { RecentButton, WelcomeRecent } from './Recent';
import './desktop.css';

const bridge = window.hxscope;
const historyKey = 'hxscope.ssh.recent';
const defaults: Remote = { mode: 'ssh', host: '', backend: 'auto', port: 8765, python: '', source: '' };

export function useDesktopActivity(name: string, active: boolean) {
  useEffect(() => {
    if (!active || !bridge?.activity) return;
    const id = desktopSession.id;
    bridge.activity(id, name, true);
    return () => bridge.activity?.(id, name, false);
  }, [name, active]);
}

function recent(): Remote[] {
  try {
    const hosts: (Remote & { attach?: boolean })[] = JSON.parse(localStorage.getItem(historyKey) || '[]');
    return hosts.map(({ attach, ...h }) => ({ ...h, backend: h.backend ?? (attach ? 'attach' : 'custom') }));
  } catch { return []; }
}

export function SettingsButton() {
  const { keys } = usePreferences();
  return <button className="btn-ghost app-settings" aria-label="Settings" title={`Settings (${shortcut(keys.settings)})`}
    onClick={() => window.dispatchEvent(new Event('hxscope-settings'))}><Settings size={14}/></button>;
}

export function DesktopStart() {
  const { showAliases } = usePreferences();
  const [hosts] = useState(recent);
  const [aliases, setAliases] = useState<string[]>([]);
  const [remote, setRemote] = useState(Boolean(desktopSession.error && hosts.length));
  const [options, setOptions] = useState(defaults);
  const [advanced, setAdvanced] = useState(false);
  const [error, setError] = useState(desktopSession.error || '');
  const [busy, setBusy] = useState('');
  useDesktopActivity('hosts', remote);
  const change = (values: Partial<Remote>) => setOptions({ ...options, ...values });
  const choices = [...hosts, ...aliases.filter(a => !hosts.some(h => h.host === a))
    .map(host => ({ ...defaults, host }))].filter(h => h.host.toLowerCase().includes(options.host.trim().toLowerCase()));

  useEffect(() => bridge?.onProgress?.(message => setBusy(value => value ? message : '')), []);
  useEffect(() => {
    let live = true;
    if (remote && showAliases) bridge?.aliases?.().then(items => { if (live) setAliases(items); });
    else setAliases([]);
    return () => { live = false; };
  }, [remote, showAliases]);

  async function connect(next: Target) {
    setError('');
    try {
      if (next.mode === 'ssh') {
        const { host, sshPort } = parseAddress(next.host);
        next = { ...next, host, sshPort: sshPort ?? next.sshPort };
      }
      setBusy(next.mode === 'ssh' ? 'Connecting to ' + next.host + '…' : next.demo ? 'Opening demo…' : 'Starting…');
      const message = await bridge!.connect!(next);
      if (message) {
        sessionStorage.removeItem('hxscope.start');
        setError(message === alreadyOpen ? '' : message);
        setBusy('');
        return;
      }
      if (next.mode === 'ssh') {
        const { host, sshPort } = next;
        const saved = [next, ...hosts.filter(h => h.host !== host || h.sshPort !== sshPort)];
        try { localStorage.setItem(historyKey, JSON.stringify(saved.slice(0, 8))); }
        catch { /* History is optional. */ }
      }
    } catch (e) {
      setBusy('');
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  useEffect(() => {
    const ssh = () => switchScreen(true);
    const demo = () => void connect({ mode: 'local', demo: true });
    const start = (e: Event) => {
      sessionStorage.setItem('hxscope.start', e.type);
      void connect({ mode: 'local', demo: false });
    };
    window.addEventListener('hxscope-ssh', ssh);
    window.addEventListener('hxscope-demo', demo);
    window.addEventListener('hxscope-new', start);
    window.addEventListener('hxscope-open', start);
    return () => {
      window.removeEventListener('hxscope-ssh', ssh);
      window.removeEventListener('hxscope-demo', demo);
      window.removeEventListener('hxscope-new', start);
      window.removeEventListener('hxscope-open', start);
    };
  }, []);

  function switchScreen(showHosts: boolean) {
    setRemote(showHosts);
    setError('');
    setOptions(defaults);
    setAdvanced(false);
  }

  return <main className="desktop-start">
    <SettingsButton/>
    <div className="connection-panel">
      <div className="app-logo"><span className="logo-hx">HX</span><span className="logo-scope">Scope</span></div>
      {busy ? <div className="connecting" role="status"><LoaderCircle size={16}/>{busy}
        <button className="btn-ghost" onClick={() => bridge?.disconnect?.()}>Cancel</button>
      </div> : remote ? <form onSubmit={e => { e.preventDefault(); connect(options); }}
        onKeyDown={e => { if (e.key === 'Escape') switchScreen(false); }}>
        <div className="ssh-heading">
          <button type="button" className="btn-ghost" aria-label="Back" onClick={() => switchScreen(false)}><ArrowLeft size={17}/></button>
          <strong>Connect to Host</strong>
          <button type="button" className="btn-ghost" title="Advanced SSH settings" aria-label="Advanced SSH settings"
            aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}><Settings2 size={17}/></button>
        </div>
        <div className="ssh-address">
          <input className="modal-input" required autoFocus aria-label="SSH host" placeholder="user@host or SSH alias"
            spellCheck={false} autoComplete="off" value={options.host}
            onChange={e => { setError(''); change({ host: e.target.value }); }}/>
          <button className="btn-primary" disabled={!options.host.trim()}>Connect <ArrowRight size={15}/></button>
        </div>
        {advanced ? <div className="ssh-settings">
          <label>SSH port<input className="modal-input" type="number" min="1" max="65535" placeholder="Default"
            value={options.sshPort ?? ''} onChange={e => change({ sshPort: Number(e.target.value) || undefined })}/></label>
          <label>Backend<select className="modal-input" value={options.backend}
            onChange={e => change({ backend: e.target.value as Remote['backend'] })}>
            <option value="auto">Automatic</option>
            <option value="custom">Custom environment</option>
            <option value="attach">Running server</option>
          </select></label>
          {options.backend === 'attach' && <label>Backend port
            <input className="modal-input" type="number" min="1" max="65535" required
              value={options.port || ''} onChange={e => change({ port: Number(e.target.value) })}/>
          </label>}
          {options.backend === 'custom' && <>
            <label>Server Python<input className="modal-input" placeholder="python3" value={options.python}
              onChange={e => change({ python: e.target.value })}/></label>
            <label>Backend directory<input className="modal-input" placeholder="Installed HXScope" value={options.source}
              onChange={e => change({ source: e.target.value })}/></label>
          </>}
        </div> : <div className="ssh-choices">
          {choices.map(h => <button type="button" className="launch-action" key={h.host + ':' + h.sshPort} onClick={() => connect(h)}>
            <Server size={16}/><span>{h.host}{h.sshPort && ':' + h.sshPort}</span>
            {h.backend !== 'auto' && <small>{h.backend === 'attach' ? 'Port ' + h.port : 'Custom'}</small>}
            <ArrowRight size={15}/>
          </button>)}
        </div>}
      </form> : <>
        <button className="launch-action" onClick={() => connect({ mode: 'local', demo: false })}>
          <Laptop size={19}/><span>Local</span><ArrowRight size={16}/>
        </button>
        <button className="launch-action" onClick={() => switchScreen(true)}>
          <Server size={19}/><span>Connect to Host…</span><small>SSH</small><ArrowRight size={16}/>
        </button>
        <RecentButton welcome/>
        <button className="launch-action" onClick={() => connect({ mode: 'local', demo: true })}>
          <FlaskConical size={19}/><span>Explore the demo</span><ArrowRight size={16}/>
        </button>
        <WelcomeRecent/>
      </>}
      {error && <div className="error-banner" role="alert">{error}</div>}
    </div>
  </main>;
}

export function ConnectionButton({ path, statusBar = false }: { path?: string | null; statusBar?: boolean }) {
  const [open, setOpen] = useState(false);
  const target = desktopSession.target;
  if (!target) return null;
  const ssh = target.mode === 'ssh';
  const label = ssh ? 'SSH: ' + target.host : 'Local';
  return <>
    <button
      className={statusBar ? `status-remote connection-badge${ssh ? ' ssh' : ''}` : 'btn-ghost connection-badge'}
      onClick={() => setOpen(true)}
      title={label + ' • Manage connection'}
    >
      {ssh ? <Server size={12}/> : <Laptop size={12}/>} <span>{label}</span>{!statusBar && <ChevronDown size={13}/>}
    </button>
    {open && <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) setOpen(false); }}>
      <div className="modal-box session-info">
        <button className="icon-close" onClick={() => setOpen(false)} aria-label="Close"><X size={16}/></button>
        <h3>{label}</h3>
        <strong>{ssh ? 'Server project' : 'Local project'}</strong>
        <code>{path || 'No project open'}</code>
        <p>Downloads are saved locally. {ssh && target.backend === 'attach'
          ? 'Disconnecting leaves the server running.' : 'Disconnecting stops the backend and any running jobs.'}</p>
        <button className="btn-ghost" onClick={() => bridge?.disconnect?.()}>
          <Power size={14}/> Disconnect
        </button>
      </div>
    </div>}
  </>;
}
