import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Download, Grid3X3, RefreshCw } from 'lucide-react';
import {
  buildStateColorMap,
  getCanonicalStates,
  getDefaultSeriesColor,
} from '../stateColors';
import type {
  PlotColorsConfig,
  UptakeGridPeptide,
  UptakeGridPoint,
  UptakeGridResponse,
} from '../types';

interface UptakeGridViewProps {
  gridData: UptakeGridResponse | null;
  projectStates?: string[];
  plotColors?: PlotColorsConfig | null;
  loading: boolean;
  /** Ordered peptide IDs matching the active Peptide Explorer filters & sort */
  visiblePeptideIds: number[];
  activePeptideId: number | null;
  focusId?: string;
  unit: 'da' | 'pct';
  scale: 'log' | 'linear';
  showPfnet: boolean;
  theme: 'light' | 'dark';
  projectName: string;
  onChangeUnit: (u: 'da' | 'pct') => void;
  onChangeScale: (s: 'log' | 'linear') => void;
  onSelectPeptide: (peptideId: number, focusFileId?: number) => void;
  onRefresh: () => void;
  scrollRef?: React.RefObject<HTMLDivElement>;
  onScroll?: (scrollTop: number) => void;
}

function formatSeqShort(seq: string): string {
  if (seq.length <= 15) return seq;
  return `${seq.slice(0, 6)}...${seq.slice(-6)}`;
}

function niceYMax(rawMax: number, unit: 'da' | 'pct'): number {
  if (unit === 'pct') {
    if (rawMax <= 100) return 100;
    return Math.ceil(rawMax / 20) * 20;
  }
  const target = Math.max(1.5, rawMax);
  if (target <= 2.5) return Math.ceil(target * 2) / 2;
  if (target <= 6) return Math.ceil(target);
  if (target <= 12) return Math.ceil(target / 2) * 2;
  return Math.ceil(target / 5) * 5;
}

function computeTimeBounds(
  projectTimeRange: [number, number] | null,
  scale: 'log' | 'linear',
) {
  const minT = projectTimeRange && projectTimeRange[0] > 0 ? projectTimeRange[0] : 10;
  const maxT =
    projectTimeRange && projectTimeRange[1] >= minT
      ? projectTimeRange[1]
      : Math.max(10000, minT * 100);
  const logMin = Math.log10(Math.max(1, minT * 0.65));
  const logMax = Math.log10(Math.max(maxT * 1.5, minT * 10));
  const linMin = 0;
  const linMax = Math.max(maxT * 1.06, 60);

  const ticks: number[] = [];
  if (scale === 'log') {
    const pMin = Math.ceil(logMin);
    const pMax = Math.floor(logMax);
    for (let p = pMin; p <= pMax; p++) {
      ticks.push(Math.pow(10, p));
    }
    if (ticks.length < 2) {
      ticks.push(minT, maxT);
    }
  } else {
    ticks.push(0, Math.round(linMax * 0.5), Math.round(linMax));
  }
  return { minT, maxT, logMin, logMax, linMin, linMax, ticks };
}

interface MiniPlotProps {
  peptide: UptakeGridPeptide;
  projectTimeRange: [number, number] | null;
  d2oFraction: number;
  unit: 'da' | 'pct';
  scale: 'log' | 'linear';
  showPfnet: boolean;
  colorByState: boolean;
  stateColorMap: Map<string, string>;
  defaultColor: string;
  pfnetColor?: string | null;
  fdLineColor?: string | null;
  isActive: boolean;
  onSelectPeptide: (peptideId: number, focusFileId?: number) => void;
}

export const MiniUptakeTile: React.FC<MiniPlotProps> = React.memo(
  ({
    peptide,
    projectTimeRange,
    d2oFraction,
    unit,
    scale,
    showPfnet,
    colorByState,
    stateColorMap,
    defaultColor,
    pfnetColor,
    fdLineColor,
    isActive,
    onSelectPeptide,
  }) => {
    const [hoveredPt, setHoveredPt] = useState<UptakeGridPoint | null>(null);

    const W = 224;
    const H = 172;
    const pad = { l: 34, r: 12, t: 10, b: 24 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;

    const bounds = useMemo(
      () => computeTimeBounds(projectTimeRange, scale),
      [projectTimeRange, scale],
    );

    const xOf = (t: number) => {
      if (scale === 'linear') {
        return (
          pad.l +
          ((Math.max(bounds.linMin, t) - bounds.linMin) /
            Math.max(1e-6, bounds.linMax - bounds.linMin)) *
            pw
        );
      }
      return (
        pad.l +
        ((Math.log10(Math.max(1, t)) - bounds.logMin) /
          Math.max(0.1, bounds.logMax - bounds.logMin)) *
          pw
      );
    };

    const validPts = useMemo(
      () =>
        peptide.points.filter((p) =>
          unit === 'da' ? p.uptake_da !== null : p.uptake_pct !== null,
        ),
      [peptide.points, unit],
    );

    const hasMeasuredFd = peptide.fd_uptake_da !== null && peptide.fd_uptake_da > 0;
    const fdLineVal = hasMeasuredFd
      ? unit === 'da'
        ? peptide.fd_uptake_da!
        : 100
      : null;

    const pfCurve =
      showPfnet && peptide.peptide_qc !== 'excluded' && peptide.pfnet_curve.length > 1
        ? peptide.pfnet_curve
        : null;
    const pfDenom =
      peptide.fd_uptake_da && peptide.fd_uptake_da > 0
        ? peptide.fd_uptake_da
        : Math.max(1e-6, peptide.max_exchangeable * d2oFraction);

    const rawMaxY = useMemo(() => {
      let m = unit === 'da' ? 1.5 : 100;
      for (const p of validPts) {
        const v = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
        if (v * 1.14 > m) m = v * 1.14;
      }
      if (fdLineVal !== null && fdLineVal * 1.12 > m) {
        m = fdLineVal * 1.12;
      }
      if (pfCurve) {
        for (const pt of pfCurve) {
          const v = unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100;
          if (v * 1.12 > m) m = v * 1.12;
        }
      }
      return niceYMax(m, unit);
    }, [validPts, fdLineVal, pfCurve, pfDenom, unit]);

    const yOf = (v: number) =>
      pad.t + ph - (Math.max(0, Math.min(rawMaxY, v)) / Math.max(1e-6, rawMaxY)) * ph;

    // Group points by series (state when colorByState, else single combined series)
    const seriesList = useMemo(() => {
      const grouped = new Map<string, UptakeGridPoint[]>();
      for (const pt of validPts) {
        const key = colorByState ? pt.state || 'default' : '__all__';
        const arr = grouped.get(key);
        if (arr) arr.push(pt);
        else grouped.set(key, [pt]);
      }
      return Array.from(grouped.entries()).map(([key, pts]) => {
        const sorted = [...pts].sort((a, b) => a.timepoint_sec - b.timepoint_sec);
        const color = colorByState ? (stateColorMap.get(key) ?? defaultColor) : defaultColor;
        // Mean line per unique timepoint within the series
        const byTime = new Map<number, number[]>();
        for (const p of sorted) {
          const v = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
          const bucket = byTime.get(p.timepoint_sec);
          if (bucket) bucket.push(v);
          else byTime.set(p.timepoint_sec, [v]);
        }
        const polyPts = Array.from(byTime.entries())
          .sort((a, b) => a[0] - b[0])
          .map(([t, vals]) => {
            const mean = vals.reduce((s, x) => s + x, 0) / vals.length;
            return `${xOf(t).toFixed(1)},${yOf(mean).toFixed(1)}`;
          })
          .join(' ');
        return { key, color, pts: sorted, polyPts };
      });
    }, [validPts, colorByState, stateColorMap, defaultColor, unit, rawMaxY, bounds, scale]);

    const pfPath = useMemo(() => {
      if (!pfCurve) return '';
      return pfCurve
        .map((pt, i) => {
          const v = unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100;
          return `${i === 0 ? 'M' : 'L'}${xOf(pt.timepoint_sec).toFixed(1)},${yOf(v).toFixed(1)}`;
        })
        .join(' ');
    }, [pfCurve, pfDenom, unit, rawMaxY, bounds, scale]);

    const yTicks = [0, rawMaxY * 0.5, rawMaxY];
    const rangeStr =
      peptide.start !== null && peptide.end !== null ? `${peptide.start}–${peptide.end}` : '';
    const titleFull = `${rangeStr ? `${rangeStr} ` : ''}${peptide.sequence} (+${peptide.charge})`;

    return (
      <div
        className={`ug-tile${isActive ? ' active' : ''}${
          peptide.peptide_qc === 'excluded' ? ' rejected' : ''
        }`}
        onClick={() => onSelectPeptide(peptide.peptide_id)}
      >
        <div className="ug-tile-hdr" title={titleFull}>
          <div className="ug-tile-title">
            {peptide.reviewed && (
              <span className="pep-rev-check" title="Reviewed">
                <Check size={10.5} strokeWidth={2.8} />
              </span>
            )}
            {rangeStr && <span className="ug-tile-range">{rangeStr}</span>}
            <span className="ug-tile-seq">{formatSeqShort(peptide.sequence)}</span>
          </div>
          <div className="ug-tile-meta">
            <span className={`tp-st-dot bg-${peptide.peptide_qc}`} title={`Peptide QC: ${peptide.peptide_qc}`} />
            <span className="ug-z">+{peptide.charge}</span>
          </div>
        </div>

        <div className="ug-svg-wrap">
          <svg viewBox={`0 0 ${W} ${H}`} className="ug-svg" preserveAspectRatio="xMidYMid meet">
            {/* Horizontal dotted gridlines */}
            {yTicks.map((yv, idx) => {
              const y = yOf(yv);
              return (
                <g key={idx}>
                  <line
                    x1={pad.l}
                    y1={y}
                    x2={pad.l + pw}
                    y2={y}
                    className={idx === 0 ? 'ug-axis-line' : 'ug-grid-line'}
                  />
                  <text x={pad.l - 5} y={y + 3} textAnchor="end" className="ug-tick-txt">
                    {unit === 'pct'
                      ? `${Math.round(yv)}`
                      : Number.isInteger(yv)
                        ? String(yv)
                        : yv.toFixed(1)}
                  </text>
                </g>
              );
            })}

            {/* Left Y-axis hairline */}
            <line
              x1={pad.l}
              y1={pad.t}
              x2={pad.l}
              y2={pad.t + ph}
              className="ug-axis-line"
            />

            {/* X ticks */}
            {bounds.ticks.map((tv, idx) => {
              const x = xOf(tv);
              if (x < pad.l - 2 || x > pad.l + pw + 2) return null;
              return (
                <g key={idx}>
                  <line
                    x1={x}
                    y1={pad.t + ph}
                    x2={x}
                    y2={pad.t + ph + 3}
                    className="ug-axis-line"
                  />
                  <text
                    x={Math.min(x, pad.l + pw - String(tv).length * 2.5)}
                    y={pad.t + ph + 14}
                    textAnchor="middle"
                    className="ug-tick-txt"
                  >
                    {String(tv)}
                  </text>
                </g>
              );
            })}

            {/* Real measured FD dashed line */}
            {fdLineVal !== null && (
              <g>
                <line
                  x1={pad.l}
                  y1={yOf(fdLineVal)}
                  x2={pad.l + pw}
                  y2={yOf(fdLineVal)}
                  className="ug-fd-line"
                  style={fdLineColor ? { stroke: fdLineColor } : undefined}
                />
                <text
                  x={pad.l + pw - 2}
                  y={Math.max(pad.t + 8, yOf(fdLineVal) - 3)}
                  textAnchor="end"
                  className="ug-fd-txt"
                  style={fdLineColor ? { fill: fdLineColor } : undefined}
                >
                  {unit === 'pct' ? 'FD 100%' : `FD mean ${fdLineVal.toFixed(2)} D`}
                </text>
              </g>
            )}

            {/* PFNet predicted curve */}
            {pfPath && (
              <path
                d={pfPath}
                className="ug-pfnet-path"
                style={pfnetColor ? { stroke: pfnetColor } : undefined}
              />
            )}

            {/* Connecting series lines */}
            {seriesList.map(
              (s) =>
                s.pts.length > 1 && (
                  <polyline
                    key={`line-${s.key}`}
                    points={s.polyPts}
                    fill="none"
                    stroke={s.color}
                    strokeWidth={1.35}
                    strokeOpacity={0.78}
                  />
                ),
            )}

            {/* Interactive clickable data points */}
            {seriesList.map((s) =>
              s.pts.map((pt) => {
                const v = unit === 'da' ? (pt.uptake_da ?? 0) : (pt.uptake_pct ?? 0);
                const cx = xOf(pt.timepoint_sec);
                const cy = yOf(v);
                const isHov = hoveredPt?.file_id === pt.file_id;
                const isLow = pt.confidence === 'low';
                return (
                  <g
                    key={`pt-${pt.file_id}`}
                    className="ug-pt-hit"
                    onMouseEnter={() => setHoveredPt(pt)}
                    onMouseLeave={() => setHoveredPt(null)}
                    onClick={(e) => e.stopPropagation()}
                    onDoubleClick={(e) => {
                      e.stopPropagation();
                      onSelectPeptide(peptide.peptide_id, pt.file_id);
                    }}
                  >
                    <circle cx={cx} cy={cy} r={7} fill="transparent" />
                    <circle
                      cx={cx}
                      cy={cy}
                      r={isHov ? 4.4 : 3.0}
                      fill={isLow ? 'var(--surface)' : s.color}
                      stroke={isHov ? 'var(--fg)' : s.color}
                      strokeWidth={isHov ? 1.5 : isLow ? 1.6 : 0.8}
                    />
                  </g>
                );
              }),
            )}
          </svg>

          {hoveredPt && (
            <div className="ug-pt-tip">
              {hoveredPt.state ? `${hoveredPt.state} · ` : ''}
              {hoveredPt.timepoint_sec} ·{' '}
              {unit === 'da'
                ? `${hoveredPt.uptake_da?.toFixed(2) ?? '—'} D`
                : `${hoveredPt.uptake_pct?.toFixed(0) ?? '—'}%`}
              {hoveredPt.confidence === 'low' ? ' · LOW' : ''}
            </div>
          )}
        </div>
      </div>
    );
  },
);

export const UptakeGridView: React.FC<UptakeGridViewProps> = ({
  gridData,
  projectStates,
  plotColors,
  loading,
  visiblePeptideIds,
  activePeptideId,
  focusId,
  unit,
  scale,
  showPfnet,
  theme,
  projectName,
  onChangeUnit,
  onChangeScale,
  onSelectPeptide,
  onRefresh,
  scrollRef,
  onScroll,
}) => {
  const [cols, setCols] = useState<number>(5);
  const [hideRej, setHideRej] = useState<boolean>(false);
  const [colorByState, setColorByState] = useState<boolean>(true);
  const [exporting, setExporting] = useState<boolean>(false);
  const [renderedCount, setRenderedCount] = useState<number>(48);

  const states = useMemo(
    () =>
      getCanonicalStates([
        ...(projectStates ?? []),
        ...(gridData?.states ?? []),
      ]),
    [projectStates, gridData?.states],
  );
  const multiState = states.length > 1;
  const effectiveByState = colorByState && multiState;

  const defaultColor =
    states.length === 1 && plotColors?.states?.[states[0]]
      ? plotColors.states[states[0]]
      : getDefaultSeriesColor(theme);

  const stateColorMap = useMemo(
    () => buildStateColorMap(states, theme, plotColors?.states),
    [states, theme, plotColors?.states],
  );

  const orderedTiles = useMemo(() => {
    if (!gridData) return [];
    const byId = new Map<number, UptakeGridPeptide>();
    for (const p of gridData.peptides) {
      byId.set(p.peptide_id, p);
    }
    const result: UptakeGridPeptide[] = [];
    for (const id of visiblePeptideIds) {
      const item = byId.get(id);
      if (!item) continue;
      if (hideRej && item.peptide_qc === 'excluded') continue;
      result.push(item);
    }
    return result;
  }, [gridData, visiblePeptideIds, hideRej]);

  useEffect(() => {
    const initial = Math.min(orderedTiles.length, 48);
    setRenderedCount((prev) => {
      if (orderedTiles.length <= 60) return orderedTiles.length;
      return prev >= orderedTiles.length ? orderedTiles.length : Math.max(initial, Math.min(prev, orderedTiles.length));
    });
  }, [orderedTiles]);

  useEffect(() => {
    if (renderedCount >= orderedTiles.length) return;
    const raf = window.requestAnimationFrame(() => {
      setRenderedCount((prev) => Math.min(orderedTiles.length, prev + 60));
    });
    return () => window.cancelAnimationFrame(raf);
  }, [renderedCount, orderedTiles.length]);

  const lastFocus = useRef<string>();
  useEffect(() => {
    if (!focusId || lastFocus.current === focusId || !gridData) return;
    if (hideRej && gridData.peptides.some(p => p.peptide_id === activePeptideId && p.peptide_qc === 'excluded')) {
      setHideRej(false);
      return;
    }
    const idx = orderedTiles.findIndex(p => p.peptide_id === activePeptideId);
    if (idx >= renderedCount) {
      setRenderedCount(Math.min(orderedTiles.length, idx + cols * 2));
      return;
    }
    const tile = scrollRef?.current?.querySelector('.ug-tile.active');
    if (!tile) return;
    lastFocus.current = focusId;
    requestAnimationFrame(() => requestAnimationFrame(() => tile.scrollIntoView({ block: 'center' })));
  }, [focusId, gridData, orderedTiles, activePeptideId, hideRej, scrollRef, renderedCount, cols]);

  const handleExportPng = () => {
    if (!gridData || orderedTiles.length === 0) return;
    setExporting(true);
    try {
      const tileW = 248;
      const tileH = 212;
      const gap = 14;
      const outerPad = 24;
      const headerH = 44;
      const nCols = Math.min(cols, Math.max(1, orderedTiles.length));
      const nRows = Math.ceil(orderedTiles.length / nCols);
      const canvasW = outerPad * 2 + nCols * tileW + (nCols - 1) * gap;
      const canvasH = outerPad * 2 + headerH + nRows * tileH + (nRows - 1) * gap;
      // 3x supersampling (~300 DPI), safely capped to browser canvas limits
      const maxCanvasEdge = 15000;
      const dpr = Math.max(
        1.5,
        Math.min(3, maxCanvasEdge / Math.max(canvasW, canvasH)),
      );

      const cv = document.createElement('canvas');
      cv.width = canvasW * dpr;
      cv.height = canvasH * dpr;
      const ctx = cv.getContext('2d');
      if (!ctx) return;
      ctx.scale(dpr, dpr);

      const isLight = theme === 'light';
      const cardBorder = isLight ? 'rgba(36,37,41,0.16)' : 'rgba(255,255,255,0.14)';
      const fg = isLight ? '#242529' : '#dce0e5';
      const muted = isLight ? '#646873' : '#878a98';
      const gridCol = isLight ? 'rgba(36,37,41,0.10)' : 'rgba(255,255,255,0.08)';
      const purple = plotColors?.pfnet || (isLight ? '#a449ab' : '#c678dd');
      const fdStroke = plotColors?.fd_line || muted;

      ctx.clearRect(0, 0, canvasW, canvasH);

      // Title & legend header
      ctx.fillStyle = fg;
      ctx.font = '700 15px -apple-system, BlinkMacSystemFont, sans-serif';
      ctx.textAlign = 'left';
      ctx.fillText(
        `${projectName} — Uptake Grid (${orderedTiles.length} peptides · Time (s) · ${unit === 'da' ? '#D' : '%D'} · ${scale === 'log' ? 'Log10' : 'Linear'})`,
        outerPad,
        outerPad + 16,
      );

      let lx = outerPad;
      const ly = outerPad + 34;
      ctx.font = '600 11px ui-monospace, monospace';
      if (effectiveByState) {
        for (const st of states) {
          const col = stateColorMap.get(st) ?? defaultColor;
          ctx.fillStyle = col;
          ctx.beginPath();
          ctx.arc(lx + 4, ly - 3.5, 3.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = muted;
          ctx.fillText(st, lx + 12, ly);
          lx += ctx.measureText(st).width + 26;
        }
      }
      if (showPfnet && gridData.has_pfnet) {
        ctx.strokeStyle = purple;
        ctx.lineWidth = 1.6;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(lx, ly - 3.5);
        ctx.lineTo(lx + 14, ly - 3.5);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = purple;
        ctx.fillText('PFNet', lx + 18, ly);
      }

      const bounds = computeTimeBounds(gridData.project_time_range, scale);

      orderedTiles.forEach((pep, idx) => {
        const col = idx % nCols;
        const row = Math.floor(idx / nCols);
        const ox = outerPad + col * (tileW + gap);
        const oy = outerPad + headerH + row * (tileH + gap);

        // Card container (transparent fill for clean slide/figure overlays)
        ctx.strokeStyle = cardBorder;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(ox, oy, tileW, tileH, 8);
        ctx.stroke();

        // Tile title
        const rangeStr = pep.start !== null && pep.end !== null ? `${pep.start}–${pep.end} ` : '';
        ctx.fillStyle = fg;
        ctx.font = '700 11px ui-monospace, monospace';
        ctx.textAlign = 'left';
        ctx.fillText(`${rangeStr}${formatSeqShort(pep.sequence)}`, ox + 10, oy + 18);
        ctx.fillStyle = muted;
        ctx.textAlign = 'right';
        ctx.fillText(`+${pep.charge}`, ox + tileW - 10, oy + 18);

        const pad = { l: 34, r: 12, t: 30, b: 24 };
        const pw = tileW - pad.l - pad.r;
        const ph = tileH - pad.t - pad.b;

        const xOf = (t: number) =>
          scale === 'linear'
            ? ox + pad.l + ((Math.max(bounds.linMin, t) - bounds.linMin) / Math.max(1e-6, bounds.linMax - bounds.linMin)) * pw
            : ox + pad.l + ((Math.log10(Math.max(1, t)) - bounds.logMin) / Math.max(0.1, bounds.logMax - bounds.logMin)) * pw;

        const validPts = pep.points.filter((p) =>
          unit === 'da' ? p.uptake_da !== null : p.uptake_pct !== null,
        );
        const hasMeasuredFd = pep.fd_uptake_da !== null && pep.fd_uptake_da > 0;
        const fdVal = hasMeasuredFd ? (unit === 'da' ? pep.fd_uptake_da! : 100) : null;
        const pfCurve =
          showPfnet && pep.peptide_qc !== 'excluded' && pep.pfnet_curve.length > 1
            ? pep.pfnet_curve
            : null;
        const pfDenom =
          pep.fd_uptake_da && pep.fd_uptake_da > 0
            ? pep.fd_uptake_da
            : Math.max(1e-6, pep.max_exchangeable * gridData.d2o_fraction);

        let mY = unit === 'da' ? 1.5 : 100;
        for (const p of validPts) {
          const v = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
          if (v * 1.14 > mY) mY = v * 1.14;
        }
        if (fdVal !== null && fdVal * 1.12 > mY) mY = fdVal * 1.12;
        if (pfCurve) {
          for (const pt of pfCurve) {
            const v = unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100;
            if (v * 1.12 > mY) mY = v * 1.12;
          }
        }
        const yMax = niceYMax(mY, unit);
        const yOf = (v: number) =>
          oy + pad.t + ph - (Math.max(0, Math.min(yMax, v)) / Math.max(1e-6, yMax)) * ph;

        // Grid & axes
        ctx.font = '9.5px ui-monospace, monospace';
        [0, yMax * 0.5, yMax].forEach((yv, i) => {
          const y = yOf(yv);
          ctx.strokeStyle = i === 0 ? cardBorder : gridCol;
          ctx.setLineDash(i === 0 ? [] : [2, 3]);
          ctx.beginPath();
          ctx.moveTo(ox + pad.l, y);
          ctx.lineTo(ox + pad.l + pw, y);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = muted;
          ctx.textAlign = 'right';
          ctx.fillText(
            unit === 'pct' ? `${Math.round(yv)}` : Number.isInteger(yv) ? String(yv) : yv.toFixed(1),
            ox + pad.l - 5,
            y + 3,
          );
        });
        ctx.strokeStyle = cardBorder;
        ctx.beginPath();
        ctx.moveTo(ox + pad.l, oy + pad.t);
        ctx.lineTo(ox + pad.l, oy + pad.t + ph);
        ctx.stroke();

        bounds.ticks.forEach((tv) => {
          const x = xOf(tv);
          if (x < ox + pad.l - 2 || x > ox + pad.l + pw + 2) return;
          ctx.fillStyle = muted;
          ctx.textAlign = 'center';
          ctx.fillText(String(tv), Math.min(x, ox + pad.l + pw - ctx.measureText(String(tv)).width / 2), oy + pad.t + ph + 14);
        });

        if (fdVal !== null) {
          ctx.strokeStyle = fdStroke;
          ctx.globalAlpha = plotColors?.fd_line ? 0.8 : 0.55;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(ox + pad.l, yOf(fdVal));
          ctx.lineTo(ox + pad.l + pw, yOf(fdVal));
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.globalAlpha = 1;
          ctx.fillStyle = fdStroke;
          ctx.textAlign = 'right';
          ctx.fillText(unit === 'pct' ? 'FD 100%' : `FD mean ${fdVal.toFixed(2)} D`,
            ox + pad.l + pw - 2, Math.max(oy + pad.t + 9, yOf(fdVal) - 3));
        }

        if (pfCurve) {
          ctx.strokeStyle = purple;
          ctx.lineWidth = 1.4;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          pfCurve.forEach((pt, i) => {
            const v = unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100;
            if (i === 0) ctx.moveTo(xOf(pt.timepoint_sec), yOf(v));
            else ctx.lineTo(xOf(pt.timepoint_sec), yOf(v));
          });
          ctx.stroke();
          ctx.setLineDash([]);
        }

        const grouped = new Map<string, UptakeGridPoint[]>();
        for (const p of validPts) {
          const key = effectiveByState ? p.state || 'default' : '__all__';
          const arr = grouped.get(key);
          if (arr) arr.push(p);
          else grouped.set(key, [p]);
        }
        grouped.forEach((pts, key) => {
          const colHex = effectiveByState ? (stateColorMap.get(key) ?? defaultColor) : defaultColor;
          const sorted = [...pts].sort((a, b) => a.timepoint_sec - b.timepoint_sec);
          if (sorted.length > 1) {
            ctx.strokeStyle = colHex;
            ctx.lineWidth = 1.3;
            ctx.globalAlpha = 0.78;
            ctx.beginPath();
            sorted.forEach((p, i) => {
              const v = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
              if (i === 0) ctx.moveTo(xOf(p.timepoint_sec), yOf(v));
              else ctx.lineTo(xOf(p.timepoint_sec), yOf(v));
            });
            ctx.stroke();
            ctx.globalAlpha = 1;
          }
          sorted.forEach((p) => {
            const v = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
            ctx.beginPath();
            ctx.arc(xOf(p.timepoint_sec), yOf(v), 2.8, 0, Math.PI * 2);
            if (p.confidence !== 'low') {
              ctx.fillStyle = colHex;
              ctx.fill();
            }
            ctx.strokeStyle = colHex;
            ctx.lineWidth = p.confidence === 'low' ? 1.5 : 0.8;
            ctx.stroke();
          });
        });
      });

      const a = document.createElement('a');
      a.href = cv.toDataURL('image/png');
      a.download = `${projectName || 'hxscope'}_uptake_grid.png`;
      a.click();
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="ug-shell">
      <div className="ug-toolbar">
        <div className="ug-tb-left">
          <span className="ug-count">
            <Grid3X3 size={13} />
            <span>
              {orderedTiles.length}
              {gridData ? ` / ${gridData.peptides.length}` : ''} peptides
            </span>
          </span>
          {effectiveByState && states.length > 0 && (
            <div className="ug-legend">
              {states.map((st) => (
                <span key={st} className="ug-lg-item">
                  <span
                    className="ug-lg-dot"
                    style={{ background: stateColorMap.get(st) ?? defaultColor }}
                  />
                  <span>{st}</span>
                </span>
              ))}
            </div>
          )}
          <span className="ug-lg-item ug-lg-muted">Time (s)</span>
          <span className="ug-lg-item ug-lg-muted">
            <span className="ug-lg-dash" />
            <span>FD</span>
          </span>
          {showPfnet && gridData?.has_pfnet && (
            <span className="ug-lg-item" style={{ color: 'var(--purple)' }}>
              <span className="ug-lg-dash ug-lg-pfnet" />
              <span>PFNet</span>
            </span>
          )}
        </div>

        <div className="ug-tb-right">
          <div className="seg">
            <button
              className={scale === 'log' ? 'active' : ''}
              onClick={() => onChangeScale('log')}
            >
              Log10
            </button>
            <button
              className={scale === 'linear' ? 'active' : ''}
              onClick={() => onChangeScale('linear')}
            >
              Linear
            </button>
          </div>
          <div className="seg">
            <button
              className={unit === 'da' ? 'active' : ''}
              onClick={() => onChangeUnit('da')}
            >
              #D
            </button>
            <button
              className={unit === 'pct' ? 'active' : ''}
              onClick={() => onChangeUnit('pct')}
            >
              %D
            </button>
          </div>
          <div className="seg" title="Grid columns per row">
            {[3, 4, 5, 6].map((n) => (
              <button
                key={n}
                className={cols === n ? 'active' : ''}
                onClick={() => setCols(n)}
              >
                {n}
              </button>
            ))}
          </div>
          {multiState && (
            <button
              type="button"
              className={`ug-toggle-btn${colorByState ? ' active' : ''}`}
              onClick={() => setColorByState((v) => !v)}
              title="Color uptake points by experimental state / group"
            >
              By State
            </button>
          )}
          <button
            type="button"
            className={`ug-toggle-btn${hideRej ? ' active' : ''}`}
            onClick={() => setHideRej((v) => !v)}
            title="Hide rejected peptides from the grid"
          >
            Hide Rej
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={onRefresh}
            disabled={loading}
            title="Refresh grid from project database"
          >
            <RefreshCw size={12} className={loading ? 'spin-icon' : undefined} />
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={handleExportPng}
            disabled={exporting || orderedTiles.length === 0}
            title="Download current grid as a high-resolution PNG image"
          >
            <Download size={12} />
            <span>PNG</span>
          </button>
        </div>
      </div>

      <div
        className="ug-scroll-area"
        ref={scrollRef}
        onScroll={(e) => onScroll?.(e.currentTarget.scrollTop)}
      >
        {loading && !gridData ? (
          <div className="ug-empty">Loading uptake grid...</div>
        ) : orderedTiles.length === 0 ? (
          <div className="ug-empty">
            No peptides match the current Peptide Explorer filters.
          </div>
        ) : (
          <div
            className="ug-grid"
            style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
          >
            {orderedTiles.slice(0, renderedCount).map((pep) => (
              <MiniUptakeTile
                key={pep.peptide_id}
                peptide={pep}
                projectTimeRange={gridData?.project_time_range ?? null}
                d2oFraction={gridData?.d2o_fraction ?? 0.85}
                unit={unit}
                scale={scale}
                showPfnet={showPfnet}
                colorByState={effectiveByState}
                stateColorMap={stateColorMap}
                defaultColor={defaultColor}
                pfnetColor={plotColors?.pfnet}
                fdLineColor={plotColors?.fd_line}
                isActive={pep.peptide_id === activePeptideId}
                onSelectPeptide={onSelectPeptide}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
