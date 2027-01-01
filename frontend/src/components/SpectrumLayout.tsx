import React, { createContext, useContext, useRef, useState } from 'react';

const preference = 'hxscope.xicPercent';
export const CompactUnit = createContext<'da' | 'pct' | null>(null);
const Split = createContext<{ percent: number; setPercent: (value: number) => void } | null>(null);

function savedPercent() {
  try {
    const value = Number(localStorage.getItem(preference));
    if (value >= 25 && value <= 75) return value;
  } catch {
    // Storage may be unavailable in a private workspace.
  }
  return 50;
}

export function SpectrumLayout({ children, compactUnit, mobility }: {
  children: React.ReactNode;
  mobility?: boolean;
  compactUnit: 'da' | 'pct' | null;
}) {
  const [percent, setPercent] = useState(savedPercent);
  const style = {
    '--xic-width': `${percent}fr`,
    '--envelope-width': `${100 - percent}fr`,
  } as React.CSSProperties;
  return (
    <Split.Provider value={{ percent, setPercent }}>
      <CompactUnit.Provider value={compactUnit}>
        <div className={mobility ? 'doc-scroll tims-on' : 'doc-scroll'} style={style}>{children}</div>
      </CompactUnit.Provider>
    </Split.Provider>
  );
}

export function SpectrumDivider({ header = false }: { header?: boolean }) {
  const split = useContext(Split);
  const drag = useRef<{ startX: number; width: number; xicWidth: number; initial: number } | null>(null);
  if (!split) return null;
  const { percent, setPercent } = split;

  function change(value: number, save: boolean) {
    const next = Math.max(25, Math.min(75, Math.round(value)));
    setPercent(next);
    if (save) {
      try { localStorage.setItem(preference, String(next)); } catch { /* Session only. */ }
    }
  }

  function move(event: React.PointerEvent<HTMLDivElement>, save: boolean) {
    const bounds = drag.current;
    if (!bounds || !event.currentTarget.hasPointerCapture(event.pointerId)) return;
    const dx = event.clientX - bounds.startX;
    change(dx === 0 ? bounds.initial : 100 * (bounds.xicWidth + dx) / bounds.width, save);
    if (save) drag.current = null;
  }

  return (
    <div
      className="spectrum-divider"
      role="separator"
      aria-label="XIC and envelope width"
      aria-orientation="vertical"
      aria-valuemin={25}
      aria-valuemax={75}
      aria-valuenow={percent}
      tabIndex={header ? 0 : -1}
      title="Drag to resize XIC and envelope · Double-click to reset"
      onPointerDown={event => {
        if (event.button !== 0 || !event.isPrimary) return;
        event.preventDefault();
        const handle = event.currentTarget;
        const [xic, next, third] = handle.parentElement!.children;
        const envelope = handle.closest('.tims-on') ? third : next;
        const start = xic.getBoundingClientRect().left;
        const width = next.getBoundingClientRect().left - start + envelope.getBoundingClientRect().width;
        const rect = handle.getBoundingClientRect();
        const xicWidth = rect.left + rect.width / 2 - start;
        drag.current = { startX: event.clientX, width, xicWidth, initial: percent };
        handle.setPointerCapture(event.pointerId);
      }}
      onPointerMove={event => move(event, false)}
      onPointerUp={event => move(event, true)}
      onLostPointerCapture={() => { drag.current = null; }}
      onClick={event => event.stopPropagation()}
      onDoubleClick={() => change(50, true)}
      onKeyDown={event => {
        if (event.key === 'ArrowLeft') change(percent - 2, true);
        else if (event.key === 'ArrowRight') change(percent + 2, true);
        else if (event.key === 'Enter' || event.key === 'Home') change(50, true);
        else return;
        event.preventDefault();
        event.stopPropagation();
      }}
    />
  );
}
