import React, { createContext, useContext, useRef, useState } from 'react';

const preference = 'hxscope.xicPercent';
const timsPreference = 'hxscope.timsSplits';
const DEFAULT_TIMS_SPLITS: [number, number, number] = [35, 30, 35];
const MIN_TIMS_COL = 16;

export const CompactUnit = createContext<'da' | 'pct' | null>(null);

type SplitContextValue = {
  mobility: boolean;
  percent: number;
  setPercent: (value: number) => void;
  timsSplits: [number, number, number];
  setTimsSplits: (value: [number, number, number]) => void;
};

const Split = createContext<SplitContextValue | null>(null);

function savedPercent(): number {
  try {
    const value = Number(localStorage.getItem(preference));
    if (value >= 25 && value <= 75) return value;
  } catch {
    // Storage may be unavailable in a private workspace.
  }
  return 50;
}

function savedTimsSplits(): [number, number, number] {
  try {
    const raw = localStorage.getItem(timsPreference);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (
        Array.isArray(parsed) &&
        parsed.length === 3 &&
        parsed.every((v) => typeof v === 'number' && Number.isFinite(v) && v >= MIN_TIMS_COL)
      ) {
        const total = parsed[0] + parsed[1] + parsed[2];
        if (Math.abs(total - 100) <= 1.5) {
          const a = Math.round(parsed[0]);
          const b = Math.round(parsed[1]);
          const c = 100 - a - b;
          if (a >= MIN_TIMS_COL && b >= MIN_TIMS_COL && c >= MIN_TIMS_COL) {
            return [a, b, c];
          }
        }
      }
    }
  } catch {
    // Storage may be unavailable in a private workspace.
  }
  return DEFAULT_TIMS_SPLITS;
}

export function SpectrumLayout({ children, compactUnit, mobility }: {
  children: React.ReactNode;
  mobility?: boolean;
  compactUnit: 'da' | 'pct' | null;
}) {
  const [percent, setPercent] = useState(savedPercent);
  const [timsSplits, setTimsSplits] = useState<[number, number, number]>(savedTimsSplits);
  const isTims = Boolean(mobility);
  const style: React.CSSProperties = isTims
    ? ({
        '--xic-width': `${timsSplits[0]}fr`,
        '--mobility-width': `${timsSplits[1]}fr`,
        '--envelope-width': `${timsSplits[2]}fr`,
      } as React.CSSProperties)
    : ({
        '--xic-width': `${percent}fr`,
        '--envelope-width': `${100 - percent}fr`,
      } as React.CSSProperties);
  return (
    <Split.Provider value={{ mobility: isTims, percent, setPercent, timsSplits, setTimsSplits }}>
      <CompactUnit.Provider value={compactUnit}>
        <div className={isTims ? 'doc-scroll tims-on' : 'doc-scroll'} style={style}>{children}</div>
      </CompactUnit.Provider>
    </Split.Provider>
  );
}

function SingleDivider({
  header,
  slot,
}: {
  header: boolean;
  slot: 0 | 1;
}) {
  const split = useContext(Split)!;
  const drag = useRef<{
    startX: number;
    totalWidth: number;
    leftPx: number;
    initialTwo: number;
    initialTims: [number, number, number];
  } | null>(null);

  const { mobility, percent, setPercent, timsSplits, setTimsSplits } = split;

  function changeTwo(value: number, save: boolean) {
    const next = Math.max(25, Math.min(75, Math.round(value)));
    setPercent(next);
    if (save) {
      try { localStorage.setItem(preference, String(next)); } catch { /* Session only. */ }
    }
  }

  function changeTims(next: [number, number, number], save: boolean) {
    setTimsSplits(next);
    if (save) {
      try { localStorage.setItem(timsPreference, JSON.stringify(next)); } catch { /* Session only. */ }
    }
  }

  function applyTimsDrag(targetPct: number, base: [number, number, number], save: boolean) {
    if (slot === 0) {
      // Resize XIC (col 0) vs Mobilogram (col 1); keep Envelope (col 2) fixed.
      const pairSum = base[0] + base[1];
      const nextXic = Math.max(MIN_TIMS_COL, Math.min(pairSum - MIN_TIMS_COL, Math.round(targetPct)));
      changeTims([nextXic, pairSum - nextXic, base[2]], save);
    } else {
      // Resize Mobilogram (col 1) vs Envelope (col 2); keep XIC (col 0) fixed.
      const pairSum = base[1] + base[2];
      const nextMob = Math.max(MIN_TIMS_COL, Math.min(pairSum - MIN_TIMS_COL, Math.round(targetPct - base[0])));
      changeTims([base[0], nextMob, pairSum - nextMob], save);
    }
  }

  function move(event: React.PointerEvent<HTMLDivElement>, save: boolean) {
    const bounds = drag.current;
    if (!bounds || !event.currentTarget.hasPointerCapture(event.pointerId)) return;
    const dx = event.clientX - bounds.startX;
    if (mobility) {
      if (dx === 0) {
        changeTims(bounds.initialTims, save);
      } else {
        const pct = (100 * (bounds.leftPx + dx)) / Math.max(1, bounds.totalWidth);
        applyTimsDrag(pct, bounds.initialTims, save);
      }
    } else {
      changeTwo(dx === 0 ? bounds.initialTwo : (100 * (bounds.leftPx + dx)) / Math.max(1, bounds.totalWidth), save);
    }
    if (save) drag.current = null;
  }

  const label = !mobility
    ? 'XIC and envelope width'
    : slot === 0
      ? 'XIC and mobilogram width'
      : 'Mobilogram and envelope width';
  const title = !mobility
    ? 'Drag to resize XIC and envelope · Double-click to reset'
    : slot === 0
      ? 'Drag to resize XIC and mobilogram · Double-click to reset'
      : 'Drag to resize mobilogram and envelope · Double-click to reset';
  const valueNow = !mobility
    ? percent
    : slot === 0
      ? timsSplits[0]
      : timsSplits[0] + timsSplits[1];

  return (
    <div
      className={slot === 1 ? 'spectrum-divider spectrum-divider-second' : 'spectrum-divider'}
      role="separator"
      aria-label={label}
      aria-orientation="vertical"
      aria-valuemin={mobility ? MIN_TIMS_COL : 25}
      aria-valuemax={mobility ? 100 - MIN_TIMS_COL : 75}
      aria-valuenow={valueNow}
      tabIndex={header ? 0 : -1}
      title={title}
      onPointerDown={event => {
        if (event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        const handle = event.currentTarget;
        const children = handle.parentElement!.children;
        const first = children[0];
        const lastPlot = mobility ? children[2] : children[1];
        const start = first.getBoundingClientRect().left;
        const lastRect = lastPlot.getBoundingClientRect();
        const totalWidth = lastRect.right - start;
        const rect = handle.getBoundingClientRect();
        const leftPx = rect.left + rect.width / 2 - start;
        drag.current = {
          startX: event.clientX,
          totalWidth,
          leftPx,
          initialTwo: percent,
          initialTims: [...timsSplits] as [number, number, number],
        };
        handle.setPointerCapture(event.pointerId);
      }}
      onPointerMove={event => move(event, false)}
      onPointerUp={event => move(event, true)}
      onLostPointerCapture={() => { drag.current = null; }}
      onClick={event => event.stopPropagation()}
      onDoubleClick={() => {
        if (mobility) changeTims(DEFAULT_TIMS_SPLITS, true);
        else changeTwo(50, true);
      }}
      onKeyDown={event => {
        if (mobility) {
          if (event.key === 'ArrowLeft') applyTimsDrag(valueNow - 2, timsSplits, true);
          else if (event.key === 'ArrowRight') applyTimsDrag(valueNow + 2, timsSplits, true);
          else if (event.key === 'Enter' || event.key === 'Home') changeTims(DEFAULT_TIMS_SPLITS, true);
          else return;
        } else {
          if (event.key === 'ArrowLeft') changeTwo(percent - 2, true);
          else if (event.key === 'ArrowRight') changeTwo(percent + 2, true);
          else if (event.key === 'Enter' || event.key === 'Home') changeTwo(50, true);
          else return;
        }
        event.preventDefault();
        event.stopPropagation();
      }}
    />
  );
}

export function SpectrumDivider({ header = false }: { header?: boolean }) {
  const split = useContext(Split);
  if (!split) return null;
  return (
    <>
      <SingleDivider header={header} slot={0} />
      {split.mobility && <SingleDivider header={header} slot={1} />}
    </>
  );
}
