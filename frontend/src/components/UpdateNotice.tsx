import { useEffect, useState } from 'react';
import { ArrowDownToLine, CircleAlert, X } from 'lucide-react';
import type { UpdateState } from '../../../electron/target';

export function UpdateNotice() {
  const [state, setState] = useState<UpdateState>({ phase: 'idle' });
  const bridge = window.hxscope;
  useEffect(() => bridge?.onUpdate?.(setState), [bridge]);
  useEffect(() => {
    if (state.phase !== 'current') return;
    const timer = window.setTimeout(() => setState({ phase: 'idle' }), 4500);
    return () => window.clearTimeout(timer);
  }, [state]);
  if (!bridge || state.phase === 'idle') return null;
  const later = () => bridge.update?.('later');
  const cancel = state.phase === 'downloading' || state.phase === 'ready';
  const message = state.phase === 'available'
    ? `HXScope ${state.version}${state.prerelease ? ' (pre-release)' : ''} is available.`
    : state.phase === 'downloading'
    ? state.percent < 100 ? `Downloading update… ${state.percent}%` : 'Preparing update…'
    : {
      checking: 'Checking for updates…', current: 'HXScope is up to date.',
      ready: 'Close all workspaces to restart and update.',
      installing: 'Restarting HXScope…', error: 'Could not update HXScope.',
    }[state.phase];
  return <aside className="update-notice" aria-label="Software update">
    <div className="update-message">
      {state.phase === 'error' ? <CircleAlert size={17}/> : <ArrowDownToLine size={17}/>}
      <span role="status">{message}</span>
      {!['available', 'installing', 'checking'].includes(state.phase) &&
        <button aria-label={cancel ? 'Cancel update' : 'Dismiss'} onClick={later}><X size={15}/></button>}
    </div>
    {state.phase === 'available' && <>
      <small>HXScope will restart when all workspaces are closed.</small>
      <div className="update-actions">
        <button onClick={later}>Later</button>
        <button className="btn-primary" onClick={() => bridge.update?.('update')}>Update</button>
      </div>
    </>}
    {state.phase === 'error' && <div className="update-actions">
      <button onClick={() => bridge.update?.('releases')}>View Releases</button>
      <button className="btn-primary" onClick={() => bridge.update?.('check')}>Retry</button>
    </div>}
    {state.phase === 'downloading' && <progress value={state.percent} max={100} aria-label="Download progress"/>}
  </aside>;
}
