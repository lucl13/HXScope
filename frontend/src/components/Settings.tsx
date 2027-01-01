import { useEffect, useRef, useState } from 'react';
import { CloudDownload, FlaskConical, Keyboard, Monitor, RotateCcw, Server, X } from 'lucide-react';
import { applyPreferences, commandIds, commands, fields, fits, integerField, type Command, type Numeric, type Patch, type Preferences } from '../../../electron/preferences';
import { keyCombo, mac, matchKey, original, shortcut, usePreferences } from '../shortcuts';
import { useDesktopActivity } from './Desktop';
import { hasActiveProject } from '../api';
import { HistoryLimitSetting } from './HistoryLimitSetting';
import { SliceCacheSetting } from './SliceCacheSetting';
import './settings.css';

const sections = [
  ['General', Monitor], ['Updates', CloudDownload], ['Remote SSH', Server],
  ['Analysis', FlaskConical], ['Keyboard Shortcuts', Keyboard],
] as const;
type Section = typeof sections[number][0];

function KeyEditor({ save }: { save: (patch: Patch) => void }) {
  const { keys } = usePreferences();
  const [search, setSearch] = useState('');
  const [record, setRecord] = useState<Command>();
  const [error, setError] = useState('');
  const bind = (id: Command, key: string) => {
    const conflict = key && commandIds.find(other => other !== id && keys[other] === key);
    if (conflict) {
      setError('Already assigned to ' + commands[conflict][0]);
      return;
    }
    setError('');
    save({ keys: { [id]: key } });
  };
  useEffect(() => {
    if (!record) return;
    const capture = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (['Meta', 'Alt', 'Shift', 'Control'].includes(e.key) || e.repeat) return;
      setRecord(undefined);
      if (e.key !== 'Escape') bind(record, keyCombo(e));
    };
    window.hxscope!.recording(true);
    window.addEventListener('keydown', capture, true);
    return () => {
      window.hxscope!.recording(false);
      window.removeEventListener('keydown', capture, true);
    };
  }, [record, keys]);
  const rows = commandIds.filter(id => (commands[id][0] + ' ' + shortcut(keys[id])).toLowerCase().includes(search.toLowerCase().trim()));
  return <>
    <div className="key-filter">
      <input className="modal-input" type="search" aria-label="Search commands" placeholder="Search commands"
        value={search} onChange={e => setSearch(e.target.value)}/>
      <button className="btn-ghost" onClick={() => { setError(''); save({ keys: original.keys }); }}>Reset All</button>
    </div>
    {error && <div className="pref-error" role="alert">{error}</div>}
    <div className="key-list">
      {rows.map(id => <div className="pref-row" key={id}>
        <span>{commands[id][0]}</span>
        <button className="binding" aria-label={'Change shortcut for ' + commands[id][0]} aria-pressed={record === id}
          onBlur={() => setRecord(undefined)}
          onClick={() => { setError(''); setRecord(record === id ? undefined : id); }}>
          {record === id ? 'Press keys…' : shortcut(keys[id]) || 'Add'}
        </button>
        <button className="btn-ghost" disabled={keys[id] === original.keys[id]} title="Reset shortcut"
          aria-label={'Reset ' + commands[id][0]} onClick={() => bind(id, original.keys[id])}><RotateCcw size={14}/></button>
      </div>)}
      {!rows.length && <p>No matching commands</p>}
    </div>
  </>;
}

export function SettingsPanel() {
  const prefs = usePreferences();
  const [section, setSection] = useState<Section>();
  const [error, setError] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  useDesktopActivity('settings', !!section);
  useEffect(() => {
    const show = (event: Event) => {
      if (document.querySelector('.modal-backdrop, .connecting')) return;
      setError('');
      setSection(event.type === 'hxscope-settings' ? 'General' : 'Keyboard Shortcuts');
    };
    const off = window.hxscope!.onCommand?.(action => {
      if (action === 'dismiss-settings') setSection(undefined);
    });
    window.addEventListener('hxscope-settings', show);
    window.addEventListener('hxscope-shortcuts', show);
    return () => {
      off?.();
      window.removeEventListener('hxscope-settings', show);
      window.removeEventListener('hxscope-shortcuts', show);
    };
  }, []);
  useEffect(() => {
    if (section && !dialog.current?.open) dialog.current?.showModal();
  }, [section]);
  if (!section) return null;

  async function save(patch: Patch) {
    try {
      applyPreferences(prefs, patch, mac);
      setError('');
      await window.hxscope!.savePreferences(patch);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save settings.');
    }
  }

  const number = (id: Numeric) => {
    const [label, , min, max] = fields[id];
    return <label className="pref-row" key={id}>{label}
      <input className="modal-input" type="number" min={min} max={max}
        step={integerField(id) ? 1 : 'any'}
        key={prefs[id]} defaultValue={prefs[id]} required
        onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); }}
        onBlur={e => {
          const input = e.currentTarget;
          if (!input.validity.valid) {
            setError(label + (max === undefined ? ` must be at least ${min}.` : ` must be between ${min} and ${max}.`));
            input.value = String(prefs[id]);
          } else if (input.valueAsNumber !== prefs[id]) void save({ [id]: input.valueAsNumber });
        }}/>
    </label>;
  };
  return <div className="modal-backdrop pref-overlay">
    <dialog className="pref-panel" aria-label="Settings" ref={dialog} onCancel={() => setSection(undefined)}
      onKeyDown={e => {
        if (matchKey(e.nativeEvent, prefs.keys) === 'close') {
          e.preventDefault();
          e.stopPropagation();
          setSection(undefined);
        }
      }}>
      <nav><h2>Settings</h2>
        {sections.map(([name, Icon]) => <button key={name} aria-current={name === section}
          onClick={() => { setSection(name); setError(''); }}><Icon size={16}/>{name}</button>)}
      </nav>
      <section>
        <header><h3>{section === 'Analysis' ? 'Analysis defaults for new projects' : section}</h3>
          <button className="btn-ghost" aria-label="Close Settings" onClick={() => setSection(undefined)}><X size={18}/></button>
        </header>
        {error && <div className="pref-error" role="alert">{error}</div>}
        {section === 'General' && <>
          <label className="pref-row">Color theme
            <select className="modal-input" value={prefs.theme} onChange={e => save({ theme: e.target.value as Preferences['theme'] })}>
              <option value="dark">One Dark</option><option value="light">One Light</option>
            </select>
          </label>
          {number('qcWorkers')}
          <p className="pref-hint">Batch QC uses up to this many processes on the local or SSH host,
            limited by available CPUs. The default is 4. Changes apply to the next peptide.</p>
          {hasActiveProject() && <HistoryLimitSetting/>}
          {hasActiveProject() && <SliceCacheSetting/>}
        </>}
        {section === 'Updates' && <>
          <label className="pref-row">Automatically check for updates
            <input type="checkbox" checked={prefs.autoCheck} onChange={e => save({ autoCheck: e.target.checked })}/>
          </label>
          <div className="pref-row"><button className="btn-ghost" onClick={() => {
            setSection(undefined); window.hxscope!.update?.('check');
          }}>Check for Updates…</button></div>
        </>}
        {section === 'Remote SSH' && <>
          <label className="pref-row">Show hosts from OpenSSH config
            <input type="checkbox" checked={prefs.showAliases} onChange={e => save({ showAliases: e.target.checked })}/>
          </label>
          {number('sshTimeout')}
        </>}
        {section === 'Analysis' && <>
          {number('ppmTolerance')}{number('d2oFraction')}{number('ntermFastExchange')}
          {number('refRtWindow')}{number('deutRtWindow')}
          <label className="pref-row">Envelope fit mode
            <select className="modal-input" value={prefs.fit} onChange={e => save({ fit: e.target.value as Preferences['fit'] })}>
              {Object.entries(fits).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
          <div className="pref-row"><button className="btn-ghost" onClick={() => save({
            ppmTolerance: original.ppmTolerance, d2oFraction: original.d2oFraction, ntermFastExchange: original.ntermFastExchange,
            refRtWindow: original.refRtWindow, deutRtWindow: original.deutRtWindow, fit: original.fit,
          })}>Reset Analysis Defaults</button></div>
        </>}
        {section === 'Keyboard Shortcuts' && <KeyEditor save={save}/>}
      </section>
    </dialog>
  </div>;
}
