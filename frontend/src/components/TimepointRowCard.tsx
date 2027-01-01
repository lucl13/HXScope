import { Mobilogram, MobilityStatus } from './Mobilogram';
import { CompactUnit, SpectrumDivider } from './SpectrumLayout';
import React from 'react';
import { Ellipsis, EyeOff, Lock, RotateCcw, TriangleAlert } from 'lucide-react';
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
  onDragMobility: (window: [number, number] | null, commit: boolean) => void;
  onToggleMask: (channelIdx: number) => void;
  onChangeFitMode: (mode: FitMode) => void;
  onSetConfidence: (conf: ConfidenceLevel) => void;
  onResetRow: () => void;
}

function RowOptions({ label, children }: { label: string; children: React.ReactNode }) {
  const [open, setOpen] = React.useState(false);
  const trigger = React.useRef<HTMLButtonElement>(null);
  const panel = React.useRef<HTMLDivElement>(null);
  React.useLayoutEffect(() => {
    if (!open || !panel.current || !trigger.current) return;
    const button = trigger.current;
    const box = panel.current;
    const bounds = button.getBoundingClientRect();
    const bottom = button.closest('.doc-scroll')?.getBoundingClientRect().bottom ?? window.innerHeight;
    const above = bounds.bottom + box.offsetHeight + 6 > bottom;
    box.style[above ? 'bottom' : 'top'] = 'calc(100% + 4px)';
    function dismiss(event: Event) {
      if (!button.contains(event.target as Node) && !box.contains(event.target as Node)) setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setOpen(false);
        button.focus();
      }
    }
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('focusin', dismiss);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('focusin', dismiss);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);

  return (
    <div className="row-options" onClick={e => e.stopPropagation()}>
      <button ref={trigger} type="button" aria-expanded={open} aria-label={`Options for ${label}`}
        title="Details and fit mode" onClick={() => setOpen(!open)}>
        <Ellipsis size={16} />
      </button>
      {open && (
        <div ref={panel} className="row-options-panel" role="group" aria-label={label}
          onChange={() => setOpen(false)}>
          <strong>{label}</strong>
          {children}
        </div>
      )}
    </div>
  );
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
  onDragMobility,
  onToggleMask,
  onChangeFitMode,
  onSetConfidence,
  onResetRow,
}) => {
  const m = row.measurement;
  const unit = React.useContext(CompactUnit);
  const isRef = row.file.role === 'reference';
  const label = row.file.role === 'deuterated'
    ? row.label.replace(/(?:[0-9.]+k?s)(?=(?: #\d+)?$)/, String(row.file.timepoint_sec))
    : row.label;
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

  const prediction = showPfnet ? row.envelope.pfnet : null;
  const ae = prediction?.ae;
  const aeColor = ae == null ? '' : ae <= 0.25 ? 'kv-pfnet-good' : ae <= 0.5 ? 'kv-pfnet-med' : 'kv-pfnet-bad';
  const r2 = m.fit_mode === 'centroid' && !row.xic.rts.length ? '—' : m.r2.toFixed(3);
  const value = isRef ? 0 : unit === 'pct' ? m.uptake_pct : m.uptake_da;
  const compactUptake = value == null ? 'N/A' : unit === 'pct'
    ? `${value.toFixed(0)}%${isFd ? ' ret' : ''}`
    : `${value.toFixed(2)} D`;
  const summary = [
    row.xic.rts.length ? `RT ${m.rt_start_min.toFixed(2)}–${m.rt_end_min.toFixed(2)} min` : null,
    m.mobility_window ? '1/K₀ ' + m.mobility_window.map(x => x.toFixed(4)).join('–') : null,
    uptakeText,
    prediction?.delta_d != null ? `PFNet Δ${prediction.delta_d.toFixed(2)} D` : null,
  ].filter(Boolean).join(' · ');
  const warning = m.status_note && !/^(OK|Manual confidence)/.test(m.status_note) ? m.status_note : null;
  const resetButton = (
    <button
      type="button"
      className="mini-reset"
      onClick={event => {
        event.stopPropagation();
        onResetRow();
      }}
      title="Reset row to automated result"
      aria-label={`Reset ${row.label} to automated result`}
    >
      <RotateCcw size={11} />
      <span>Reset</span>
    </button>
  );
  const details = (
    <>
      <div className="st-metrics">
        <div className="kv kv-rt">
          <span className="kv-k">RT</span>
          <span className="kv-v">
            {row.xic.rts.length > 0
              ? `${m.rt_start_min.toFixed(2)}–${m.rt_end_min.toFixed(2)}m`
              : '—'}
          </span>
        </div>
        <MobilityStatus row={row} />
        <div className="kv kv-fit">
          <span className="kv-k">Fit R²</span>
          <span className="kv-v">{r2}</span>
        </div>
        <div className="kv">
          <span className="kv-k">Uptake</span>
          <span className="kv-v">{uptakeText}</span>
        </div>
        <div className="kv">
          <span className="kv-k">Mask</span>
          <span className="kv-v" title={maskText}>{maskText}</span>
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
              className={`kv-v ${aeColor}`}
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

      <div className="st-controls" onClick={unit ? undefined : e => e.stopPropagation()}>
        {isRef ? (
          <span className="kv-k" style={{ flex: 1, fontSize: 10.5 }}>
            Natural P0
          </span>
        ) : (
          <select
            className="mode-select"
            aria-label="Fit mode"
            value={m.fit_mode}
            onChange={(e) => onChangeFitMode(e.target.value as FitMode)}
          >
            <option value="unimodal">Unimodal</option>
            <option value="nnls">NNLS</option>
            <option value="bimodal">Bimodal</option>
            <option value="centroid">Centroid</option>
          </select>
        )}
        {!unit && resetButton}
      </div>
    </>
  );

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

      <Mobilogram row={row} theme={theme} onChange={onDragMobility} onFocus={onFocus} />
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

      <div className="tp-status-col tp-review">
        <div className="st-top">
          <span className="tp-label-wrap" title={unit ? `${row.label} · ${summary}` : `${row.file.name} · ${m.status_note}`}>
            <span className={`tp-st-dot bg-${m.confidence}`} />
            <span className="tp-label">{label}</span>
          </span>
          {unit && !isRef && m.fit_mode !== 'unimodal' && (
            <span className="fit-tag" title={`Fit mode · ${m.fit_mode}`}>
              {m.fit_mode === 'bimodal' ? 'Bimodal' : m.fit_mode === 'nnls' ? 'NNLS' : 'Centroid'}
            </span>
          )}
          {unit && m.masked_channels.length > 0 && (
            <span className="mask-count" title={`Masked · ${maskText}`}>
              <EyeOff size={11} />{m.masked_channels.length}
            </span>
          )}
          {unit && warning && (
            <span className="row-warning" title={warning}><TriangleAlert size={13} aria-label={warning} /></span>
          )}
          {m.is_manual && (
            <span
              className="tp-lock-tag"
              title={`Manually edited (${m.confidence.toUpperCase()}) · ${m.status_note}`}
            >
              <Lock size={9.5} strokeWidth={2.4} />
              {!unit && <span>Edited</span>}
            </span>
          )}
        </div>

        {unit ? (
          <div className="row-summary" title={summary}>
            <strong>{compactUptake}</strong>
            <span>R² {r2}</span>
            {prediction && <span style={{ color: 'var(--purple)' }}>AE {prediction.ae?.toFixed(2) ?? 'N/A'}</span>}
          </div>
        ) : details}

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
              aria-label={label}
              aria-pressed={m.confidence === conf}
              title={label}
              onClick={() => onSetConfidence(conf)}
            >
              <span className="conf-label">{label}</span>
              <span className="conf-short">{label[0]}</span>
            </button>
          ))}
        </div>
        {unit && resetButton}
        {unit && <RowOptions label={label}>{details}</RowOptions>}
      </div>
      <SpectrumDivider />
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
