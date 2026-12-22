import React, { useEffect, useRef, useState } from 'react';
import type { EnvelopeData } from '../types';

interface EnvelopeCanvasProps {
  envelope: EnvelopeData;
  mzRange: [number, number];
  refCentroidMz: number;
  theme: 'light' | 'dark';
  onToggleMaskChannel: (channelIdx: number) => void;
  onFocusRow: () => void;
}

function formatSci(v: number): string {
  if (!Number.isFinite(v) || v <= 0) return '0';
  if (v < 100 && v >= 1) return v.toFixed(0);
  return v.toExponential(1).replace('e+', 'e');
}

export const EnvelopeCanvas: React.FC<EnvelopeCanvasProps> = ({
  envelope,
  mzRange,
  refCentroidMz,
  theme,
  onToggleMaskChannel,
  onFocusRow,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [viewRange, setViewRange] = useState<[number, number]>(mzRange);
  const [hoverCh, setHoverCh] = useState<number | null>(null);

  useEffect(() => {
    setViewRange(mzRange);
  }, [mzRange[0], mzRange[1]]);

  const isZoomed =
    Math.abs(viewRange[0] - mzRange[0]) > 0.05 || Math.abs(viewRange[1] - mzRange[1]) > 0.05;

  const hitboxesRef = useRef<Array<{ k: number; x0: number; x1: number }>>([]);
  const geomRef = useRef<{
    mzMin: number;
    mzMax: number;
    mzOf: (x: number) => number;
  } | null>(null);
  const latestRangesRef = useRef({ mzRange, viewRange });
  latestRangesRef.current = { mzRange, viewRange };

  // Wheel zoom around cursor m/z
  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv) return;
    const onWheel = (evt: WheelEvent) => {
      const g = geomRef.current;
      if (!g) return;
      evt.preventDefault();
      const x = evt.clientX - cv.getBoundingClientRect().left;
      const anchorMz = g.mzOf(x);
      const [fullLo, fullHi] = latestRangesRef.current.mzRange;
      const [curLo, curHi] = latestRangesRef.current.viewRange;
      const fullSpan = Math.max(1.0, fullHi - fullLo);
      const curSpan = Math.max(0.6, curHi - curLo);
      const factor = evt.deltaY < 0 ? 0.78 : 1.28;
      const nextSpan = Math.max(0.6, Math.min(fullSpan, curSpan * factor));
      const ratio = (anchorMz - curLo) / curSpan;
      let nextLo = anchorMz - ratio * nextSpan;
      let nextHi = nextLo + nextSpan;
      if (nextLo < fullLo) {
        nextLo = fullLo;
        nextHi = Math.min(fullHi, fullLo + nextSpan);
      }
      if (nextHi > fullHi) {
        nextHi = fullHi;
        nextLo = Math.max(fullLo, fullHi - nextSpan);
      }
      setViewRange([nextLo, nextHi]);
    };
    cv.addEventListener('wheel', onWheel, { passive: false });
    return () => cv.removeEventListener('wheel', onWheel);
  }, []);

  useEffect(() => {
    const host = hostRef.current;
    const canvas = canvasRef.current;
    if (!host || !canvas) return;

    const draw = () => {
      const rect = host.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const w = Math.max(120, Math.floor(rect.width));
      const h = Math.max(90, Math.floor(rect.height));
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
      const accent = style.getPropertyValue('--accent').trim() || '#74ade8';
      const orange = style.getPropertyValue('--orange').trim() || '#d19a66';
      const red = style.getPropertyValue('--red').trim() || '#d07277';
      const redSoft = style.getPropertyValue('--red-soft').trim() || 'rgba(208, 114, 119, 0.16)';
      const fillTop = style.getPropertyValue('--accent-fill-top').trim() || 'rgba(116, 173, 232, 0.24)';
      const fillBot = style.getPropertyValue('--accent-fill-bot').trim() || 'rgba(116, 173, 232, 0.02)';

      const pad = { l: 48, r: 14, t: 12, b: 24 };
      const pw = w - pad.l - pad.r;
      const ph = h - pad.t - pad.b;

      const [mzMin, mzMax] = viewRange;
      const span = Math.max(0.5, mzMax - mzMin);
      const xOf = (mz: number) => pad.l + ((mz - mzMin) / span) * pw;
      const mzOf = (x: number) => mzMin + Math.max(0, Math.min(1, (x - pad.l) / pw)) * span;
      geomRef.current = { mzMin, mzMax, mzOf };

      const mzs = envelope.isotope_mzs;
      const obs = envelope.observed_intensities;
      const fit = envelope.fitted_intensities;
      const maxVal = Math.max(1e-6, ...obs, ...fit);
      const yMax = maxVal * 1.16;
      const yOf = (v: number) => pad.t + ph - (Math.max(0, v) / yMax) * ph;

      // Subtle gridlines at 50% and 100% of raw peak max
      ctx.strokeStyle = border;
      ctx.lineWidth = 0.8;
      ctx.setLineDash([2, 4]);
      for (const frac of [0.5, 1.0]) {
        const gy = yOf(maxVal * frac);
        ctx.beginPath();
        ctx.moveTo(pad.l, gy);
        ctx.lineTo(pad.l + pw, gy);
        ctx.stroke();
      }
      ctx.setLineDash([]);

      // Baseline
      ctx.strokeStyle = border;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(pad.l, pad.t + ph);
      ctx.lineTo(pad.l + pw, pad.t + ph);
      ctx.stroke();

      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, pw, ph);
      ctx.clip();

      // Non-target background MS1 ions
      if (envelope.raw_mz.length > 0 && mzs.length > 0) {
        ctx.strokeStyle = 'rgba(139, 148, 158, 0.28)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let i = 0; i < envelope.raw_mz.length; i++) {
          const rmz = envelope.raw_mz[i];
          if (rmz < mzMin || rmz > mzMax) continue;
          let nearTarget = false;
          for (let k = 0; k < mzs.length; k++) {
            if (Math.abs(rmz - mzs[k]) <= 0.04) {
              nearTarget = true;
              break;
            }
          }
          if (nearTarget) continue;
          const x = xOf(rmz);
          ctx.moveTo(x, pad.t + ph);
          ctx.lineTo(x, yOf(Math.min(maxVal, envelope.raw_intensity[i])));
        }
        ctx.stroke();
      }

      // Soft blue aura under fitted envelope
      if (mzs.length > 1) {
        const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
        grad.addColorStop(0, fillTop);
        grad.addColorStop(1, fillBot);
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.moveTo(xOf(mzs[0]), pad.t + ph);
        for (let k = 0; k < mzs.length; k++) {
          ctx.lineTo(xOf(mzs[k]), yOf(fit[k] ?? 0));
        }
        ctx.lineTo(xOf(mzs[mzs.length - 1]), pad.t + ph);
        ctx.closePath();
        ctx.fill();
      }

      // Shared 0s M_ND reference centroid line
      if (refCentroidMz >= mzMin && refCentroidMz <= mzMax) {
        ctx.strokeStyle = 'rgba(139, 148, 158, 0.55)';
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(xOf(refCentroidMz), pad.t);
        ctx.lineTo(xOf(refCentroidMz), pad.t + ph);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      // Observed isotope channel sticks & interactive click hitboxes
      const maskedSet = new Set(envelope.masked_channels);
      const hits: Array<{ k: number; x0: number; x1: number }> = [];
      const visChannels = mzs.filter((m) => m >= mzMin && m <= mzMax).length;
      const bandW = Math.max(8, (pw / Math.max(4, visChannels + 1)) * 0.65);

      for (let k = 0; k < mzs.length; k++) {
        if (mzs[k] < mzMin - 0.5 || mzs[k] > mzMax + 0.5) continue;
        const x = xOf(mzs[k]);
        hits.push({ k, x0: x - bandW / 2, x1: x + bandW / 2 });
        if (hoverCh === k) {
          ctx.fillStyle = 'rgba(135, 138, 152, 0.14)';
          ctx.fillRect(x - bandW / 2, pad.t, bandW, ph);
        }
        if (maskedSet.has(k)) {
          ctx.fillStyle = redSoft;
          ctx.fillRect(x - bandW / 2, pad.t, bandW, ph);
        }
        const isAnomaly =
          !maskedSet.has(k) &&
          obs[k] > maxVal * 0.15 &&
          fit[k] !== undefined &&
          obs[k] > fit[k] * 1.45;
        ctx.strokeStyle = maskedSet.has(k)
          ? 'rgba(135, 138, 152, 0.45)'
          : isAnomaly
            ? red
            : fg;
        ctx.lineWidth = isAnomaly || hoverCh === k ? 2.6 : 2.0;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(x, pad.t + ph - 0.5);
        ctx.lineTo(x, yOf(obs[k] ?? 0));
        ctx.stroke();
      }
      hitboxesRef.current = hits;

      // Fitted envelope smooth polyline + dots
      if (mzs.length > 0) {
        ctx.strokeStyle = accent;
        ctx.lineWidth = 1.85;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        for (let k = 0; k < mzs.length; k++) {
          const x = xOf(mzs[k]);
          const y = yOf(fit[k] ?? 0);
          if (k === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();

        ctx.fillStyle = accent;
        for (let k = 0; k < mzs.length; k++) {
          if ((fit[k] ?? 0) < yMax * 0.015) continue;
          ctx.beginPath();
          ctx.arc(xOf(mzs[k]), yOf(fit[k]), 2.4, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Current active centroid vertical line + top triangle indicator
      const activeCent =
        envelope.fit_mode === 'centroid'
          ? envelope.observed_centroid_mz
          : envelope.fitted_centroid_mz;
      if (activeCent >= mzMin && activeCent <= mzMax) {
        const xc = xOf(activeCent);
        ctx.strokeStyle = orange;
        ctx.lineWidth = 1.85;
        ctx.beginPath();
        ctx.moveTo(xc, pad.t + 2);
        ctx.lineTo(xc, pad.t + ph);
        ctx.stroke();

        ctx.fillStyle = orange;
        ctx.beginPath();
        ctx.moveTo(xc, pad.t + 6);
        ctx.lineTo(xc - 4, pad.t);
        ctx.lineTo(xc + 4, pad.t);
        ctx.closePath();
        ctx.fill();
      }
      ctx.restore();

      // Adaptive edge-aligned m/z ticks
      ctx.fillStyle = muted;
      ctx.font = '10px ui-monospace, monospace';
      const nTicks = pw < 210 ? 2 : 4;
      for (let i = 0; i <= nTicks; i++) {
        const mz = mzMin + (i / nTicks) * span;
        ctx.textAlign = i === 0 ? 'left' : i === nTicks ? 'right' : 'center';
        ctx.fillText(mz.toFixed(1), xOf(mz), pad.t + ph + 16);
      }

      ctx.textAlign = 'right';
      ctx.fillText(formatSci(maxVal), pad.l - 6, yOf(maxVal) + 3);
      ctx.fillText(formatSci(maxVal * 0.5), pad.l - 6, yOf(maxVal * 0.5) + 3);
      ctx.fillText('0', pad.l - 6, pad.t + ph + 3);
    };

    draw();
    const ro = new ResizeObserver(draw);
    ro.observe(host);
    return () => ro.disconnect();
  }, [envelope, viewRange, refCentroidMz, hoverCh, theme]);

  const handleClick = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    evt.stopPropagation();
    onFocusRow();
    const cv = canvasRef.current;
    if (!cv) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    const hit = hitboxesRef.current.find((b) => x >= b.x0 && x <= b.x1);
    if (hit) {
      onToggleMaskChannel(hit.k);
    }
  };

  const handleMouseMove = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const cv = canvasRef.current;
    if (!cv) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    const hit = hitboxesRef.current.find((b) => x >= b.x0 && x <= b.x1);
    setHoverCh(hit ? hit.k : null);
  };

  const hoverMasked = hoverCh !== null && envelope.masked_channels.includes(hoverCh);

  return (
    <div ref={hostRef} className="canvas-host">
      <canvas
        ref={canvasRef}
        style={{ cursor: hoverCh !== null ? 'pointer' : 'crosshair' }}
        onClick={handleClick}
        onMouseMove={handleMouseMove}
        onMouseLeave={() => setHoverCh(null)}
        onDoubleClick={(e) => {
          e.stopPropagation();
          setViewRange(mzRange);
        }}
      />
      {hoverCh !== null && hoverCh < envelope.isotope_mzs.length && (
        <div className="canvas-tooltip">
          M{hoverCh} · {envelope.isotope_mzs[hoverCh].toFixed(2)} m/z · Obs{' '}
          {formatSci(envelope.observed_intensities[hoverCh])} · Fit{' '}
          {formatSci(envelope.fitted_intensities[hoverCh])}
          {hoverMasked ? ' [Masked]' : ''}
        </div>
      )}
      {isZoomed && (
        <button
          type="button"
          className="zoom-reset-pill"
          onClick={(e) => {
            e.stopPropagation();
            setViewRange(mzRange);
          }}
        >
          Reset Zoom
        </button>
      )}
    </div>
  );
};
