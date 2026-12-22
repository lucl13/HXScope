import React, { useEffect, useRef } from 'react';
import type { RawUptakePoint } from '../types';

interface UptakeCanvasProps {
  points: RawUptakePoint[];
  maxExchangeable: number;
  d2oFraction: number;
  fdUptakeDa: number | null;
  fdUptakePct: number | null;
  activeFileId: number | null;
  unit: 'da' | 'pct';
  scale: 'log' | 'linear';
  theme: 'light' | 'dark';
  onSelectFile?: (fileId: number) => void;
}

export const UptakeCanvas: React.FC<UptakeCanvasProps> = ({
  points,
  maxExchangeable,
  d2oFraction,
  fdUptakeDa,
  fdUptakePct,
  activeFileId,
  unit,
  scale,
  theme,
  onSelectFile,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const hitPointsRef = useRef<Array<{ fileId: number; x: number; y: number }>>([]);

  useEffect(() => {
    const host = hostRef.current;
    const canvas = canvasRef.current;
    if (!host || !canvas) return;

    const draw = () => {
      const rect = host.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const w = Math.max(200, Math.floor(rect.width));
      const h = Math.max(120, Math.floor(rect.height));
      if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
        canvas.width = Math.floor(w * dpr);
        canvas.height = Math.floor(h * dpr);
      }
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const style = getComputedStyle(document.documentElement);
      const fg = style.getPropertyValue('--fg').trim() || '#dce0e5';
      const muted = style.getPropertyValue('--fg-muted').trim() || '#878a98';
      const border = style.getPropertyValue('--border').trim() || '#3c424e';
      const orange = style.getPropertyValue('--orange').trim() || '#d19a66';
      const orangeGlow = style.getPropertyValue('--orange-glow').trim() || 'rgba(209, 154, 102, 0.22)';
      const accent = style.getPropertyValue('--accent').trim() || '#74ade8';
      const green = style.getPropertyValue('--green').trim() || '#a1c181';

      const pad = { l: 54, r: 24, t: 18, b: 32 };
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
      const minT = times.length ? Math.min(...times) : 10;
      const maxT = times.length ? Math.max(...times) : 10000;

      const logMin = Math.log10(Math.max(1, minT * 0.4));
      const logMax = Math.log10(Math.max(maxT * 2.2, minT * 10));
      const linMax = Math.max(maxT * 1.08, 60);

      const values = finite.map((p) => (unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0)));
      const theoMax = unit === 'da' ? maxExchangeable * d2oFraction : 100;
      const refLineVal =
        unit === 'da'
          ? fdUptakeDa ?? theoMax
          : fdUptakePct ?? 100;
      const maxY = Math.max(
        unit === 'da' ? 4 : 110,
        refLineVal * 1.14,
        ...(values.length ? values.map((v) => v * 1.16) : [0]),
      );

      const xOf = (t: number) => {
        if (scale === 'linear') {
          return pad.l + (Math.max(0, t) / linMax) * pw;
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

      // Reference FD / maxD dashed line
      if (refLineVal > 0) {
        const yRef = yOf(refLineVal);
        ctx.strokeStyle = 'rgba(139, 148, 158, 0.7)';
        ctx.setLineDash([5, 4]);
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        ctx.moveTo(pad.l, yRef);
        ctx.lineTo(pad.l + pw, yRef);
        ctx.stroke();
        ctx.setLineDash([]);

        ctx.fillStyle = muted;
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.textAlign = 'right';
        const refLbl =
          fdUptakeDa !== null
            ? unit === 'da'
              ? `FD ${refLineVal.toFixed(2)} D`
              : `FD ${refLineVal.toFixed(0)}%`
            : unit === 'da'
              ? `maxD ${refLineVal.toFixed(1)} D`
              : '100% maxD';
        ctx.fillText(refLbl, pad.l + pw - 4, Math.max(pad.t + 11, yRef - 6));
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

      const palette = [orange, accent, green, '#b477cf'];
      let stateIdx = 0;
      const stateColors = new Map<string, string>();
      byState.forEach((tMap, stateName) => {
        const col = palette[stateIdx % palette.length];
        stateColors.set(stateName, col);
        stateIdx++;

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

      // Individual raw points
      const hits: Array<{ fileId: number; x: number; y: number }> = [];
      finite.forEach((p) => {
        const val = unit === 'da' ? (p.uptake_da ?? 0) : (p.uptake_pct ?? 0);
        const x = xOf(p.timepoint_sec);
        const y = yOf(val);
        const col = stateColors.get(p.state) || orange;
        hits.push({ fileId: p.file_id, x, y });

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
        }

        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(x, y, 5, 0, Math.PI * 2);
        ctx.fill();
      });
      hitPointsRef.current = hits;

      // X ticks
      ctx.fillStyle = muted;
      ctx.font = '10.5px ui-monospace, monospace';
      ctx.textAlign = 'center';
      const xTicks =
        scale === 'log'
          ? [10, 100, 1000, 10000, 100000].filter((t) => Math.log10(t) >= logMin && Math.log10(t) <= logMax)
          : [0, 0.25, 0.5, 0.75, 1.0].map((f) => Math.round(f * linMax));
      const tickList = xTicks.length ? xTicks : Array.from(new Set(times));
      tickList.forEach((t) => {
        const lbl = t >= 1000 && t % 1000 === 0 ? `${t / 1000}ks` : `${t}s`;
        ctx.fillText(lbl, xOf(t), pad.t + ph + 18);
      });

      // Y ticks
      ctx.textAlign = 'right';
      for (let i = 0; i <= 4; i++) {
        const v = (i / 4) * maxY;
        ctx.fillText(unit === 'da' ? v.toFixed(1) : `${v.toFixed(0)}%`, pad.l - 8, yOf(v) + 3.5);
      }

      // Multi-state / replicate color legend
      if (stateColors.size > 1) {
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.textAlign = 'left';
        let lx = pad.l + 10;
        const ly = pad.t + 10;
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
    };

    draw();
    const ro = new ResizeObserver(draw);
    ro.observe(host);
    return () => ro.disconnect();
  }, [points, maxExchangeable, d2oFraction, fdUptakeDa, fdUptakePct, activeFileId, unit, scale, theme]);

  const handleClick = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    if (!onSelectFile || !canvasRef.current) return;
    const rect = canvasRef.current.getBoundingClientRect();
    const x = evt.clientX - rect.left;
    const y = evt.clientY - rect.top;
    let best: { fileId: number; dist: number } | null = null;
    for (const pt of hitPointsRef.current) {
      const d = Math.hypot(pt.x - x, pt.y - y);
      if (d <= 15 && (!best || d < best.dist)) {
        best = { fileId: pt.fileId, dist: d };
      }
    }
    if (best) onSelectFile(best.fileId);
  };

  return (
    <div ref={hostRef} className="canvas-host">
      <canvas
        ref={canvasRef}
        style={{ cursor: onSelectFile ? 'pointer' : 'default' }}
        onClick={handleClick}
      />
    </div>
  );
};
