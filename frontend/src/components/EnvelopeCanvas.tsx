import { CompactUnit } from './SpectrumLayout';
import React, { useEffect, useRef, useState } from 'react';
import { getCanvasPalette } from '../canvasPalette';
import type { EnvelopeData, PlotColorsConfig } from '../types';

interface EnvelopeCanvasProps {
  envelope: EnvelopeData;
  mzRange: [number, number];
  refCentroidMz: number;
  showPfnet?: boolean;
  plotColors?: PlotColorsConfig | null;
  theme: 'light' | 'dark';
  onToggleMaskChannel: (channelIdx: number) => void;
  onFocusRow: () => void;
}

function formatSci(v: number): string {
  if (!Number.isFinite(v) || v <= 0) return '0';
  if (v >= 1000) return v.toExponential(1).replace('e+', 'e');
  if (v >= 1) return v.toFixed(0);
  if (v >= 0.01) return v.toFixed(2);
  return v.toExponential(1);
}

export const EnvelopeCanvas: React.FC<EnvelopeCanvasProps> = ({
  envelope,
  mzRange,
  refCentroidMz,
  showPfnet = true,
  plotColors,
  theme,
  onToggleMaskChannel,
  onFocusRow,
}) => {
  const compact = React.useContext(CompactUnit) !== null;
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const resetSig = `${mzRange[0]}|${mzRange[1]}`;
  const resetSigRef = useRef(resetSig);
  resetSigRef.current = resetSig;
  const mzRangeRef = useRef(mzRange);
  mzRangeRef.current = mzRange;
  const [zoomState, setZoomState] = useState<{
    sig: string;
    range: [number, number];
    yZoom: number;
  }>(() => ({ sig: resetSig, range: mzRange, yZoom: 1.0 }));
  const viewRange: [number, number] = zoomState.sig === resetSig ? zoomState.range : mzRange;
  const yZoom = zoomState.sig === resetSig ? zoomState.yZoom : 1.0;
  const setViewRange = (next: [number, number]) =>
    setZoomState((prev) => {
      const sig = resetSigRef.current;
      return {
        sig,
        range: next,
        yZoom: prev.sig === sig ? prev.yZoom : 1.0,
      };
    });
  const setYZoom = (next: number | ((prev: number) => number)) =>
    setZoomState((prev) => {
      const sig = resetSigRef.current;
      const curY = prev.sig === sig ? prev.yZoom : 1.0;
      const curR = prev.sig === sig ? prev.range : mzRangeRef.current;
      return {
        sig,
        range: curR,
        yZoom: typeof next === 'function' ? next(curY) : next,
      };
    });
  const [hoverCh, setHoverCh] = useState<number | null>(null);
  const [hoverYAxis, setHoverYAxis] = useState<boolean>(false);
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

  const isXZoomed =
    Math.abs(viewRange[0] - mzRange[0]) > 0.05 || Math.abs(viewRange[1] - mzRange[1]) > 0.05;
  const isYZoomed = Math.abs(yZoom - 1.0) > 0.02;
  const isZoomed = isXZoomed || isYZoomed;

  const hitboxesRef = useRef<Array<{ k: number; x0: number; x1: number }>>([]);
  const yDragRef = useRef<{ startY: number; startZoom: number; moved: boolean } | null>(null);
  const geomRef = useRef<{
    padL: number;
    mzMin: number;
    mzMax: number;
    mzOf: (x: number) => number;
  } | null>(null);
  const latestRangesRef = useRef({ mzRange, viewRange, yZoom });
  latestRangesRef.current = { mzRange, viewRange, yZoom };

  // Wheel zoom: over Y-axis strip (x < padL) or Shift+Wheel zooms Y-axis; otherwise zooms X-axis
  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv) return;
    const onWheel = (evt: WheelEvent) => {
      const g = geomRef.current;
      if (!g) return;
      evt.preventDefault();
      const x = evt.clientX - cv.getBoundingClientRect().left;
      if (evt.shiftKey || x < g.padL) {
        const yFactor = evt.deltaY < 0 ? 1.32 : 1 / 1.32;
        setYZoom((prev) => Math.max(0.2, Math.min(200.0, prev * yFactor)));
        return;
      }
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

  // Vertical drag on Y-axis strip to stretch/compress Y scale smoothly
  useEffect(() => {
    const onMove = (evt: MouseEvent) => {
      const d = yDragRef.current;
      if (!d) return;
      const dy = d.startY - evt.clientY;
      if (Math.abs(dy) > 2) d.moved = true;
      const nextZoom = Math.max(0.2, Math.min(200.0, d.startZoom * Math.exp(dy * 0.015)));
      setYZoom(nextZoom);
    };
    const onUp = () => {
      yDragRef.current = null;
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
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
    const w = Math.max(120, rawW);
    const h = Math.max(compact ? 64 : 90, rawH);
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
    const accent = plotColors?.fit || palette.accent;
    const orange = palette.orange;
    const red = palette.red;
    const redSoft = palette.redSoft;
    const purple = plotColors?.pfnet || palette.purple;
    const surface = palette.surface;
    const fillTop = palette.envFillTop;
    const fillBot = palette.envFillBot;

      const pad = compact ? { l: 14, r: 8, t: 9, b: 6 } : { l: 48, r: 14, t: 12, b: 24 };
      const pw = w - pad.l - pad.r;
      const ph = h - pad.t - pad.b;

      const [mzMin, mzMax] = viewRange;
      const span = Math.max(0.5, mzMax - mzMin);
      const xOf = (mz: number) => pad.l + ((mz - mzMin) / span) * pw;
      const mzOf = (x: number) => mzMin + Math.max(0, Math.min(1, (x - pad.l) / pw)) * span;
      geomRef.current = { padL: pad.l, mzMin, mzMax, mzOf };

      const mzs = envelope.isotope_mzs;
      const obs = envelope.observed_intensities;
      const fit = envelope.fitted_intensities;
      const showLocalFit = envelope.fit_mode !== 'centroid';
      const pfnetInts =
        showPfnet && envelope.pfnet && envelope.pfnet.intensities.length === mzs.length
          ? envelope.pfnet.intensities
          : null;

      if (mzs.length === 0) {
        geomRef.current = null;
        hitboxesRef.current = [];
        ctx.strokeStyle = border;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 4]);
        ctx.strokeRect(pad.l, pad.t + 6, Math.max(20, pw), Math.max(20, ph - 12));
        ctx.setLineDash([]);
        ctx.fillStyle = muted;
        ctx.font = '500 11px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.fillText('No envelope bins', pad.l + pw / 2, pad.t + ph / 2 + 4);
        return;
      }

      // Auto-scale Y strictly from UNMASKED visible channels (+ fit / PFNet) so giant masked
      // interference spikes never crush the real peptide envelope flat against the baseline.
      const maskedSet = new Set(envelope.masked_channels);
      let unmaskedMax = 0;
      for (let k = 0; k < mzs.length; k++) {
        if (mzs[k] < mzMin - 0.3 || mzs[k] > mzMax + 0.3) continue;
        if (!maskedSet.has(k)) {
          const ov = obs[k] ?? 0;
          if (ov > unmaskedMax) unmaskedMax = ov;
        }
        if (showLocalFit) {
          const fv = fit[k] ?? 0;
          if (fv > unmaskedMax) unmaskedMax = fv;
        }
        if (pfnetInts) {
          const pv = pfnetInts[k] ?? 0;
          if (pv > unmaskedMax) unmaskedMax = pv;
        }
      }
      if (unmaskedMax <= 1e-6) {
        // Fallback only if every visible channel is masked or zero
        for (let k = 0; k < mzs.length; k++) {
          const ov = obs[k] ?? 0;
          if (ov > unmaskedMax) unmaskedMax = ov;
        }
      }
      const autoMax = Math.max(1e-6, unmaskedMax);
      const maxVal = autoMax / yZoom;
      const yMax = maxVal * 1.16;
      const yOf = (v: number) => pad.t + ph - (Math.max(0, v) / yMax) * ph;

      // Subtle interactive highlight on Y-axis strip when hovering or Y-zoomed
      if (hoverYAxis || isYZoomed) {
        ctx.fillStyle = 'rgba(116, 173, 232, 0.08)';
        ctx.fillRect(0, pad.t, pad.l - 2, ph);
      }

      if (!compact) {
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
      }

      // Baseline
      ctx.strokeStyle = border;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(pad.l, compact ? pad.t : pad.t + ph);
      if (compact) ctx.lineTo(pad.l, pad.t + ph);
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

      // Soft blue aura under fitted envelope (omitted in pure centroid / HXMS-raw mode)
      if (showLocalFit && mzs.length > 1) {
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
      const hits: Array<{ k: number; x0: number; x1: number }> = [];
      const visChannels = mzs.filter((m) => m >= mzMin && m <= mzMax).length;
      const stepPx =
        mzs.length >= 2
          ? Math.max(2, Math.abs(xOf(mzs[1]) - xOf(mzs[0])))
          : Math.max(8, pw / Math.max(4, visChannels + 1));
      const hitW = Math.max(4, stepPx * 0.88);
      const bandW = Math.max(
        2,
        Math.min(8, stepPx * 0.56, stepPx >= 5 ? stepPx - 2 : stepPx - 1.2),
      );

      for (let k = 0; k < mzs.length; k++) {
        if (mzs[k] < mzMin - 0.5 || mzs[k] > mzMax + 0.5) continue;
        const x = xOf(mzs[k]);
        hits.push({ k, x0: x - hitW / 2, x1: x + hitW / 2 });
        if (hoverCh === k) {
          ctx.fillStyle = 'rgba(135, 138, 152, 0.14)';
          ctx.fillRect(x - bandW / 2, pad.t, bandW, ph);
        }
        if (maskedSet.has(k)) {
          ctx.save();
          ctx.beginPath();
          ctx.rect(x - bandW / 2, pad.t, bandW, ph);
          ctx.clip();
          ctx.fillStyle = redSoft;
          ctx.globalAlpha = 0.42;
          ctx.fillRect(x - bandW / 2, pad.t, bandW, ph);
          ctx.strokeStyle = red;
          ctx.globalAlpha = 0.24;
          ctx.lineWidth = 0.9;
          for (let dy = -bandW; dy < ph + bandW; dy += 6) {
            ctx.beginPath();
            ctx.moveTo(x - bandW / 2, pad.t + dy);
            ctx.lineTo(x + bandW / 2, pad.t + dy - bandW);
            ctx.stroke();
          }
          ctx.restore();
        }
        const obsVal = obs[k] ?? 0;
        const isClipped = obsVal > yMax;
        const isAnomaly =
          showLocalFit &&
          !maskedSet.has(k) &&
          obsVal > autoMax * 0.15 &&
          fit[k] !== undefined &&
          obsVal > fit[k] * 1.45;
        ctx.strokeStyle = maskedSet.has(k)
          ? 'rgba(135, 138, 152, 0.38)'
          : isAnomaly
            ? red
            : fg;
        ctx.lineWidth = isAnomaly || hoverCh === k ? 2.5 : 2.0;
        ctx.lineCap = 'round';
        if (maskedSet.has(k)) {
          ctx.setLineDash([2.5, 2.5]);
        }
        ctx.beginPath();
        ctx.moveTo(x, pad.t + ph - 0.5);
        ctx.lineTo(x, isClipped ? pad.t + 5 : yOf(obsVal));
        ctx.stroke();
        if (maskedSet.has(k)) {
          ctx.setLineDash([]);
        }

        // Off-scale clip chevron so giant masked or Y-zoomed peaks remain clearly indicated
        if (isClipped) {
          ctx.fillStyle = maskedSet.has(k) ? red : orange;
          ctx.beginPath();
          ctx.moveTo(x, pad.t + 1);
          ctx.lineTo(x - 3.5, pad.t + 6);
          ctx.lineTo(x + 3.5, pad.t + 6);
          ctx.closePath();
          ctx.fill();
        }
      }
      hitboxesRef.current = hits;

      // Fitted envelope smooth polyline + dots
      if (showLocalFit && mzs.length > 0) {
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

      // PFNet reconstructed isotopic envelope overlay (purple dashed curve + hollow rings)
      if (pfnetInts && mzs.length > 0) {
        ctx.save();
        ctx.strokeStyle = purple;
        ctx.lineWidth = 1.95;
        ctx.lineJoin = 'round';
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        for (let k = 0; k < mzs.length; k++) {
          const x = xOf(mzs[k]);
          const y = yOf(pfnetInts[k] ?? 0);
          if (k === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        for (let k = 0; k < mzs.length; k++) {
          if ((pfnetInts[k] ?? 0) < yMax * 0.015) continue;
          const x = xOf(mzs[k]);
          const y = yOf(pfnetInts[k]);
          ctx.fillStyle = surface;
          ctx.beginPath();
          ctx.arc(x, y, 2.7, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = purple;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.arc(x, y, 2.7, 0, Math.PI * 2);
          ctx.stroke();
        }

        // PFNet predicted centroid dashed marker + top hollow triangle
        const pfCent = envelope.pfnet?.centroid_mz ?? 0;
        if (pfCent >= mzMin && pfCent <= mzMax) {
          const xp = xOf(pfCent);
          ctx.strokeStyle = purple;
          ctx.lineWidth = 1.25;
          ctx.setLineDash([2, 3]);
          ctx.beginPath();
          ctx.moveTo(xp, pad.t + 7);
          ctx.lineTo(xp, pad.t + ph);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = purple;
          ctx.beginPath();
          ctx.moveTo(xp, pad.t + 6);
          ctx.lineTo(xp - 3.5, pad.t);
          ctx.lineTo(xp + 3.5, pad.t);
          ctx.closePath();
          ctx.fill();
        }
        ctx.restore();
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

      if (compact) return;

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
  }, [envelope, viewRange[0], viewRange[1], yZoom, refCentroidMz, showPfnet, plotColors, hoverCh, hoverYAxis, isYZoomed, theme, compact, sizeTick]);

  const handleMouseDown = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const cv = canvasRef.current;
    const g = geomRef.current;
    if (!cv || !g) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    if (x < g.padL) {
      evt.preventDefault();
      evt.stopPropagation();
      onFocusRow();
      yDragRef.current = { startY: evt.clientY, startZoom: yZoom, moved: false };
    }
  };

  const handleClick = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    evt.stopPropagation();
    onFocusRow();
    const cv = canvasRef.current;
    const g = geomRef.current;
    if (!cv) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    if (g && x < g.padL) return;
    const hit = hitboxesRef.current.find((b) => x >= b.x0 && x <= b.x1);
    if (hit) {
      onToggleMaskChannel(hit.k);
    }
  };

  const handleMouseMove = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const cv = canvasRef.current;
    const g = geomRef.current;
    if (!cv) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    if (g && x < g.padL) {
      setHoverYAxis(true);
      setHoverCh(null);
      return;
    }
    setHoverYAxis(false);
    const hit = hitboxesRef.current.find((b) => x >= b.x0 && x <= b.x1);
    setHoverCh(hit ? hit.k : null);
  };

  const hoverMasked = hoverCh !== null && envelope.masked_channels.includes(hoverCh);

  return (
    <div ref={hostRef} className="canvas-host">
      <canvas
        ref={canvasRef}
        style={{ cursor: hoverYAxis ? 'ns-resize' : hoverCh !== null ? 'pointer' : 'crosshair' }}
        onMouseDown={handleMouseDown}
        onClick={handleClick}
        onMouseMove={handleMouseMove}
        onMouseLeave={() => {
          setHoverCh(null);
          setHoverYAxis(false);
        }}
        onDoubleClick={(e) => {
          e.stopPropagation();
          setViewRange(mzRange);
          setYZoom(1.0);
        }}
      />
      {hoverYAxis && (
        <div className="canvas-tooltip axis-tip">
          Y {yZoom >= 1 ? `×${yZoom.toFixed(1)}` : `÷${(1 / yZoom).toFixed(1)}`} · Drag to scale · Double-click to reset
        </div>
      )}
      {!hoverYAxis && hoverCh !== null && hoverCh < envelope.isotope_mzs.length && (
        <div className="canvas-tooltip">
          M{hoverCh} · {envelope.isotope_mzs[hoverCh].toFixed(2)} m/z · Obs{' '}
          {formatSci(envelope.observed_intensities[hoverCh])}
          {envelope.fit_mode !== 'centroid'
            ? ` · Fit ${formatSci(envelope.fitted_intensities[hoverCh])}`
            : ''}
          {showPfnet && envelope.pfnet && hoverCh < envelope.pfnet.intensities.length
            ? ` · PFNet ${formatSci(envelope.pfnet.intensities[hoverCh])}`
            : ''}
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
            setYZoom(1.0);
          }}
        >
          {isYZoomed
            ? `Y ${yZoom >= 1 ? `×${yZoom.toFixed(1)}` : `÷${(1 / yZoom).toFixed(1)}`} · Reset`
            : 'Reset Zoom'}
        </button>
      )}
    </div>
  );
};
