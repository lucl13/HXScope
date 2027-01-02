import React, { useEffect, useRef, useState } from 'react';
import { getCanvasPalette } from '../canvasPalette';
import {
  buildStateColorMap,
  getCanonicalStates,
  getDefaultSeriesColor,
} from '../stateColors';
import type { PfnetCurvePoint, PlotColorsConfig, RawUptakePoint } from '../types';

interface UptakeCanvasProps {
  points: RawUptakePoint[];
  projectStates?: string[];
  plotColors?: PlotColorsConfig | null;
  pfnetCurve?: PfnetCurvePoint[];
  showPfnet?: boolean;
  projectTimeRange?: [number, number] | null;
  maxExchangeable: number;
  d2oFraction: number;
  fdUptakeDa: number | null;
  activeFileId: number | null;
  unit: 'da' | 'pct';
  scale: 'log' | 'linear';
  theme: 'light' | 'dark';
  onSelectFile?: (fileId: number) => void;
  onJumpToFile?: (fileId: number) => void;
}

interface HitPoint {
  fileId: number;
  x: number;
  y: number;
  point: RawUptakePoint;
  color: string;
}

export const UptakeCanvas: React.FC<UptakeCanvasProps> = ({
  points,
  projectStates,
  plotColors,
  pfnetCurve,
  showPfnet = true,
  projectTimeRange = null,
  maxExchangeable,
  d2oFraction,
  fdUptakeDa,
  activeFileId,
  unit,
  scale,
  theme,
  onSelectFile,
  onJumpToFile,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const hitPointsRef = useRef<HitPoint[]>([]);
  const [hoveredFileId, setHoveredFileId] = useState<number | null>(null);

  const sizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 });
  const [sizeTick, setSizeTick] = useState(0);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect ?? host.getBoundingClientRect();
      const nw = Math.floor(rect.width);
      const nh = Math.floor(rect.height);
      if (nw !== sizeRef.current.w || nh !== sizeRef.current.h) {
        sizeRef.current = { w: nw, h: nh };
        setSizeTick((t) => t + 1);
      }
    });
    ro.observe(host);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const host = hostRef.current;
    const canvas = canvasRef.current;
    if (!host || !canvas) return;

    let rawW = sizeRef.current.w;
    let rawH = sizeRef.current.h;
    if (rawW <= 0 || rawH <= 0) {
      const rect = host.getBoundingClientRect();
      rawW = Math.floor(rect.width);
      rawH = Math.floor(rect.height);
      sizeRef.current = { w: rawW, h: rawH };
    }
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(200, rawW);
    const h = Math.max(120, rawH);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const palette = getCanvasPalette(theme);
    const fg = palette.fg;
    const muted = palette.muted;
    const border = palette.border;
    const surface2 = palette.surface2;
    const orange = palette.orange;
    const orangeGlow = palette.orangeGlow;
    const accent = palette.accent;
    const green = palette.green;
    const purple = plotColors?.pfnet || palette.purple;
    const fdLineStroke = plotColors?.fd_line || 'rgba(139, 148, 158, 0.7)';
    const fdLineLabelCol = plotColors?.fd_line || muted;

      const pad = { l: 54, r: 24, t: 18, b: 32 };
      const compact = h < 160;
      const pw = w - pad.l - pad.r;
      const ph = h - pad.t - pad.b;

      const finite = points
        .filter(
          (p) =>
            p.role === 'deuterated' &&
            p.timepoint_sec > 0 &&
            p.confidence !== 'excluded' &&
            (unit === 'da' ? p.uptake_da !== null : p.uptake_pct !== null),
        )
        .sort((a, b) => a.timepoint_sec - b.timepoint_sec);

      const times = finite.map((p) => p.timepoint_sec);
      const hasProjRange =
        projectTimeRange !== null &&
        projectTimeRange[0] > 0 &&
        projectTimeRange[1] >= projectTimeRange[0];
      const minT = hasProjRange
        ? projectTimeRange![0]
        : times.length
          ? Math.min(...times)
          : 10;
      const maxT = hasProjRange
        ? projectTimeRange![1]
        : times.length
          ? Math.max(...times)
          : 10000;

      const logMin = Math.log10(Math.max(1, minT * 0.7));
      const logMax = Math.log10(Math.max(maxT * 1.4, minT * 10));
      const linMin = hasProjRange ? Math.max(0, minT) : 0;
      const linMax = Math.max(maxT * 1.04, linMin + 60);

      const values = finite.map((p) => (unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0)));
      const hasMeasuredFd = fdUptakeDa !== null && fdUptakeDa > 0;
      const fdLineVal = hasMeasuredFd ? (unit === 'da' ? fdUptakeDa! : 100) : null;
      const pfCurve = showPfnet && pfnetCurve && pfnetCurve.length > 1 ? pfnetCurve : null;
      const pfDenom =
        fdUptakeDa && fdUptakeDa > 0 ? fdUptakeDa : Math.max(1e-6, maxExchangeable * d2oFraction);
      const pfMaxVal = pfCurve
        ? Math.max(
            0,
            ...pfCurve.map((pt) =>
              unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100,
            ),
          )
        : 0;
      const maxY = Math.max(
        unit === 'da' ? 2 : 100,
        (fdLineVal ?? 0) * 1.14,
        pfMaxVal * 1.12,
        ...(values.length ? values.map((v) => v * 1.16) : [0]),
      );

      const xOf = (t: number) => {
        if (scale === 'linear') {
          return pad.l + ((Math.max(linMin, t) - linMin) / Math.max(1e-6, linMax - linMin)) * pw;
        }
        return pad.l + ((Math.log10(Math.max(1, t)) - logMin) / Math.max(0.1, logMax - logMin)) * pw;
      };
      const yOf = (v: number) => pad.t + ph - (Math.max(0, Math.min(maxY, v)) / maxY) * ph;

      // Dotted horizontal gridlines
      ctx.strokeStyle = border;
      ctx.lineWidth = 0.9;
      ctx.setLineDash([2, 4]);
      for (let i = 0; i < 4; i++) {
        const y = pad.t + (i / 4) * ph;
        ctx.beginPath();
        ctx.moveTo(pad.l, y);
        ctx.lineTo(pad.l + pw, y);
        ctx.stroke();
      }
      ctx.setLineDash([]);

      // Axes
      ctx.strokeStyle = border;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(pad.l, pad.t);
      ctx.lineTo(pad.l, pad.t + ph);
      ctx.lineTo(pad.l + pw, pad.t + ph);
      ctx.stroke();

      // Measured FD horizontal dashed line (omitted when no measured FD is available)
      if (fdLineVal !== null) {
        const yRef = yOf(fdLineVal);
        ctx.strokeStyle = fdLineStroke;
        ctx.setLineDash([5, 4]);
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        ctx.moveTo(pad.l, yRef);
        ctx.lineTo(pad.l + pw, yRef);
        ctx.stroke();
        ctx.setLineDash([]);

        ctx.fillStyle = fdLineLabelCol;
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.textAlign = 'right';
        const refLbl =
          unit === 'da' ? `FD mean ${fdLineVal.toFixed(2)} D` : `FD ${fdLineVal.toFixed(0)}%`;
        ctx.fillText(refLbl, pad.l + pw - 4, compact ? pad.t - 5 : Math.max(pad.t + 11, yRef - 6));
      }

      // Group mean points per state for subtle straight segments (NO kinetic curve fit)
      const byState = new Map<string, Map<number, number[]>>();
      finite.forEach((p) => {
        const val = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
        if (!byState.has(p.state)) byState.set(p.state, new Map());
        const tMap = byState.get(p.state)!;
        if (!tMap.has(p.timepoint_sec)) tMap.set(p.timepoint_sec, []);
        tMap.get(p.timepoint_sec)!.push(val);
      });

      const canonicalStates = getCanonicalStates(
        projectStates && projectStates.length > 0
          ? [...projectStates, ...byState.keys()]
          : Array.from(byState.keys()),
      );
      const globalColorMap = buildStateColorMap(canonicalStates, theme, plotColors?.states);
      const fallbackCol = getDefaultSeriesColor(theme);
      const stateColors = new Map<string, string>();
      const orderedPresentStates = canonicalStates.filter((s) => byState.has(s));
      orderedPresentStates.forEach((stateName) => {
        const tMap = byState.get(stateName)!;
        const customSingle = plotColors?.states?.[stateName];
        const col =
          canonicalStates.length <= 1
            ? (customSingle || fallbackCol)
            : (globalColorMap.get(stateName) ?? fallbackCol);
        stateColors.set(stateName, col);

        const sortedT = Array.from(tMap.keys()).sort((a, b) => a - b);
        ctx.strokeStyle = `${col}66`;
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        sortedT.forEach((t, idx) => {
          const vals = tMap.get(t)!;
          const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
          const x = xOf(t);
          const y = yOf(mean);
          if (idx === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        });
        ctx.stroke();
      });

      // Optional PFNet predicted uptake trajectory (purple dashed curve)
      if (pfCurve) {
        ctx.save();
        ctx.strokeStyle = purple;
        ctx.lineWidth = 2.0;
        ctx.setLineDash([5, 3]);
        ctx.beginPath();
        let started = false;
        for (const pt of pfCurve) {
          const x = xOf(pt.timepoint_sec);
          if (x < pad.l || x > pad.l + pw) continue;
          const v = unit === 'da' ? pt.uptake_da : (pt.uptake_da / pfDenom) * 100;
          const y = yOf(v);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
        ctx.restore();
      }

      // Individual raw points
      const hits: HitPoint[] = [];
      let hoveredHit: HitPoint | null = null;
      finite.forEach((p) => {
        const val = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
        const x = xOf(p.timepoint_sec);
        const y = yOf(val);
        const col = stateColors.get(p.state) || orange;
        const hp: HitPoint = { fileId: p.file_id, x, y, point: p, color: col };
        hits.push(hp);

        if (p.file_id === hoveredFileId) {
          hoveredHit = hp;
        }

        if (p.file_id === activeFileId) {
          ctx.fillStyle = orangeGlow;
          ctx.beginPath();
          ctx.arc(x, y, 12, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = fg;
          ctx.lineWidth = 1.8;
          ctx.beginPath();
          ctx.arc(x, y, 8, 0, Math.PI * 2);
          ctx.stroke();
        } else if (p.file_id === hoveredFileId) {
          ctx.strokeStyle = fg;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.arc(x, y, 7.5, 0, Math.PI * 2);
          ctx.stroke();
        }

        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(x, y, p.file_id === hoveredFileId ? 6 : 5, 0, Math.PI * 2);
        ctx.fill();
      });
      hitPointsRef.current = hits;

      // X ticks
      ctx.fillStyle = muted;
      ctx.font = '10.5px ui-monospace, monospace';
      ctx.textAlign = 'center';
      const xTicks =
        scale === 'log'
          ? [1, 10, 100, 1000, 10000, 100000, 1000000].filter(
              (t) => Math.log10(t) >= logMin && Math.log10(t) <= logMax,
            )
          : [0, 0.25, 0.5, 0.75, 1.0].map((f) => Math.round(linMin + f * (linMax - linMin)));
      const tickList = xTicks.length ? xTicks : Array.from(new Set(times));
      tickList.forEach((t) => {
        const lbl = String(t);
        const half = ctx.measureText(lbl).width / 2;
        ctx.fillText(lbl, Math.min(w - half - 2, xOf(t)), pad.t + ph + 18);
      });

      // Y ticks
      ctx.textAlign = 'right';
      for (let i = 0; i <= 4; i++) {
        const v = (i / 4) * maxY;
        ctx.fillText(unit === 'da' ? v.toFixed(1) : `${v.toFixed(0)}%`, pad.l - 8, yOf(v) + 3.5);
      }

      // Multi-state / replicate + PFNet color legend (show state badge whenever project has >1 state)
      const showStateLegend = canonicalStates.length > 1 && stateColors.size > 0;
      if (showStateLegend || pfCurve) {
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.textAlign = 'left';
        let lx = pad.l + 10;
        const ly = compact ? pad.t - 5 : pad.t + 10;
        if (showStateLegend) {
          stateColors.forEach((col, stateName) => {
            ctx.fillStyle = col;
            ctx.beginPath();
            ctx.arc(lx, ly - 3.5, 4, 0, Math.PI * 2);
            ctx.fill();
            ctx.fillStyle = fg;
            ctx.fillText(stateName, lx + 8, ly);
            lx += ctx.measureText(stateName).width + 24;
          });
        }
        if (pfCurve) {
          ctx.save();
          ctx.strokeStyle = purple;
          ctx.lineWidth = 2;
          ctx.setLineDash([4, 2]);
          ctx.beginPath();
          ctx.moveTo(lx - 3, ly - 3.5);
          ctx.lineTo(lx + 11, ly - 3.5);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = purple;
          ctx.fillText('PFNet', lx + 15, ly);
        }
      }

      // Hover tooltip overlay
      if (hoveredHit !== null) {
        const hp: HitPoint = hoveredHit;
        const p = hp.point;
        const daTxt = p.uptake_da !== null ? `${p.uptake_da.toFixed(2)} D` : '—';
        const pctTxt = p.uptake_pct !== null ? ` (${p.uptake_pct.toFixed(1)}%)` : '';
        const r2Txt =
          p.r2 !== undefined && p.r2 !== null && Number.isFinite(p.r2)
            ? ` · R² ${p.r2.toFixed(3)}`
            : '';
        const line1 = `${p.state} · ${p.timepoint_sec} · ${p.confidence.toUpperCase()}`;
        const line2 = `${daTxt}${pctTxt}${r2Txt}`;

        ctx.save();
        ctx.font = '600 10.5px ui-monospace, monospace';
        const w1 = ctx.measureText(line1).width;
        ctx.font = '500 10.5px ui-monospace, monospace';
        const w2 = ctx.measureText(line2).width;
        const boxW = Math.max(w1, w2) + 18;
        const boxH = 38;

        let bx = hp.x + 12;
        if (bx + boxW > w - 8) bx = hp.x - boxW - 12;
        bx = Math.max(pad.l + 4, bx);
        let by = hp.y - boxH / 2;
        by = Math.max(pad.t + 4, Math.min(pad.t + ph - boxH - 4, by));

        ctx.fillStyle = surface2;
        ctx.strokeStyle = border;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(bx, by, boxW, boxH, 6);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = hp.color;
        ctx.beginPath();
        ctx.arc(bx + 9, by + 13, 3.2, 0, Math.PI * 2);
        ctx.fill();

        ctx.textAlign = 'left';
        ctx.fillStyle = fg;
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.fillText(line1, bx + 16, by + 16);

        ctx.fillStyle = muted;
        ctx.font = '500 10.5px ui-monospace, monospace';
        ctx.fillText(line2, bx + 9, by + 30);
        ctx.restore();
      }
  }, [
    points,
    projectStates,
    plotColors,
    pfnetCurve,
    showPfnet,
    projectTimeRange,
    maxExchangeable,
    d2oFraction,
    fdUptakeDa,
    activeFileId,
    hoveredFileId,
    unit,
    scale,
    theme,
    sizeTick,
  ]);

  const findNearestHit = (evt: React.MouseEvent<HTMLCanvasElement>): HitPoint | null => {
    if (!canvasRef.current) return null;
    const rect = canvasRef.current.getBoundingClientRect();
    const x = evt.clientX - rect.left;
    const y = evt.clientY - rect.top;
    let best: { hp: HitPoint; dist: number } | null = null;
    for (const pt of hitPointsRef.current) {
      const d = Math.hypot(pt.x - x, pt.y - y);
      if (d <= 16 && (!best || d < best.dist)) {
        best = { hp: pt, dist: d };
      }
    }
    return best ? best.hp : null;
  };

  const handleClick = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    if (!onSelectFile) return;
    const hit = findNearestHit(evt);
    if (hit) onSelectFile(hit.fileId);
  };

  const handleDoubleClick = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const handler = onJumpToFile ?? onSelectFile;
    if (!handler) return;
    const hit = findNearestHit(evt);
    if (hit) handler(hit.fileId);
  };

  const handleMouseMove = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const hit = findNearestHit(evt);
    const nextId = hit ? hit.fileId : null;
    if (nextId !== hoveredFileId) setHoveredFileId(nextId);
  };

  return (
    <div ref={hostRef} className="canvas-host">
      <canvas
        ref={canvasRef}
        title={hoveredFileId !== null && onJumpToFile ? 'Double-click to jump to spectrum' : undefined}
        style={{
          cursor: hoveredFileId !== null && (onSelectFile || onJumpToFile) ? 'pointer' : 'default',
        }}
        onClick={handleClick}
        onDoubleClick={handleDoubleClick}
        onMouseMove={handleMouseMove}
        onMouseLeave={() => setHoveredFileId(null)}
      />
    </div>
  );
};
