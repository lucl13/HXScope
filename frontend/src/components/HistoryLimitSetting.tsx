import { useEffect, useState } from 'react';
import { projectHistory, setHistoryLimit } from '../api';

export function HistoryLimitSetting() {
  const [saved, setSaved] = useState<number>();
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    projectHistory().then(({ max_history }) => {
      if (!active) return;
      if (max_history === undefined) {
        setError('Update the HXScope backend to change the history limit.');
        return;
      }
      setSaved(max_history);
      setValue(String(max_history));
    }).catch(e => { if (active) setError(String(e)); });
    return () => { active = false; };
  }, []);

  const limit = Number(value);
  const valid = Number.isSafeInteger(limit) && limit > 0;
  const apply = async () => {
    if (!valid || saving || limit === saved) return;
    setSaving(true);
    setError('');
    try {
      const result = await setHistoryLimit(limit);
      setSaved(result.max_history);
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  };

  return <div>
    <div className="pref-row">
      <label htmlFor="max-history">Max history</label>
      <input id="max-history" className="modal-input" type="number" min={1} step={1}
        style={{ marginLeft: 'auto' }} value={value} disabled={saving || saved === undefined}
        onChange={e => setValue(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') void apply(); }}/>
      <button className="btn-primary" disabled={saving || !valid || saved === undefined || limit === saved}
        onClick={apply}>{saving ? 'Saving…' : 'Apply'}</button>
    </div>
    <p className="pref-hint">
      Keep up to this many human and agent edits in this project. The default is 100.
      Older edits are removed on the next new edit.
    </p>
    {saved !== undefined && !valid && <div className="pref-error" role="alert">Enter a positive whole number.</div>}
    {error && <div className="pref-error" role="alert">{error}</div>}
  </div>;
}
