import React, { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { fetchMobilograms } from '../api';
import type { Mobilograms, PeptideDetailResponse, TimepointRowData } from '../types';
import { XicCanvas } from './XicCanvas';

type Range = [number, number];
type View = {
  data: Mobilograms | null | undefined;
  bounds: Range;
  pending: boolean;
};
const Context = createContext<View | null>(null);

export function MobilityStatus({ row }: { row: TimepointRowData }) {
  const view = useContext(Context);
  const window = row.measurement.mobility_window;
  if (!window && !view?.data?.traces[row.file.file_id]) return null;
  return <div className="kv kv-mobility">
    <span className="kv-k">1/K₀</span>
    <span className="kv-v">{window ? window.map(x => x.toFixed(4)).join('–') : 'Full range'}</span>
  </div>;
}

function peakRange(bounds: Range, peak: Range | null | undefined, x: number[], y: number[]): Range {
  const center = peak ? (peak[0] + peak[1]) / 2 : x[y.indexOf(Math.max(...y))];
  const span = Math.min(bounds[1] - bounds[0], Math.max(0.16, peak ? 3.2 * (peak[1] - peak[0]) : 0));
  const lo = Math.max(bounds[0], Math.min(center - span / 2, bounds[1] - span));
  return [lo, lo + span];
}

type RowState = {
  fid: number;
  isRef: boolean;
  start: number;
  end: number;
  refMob: [number, number] | null;
};

type CachedMobilogramEntry = {
  owner: string;
  key: string;
  rowStates: RowState[];
  data: Mobilograms;
};

const mobilogramCache = new Map<string, CachedMobilogramEntry>();
const MAX_MOBILOGRAM_CACHE = 48;

export function buildMobilogramMeta(project: string | null, detail: PeptideDetailResponse | null) {
  const pid = detail?.peptide.peptide_id;
  const owner = JSON.stringify([project, pid, detail?.config.ppm_tolerance, detail?.rows.map(r => r.file.path)]);
  const rowStates: RowState[] =
    detail?.rows.map((r) => ({
      fid: r.file.file_id,
      isRef: r.file.role === 'reference',
      start: r.measurement.rt_start_min,
      end: r.measurement.rt_end_min,
      refMob: r.file.role === 'reference' ? r.measurement.mobility_window ?? null : null,
    })) ?? [];
  const key = JSON.stringify(rowStates.map(r => [r.start, r.end, r.refMob]));
  return { pid, owner, rowStates, key };
}

export function cacheMobilograms(project: string | null, detail: PeptideDetailResponse, data: Mobilograms) {
  const { owner, rowStates, key } = buildMobilogramMeta(project, detail);
  mobilogramCache.delete(owner);
  mobilogramCache.set(owner, { owner, key, rowStates, data });
  if (mobilogramCache.size > MAX_MOBILOGRAM_CACHE) {
    const oldest = mobilogramCache.keys().next().value;
    if (oldest !== undefined) mobilogramCache.delete(oldest);
  }
}

export function clearMobilogramCache() {
  mobilogramCache.clear();
}

function mergePartialMobilograms(base: Mobilograms, delta: Mobilograms): Mobilograms {
  const axes = [...base.axes];
  const traces = { ...base.traces };
  const findOrAddAxis = (axis: number[]) => {
    const idx = axes.findIndex(
      (a) => a.length === axis.length && (a.length === 0 || (a[0] === axis[0] && a[a.length - 1] === axis[axis.length - 1])),
    );
    if (idx >= 0) return idx;
    axes.push(axis);
    return axes.length - 1;
  };
  for (const [fidStr, tr] of Object.entries(delta.traces)) {
    const fid = Number(fidStr);
    const srcAxis = delta.axes[tr.axis];
    if (!srcAxis) continue;
    traces[fid] = { ...tr, axis: findOrAddAxis(srcAxis) };
  }
  return { axes, traces };
}

export function MobilityProvider({ children, detail, project, dragging }: {
  children: React.ReactNode;
  detail: PeptideDetailResponse | null;
  project: string | null;
  dragging: boolean;
}) {
  const { pid, owner, rowStates, key } = useMemo(
    () => buildMobilogramMeta(project, detail),
    [project, detail],
  );
  const [loaded, setLoaded] = useState<{
    owner: string;
    key: string;
    rowStates: RowState[];
    data: Mobilograms | null;
  }>();
  const cachedEntry = mobilogramCache.get(owner);
  const activeEntry = loaded?.owner === owner ? loaded : cachedEntry;

  useEffect(() => {
    if (!project || !pid || dragging) return;
    const baseEntry = loaded?.owner === owner ? loaded : mobilogramCache.get(owner);
    let singleFileId: number | undefined;
    if (baseEntry && baseEntry.data && baseEntry.rowStates.length === rowStates.length) {
      const changed: RowState[] = [];
      for (let i = 0; i < rowStates.length; i++) {
        const cur = rowStates[i];
        const prev = baseEntry.rowStates[i];
        if (
          cur.fid !== prev.fid ||
          cur.start !== prev.start ||
          cur.end !== prev.end ||
          JSON.stringify(cur.refMob) !== JSON.stringify(prev.refMob)
        ) {
          changed.push(cur);
        }
      }
      if (changed.length === 0) {
        if (loaded?.owner !== owner || loaded.key !== key) {
          setLoaded({ owner, key, rowStates, data: baseEntry.data });
        }
        return;
      }
      if (changed.length === 1 && !changed[0].isRef) {
        singleFileId = changed[0].fid;
      }
    }
    const isPeptideSwitch = !baseEntry;
    const controller = new AbortController();
    const runFetch = () => {
      fetchMobilograms(pid, controller.signal, singleFileId)
        .then(data => {
          if (controller.signal.aborted) return;
          setLoaded((prev) => {
            const prevData = prev?.owner === owner ? prev.data : baseEntry?.data;
            const merged =
              singleFileId !== undefined && prevData
                ? mergePartialMobilograms(prevData, data)
                : data;
            mobilogramCache.delete(owner);
            mobilogramCache.set(owner, { owner, key, rowStates, data: merged });
            if (mobilogramCache.size > MAX_MOBILOGRAM_CACHE) {
              const oldest = mobilogramCache.keys().next().value;
              if (oldest !== undefined) mobilogramCache.delete(oldest);
            }
            return { owner, key, rowStates, data: merged };
          });
        })
        .catch(() => { if (!controller.signal.aborted) setLoaded({ owner, key, rowStates, data: null }); });
    };
    if (isPeptideSwitch) {
      runFetch();
      return () => { controller.abort(); };
    }
    const timer = window.setTimeout(runFetch, 80);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [project, owner, key, pid, dragging]);

  const data = activeEntry ? activeEntry.data : undefined;
  const pending = activeEntry?.key !== key;
  const bounds = useMemo<Range>(() => {
    const axes = data?.axes.filter(a => a.length > 1);
    return axes?.length
      ? [Math.min(...axes.map(a => a[0])), Math.max(...axes.map(a => a[a.length - 1]))]
      : [0, 1];
  }, [data]);
  const value = useMemo(() => ({ data, bounds, pending }), [data, bounds, pending]);
  return <Context.Provider value={project ? value : null}>{children}</Context.Provider>;
}

type Props = {
  row: TimepointRowData;
  theme: 'light' | 'dark';
  onFocus?: () => void;
  onChange?: (window: Range | null, commit: boolean) => void;
};

export function Mobilogram({ row, theme, onFocus, onChange }: Props) {
  const view = useContext(Context);
  const data = view?.data;
  const trace = data?.traces[row.file.file_id];
  const reference = row.file.role !== 'reference' && row.reference_file_id != null
    ? data?.traces[row.reference_file_id] : undefined;
  const xic = useMemo(() => {
    if (!data || !trace || !trace.intensity.some(y => y > 0)) return null;
    return {
      rts: data.axes[trace.axis],
      intensities: trace.intensity,
      ref_rts: reference ? data.axes[reference.axis] : [],
      ref_intensities: reference?.intensity ?? [],
    };
  }, [data, trace, reference]);
  if (!view) return null;
  const window = row.measurement.mobility_window;
  const updating = view.pending && trace &&
    (trace.start !== row.measurement.rt_start_min || trace.end !== row.measurement.rt_end_min);
  const [lo, hi] = window ?? view.bounds;
  return <div className="tp-plot-col" style={updating ? { opacity: 0.45, pointerEvents: 'none' } : undefined}>
    {xic ? (
      <XicCanvas
        resetKey={row.measurement.peptide_id}
        xic={xic} theme={theme}
        rtRange={view.bounds} rtStart={lo} rtEnd={hi} refApexRt={null}
        mobility={{
          label: row.label + ' · Mobilogram · 1/K₀',
          active: !!window,
          focus: peakRange(view.bounds, window ?? trace?.suggested, xic.rts, xic.intensities),
          auto: !view.pending && trace?.suggested && onChange
            ? () => onChange(trace.suggested!, true) : undefined,
          clear: () => onChange?.(null, true),
        }}
        onFocusRow={() => onFocus?.()}
        onDragChange={(start, end, commit) => onChange?.([start, end], commit)}
      />
    ) : (
      <div className="canvas-host mobility-host">
        {data === undefined ? 'Loading…' : !trace ? 'Mobility unavailable' : 'No signal'}
        {window && onChange && <button className="zoom-reset-pill" onClick={() => onChange(null, true)}>Full range</button>}
      </div>
    )}
  </div>;
}
