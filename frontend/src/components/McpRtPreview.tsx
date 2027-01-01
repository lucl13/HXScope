import { Mobilogram } from './Mobilogram';
import { SpectrumDivider } from './SpectrumLayout';
import React, { useEffect, useState } from 'react';
import { fetchMcpPreview } from '../api';
import type { PlotColorsConfig, TimepointRowData } from '../types';
import { XicCanvas } from './XicCanvas';
import { EnvelopeCanvas } from './EnvelopeCanvas';

type Props = {
  eventId: string;
  row: TimepointRowData;
  runLabel?: string;
  mzRange: [number, number];
  refCentroidMz: number;
  showPfnet: boolean;
  theme: 'light' | 'dark';
  plotColors: PlotColorsConfig;
  onDismiss: () => void;
};

const ignore = () => {};
type Trial = Pick<TimepointRowData, 'measurement' | 'envelope'>;

export function McpRtPreview({ eventId, row, runLabel, mzRange, refCentroidMz, showPfnet, theme, plotColors, onDismiss }: Props) {
  const [trial, setTrial] = useState<Trial>();
  const [error, setError] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    let active = true;
    fetchMcpPreview(eventId).then(data => {
      if (active) setTrial(data);
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [eventId]);

  if (!trial) return <div className="rt-preview-bar">
    {error ? 'Preview unavailable' : 'Loading RT preview…'}
    <button className="btn-ghost" onClick={onDismiss}>Dismiss</button>
  </div>;

  const original = row.measurement;
  const candidate = trial.measurement;
  const selected = saved ? row : trial;
  const m = selected.measurement;
  const lo = Math.min(original.rt_start_min, candidate.rt_start_min);
  const hi = Math.max(original.rt_end_min, candidate.rt_end_min);
  const pad = Math.max(0.06, (hi - lo) * 0.5);
  const range = (v: typeof m) => v.rt_start_min.toFixed(4) + '–' + v.rt_end_min.toFixed(4);
  const uptake = (v: typeof m) => v.uptake_da == null ? '—' : v.uptake_da.toFixed(4) + ' D';

  return <section className="rt-preview" aria-label="MCP RT preview">
    <div className="rt-preview-bar" role="status">
      <strong>RT preview · Unsaved</strong>
      <span>{runLabel || row.label}</span>
      <button className="btn-ghost" onClick={() => setSaved(v => !v)}>
        {saved ? 'Show preview' : 'Show saved'}
      </button>
      <button className="btn-ghost" onClick={onDismiss}>Dismiss</button>
    </div>
    <div className="tp-card active">
      <div className="tp-plot-col">
        <XicCanvas xic={row.xic} rtRange={[lo - pad, hi + pad]} theme={theme}
          rtStart={m.rt_start_min} rtEnd={m.rt_end_min}
          savedWindow={saved ? undefined : [original.rt_start_min, original.rt_end_min]}
          refApexRt={row.ref_apex_rt ?? null} onFocusRow={ignore} onDragChange={ignore} />
      </div>
      <Mobilogram row={row} theme={theme} />
      <div className="tp-plot-col">
        <EnvelopeCanvas envelope={selected.envelope} theme={theme} mzRange={mzRange}
          refCentroidMz={refCentroidMz} showPfnet={showPfnet} plotColors={plotColors}
          onToggleMaskChannel={ignore} onFocusRow={ignore} />
      </div>
      <div className="tp-status-col">
        <strong>{saved ? 'Saved' : 'Preview'} · {m.fit_mode}</strong>
        <span className="rt-original">Saved · {range(original)} min</span>
        <span className="rt-candidate">Trial · {range(candidate)} min</span>
        <div className="kv"><span>Fit R²</span><span>{original.r2.toFixed(4)} → {candidate.r2.toFixed(4)}</span></div>
        <div className="kv"><span>Uptake</span><span>{uptake(original)} → {uptake(candidate)}</span></div>
        <span>Read only · Esc to dismiss</span>
      </div>
      <SpectrumDivider />
    </div>
  </section>;
}
