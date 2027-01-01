import { useEffect, useState } from 'react';
import { fetchSliceCache, setSliceCacheLimit, type SliceCacheSettings } from '../api';

const PRESETS_MB = [512, 1024, 2048, 4096, 8192] as const;

function formatMem(mb: number): string {
  if (mb >= 1024) {
    const gb = mb / 1024;
    return Number.isInteger(gb) ? `${gb} GB` : `${gb.toFixed(1)} GB`;
  }
  return `${mb} MB`;
}

export function SliceCacheSetting() {
  const [info, setInfo] = useState<SliceCacheSettings>();
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    fetchSliceCache()
      .then((res) => {
        if (!active) return;
        setInfo(res);
        setValue(String(res.slice_cache_mb));
      })
      .catch((e) => {
        if (active) setError(String(e));
      });
    return () => {
      active = false;
    };
  }, []);

  const minMb = info?.min_mb ?? 64;
  const maxMb = info?.max_mb ?? 32768;
  const saved = info?.slice_cache_mb;
  const limit = Number(value);
  const valid = Number.isSafeInteger(limit) && limit >= minMb && limit <= maxMb;

  const applyValue = async (nextMb: number) => {
    if (saving || saved === undefined || nextMb === saved) return;
    if (!Number.isSafeInteger(nextMb) || nextMb < minMb || nextMb > maxMb) return;
    setSaving(true);
    setError('');
    try {
      const result = await setSliceCacheLimit(nextMb);
      setInfo(result);
      setValue(String(result.slice_cache_mb));
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  };

  const usedMb = info ? Math.round(info.used_bytes / (1024 * 1024)) : 0;

  return (
    <div style={{ marginTop: 14 }}>
      <div className="pref-row">
        <label htmlFor="slice-cache-mb">Slice cache limit (MB)</label>
        <input
          id="slice-cache-mb"
          className="modal-input"
          type="number"
          min={minMb}
          max={maxMb}
          step={64}
          style={{ marginLeft: 'auto' }}
          value={value}
          disabled={saving || saved === undefined}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && valid) void applyValue(limit);
          }}
        />
        <button
          type="button"
          className="btn-primary"
          disabled={saving || !valid || saved === undefined || limit === saved}
          onClick={() => void applyValue(limit)}
        >
          {saving ? 'Saving…' : 'Apply'}
        </button>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
        {PRESETS_MB.filter((mb) => mb >= minMb && mb <= maxMb).map((mb) => (
          <button
            key={mb}
            type="button"
            className="btn-ghost"
            style={{
              padding: '2px 8px',
              fontSize: 11,
              borderColor: saved === mb ? 'var(--accent)' : undefined,
              color: saved === mb ? 'var(--accent)' : undefined,
            }}
            disabled={saving || saved === undefined || saved === mb}
            onClick={() => void applyValue(mb)}
          >
            {formatMem(mb)}
          </button>
        ))}
      </div>
      <p className="pref-hint">
        Maximum decoded MS1 slice memory kept in RAM for fast peptide switching and curation.
        Default is 2048 MB (2 GB).
        {info && (
          <>
            {' '}
            Currently using {usedMb} MB / {formatMem(info.slice_cache_mb)} ({info.cached_slices}{' '}
            cached {info.cached_slices === 1 ? 'slice' : 'slices'}).
          </>
        )}
      </p>
      {saved !== undefined && !valid && (
        <div className="pref-error" role="alert">
          Enter a whole number between {minMb} and {maxMb} MB.
        </div>
      )}
      {error && (
        <div className="pref-error" role="alert">
          {error}
        </div>
      )}
    </div>
  );
}
