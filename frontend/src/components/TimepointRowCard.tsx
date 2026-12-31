import React from 'react';
import { Lock, RotateCcw } from 'lucide-react';
import type { ConfidenceLevel, FitMode, PlotColorsConfig, TimepointRowData } from '../types';
import { EnvelopeCanvas } from './EnvelopeCanvas';
import { XicCanvas } from './XicCanvas';

interface TimepointRowCardProps {
  row: TimepointRowData;
  isActive: boolean;
  rtRange: [number, number];
  mzRange: [number, number];
  refCentroidMz: number;
  refApexRt: number | null;
  inputRtMin: number | null;
  showPfnet?: boolean;
  plotColors?: PlotColorsConfig | null;
  canExtendLeft?: boolean;
  canExtendRight?: boolean;
  extendingDir?: 'left' | 'right' | null;
  theme: 'light' | 'dark';
  onFocus: () => void;
  onDragRt: (
    rtStart: number,
    rtEnd: number,
    commit: boolean,
    extendDir?: 'left' | 'right' | null,
  ) => void;
  onToggleMask: (channelIdx: number) => void;
  onChangeFitMode: (mode: FitMode) => void;
  onSetConfidence: (conf: ConfidenceLevel) => void;
  onResetRow: () => void;
}

export const TimepointRowCard: React.FC<TimepointRowCardProps> = React.memo(({
  row,
  isActive,
  rtRange,
  mzRange,
  refCentroidMz,
  refApexRt,
  inputRtMin,
  showPfnet = true,
  plotColors,
  canExtendLeft = false,
  canExtendRight = false,
  extendingDir = null,
  theme,
  onFocus,
  onDragRt,
  onToggleMask,
  onChangeFitMode,
  onSetConfidence,
  onResetRow,
}) => {
  const m = row.measurement;
  const isRef = row.file.role === 'reference';
  const isFd = row.file.role === 'fully_deuterated';
  const uptakeText = isRef
    ? '0.00 D (Ref)'
    : m.uptake_da !== null
      ? `${m.uptake_da.toFixed(2)} D${
          m.uptake_pct !== null
            ? isFd
              ? ` (${m.uptake_pct.toFixed(0)}% ret)`
              : ` (${m.uptake_pct.toFixed(0)}%)`
            : ''
        }`
      : 'N/A';
  const maskText = m.masked_channels.length
    ? m.masked_channels.map((k) => `M${k}`).join(',')
    : 'None';

  return (
    <div className={`tp-card${isActive ? ' active' : ''}`} onClick={onFocus}>
      {/* Column 1: Chromatogram (XIC) */}
      <div className="tp-plot-col">
        <XicCanvas
          xic={row.xic}
          rtRange={rtRange}
          rtStart={m.rt_start_min}
          rtEnd={m.rt_end_min}
          refApexRt={refApexRt}
          inputRtMin={inputRtMin}
          isReference={isRef}
          canExtendLeft={canExtendLeft}
          canExtendRight={canExtendRight}
          extendingDir={extendingDir}
          theme={theme}
          onDragChange={onDragRt}
          onFocusRow={onFocus}
        />
      </div>

      {/* Column 2: MS1 Envelope & Fit */}
      <div className="tp-plot-col">
        <EnvelopeCanvas
          envelope={row.envelope}
          mzRange={mzRange}
          refCentroidMz={refCentroidMz}
          showPfnet={showPfnet}
          plotColors={plotColors}
          theme={theme}
          onToggleMaskChannel={onToggleMask}
          onFocusRow={onFocus}
        />
      </div>

      {/* Column 3: Per-Timepoint Status & Controls */}
      <div className="tp-status-col">
        <div className="st-top">
          <span className="tp-label-wrap" title={`${row.file.name} · ${m.status_note}`}>
            <span className={`tp-st-dot bg-${m.confidence}`} />
            <span className="tp-label">{row.label}</span>
          </span>
          {m.is_manual && (
            <span
              className="tp-lock-tag"
              title={`Manually edited (${m.confidence.toUpperCase()}) · ${m.status_note}`}
            >
              <Lock size={9.5} strokeWidth={2.4} />
              <span>Edited</span>
            </span>
          )}
        </div>

        <div className="st-metrics">
          <div className="kv">
            <span className="kv-k">RT</span>
            <span className="kv-v">
              {row.xic.rts.length > 0
                ? `${m.rt_start_min.toFixed(2)}–${m.rt_end_min.toFixed(2)}m`
                : '—'}
            </span>
          </div>
          <div className="kv">
            <span className="kv-k">Fit R²</span>
            <span className="kv-v">
              {m.fit_mode === 'centroid' && row.xic.rts.length === 0 ? '—' : m.r2.toFixed(3)}
            </span>
          </div>
          <div className="kv">
            <span className="kv-k">Uptake</span>
            <span className="kv-v">{uptakeText}</span>
          </div>
          <div className="kv">
            <span className="kv-k">Mask</span>
            <span className="kv-v">{maskText}</span>
          </div>
          {showPfnet && row.envelope.pfnet && (
            <div
              className="kv"
              title={`PFNet predicted uptake: ${row.envelope.pfnet.uptake_da.toFixed(2)} D | L1 envelope error (AE): ${row.envelope.pfnet.ae?.toFixed(3) ?? 'N/A'}`}
            >
              <span className="kv-k" style={{ color: 'var(--purple)' }}>
                PFNet
              </span>
              <span
                className={`kv-v ${
                  (row.envelope.pfnet.ae ?? 0) <= 0.25
                    ? 'kv-pfnet-good'
                    : (row.envelope.pfnet.ae ?? 0) <= 0.5
                      ? 'kv-pfnet-med'
                      : 'kv-pfnet-bad'
                }`}
              >
                AE {row.envelope.pfnet.ae !== null ? row.envelope.pfnet.ae.toFixed(2) : 'N/A'}
                {row.envelope.pfnet.delta_d !== null
                  ? ` · Δ${row.envelope.pfnet.delta_d >= 0 ? '+' : ''}${row.envelope.pfnet.delta_d.toFixed(2)}D`
                  : ''}
              </span>
            </div>
          )}
          {m.fit_mode === 'bimodal' &&
            row.envelope.bimodal_low_d !== null &&
            row.envelope.bimodal_high_d !== null && (
              <div className="kv">
                <span className="kv-k">EX1</span>
                <span className="kv-v">
                  {row.envelope.bimodal_low_d.toFixed(1)}/{row.envelope.bimodal_high_d.toFixed(1)}D (
                  {Math.round((row.envelope.bimodal_high_fraction ?? 0.5) * 100)}%)
                </span>
              </div>
            )}
          {m.confidence !== 'high' && m.status_note && !m.status_note.startsWith('OK') && (
            <div className="status-diag" title={m.status_note}>
              {m.status_note}
            </div>
          )}
        </div>

        <div className="st-controls" onClick={(e) => e.stopPropagation()}>
          {isRef ? (
            <span className="kv-k" style={{ flex: 1, fontSize: 10.5 }}>
              Natural P0
            </span>
          ) : (
            <select
              className="mode-select"
              value={m.fit_mode}
              onChange={(e) => onChangeFitMode(e.target.value as FitMode)}
            >
              <option value="unimodal">Unimodal</option>
              <option value="nnls">NNLS</option>
              <option value="bimodal">Bimodal</option>
              <option value="centroid">Centroid</option>
            </select>
          )}
          <button
            className="mini-reset"
            onClick={onResetRow}
            title="Reset row to automated result"
          >
            <RotateCcw size={11} />
            <span>Reset</span>
          </button>
        </div>

        <div className="conf-bar" onClick={(e) => e.stopPropagation()}>
          {(
            [
              ['high', 'High'],
              ['medium', 'Med'],
              ['low', 'Low'],
              ['excluded', 'Rej'],
            ] as const
          ).map(([conf, label]) => (
            <button
              key={conf}
              className={`cbtn cbtn-${conf}${m.confidence === conf ? ' active' : ''}`}
              onClick={() => onSetConfidence(conf)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}, (prev, next) => (
  prev.row === next.row &&
  prev.isActive === next.isActive &&
  prev.rtRange[0] === next.rtRange[0] &&
  prev.rtRange[1] === next.rtRange[1] &&
  prev.mzRange[0] === next.mzRange[0] &&
  prev.mzRange[1] === next.mzRange[1] &&
  prev.refCentroidMz === next.refCentroidMz &&
  prev.refApexRt === next.refApexRt &&
  prev.inputRtMin === next.inputRtMin &&
  prev.showPfnet === next.showPfnet &&
  prev.plotColors === next.plotColors &&
  prev.canExtendLeft === next.canExtendLeft &&
  prev.canExtendRight === next.canExtendRight &&
  prev.extendingDir === next.extendingDir &&
  prev.theme === next.theme
));
