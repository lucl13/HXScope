import React, {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import { ArrowUpRight, LayoutGrid } from "lucide-react";
import snapshot from "./data/overview.json";
import "./overview.css";

const STATES = ["Apo", "Bound"] as const;
type State = (typeof STATES)[number];
type Range = [number, number];
type Detail = (typeof snapshot.peptides)[number];
type Row = Detail["rows"][number];

const FEATURED_TIMES = [1, 100, 1000] as const;

const STATE_COLORS: Record<State, string> = {
  Apo: "#74ade8",
  Bound: "#a1c181",
};

const clamp = (n: number, lo: number, hi: number) =>
  Math.max(lo, Math.min(hi, n));

function formatTime(sec: number): string {
  return sec >= 1000 ? `${sec / 1000}ks` : `${sec}s`;
}

// Precompute per-peptide shared m/z and RT ranges across the 3 featured timepoints.
const PEPTIDES = snapshot.peptides.map((detail) => {
  const peaks = detail.rows.flatMap(({ envelope: e }) => {
    const threshold = Math.max(...e.observed_intensities) * 0.005;
    return e.isotope_mzs.filter((_, k) => e.observed_intensities[k] > threshold);
  });
  const mzRange: Range = [Math.min(...peaks) - 0.45, Math.max(...peaks) + 0.55];

  const featuredByState: Record<State, Row[]> = {
    Apo: FEATURED_TIMES.map(
      (t) =>
        detail.rows.find(
          (r) => r.file.state === "Apo" && r.file.timepoint_sec === t,
        )!,
    ),
    Bound: FEATURED_TIMES.map(
      (t) =>
        detail.rows.find(
          (r) => r.file.state === "Bound" && r.file.timepoint_sec === t,
        )!,
    ),
  };

  const apexes = [...featuredByState.Apo, ...featuredByState.Bound].map(
    (r) => r.measurement.apex_rt_min,
  );
  const rtCenter = (Math.min(...apexes) + Math.max(...apexes)) / 2;
  const rtRange: Range = [rtCenter - 0.28, rtCenter + 0.28];

  const rowsByState: Record<State, Row[]> = {
    Apo: detail.rows
      .filter((r) => r.file.state === "Apo")
      .sort((a, b) => a.file.timepoint_sec - b.file.timepoint_sec),
    Bound: detail.rows
      .filter((r) => r.file.state === "Bound")
      .sort((a, b) => a.file.timepoint_sec - b.file.timepoint_sec),
  };

  return { detail, mzRange, rtRange, featuredByState, rowsByState };
});

type PeptideBundle = (typeof PEPTIDES)[number];

function computeMaskedMetrics(
  bundle: PeptideBundle,
  row: Row,
  maskedSet: Set<number>,
) {
  if (!maskedSet.size) {
    return {
      centroidMz: row.measurement.observed_centroid_mz,
      uptakeDa: row.measurement.uptake_da,
    };
  }
  const { isotope_mzs, observed_intensities } = row.envelope;
  let weighted = 0;
  let total = 0;
  for (let k = 0; k < observed_intensities.length; k++) {
    if (!maskedSet.has(k) && observed_intensities[k] > 0) {
      weighted += observed_intensities[k] * isotope_mzs[k];
      total += observed_intensities[k];
    }
  }
  if (total <= 0) {
    return {
      centroidMz: row.measurement.observed_centroid_mz,
      uptakeDa: row.measurement.uptake_da,
    };
  }
  const centroidMz = weighted / total;
  const uptakeDa = Math.max(
    0,
    (centroidMz - row.ref_centroid_mz) * bundle.detail.peptide.charge,
  );
  return { centroidMz, uptakeDa };
}

function smoothPath(points: number[][]): string {
  if (points.length < 2) return "";
  const slopes = points
    .slice(1)
    .map(([x, y], i) => (y - points[i][1]) / (x - points[i][0] || 1));
  const tangents = points.map((_, i) => {
    if (i === 0) return slopes[0];
    if (i === points.length - 1) return slopes[i - 1];
    const a = slopes[i - 1];
    const b = slopes[i];
    return a * b <= 0 ? 0 : (2 * a * b) / (a + b);
  });
  return (
    `M${points[0][0].toFixed(1)},${points[0][1].toFixed(1)}` +
    points
      .slice(1)
      .map(([x, y], i) => {
        const [px, py] = points[i];
        const dx = (x - px) / 3;
        return ` C${(px + dx).toFixed(1)},${(py + tangents[i] * dx).toFixed(1)} ${(x - dx).toFixed(1)},${(y - tangents[i + 1] * dx).toFixed(1)} ${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join("")
  );
}

function useSvgWidth(fallback = 480) {
  const ref = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const w = el.getBoundingClientRect().width;
      if (w > 20) setWidth(w);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, width };
}

function UptakeChart({
  bundle,
  activeState,
  hoveredTime,
  onHoverTime,
  masksByFile,
  compact = false,
}: {
  bundle: PeptideBundle;
  activeState?: State;
  hoveredTime?: number | null;
  onHoverTime?: (t: number | null) => void;
  masksByFile: Record<number, number[]>;
  compact?: boolean;
}) {
  const { ref, width } = useSvgWidth(compact ? 230 : 640);
  const height = compact ? 142 : 122;
  const padL = compact ? 25 : 30;
  const padR = compact ? 11 : 15;
  const padT = compact ? 15 : 16;
  const padB = 19;
  const plotW = Math.max(80, width - padL - padR);
  const plotH = height - padT - padB;

  const fd = bundle.detail.fd_uptake_da;
  const maxY = Math.max(4, Math.ceil(fd / 2) * 2);
  const yTicks = [0, maxY / 2, maxY];

  const xPos = (t: number) =>
    padL + (Math.log10(Math.max(1, t)) / 4) * plotW;
  const yPos = (v: number) =>
    padT + plotH - (clamp(v, 0, maxY) / maxY) * plotH;

  return (
    <svg
      ref={ref}
      className="ws-svg"
      height={height}
      role="img"
      aria-label={`${bundle.detail.peptide.sequence} deuterium uptake`}
    >
      {yTicks.map((v) => (
        <g key={v}>
          <line
            x1={padL}
            x2={width - padR}
            y1={yPos(v)}
            y2={yPos(v)}
            className="ws-grid"
          />
          <text
            x={padL - 7}
            y={yPos(v) + 3}
            textAnchor="end"
            className="ws-tick"
          >
            {v}
          </text>
        </g>
      ))}

      <line
        x1={padL}
        x2={width - padR}
        y1={yPos(fd)}
        y2={yPos(fd)}
        className="ws-fd-line"
      />
      <text
        x={width - padR}
        y={Math.max(11, yPos(fd) - 5)}
        textAnchor="end"
        className="ws-fd-label"
      >
        FD {fd.toFixed(1)} D
      </text>

      {[1, 10, 100, 1000, 10000].map((t) => (
        <text
          key={t}
          x={xPos(t)}
          y={height - 5}
          textAnchor="middle"
          className="ws-tick"
        >
          {formatTime(t)}
        </text>
      ))}

      {STATES.map((state) => {
        const rows = bundle.rowsByState[state];
        const pts = rows.map((row) => {
          const masked = masksByFile[row.file.file_id];
          const val = masked?.length
            ? computeMaskedMetrics(bundle, row, new Set(masked)).uptakeDa
            : row.measurement.uptake_da;
          return {
            row,
            val,
            cx: xPos(row.file.timepoint_sec),
            cy: yPos(val),
            isFeatured: (FEATURED_TIMES as readonly number[]).includes(
              row.file.timepoint_sec,
            ),
          };
        });
        const pathD = smoothPath(pts.map((p) => [p.cx, p.cy]));

        return (
          <g key={state}>
            <path
              d={pathD}
              fill="none"
              stroke={STATE_COLORS[state]}
              strokeWidth={compact ? 1.55 : 1.85}
              strokeOpacity={!compact && activeState && activeState !== state ? 0.52 : 0.94}
              strokeLinecap="round"
            />
            {pts.map(({ row, val, cx, cy, isFeatured }) => {
              const t = row.file.timepoint_sec;
              const isFeaturedActive = !compact && activeState === state && isFeatured;
              const isHovered = isFeaturedActive && hoveredTime === t;
              return (
                <g
                  key={row.file.file_id}
                  className={isFeaturedActive ? "ws-featured-pt" : undefined}
                  onMouseEnter={
                    isFeaturedActive && onHoverTime
                      ? () => onHoverTime(t)
                      : undefined
                  }
                  onMouseLeave={
                    isFeaturedActive && onHoverTime
                      ? () => onHoverTime(null)
                      : undefined
                  }
                >
                  <title>
                    {state} · {formatTime(t)} · {val.toFixed(2)} D
                  </title>
                  {isFeaturedActive && (
                    <circle
                      cx={cx}
                      cy={cy}
                      r={isHovered ? 8.5 : 5.8}
                      fill={isHovered ? STATE_COLORS[state] : "none"}
                      fillOpacity={isHovered ? 0.2 : 0}
                      stroke={STATE_COLORS[state]}
                      strokeOpacity={isHovered ? 0.92 : 0.42}
                      strokeWidth={isHovered ? 1.5 : 1.15}
                      className="ws-pt-ring"
                    />
                  )}
                  <circle
                    cx={cx}
                    cy={cy}
                    r={isHovered ? 4.2 : isFeaturedActive ? 3.4 : compact ? 2.5 : 2.8}
                    fill={STATE_COLORS[state]}
                    stroke="#1c2026"
                    strokeWidth="1"
                    opacity={!compact && activeState && activeState !== state ? 0.56 : 1}
                    className="ws-pt-dot"
                  />
                  {isFeaturedActive && (
                    <circle cx={cx} cy={cy} r="11" fill="transparent" />
                  )}
                </g>
              );
            })}
          </g>
        );
      })}
    </svg>
  );
}

function XicMiniPlot({
  row,
  rtRange,
  rtWindow,
  showAxis,
  onChangeWindow,
}: {
  row: Row;
  rtRange: Range;
  rtWindow: Range;
  showAxis: boolean;
  onChangeWindow: (next: Range) => void;
}) {
  const { ref, width } = useSvgWidth(190);
  const [dragEdge, setDragEdge] = useState<0 | 1 | null>(null);
  const height = showAxis ? 88 : 72;
  const padL = 11;
  const padR = 11;
  const padT = 11;
  const padB = showAxis ? 19 : 6;
  const plotW = Math.max(50, width - padL - padR);
  const plotH = height - padT - padB;

  const { rts, intensities } = row.xic;
  const maxInt = Math.max(...intensities, 1);

  const xPos = (rt: number) =>
    padL + ((rt - rtRange[0]) / (rtRange[1] - rtRange[0])) * plotW;
  const yPos = (val: number) => padT + plotH - (val / maxInt) * plotH;

  const polyPoints = useMemo(
    () =>
      rts
        .map((rt, i) => [xPos(rt), yPos(intensities[i])])
        .filter(([px]) => px >= padL && px <= width - padR)
        .map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`)
        .join(" "),
    [rts, intensities, width, rtRange[0], rtRange[1]],
  );

  const [rtStart, rtEnd] = rtWindow;
  const xStart = clamp(xPos(rtStart), padL, width - padR);
  const xEnd = clamp(xPos(rtEnd), padL, width - padR);

  function onPointerMove(e: React.PointerEvent<SVGSVGElement>) {
    if (dragEdge === null || !e.currentTarget.hasPointerCapture(e.pointerId))
      return;
    const rect = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const rt =
      rtRange[0] + ((px - padL) / plotW) * (rtRange[1] - rtRange[0]);
    if (dragEdge === 0) {
      onChangeWindow([clamp(rt, rtRange[0] + 0.01, rtEnd - 0.025), rtEnd]);
    } else {
      onChangeWindow([rtStart, clamp(rt, rtStart + 0.025, rtRange[1] - 0.01)]);
    }
  }

  return (
    <svg
      ref={ref}
      className="ws-svg"
      height={height}
      role="img"
      aria-label={`${row.file.state} ${formatTime(row.file.timepoint_sec)} chromatogram`}
      onPointerMove={onPointerMove}
      onLostPointerCapture={() => setDragEdge(null)}
    >
      <line
        x1={padL}
        x2={width - padR}
        y1={padT + plotH}
        y2={padT + plotH}
        className="ws-grid"
      />
      <line
        x1={padL}
        x2={width - padR}
        y1={padT + plotH * 0.5}
        y2={padT + plotH * 0.5}
        className="ws-grid"
      />

      <rect
        x={xStart}
        y={padT}
        width={Math.max(1, xEnd - xStart)}
        height={plotH}
        fill="rgba(116, 173, 232, 0.14)"
      />

      <polyline
        points={polyPoints}
        fill="none"
        stroke="#dce0e5"
        strokeWidth="1.55"
        strokeLinejoin="round"
      />

      {[xStart, xEnd].map((edgeX, i) => (
        <g
          key={i}
          transform={`translate(${edgeX}, ${padT})`}
          className={`ws-rt-handle${dragEdge === i ? " dragging" : ""}`}
          onPointerDown={(e) => {
            if (e.button !== 0) return;
            e.stopPropagation();
            setDragEdge(i as 0 | 1);
            ref.current?.setPointerCapture(e.pointerId);
          }}
        >
          <title>Drag RT integration window</title>
          <line
            y1={0}
            y2={plotH}
            stroke="#74ade8"
            strokeWidth="1"
            strokeDasharray={i === 0 ? "2 2" : undefined}
            opacity="0.72"
          />
          <rect
            className="ws-rt-tab"
            x={i === 0 ? -6 : 0}
            y={-2.5}
            width="6"
            height="8"
            rx="1.8"
          />
          <path
            className="ws-rt-grip"
            d={i === 0 ? "M-3 -0.5v4" : "M3 -0.5v4"}
          />
          <rect
            x={i === 0 ? -12 : -4}
            y={-8}
            width="16"
            height={plotH + 12}
            fill="transparent"
          />
        </g>
      ))}

      {showAxis &&
        (width < 120 ? [0, 1] : [0, 0.5, 1]).map((f, i, arr) => {
          const val = rtRange[0] + f * (rtRange[1] - rtRange[0]);
          return (
            <text
              key={i}
              x={xPos(val)}
              y={height - 4}
              textAnchor={
                i === 0 ? "start" : i === arr.length - 1 ? "end" : "middle"
              }
              className="ws-tick"
            >
              {val.toFixed(2)}
            </text>
          );
        })}
    </svg>
  );
}

function EnvelopeMiniPlot({
  row,
  mzRange,
  centroidMz,
  maskedSet,
  showAxis,
  onToggleMask,
}: {
  row: Row;
  mzRange: Range;
  centroidMz: number;
  maskedSet: Set<number>;
  showAxis: boolean;
  onToggleMask: (k: number) => void;
}) {
  const { ref, width } = useSvgWidth(340);
  const hatchId = useId();
  const height = showAxis ? 88 : 72;
  const padL = 13;
  const padR = 13;
  const padT = 12;
  const padB = showAxis ? 19 : 6;
  const plotW = Math.max(80, width - padL - padR);
  const plotH = height - padT - padB;

  const { isotope_mzs, observed_intensities, fitted_intensities } = row.envelope;
  const maxInt = Math.max(...observed_intensities, ...fitted_intensities, 1);

  const xPos = (mz: number) =>
    padL + ((mz - mzRange[0]) / (mzRange[1] - mzRange[0])) * plotW;
  const yPos = (val: number) => padT + plotH - (val / maxInt) * plotH;

  const stepPx =
    isotope_mzs.length > 1
      ? Math.abs(xPos(isotope_mzs[1]) - xPos(isotope_mzs[0]))
      : 16;
  const bandW = Math.min(8, stepPx * 0.54);

  const fitPts = isotope_mzs
    .map((mz, k) => [xPos(mz), yPos(fitted_intensities[k])])
    .filter(([px]) => px >= padL && px <= width - padR);

  const cxCentroid = clamp(xPos(centroidMz), padL, width - padR);

  return (
    <svg
      ref={ref}
      className="ws-svg"
      height={height}
      role="img"
      aria-label={`${row.file.state} ${formatTime(row.file.timepoint_sec)} MS1 envelope`}
    >
      <defs>
        <pattern
          id={hatchId}
          width="4"
          height="4"
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(45)"
        >
          <rect width="4" height="4" fill="#d07277" opacity="0.12" />
          <line y2="4" stroke="#d07277" opacity="0.6" strokeWidth="1.8" />
        </pattern>
      </defs>

      <line
        x1={padL}
        x2={width - padR}
        y1={padT + plotH}
        y2={padT + plotH}
        className="ws-grid"
      />
      <line
        x1={padL}
        x2={width - padR}
        y1={padT + plotH * 0.5}
        y2={padT + plotH * 0.5}
        className="ws-grid"
      />

      {/* Centroid line & caret */}
      <line
        x1={cxCentroid}
        x2={cxCentroid}
        y1={padT}
        y2={padT + plotH}
        stroke="#dec184"
        strokeWidth="1.2"
        opacity="0.82"
      />
      <path
        d={`M${cxCentroid - 3.5} ${padT - 5} H${cxCentroid + 3.5} L${cxCentroid} ${padT} Z`}
        fill="#dec184"
      />

      {/* Observed sticks + optional rose hatch on masked peak */}
      {isotope_mzs.map((mz, k) => {
        const px = xPos(mz);
        if (px < padL || px > width - padR) return null;
        const obs = observed_intensities[k];
        const isMasked = maskedSet.has(k);
        return (
          <g key={k}>
            {isMasked && (
              <rect
                x={px - bandW / 2}
                y={padT}
                width={bandW}
                height={plotH}
                fill={`url(#${hatchId})`}
              />
            )}
            {obs > 0 && (
              <line
                x1={px}
                x2={px}
                y1={padT + plotH}
                y2={yPos(obs)}
                stroke={isMasked ? "#d07277" : "#dce0e5"}
                strokeWidth="1.85"
                strokeLinecap="round"
                strokeDasharray={isMasked ? "2 3" : undefined}
                opacity={isMasked ? 0.5 : 0.94}
              />
            )}
          </g>
        );
      })}

      {/* Sky-blue fitted envelope & nodes */}
      {fitPts.length > 1 && (
        <polyline
          points={fitPts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" ")}
          fill="none"
          stroke="#74ade8"
          strokeWidth="1.45"
          strokeLinejoin="round"
          opacity="0.92"
        />
      )}
      {isotope_mzs.map((mz, k) => {
        const px = xPos(mz);
        const fit = fitted_intensities[k];
        if (px < padL || px > width - padR || fit <= maxInt * 0.02) return null;
        return (
          <circle
            key={k}
            cx={px}
            cy={yPos(fit)}
            r="1.9"
            fill="#74ade8"
            opacity="0.95"
          />
        );
      })}

      {/* Subtle click-to-mask peak targets */}
      {isotope_mzs.map((mz, k) => {
        const px = xPos(mz);
        if (px < padL || px > width - padR) return null;
        if (observed_intensities[k] <= 0 && !maskedSet.has(k)) return null;
        const label = `${maskedSet.has(k) ? "Unmask" : "Mask"} M${k} (${mz.toFixed(2)} m/z)`;
        return (
          <rect
            key={k}
            className="ws-peak-hit"
            x={px - stepPx / 2}
            y={padT}
            width={stepPx}
            height={plotH}
            role="button"
            tabIndex={0}
            aria-label={label}
            aria-pressed={maskedSet.has(k)}
            onClick={() => onToggleMask(k)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onToggleMask(k);
              }
            }}
          >
            <title>{label}</title>
          </rect>
        );
      })}

      {showAxis &&
        (width < 230 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map(
          (f, i, arr) => {
            const val = mzRange[0] + f * (mzRange[1] - mzRange[0]);
            return (
              <text
                key={i}
                x={xPos(val)}
                y={height - 4}
                textAnchor={
                  i === 0 ? "start" : i === arr.length - 1 ? "end" : "middle"
                }
                className="ws-tick"
              >
                {val.toFixed(1)}
              </text>
            );
          },
        )}
    </svg>
  );
}

export function ProductOverview() {
  const [activeTab, setActiveTab] = useState<"peptide" | "grid">("peptide");
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [state, setState] = useState<State>("Apo");
  const [hoveredTime, setHoveredTime] = useState<number | null>(null);
  const [rtOverrides, setRtOverrides] = useState<Record<number, Range>>({});
  const [masksByFile, setMasksByFile] = useState<Record<number, number[]>>({});

  const bundle = PEPTIDES[selectedIdx];
  const peptide = bundle.detail.peptide;
  const featuredRows = bundle.featuredByState[state];

  function toggleMask(row: Row, k: number) {
    const fid = row.file.file_id;
    const current = masksByFile[fid] ?? [];
    const next = current.includes(k)
      ? current.filter((x) => x !== k)
      : [...current, k];
    const hasSignal = row.envelope.observed_intensities.some(
      (v, idx) => v > 0 && !next.includes(idx),
    );
    if (!hasSignal) return;
    setMasksByFile((prev) => {
      const copy = { ...prev };
      if (next.length) copy[fid] = next;
      else delete copy[fid];
      return copy;
    });
  }

  function resetRow(fid: number) {
    setMasksByFile((prev) => {
      const copy = { ...prev };
      delete copy[fid];
      return copy;
    });
    setRtOverrides((prev) => {
      const copy = { ...prev };
      delete copy[fid];
      return copy;
    });
  }

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (
        e.metaKey ||
        e.ctrlKey ||
        e.altKey ||
        e.defaultPrevented ||
        (e.target instanceof HTMLElement &&
          (e.target.isContentEditable ||
            e.target.matches("input,textarea,select")))
      ) {
        return;
      }
      const key = e.key.toLowerCase();
      if (key === "j") {
        setSelectedIdx((i) => Math.min(PEPTIDES.length - 1, i + 1));
        setActiveTab("peptide");
      } else if (key === "k") {
        setSelectedIdx((i) => Math.max(0, i - 1));
        setActiveTab("peptide");
      } else if (key === "g") {
        setActiveTab((t) => (t === "grid" ? "peptide" : "grid"));
      } else {
        return;
      }
      e.preventDefault();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <div
      className="hx-ws"
      role="region"
      aria-label="Interactive HXScope workspace preview"
    >
      {/* Minimal Top Bar */}
      <div className="ws-topbar">
        <div className="ws-brand">
          <span className="ws-wordmark">
            <span className="ws-hx">HX</span>Scope
          </span>
          <span className="ws-proj-name">/ Apo_Bound_Demo.hdxproj</span>
        </div>
        <a
          className="ws-demo-cta"
          href="./demo.html"
          target="_blank"
          rel="noreferrer"
        >
          Open full demo
          <ArrowUpRight size={13} />
        </a>
      </div>

      {/* Two-Column Workspace */}
      <div className="ws-body">
        {/* Clean Minimal Peptide Rail */}
        <aside className="ws-sidebar" aria-label="Peptides">
          <div className="ws-sidebar-head">
            <span>PEPTIDES</span>
            <span className="ws-count">{PEPTIDES.length}</span>
          </div>
          <div className="ws-pep-list">
            {PEPTIDES.map((b, idx) => {
              const p = b.detail.peptide;
              const active = idx === selectedIdx;
              return (
                <button
                  key={p.peptide_id}
                  type="button"
                  className={`ws-pep-item${active ? " active" : ""}`}
                  aria-pressed={active}
                  onClick={() => {
                    setSelectedIdx(idx);
                    setActiveTab("peptide");
                  }}
                >
                  <strong>{p.sequence}</strong>
                  <span>
                    {p.start}–{p.end} <b>+{p.charge}</b>
                  </span>
                </button>
              );
            })}
          </div>
        </aside>

        {/* Right Workspace */}
        <div className="ws-main">
          {/* Minimal Dual-Tab Bar */}
          <div className="ws-tabbar">
            <div className="ws-tabs" role="tablist" aria-label="Workspace view">
              <button
                type="button"
                role="tab"
                className={`ws-tab${activeTab === "peptide" ? " active" : ""}`}
                aria-selected={activeTab === "peptide"}
                onClick={() => setActiveTab("peptide")}
              >
                <span className="ws-tab-range">
                  {peptide.start}–{peptide.end} ·
                </span>
                <span className="ws-tab-seq">{peptide.sequence}</span>
              </button>
              <button
                type="button"
                role="tab"
                className={`ws-tab${activeTab === "grid" ? " active" : ""}`}
                aria-selected={activeTab === "grid"}
                onClick={() => setActiveTab("grid")}
              >
                <LayoutGrid size={12} />
                Uptake Grid
                <span className="ws-tab-count">{PEPTIDES.length}</span>
              </button>
            </div>

            {activeTab === "peptide" && (
              <div className="ws-seg" role="group" aria-label="State">
                {STATES.map((s) => (
                  <button
                    key={s}
                    type="button"
                    aria-pressed={state === s}
                    onClick={() => setState(s)}
                  >
                    {s}
                  </button>
                ))}
              </div>
            )}
          </div>

          {activeTab === "grid" ? (
            <div className="ws-grid-stage">
              <div className="ws-grid-head">
                <div className="ws-legend">
                  {STATES.map((s) => (
                    <span key={s}>
                      <i style={{ background: STATE_COLORS[s] }} />
                      {s}
                    </span>
                  ))}
                </div>
                <span className="ws-subtle">Click a peptide to inspect spectra</span>
              </div>
              <div className="ws-tile-grid">
                {PEPTIDES.map((b, idx) => {
                  const p = b.detail.peptide;
                  return (
                    <button
                      key={p.peptide_id}
                      type="button"
                      className={`ws-tile${idx === selectedIdx ? " active" : ""}`}
                      onClick={() => {
                        setSelectedIdx(idx);
                        setActiveTab("peptide");
                      }}
                    >
                      <div className="ws-tile-head">
                        <strong>{p.sequence}</strong>
                        <span>
                          {p.start}–{p.end} · +{p.charge}
                        </span>
                      </div>
                      <UptakeChart
                        bundle={b}
                        masksByFile={masksByFile}
                        compact
                      />
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="ws-peptide-stage">
              {/* Uptake Card */}
              <section className="ws-card">
                <div className="ws-card-head">
                  <span className="ws-card-title">DEUTERIUM UPTAKE</span>
                  <div className="ws-legend">
                    {STATES.map((s) => (
                      <span key={s}>
                        <i style={{ background: STATE_COLORS[s] }} />
                        {s}
                      </span>
                    ))}
                  </div>
                </div>
                <UptakeChart
                  bundle={bundle}
                  activeState={state}
                  hoveredTime={hoveredTime}
                  onHoverTime={setHoveredTime}
                  masksByFile={masksByFile}
                />
              </section>

              {/* Single Cohesive 3-Timepoint Spectral Panel (No Internal Scroll!) */}
              <section className="ws-spectra-card">
                <div className="ws-spectra-hdr" aria-hidden="true">
                  <span>
                    XIC <small>min</small>
                  </span>
                  <span>
                    MS1 ENVELOPE &amp; FIT <small>m/z</small>
                  </span>
                  <span>UPTAKE</span>
                </div>

                {featuredRows.map((row, idx) => {
                  const fid = row.file.file_id;
                  const masked: number[] = masksByFile[fid] ?? [];
                  const maskedSet = new Set<number>(masked);
                  const { centroidMz, uptakeDa } = computeMaskedMetrics(
                    bundle,
                    row,
                    maskedSet,
                  );
                  const rtWindow: Range = rtOverrides[fid] ?? [
                    row.measurement.rt_start_min,
                    row.measurement.rt_end_min,
                  ];
                  const isEdited = Boolean(masked.length || rtOverrides[fid]);
                  const showAxis = idx === featuredRows.length - 1;
                  const tSec = row.file.timepoint_sec;
                  const isRowHovered = hoveredTime === tSec;

                  return (
                    <div
                      key={fid}
                      className={`ws-spec-row${isRowHovered ? " hovered" : ""}`}
                      onMouseEnter={() => setHoveredTime(tSec)}
                      onMouseLeave={() => setHoveredTime(null)}
                    >
                      <div className="ws-spec-cell ws-spec-xic">
                        <XicMiniPlot
                          row={row}
                          rtRange={bundle.rtRange}
                          rtWindow={rtWindow}
                          showAxis={showAxis}
                          onChangeWindow={(next) =>
                            setRtOverrides((prev) => ({ ...prev, [fid]: next }))
                          }
                        />
                      </div>
                      <div className="ws-spec-cell ws-spec-env">
                        <EnvelopeMiniPlot
                          row={row}
                          mzRange={bundle.mzRange}
                          centroidMz={centroidMz}
                          maskedSet={maskedSet}
                          showAxis={showAxis}
                          onToggleMask={(k) => toggleMask(row, k)}
                        />
                      </div>
                      <div className="ws-spec-stat">
                        <div className="ws-stat-time">
                          <i style={{ background: STATE_COLORS[state] }} />
                          <span>{formatTime(row.file.timepoint_sec)}</span>
                        </div>
                        <strong className="ws-stat-val">
                          {uptakeDa.toFixed(2)} D
                        </strong>
                        <div className="ws-stat-sub">
                          <span>R² {row.measurement.r2.toFixed(3)}</span>
                          {isEdited && (
                            <button
                              type="button"
                              className="ws-stat-reset"
                              onClick={() => resetRow(fid)}
                            >
                              Reset
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

const standalone = document.getElementById("overview-root");
if (standalone) createRoot(standalone).render(<ProductOverview />);
