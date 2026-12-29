import { useEffect, useState } from 'react';
import { shortcut, usePreferences } from '../shortcuts';
import { History, Redo2, X } from 'lucide-react';
import { listTasks, type Task, desktopSession, projectHistory, type ReviewLog } from '../api';
import { ConnectionButton } from './Desktop';
import { targetKey } from '../../../electron/target';
import type { ProjectSummary } from '../types';

function viewKey(path: string) {
  return 'hxscope.view:' + targetKey(desktopSession.target!) + ':' + path;
}

export function lastView(project: ProjectSummary) {
  const fallback = { peptide: project.peptides?.[0]?.peptide_id ?? null, grid: false };
  if (!desktopSession.target || !project.project_dir) return fallback;
  try {
    const saved = JSON.parse(localStorage.getItem(viewKey(project.project_dir)) || 'null');
    if (saved && project.peptides?.some(p => p.peptide_id === saved.peptide)) return saved as typeof fallback;
  } catch { /* Use the first peptide. */ }
  return fallback;
}

export function useView(path: string | null | undefined, peptide: number | null, grid: boolean) {
  useEffect(() => {
    if (!desktopSession.target || !path || peptide === null) return;
    try { localStorage.setItem(viewKey(path), JSON.stringify({ peptide, grid })); }
    catch { /* Optional preferences. */ }
  }, [path, peptide, grid]);
}

export function useHistoryState(path?: string | null) {
  const [log, setLog] = useState<ReviewLog>();
  const [error, setError] = useState('');
  const [status, setStatus] = useState('Saved');
  const [pending, setPending] = useState(true);
  useEffect(() => {
    if (!path || !desktopSession.id) return;
    let revision = 0;
    const refresh = async () => {
      const id = ++revision;
      setPending(true);
      try {
        const data = await projectHistory();
        if (revision === id) { setLog(data); setError(''); }
      } catch (e) {
        if (revision === id) { setLog(undefined); setError(String(e)); }
      } finally {
        if (revision === id) setPending(false);
      }
    };
    const update = (e: Event) => {
      const next = (e as CustomEvent<string>).detail;
      setStatus(next);
      if (next === 'Saving…') {
        revision++;
        setPending(true);
      } else void refresh();
    };
    void refresh();
    window.addEventListener('hxscope-save', update);
    const off = window.hxscope?.onProgress?.((_, summary) => {
      if (!summary) return;
      setStatus(previous => previous === 'Saved' ? previous : 'Reconnected · Check last edit');
      void refresh();
    });
    return () => { revision++; off?.(); window.removeEventListener('hxscope-save', update); };
  }, [path]);
  return {
    status, log, error,
    undo: !pending && !!log?.entries.some(r => r.applied),
    redo: !pending && !!log?.entries.some(r => !r.applied),
  };
}

export function WorkspaceBar({ project, move, open, review }: {
  review: ReturnType<typeof useHistoryState>;
  open: (path: string) => void;
  project: ProjectSummary | null;
  move: (direction: 'undo' | 'redo') => void;
}) {
  const { keys } = usePreferences();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [panel, setPanel] = useState(false);
  const [latency, setLatency] = useState('');
  const [taskError, setTaskError] = useState('');
  const [restored, setRestored] = useState(desktopSession.restored);
  const active = tasks.find(t => t.status === 'queued' || t.status === 'running');
  useEffect(() => {
    let live = true;
    let timer: number;
    async function poll() {
      const start = performance.now();
      let delay = 8000;
      try {
        const rows = await listTasks();
        if (!live) return;
        setTasks(rows);
        setLatency(Math.round(performance.now() - start) + ' ms');
        setTaskError('');
        if (rows.some(r => ['queued','running'].includes(r.status))) delay = 1200;
      } catch (err) {
        if (live) { setTaskError(String(err)); setLatency('Unavailable'); }
      }
      if (live) timer = window.setTimeout(poll, delay);
    }
    void poll();
    const display = () => setPanel(true);
    window.addEventListener('hxscope-tasks', display);
    return () => { live = false; clearTimeout(timer); window.removeEventListener('hxscope-tasks', display); };
  }, [panel]);
  const [show, setShow] = useState(false);
  const { log, error, status, undo, redo } = review;
  useEffect(() => {
    const history = () => setShow(true);
    window.addEventListener('hxscope-history', history);
    return () => window.removeEventListener('hxscope-history', history);
  }, []);
  const counts = project?.confidence_counts || {};
  return <footer className="workspace-bar" data-undo={undo} data-redo={redo}>
    <ConnectionButton path={project?.project_dir} statusBar />
    {project?.loaded && <>
      <span className="status-qc" title="Measurement confidence counts (High / Medium / Low)">
        <span className="status-qc-item high"><span className="sdot" />{counts.high || 0}</span>
        <span className="status-qc-item med"><span className="sdot" />{counts.medium || 0}</span>
        <span className="status-qc-item low"><span className="sdot" />{counts.low || 0}</span>
      </span>
      <span className="status-sep" />
      <span>{project.reviewed_count || 0}/{project.peptides?.length ?? 0} reviewed</span>
      <span className="status-sep" />
      <span className={status === 'Save failed' ? 'save-error' : ''} role="status">{status}</span>
      <button onClick={() => setShow(true)}><History size={12}/> History</button>
      <button disabled={!redo} onClick={() => move('redo')} title={`Redo (${shortcut(keys.redo)})`}><Redo2 size={12}/> Redo</button>
    </>}
    <span style={{ flex: 1 }}/>
    {restored && <button onClick={() => setRestored(false)}>Session restarted · Check pending edits and jobs ×</button>}
    {desktopSession.target?.mode === 'ssh' && <span className="status-meta" title="Server round trip">{taskError ? 'SSH' : 'SSH connected'} · {latency}</span>}
    <button onClick={() => setPanel(true)}>Tasks{active && ' · ' + active.current + '/' + active.total}</button>
    {panel && <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) setPanel(false); }}>
      <section className="modal-box work-list" role="dialog" aria-label="Background Tasks">
        <button className="icon-close" aria-label="Close tasks" onClick={() => setPanel(false)}><X size={16}/></button>
        <h3>Background Tasks</h3>
        {taskError ? <p>{taskError}</p> : !tasks.length && <p>No tasks in this session</p>}
        {tasks.map(t => <div key={t.job_id}>
          <div className="work-entry"><strong>{t.name}</strong><span>{t.status}</span></div>
          {t.status === 'running' && <progress max={t.total} value={t.current}/>}
          <p>{t.error || t.message}</p>
          {t.result?.project_dir && <button disabled={!!active} onClick={() => {
            setPanel(false); open(t.result!.project_dir);
          }}>Open Project</button>}
          {!!t.logs.length && <details><summary>Log</summary>{t.logs.map((l,i) => <code key={i}>{l}</code>)}</details>}
        </div>)}
      </section>
    </div>}
    {show && <div className="modal-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) setShow(false); }}>
      <section className="modal-box work-list" role="dialog" aria-label="Edit History">
        <button className="icon-close" aria-label="Close history" onClick={() => setShow(false)}><X size={16}/></button>
        <h3>Edit History</h3>
        {error && <div className="error-banner">{error}</div>}
        {log && <>
          <div className="work-actions">
            <button disabled={!undo} onClick={() => move('undo')}>Undo</button>
            <button disabled={!redo} onClick={() => move('redo')}>Redo</button>
          </div>
          {!log.entries.length && <p>No edits yet</p>}
          {log.entries.map(r => <div className="work-entry" key={r.id}>
            <span>{r.label}{!r.applied && ' · Undone'}</span><time>{new Date(r.created).toLocaleString('en-US')}</time>
          </div>)}
          {log.backups.length > 0 && <h4>Database backups</h4>}
          {log.backups.map(path => <code key={path}>{path}</code>)}
        </>}
      </section>
    </div>}
  </footer>;
}
