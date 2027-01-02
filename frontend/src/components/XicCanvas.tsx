import { CompactUnit } from './SpectrumLayout';
import React, { useEffect, useRef, useState } from 'react';
import { getCanvasPalette } from '../canvasPalette';
import type { XicTrace } from '../types';

interface XicCanvasProps {
  xic: XicTrace;
  resetKey?: number | string;
  mobility?: {
    label: string; active: boolean; focus: [number, number]; auto?: () => void; clear: () => void;
  };
  rtRange: [number, number];
  savedWindow?: [number, number];
  rtStart: number;
  rtEnd: number;
  refApexRt: number | null;
  inputRtMin?: number | null;
  isReference?: boolean;
  canExtendLeft?: boolean;
  canExtendRight?: boolean;
  extendingDir?: 'left' | 'right' | null;
  theme: 'light' | 'dark';
  onDragChange: (
    rtStart: number,
    rtEnd: number,
    commit: boolean,
    extendDir?: 'left' | 'right' | null,
  ) => void;
  onFocusRow: () => void;
}

function formatSci(v: number): string {
  if (!Number.isFinite(v) || v <= 0) return '0';
  if (v < 100 && v >= 1) return v.toFixed(0);
  return v.toExponential(1).replace('e+', 'e');
}

export const XicCanvas: React.FC<XicCanvasProps> = ({
  xic,
  resetKey,
  mobility,
  rtRange,
  rtStart,
  rtEnd,
  savedWindow,
  refApexRt,
  inputRtMin = null,
  isReference = false,
  canExtendLeft = false,
  canExtendRight = false,
  extendingDir = null,
  theme,
  onDragChange,
  onFocusRow,
}) => {
  const minWidth = mobility ? 0.002 : 0.04;
  const minSpan = mobility ? 0.01 : 0.15;
  const hasWindow = !mobility || mobility.active;
  const compact = React.useContext(CompactUnit) !== null;
  const hostRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const defaultRange = mobility?.focus ?? rtRange;
  const resetSig = `${resetKey ?? ''}|${rtRange[0]}|${rtRange[1]}`;
  const resetSigRef = useRef(resetSig);
  resetSigRef.current = resetSig;
  const defaultRangeRef = useRef(defaultRange);
  defaultRangeRef.current = defaultRange;
  const [zoomState, setZoomState] = useState<{
    sig: string;
    range: [number, number];
    yZoom: number;
  }>(() => ({ sig: resetSig, range: defaultRange, yZoom: 1.0 }));
  const viewRange: [number, number] = zoomState.sig === resetSig ? zoomState.range : defaultRange;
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
      const curR = prev.sig === sig ? prev.range : defaultRangeRef.current;
      return {
        sig,
        range: curR,
        yZoom: typeof next === 'function' ? next(curY) : next,
      };
    });
  const [hoverInfo, setHoverInfo] = useState<{ x: number; rt: number; inten: number } | null>(null);
  const [hoverYAxis, setHoverYAxis] = useState<boolean>(false);
  const [hoverTarget, setHoverTarget] = useState<'left' | 'right' | 'window' | null>(null);
  const [activeDrag, setActiveDrag] = useState<'left' | 'right' | 'window' | 'brush' | null>(null);
  const [edgeHint, setEdgeHint] = useState<'left' | 'right' | null>(null);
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

  // Keep wheel zoom local, but reveal a restored selection after reset or undo.
  useEffect(() => {
    if (mobility && !activeDrag && (rtEnd <= viewRange[0] || rtStart >= viewRange[1])) {
      setViewRange(defaultRange);
    }
  }, [rtStart, rtEnd, activeDrag]);

  const hasXic = xic.rts.length > 0;
  const isXZoomed =
    hasXic &&
    (Math.abs(viewRange[0] - defaultRange[0]) > 1e-6 || Math.abs(viewRange[1] - defaultRange[1]) > 1e-6);
  const isYZoomed = hasXic && Math.abs(yZoom - 1.0) > 0.02;
  const isZoomed = isXZoomed || isYZoomed;

  const yDragRef = useRef<{ startY: number; startZoom: number } | null>(null);

  const geomRef = useRef<{
    rtMin: number;
    rtMax: number;
    padL: number;
    pw: number;
    xOf: (rt: number) => number;
    rtOf: (x: number) => number;
    rawRtOf: (x: number) => number;
  } | null>(null);

  const dragRef = useRef<{
    handle: 'left' | 'right' | 'window' | 'brush';
    startX: number;
    anchorRt: number;
    offsetRt: number;
    latestStart: number;
    latestEnd: number;
    moved: boolean;
    changed: boolean;
    hitEdge: 'left' | 'right' | null;
  } | null>(null);

  const latestPropsRef = useRef({
    rtStart,
    rtEnd,
    onDragChange,
    rtRange,
    viewRange,
    canExtendLeft,
    canExtendRight,
  });
  latestPropsRef.current = {
    rtStart,
    rtEnd,
    onDragChange,
    rtRange,
    viewRange,
    canExtendLeft,
    canExtendRight,
  };

  // Asymmetric outer-biased hit test: outer side of each edge has a generous 14px target
  // matching the outward-facing top tab, while inner side shrinks dynamically on narrow peaks
  // so left/right never steal from each other and the center remains grabbable.
  const classifyXTarget = (
    x: number,
    xs: number,
    xe: number,
  ): 'left' | 'right' | 'window' | null => {
    if (!hasWindow) return null;
    const wPx = Math.max(0, xe - xs);
    const outerTol = 14;
    const innerTol = Math.min(7, wPx * 0.25);
    const hitLeft = x >= xs - outerTol && x <= xs + innerTol;
    const hitRight = x >= xe - innerTol && x <= xe + outerTol;
    if (hitLeft && hitRight) {
      return Math.abs(x - xs) <= Math.abs(x - xe) ? 'left' : 'right';
    }
    if (hitLeft) return 'left';
    if (hitRight) return 'right';
    if (hasWindow && x > xs && x < xe) return 'window';
    return null;
  };

  // Non-passive wheel listener: over Y-axis strip (x < padL) or Shift+Wheel zooms Y-axis; else X-axis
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
      const anchorRt = g.rtOf(x);
      const [fullLo, fullHi] = latestPropsRef.current.rtRange;
      const [curLo, curHi] = latestPropsRef.current.viewRange;
      const fullSpan = fullHi - fullLo;
      const curSpan = curHi - curLo;
      const factor = evt.deltaY < 0 ? 0.78 : 1.28;
      const nextSpan = Math.min(fullSpan, Math.max(minSpan, curSpan * factor));
      const ratio = (anchorRt - curLo) / curSpan;
      let nextLo = anchorRt - ratio * nextSpan;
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
  }, [minSpan]);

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

    const { fg, muted, border, accent, green, orange, fillTop, fillBot, bandFill } = getCanvasPalette(theme);

      const pad = compact ? { l: 14, r: 8, t: 9, b: 6 } : { l: 48, r: 14, t: 12, b: 24 };
      const pw = w - pad.l - pad.r;
      const ph = h - pad.t - pad.b;

      if (xic.rts.length === 0) {
        geomRef.current = null;
        ctx.strokeStyle = border;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 4]);
        ctx.strokeRect(pad.l, pad.t + 6, Math.max(20, pw), Math.max(20, ph - 12));
        ctx.setLineDash([]);
        ctx.fillStyle = muted;
        ctx.font = '500 11px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.fillText('No XIC trace (HXMS import)', pad.l + pw / 2, pad.t + ph / 2 + 4);
        return;
      }

      const [rtMin, rtMax] = viewRange;
      const span = Math.max(1e-8, rtMax - rtMin);
      const xOf = (rt: number) => pad.l + ((rt - rtMin) / span) * pw;
      const rtOf = (x: number) => rtMin + Math.max(0, Math.min(1, (x - pad.l) / pw)) * span;
      const rawRtOf = (x: number) => rtMin + ((x - pad.l) / pw) * span;
      geomRef.current = { rtMin, rtMax, padL: pad.l, pw, xOf, rtOf, rawRtOf };

      const visInt: number[] = [];
      for (let i = 0; i < xic.rts.length; i++) {
        if (xic.rts[i] >= rtMin && xic.rts[i] <= rtMax) {
          visInt.push(xic.intensities[i]);
        }
      }
      const rawMaxSample = visInt.length ? Math.max(...visInt) : 1.0;
      const maxSample = Math.max(rawMaxSample, 1e-6) / yZoom;
      const yMax = maxSample * 1.14;
      const yOf = (v: number) => pad.t + ph - (Math.max(0, v) / yMax) * ph;

      if (hoverYAxis || isYZoomed) {
        ctx.fillStyle = 'rgba(116, 173, 232, 0.08)';
        ctx.fillRect(0, pad.t, pad.l - 2, ph);
      }

      if (!compact) {
        ctx.strokeStyle = border;
        ctx.lineWidth = 0.8;
        ctx.setLineDash([2, 4]);
        for (const f of [0.5, 1.0]) {
          const gy = yOf(maxSample * f);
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

      const xsRaw = xOf(rtStart);
      const xeRaw = xOf(rtEnd);
      const xs = Math.max(pad.l, Math.min(pad.l + pw, xsRaw));
      const xe = Math.max(pad.l, Math.min(pad.l + pw, xeRaw));

      // Soft gradient area fill inside active RT window
      if (hasWindow && xic.rts.length > 1 && xe > xs) {
        const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
        grad.addColorStop(0, fillTop);
        grad.addColorStop(1, fillBot);
        ctx.save();
        ctx.beginPath();
        ctx.rect(xs, pad.t, Math.max(1, xe - xs), ph);
        ctx.clip();
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.moveTo(xOf(xic.rts[0]), pad.t + ph);
        for (let i = 0; i < xic.rts.length; i++) {
          ctx.lineTo(xOf(xic.rts[i]), yOf(xic.intensities[i]));
        }
        ctx.lineTo(xOf(xic.rts[xic.rts.length - 1]), pad.t + ph);
        ctx.closePath();
        ctx.fill();
        ctx.restore();
      }

      const highlighted = activeDrag ?? hoverTarget;

      if (hasWindow && xe > xs) {
        ctx.fillStyle = bandFill;
        ctx.fillRect(xs, pad.t, Math.max(1, xe - xs), ph);
        if (highlighted === 'window') {
          ctx.fillStyle = accent;
          ctx.globalAlpha = 0.08;
          ctx.fillRect(xs, pad.t, Math.max(1, xe - xs), ph);
          ctx.globalAlpha = 1;
        }
      }

      // Clipped XIC curves
      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, pw, ph);
      ctx.clip();

      if (xic.ref_rts.length > 1) {
        const maxRef = Math.max(...xic.ref_intensities, 1e-6);
        const refScale = Math.max(rawMaxSample, 1e-6) / maxRef;
        ctx.strokeStyle = 'rgba(139, 148, 158, 0.50)';
        ctx.lineWidth = 1.2;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < xic.ref_rts.length; i++) {
          const rt = xic.ref_rts[i];
          if (rt < rtMin - 0.1 || rt > rtMax + 0.1) continue;
          const x = xOf(rt);
          const y = yOf(xic.ref_intensities[i] * refScale);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
        ctx.setLineDash([]);
      }

      if (xic.rts.length > 1) {
        ctx.strokeStyle = fg;
        ctx.lineWidth = 1.8;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < xic.rts.length; i++) {
          const rt = xic.rts[i];
          if (rt < rtMin - 0.1 || rt > rtMax + 0.1) continue;
          const x = xOf(rt);
          const y = yOf(xic.intensities[i]);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
      }
      ctx.restore();

      // Shared 0s Ref Apex vertical hairline
      if (refApexRt !== null && refApexRt >= rtMin && refApexRt <= rtMax) {
        ctx.strokeStyle = 'rgba(139, 148, 158, 0.42)';
        ctx.lineWidth = 1;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(xOf(refApexRt), pad.t);
        ctx.lineTo(xOf(refApexRt), pad.t + ph);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      // Input MS/MS RT marker on reference row (shows original peptide-list RT anchor)
      if (isReference && inputRtMin !== null && inputRtMin >= rtMin && inputRtMin <= rtMax) {
        const xi = xOf(inputRtMin);
        ctx.strokeStyle = green;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(xi, pad.t);
        ctx.lineTo(xi, pad.t + ph);
        ctx.stroke();
        ctx.setLineDash([]);
      }

      // Hover crosshair
      if (hoverInfo && hoverInfo.x >= pad.l && hoverInfo.x <= pad.l + pw) {
        ctx.strokeStyle = 'rgba(135, 138, 152, 0.35)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hoverInfo.x, pad.t);
        ctx.lineTo(hoverInfo.x, pad.t + ph);
        ctx.stroke();
      }

      // Precision top-tabbed RT Handles (keeps chromatogram peak belly unobstructed,
      // and highlights ONLY the exact handle under the cursor or being dragged)
      if (hasWindow) [xsRaw, xeRaw].forEach((xh, idx) => {
        if (xh < pad.l - 2 || xh > pad.l + pw + 2) return;
        const side = idx === 0 ? 'left' : 'right';
        const isHi = highlighted === side;
        if (isHi) {
          ctx.strokeStyle = accent;
          ctx.globalAlpha = 0.24;
          ctx.lineWidth = 6;
          ctx.beginPath();
          ctx.moveTo(xh, pad.t);
          ctx.lineTo(xh, pad.t + ph);
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = accent;
        ctx.lineWidth = isHi ? 2.4 : 1.5;
        ctx.beginPath();
        ctx.moveTo(xh, pad.t);
        ctx.lineTo(xh, pad.t + ph);
        ctx.stroke();

        // Outward-facing top-edge grabber flag
        const tabW = isHi ? 10 : 8;
        const tabH = isHi ? 13 : 11;
        const tx = idx === 0 ? xh - tabW + 1 : xh - 1;
        ctx.fillStyle = accent;
        ctx.beginPath();
        ctx.roundRect(tx, pad.t, tabW, tabH, [2.5, 2.5, 2.5, 2.5]);
        ctx.fill();
        ctx.fillStyle = isHi ? '#ffffff' : 'rgba(255,255,255,0.88)';
        ctx.fillRect(tx + (tabW - 1.4) / 2, pad.t + 2.5, 1.4, tabH - 5);
      });

      if (savedWindow) {
        ctx.save();
        ctx.strokeStyle = orange;
        ctx.lineWidth = 2;
        ctx.setLineDash([5, 4]);
        for (const rt of savedWindow) {
          ctx.beginPath();
          ctx.moveTo(xOf(rt), pad.t);
          ctx.lineTo(xOf(rt), pad.t + ph);
          ctx.stroke();
        }
        ctx.restore();
      }

      if (edgeHint) {
        ctx.save();
        ctx.fillStyle = accent;
        ctx.globalAlpha = 0.22;
        const barW = 6;
        if (edgeHint === 'left') {
          ctx.fillRect(pad.l, pad.t, barW, ph);
        } else {
          ctx.fillRect(pad.l + pw - barW, pad.t, barW, ph);
        }
        ctx.restore();
      }

      if (compact) return;

      // Adaptive edge-aligned X ticks (soft muted contrast so peaks stay primary)
      ctx.fillStyle = muted;
      ctx.globalAlpha = 0.82;
      ctx.font = '10px ui-monospace, monospace';
      const nTicks = pw < 210 ? 2 : 4;
      for (let i = 0; i <= nTicks; i++) {
        const rt = rtMin + (i / nTicks) * span;
        ctx.textAlign = i === 0 ? 'left' : i === nTicks ? 'right' : 'center';
        ctx.fillText(rt.toFixed(mobility && span < 0.12 ? 3 : 2), xOf(rt), pad.t + ph + 16);
      }

      ctx.textAlign = 'right';
      ctx.fillText(formatSci(maxSample), pad.l - 6, yOf(maxSample) + 3);
      ctx.fillText(formatSci(maxSample * 0.5), pad.l - 6, yOf(maxSample * 0.5) + 3);
      ctx.fillText('0', pad.l - 6, pad.t + ph + 3);
      ctx.globalAlpha = 1;
  }, [xic, viewRange[0], viewRange[1], yZoom, savedWindow, rtStart, rtEnd, refApexRt, inputRtMin, isReference, hoverInfo, hoverYAxis, hoverTarget, activeDrag, edgeHint, isYZoomed, theme, compact, hasWindow, mobility, sizeTick]);

  useEffect(() => {
    const onMove = (evt: MouseEvent) => {
      const yd = yDragRef.current;
      if (yd) {
        const dy = yd.startY - evt.clientY;
        setYZoom(Math.max(0.2, Math.min(200.0, yd.startZoom * Math.exp(dy * 0.015))));
        return;
      }
      const d = dragRef.current;
      const g = geomRef.current;
      const cv = canvasRef.current;
      if (!d || !g || !cv) return;
      const x = evt.clientX - cv.getBoundingClientRect().left;
      const minMovePx = d.handle === 'brush' ? 5 : 3;
      if (!d.moved && Math.abs(x - d.startX) < minMovePx) {
        return;
      }
      if (!d.moved) {
        d.moved = true;
        setActiveDrag(d.handle);
      }
      const rt = g.rtOf(x);
      const rawRt = g.rawRtOf(x);
      const [fullLo, fullHi] = latestPropsRef.current.rtRange;
      const { canExtendLeft: canLeft, canExtendRight: canRight } = latestPropsRef.current;
      let ns = d.latestStart;
      let ne = d.latestEnd;
      let nextHitEdge: 'left' | 'right' | null = null;
      const edgeTol = 0.02;
      if (d.handle === 'left') {
        ns = Math.max(fullLo, Math.min(ne - minWidth, rt));
        if (canLeft && rawRt <= fullLo + edgeTol) nextHitEdge = 'left';
      } else if (d.handle === 'right') {
        ne = Math.min(fullHi, Math.max(ns + minWidth, rt));
        if (canRight && rawRt >= fullHi - edgeTol) nextHitEdge = 'right';
      } else if (d.handle === 'brush') {
        const lo = Math.max(fullLo, Math.min(d.anchorRt, rt));
        const hi = Math.min(fullHi, Math.max(d.anchorRt, rt));
        if (hi - lo < minWidth) return;
        ns = lo;
        ne = hi;
        if (canLeft && rawRt <= fullLo + edgeTol) nextHitEdge = 'left';
        else if (canRight && rawRt >= fullHi - edgeTol) nextHitEdge = 'right';
      } else {
        const width = ne - ns;
        const desiredStart = rawRt - d.offsetRt;
        ns = Math.max(fullLo, Math.min(fullHi - width, rt - d.offsetRt));
        ne = ns + width;
        if (canLeft && desiredStart <= fullLo + edgeTol) nextHitEdge = 'left';
        else if (canRight && desiredStart + width >= fullHi - edgeTol) nextHitEdge = 'right';
      }
      d.changed = true;
      d.latestStart = ns;
      d.latestEnd = ne;
      if (d.hitEdge !== nextHitEdge) {
        d.hitEdge = nextHitEdge;
        setEdgeHint(nextHitEdge);
      }
      latestPropsRef.current.onDragChange(ns, ne, false);
    };

    const onUp = () => {
      if (yDragRef.current) {
        yDragRef.current = null;
        return;
      }
      const d = dragRef.current;
      if (!d) return;
      dragRef.current = null;
      setActiveDrag(null);
      setEdgeHint(null);
      if (d.changed) {
        latestPropsRef.current.onDragChange(d.latestStart, d.latestEnd, true, d.hitEdge);
      }
    };

    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, [minWidth]);

  const handleMouseDown = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const g = geomRef.current;
    const cv = canvasRef.current;
    if (!g || !cv) return;
    if (evt.button !== 0) return;
    onFocusRow();
    const x = evt.clientX - cv.getBoundingClientRect().left;
    if (x < g.padL) {
      evt.preventDefault();
      evt.stopPropagation();
      yDragRef.current = { startY: evt.clientY, startZoom: yZoom };
      return;
    }
    if (x > g.padL + g.pw) return;
    const xs = g.xOf(rtStart);
    const xe = g.xOf(rtEnd);
    const target = mobility && evt.shiftKey ? null : classifyXTarget(x, xs, xe);
    const handle: 'left' | 'right' | 'window' | 'brush' = target ?? 'brush';

    evt.preventDefault();
    evt.stopPropagation();
    const anchorRt = g.rtOf(x);
    dragRef.current = {
      handle,
      startX: x,
      anchorRt,
      offsetRt: anchorRt - rtStart,
      latestStart: rtStart,
      latestEnd: rtEnd,
      moved: false,
      changed: false,
      hitEdge: null,
    };
  };

  const handleMouseMoveHover = (evt: React.MouseEvent<HTMLCanvasElement>) => {
    const g = geomRef.current;
    const cv = canvasRef.current;
    if (!g || !cv) return;
    const x = evt.clientX - cv.getBoundingClientRect().left;
    if (dragRef.current) {
      cv.style.cursor =
        dragRef.current.handle === 'window'
          ? 'grabbing'
          : dragRef.current.handle === 'brush'
            ? 'crosshair'
            : 'ew-resize';
    } else if (!yDragRef.current) {
      if (x < g.padL) {
        cv.style.cursor = 'ns-resize';
        setHoverYAxis(true);
        setHoverTarget(null);
        setHoverInfo(null);
        return;
      }
      setHoverYAxis(false);
      const xs = g.xOf(rtStart);
      const xe = g.xOf(rtEnd);
      const target = mobility && evt.shiftKey ? null : classifyXTarget(x, xs, xe);
      setHoverTarget((prev) => (prev === target ? prev : target));
      cv.style.cursor =
        target === 'left' || target === 'right'
          ? 'ew-resize'
          : target === 'window'
            ? 'grab'
            : 'crosshair';
    }
    if (x >= g.padL && x <= g.padL + g.pw && xic.rts.length > 0) {
      const rt = g.rtOf(x);
      let bestIdx = 0;
      let bestDist = Infinity;
      for (let i = 0; i < xic.rts.length; i++) {
        const dist = Math.abs(xic.rts[i] - rt);
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = i;
        }
      }
      setHoverInfo({ x, rt: xic.rts[bestIdx], inten: xic.intensities[bestIdx] });
    } else {
      setHoverInfo(null);
    }
  };

  return (
    <div ref={hostRef} className={mobility ? "canvas-host mobility-host" : "canvas-host"}>
      <canvas
        ref={canvasRef}
        aria-label={mobility?.label}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMoveHover}
        onMouseLeave={() => {
          setHoverInfo(null);
          setHoverYAxis(false);
          setHoverTarget(null);
        }}
        onDoubleClick={(e) => {
          e.stopPropagation();
          setViewRange(defaultRange);
          setYZoom(1.0);
        }}
      />
      {hoverYAxis && (
        <div className="canvas-tooltip axis-tip">
          Y {yZoom >= 1 ? `×${yZoom.toFixed(1)}` : `÷${(1 / yZoom).toFixed(1)}`} · Drag to scale · Double-click to reset
        </div>
      )}
      {!hoverYAxis && extendingDir && (
        <div className="canvas-tooltip">
          {extendingDir === 'left' ? '← Caching +3m…' : 'Caching +3m… →'}
        </div>
      )}
      {!hoverYAxis && !extendingDir && activeDrag && (
        <div className="canvas-tooltip">
          {edgeHint === 'left' ? '← Release to pan & cache +3m · ' : ''}
          {mobility ? `1/K₀ ${rtStart.toFixed(4)}–${rtEnd.toFixed(4)}`
            : `RT ${rtStart.toFixed(2)}–${rtEnd.toFixed(2)}m (${(rtEnd - rtStart).toFixed(2)}m)`}
          {edgeHint === 'right' ? ' · Release to pan & cache +3m →' : ''}
        </div>
      )}
      {!hoverYAxis && !extendingDir && !activeDrag && hoverInfo && (
        <div className="canvas-tooltip">
          {mobility ? `1/K₀ ${hoverInfo.rt.toFixed(4)}` : `RT ${hoverInfo.rt.toFixed(2)}m`} · {formatSci(hoverInfo.inten)}
        </div>
      )}
      {mobility && !mobility.active && mobility.auto && !activeDrag && (
        <button type="button" className="zoom-reset-pill mobility-clear"
          title="Integrate the detected mobility peak" aria-label="Apply automatic mobility window"
          onClick={event => { event.stopPropagation(); mobility.auto?.(); }}>
          Auto
        </button>
      )}
      {mobility?.active && !activeDrag && (
        <button type="button" className="zoom-reset-pill mobility-clear"
          title="Restore the full mobility range" aria-label="Clear mobility window"
          onClick={event => { event.stopPropagation(); mobility.clear(); }}>
          Full range
        </button>
      )}
      {isZoomed && !activeDrag && (
        <button
          type="button"
          className="zoom-reset-pill"
          onClick={(e) => {
            e.stopPropagation();
            setViewRange(defaultRange);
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
