import React, { useEffect, useRef } from 'react';
import { Palette, RotateCcw, X } from 'lucide-react';
import {
  COLOR_PRESETS,
  QUICK_SWATCHES,
  buildStateColorMap,
  getDefaultFdLineColor,
  getDefaultFitColor,
  getDefaultPfnetColor,
  getDefaultSeriesColor,
} from '../stateColors';
import type { PlotColorsConfig } from '../types';

interface ColorSettingsPopoverProps {
  states: string[];
  theme: 'light' | 'dark';
  colors: PlotColorsConfig;
  anchorRef?: React.RefObject<HTMLElement | null>;
  persisted?: boolean;
  onChange: (next: PlotColorsConfig) => void;
  onClose: () => void;
}

export const ColorSettingsPopover: React.FC<ColorSettingsPopoverProps> = ({
  states,
  theme,
  colors,
  anchorRef,
  persisted = true,
  onChange,
  onClose,
}) => {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [expandedState, setExpandedState] = React.useState<string | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorRef?.current?.contains(target)) return;
      onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('mousedown', onMouseDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('mousedown', onMouseDown);
    };
  }, [onClose, anchorRef]);

  const effectiveStateMap = buildStateColorMap(states, theme, colors.states);
  const defaultSeries = getDefaultSeriesColor(theme);
  const defaultPfnet = getDefaultPfnetColor(theme);
  const defaultFit = getDefaultFitColor(theme);
  const defaultFd = getDefaultFdLineColor(theme);

  const hasCustomColors =
    Boolean(colors.states && Object.keys(colors.states).length > 0) ||
    Boolean(colors.pfnet) ||
    Boolean(colors.fit) ||
    Boolean(colors.fd_line);

  const setStateColor = (stateName: string, hex: string | null) => {
    const nextStates = { ...(colors.states || {}) };
    if (hex) nextStates[stateName] = hex.toLowerCase();
    else delete nextStates[stateName];
    onChange({
      ...colors,
      states: Object.keys(nextStates).length > 0 ? nextStates : undefined,
    });
  };

  const applyPreset = (presetId: string) => {
    const preset = COLOR_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    if (preset.colors.length === 0) {
      onChange({
        ...colors,
        states: undefined,
      });
      return;
    }
    const nextStates: Record<string, string> = {};
    states.forEach((st, idx) => {
      nextStates[st] = preset.colors[idx % preset.colors.length];
    });
    onChange({
      ...colors,
      states: nextStates,
    });
  };

  const handleResetAll = () => {
    setExpandedState(null);
    onChange({});
  };

  return (
    <div
      ref={panelRef}
      className="color-popover"
      role="dialog"
      aria-label="Plot Colors"
    >
      <div className="color-pop-hdr">
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <Palette size={13} style={{ color: 'var(--accent)' }} />
          <span style={{ fontWeight: 700, fontSize: 12.5 }}>Plot Colors</span>
        </div>
        <button
          type="button"
          className="icon-close"
          onClick={onClose}
          title="Close (Esc)"
          style={{ padding: 2 }}
        >
          <X size={13} />
        </button>
      </div>

      {/* Presets */}
      <div className="color-pop-sec">
        <div className="color-pop-label">State Presets</div>
        <div className="color-preset-row">
          {COLOR_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className="color-preset-btn"
              onClick={() => applyPreset(preset.id)}
              title={`Apply ${preset.label} palette to all states`}
            >
              {preset.colors.length > 0 && (
                <span className="color-preset-dots">
                  {preset.colors.slice(0, 3).map((c) => (
                    <span key={c} className="color-preset-dot" style={{ background: c }} />
                  ))}
                </span>
              )}
              <span>{preset.label}</span>
            </button>
          ))}
        </div>
      </div>

      {/* Per-State Colors */}
      <div className="color-pop-sec">
        <div className="color-pop-label">States ({states.length})</div>
        <div className="color-row-list">
          {states.length === 0 ? (
            <div style={{ fontSize: 11.5, color: 'var(--fg-muted)' }}>No states in project.</div>
          ) : (
            states.map((st) => {
              const currentHex =
                colors.states?.[st] ||
                (states.length <= 1 ? defaultSeries : (effectiveStateMap.get(st) ?? defaultSeries));
              const isCustom = Boolean(colors.states?.[st]);
              const isExpanded = expandedState === st;
              return (
                <div key={st} className="color-item-wrap">
                  <div className="color-item-row">
                    <button
                      type="button"
                      className="color-item-name"
                      onClick={() => setExpandedState(isExpanded ? null : st)}
                      title="Click to toggle quick swatches"
                    >
                      <span className="color-swatch-dot" style={{ background: currentHex }} />
                      <span className="color-item-text">{st}</span>
                    </button>
                    <div className="color-item-controls">
                      <span className="color-hex-code">{currentHex}</span>
                      <label className="color-picker-wrap" title={`Pick custom color for ${st}`}>
                        <span className="color-picker-preview" style={{ background: currentHex }} />
                        <input
                          type="color"
                          value={currentHex}
                          onChange={(e) => setStateColor(st, e.target.value)}
                        />
                      </label>
                      {isCustom && (
                        <button
                          type="button"
                          className="color-mini-reset"
                          onClick={() => setStateColor(st, null)}
                          title={`Reset ${st} to theme default`}
                        >
                          <RotateCcw size={11} />
                        </button>
                      )}
                    </div>
                  </div>
                  {isExpanded && (
                    <div className="color-quick-swatches">
                      {QUICK_SWATCHES.map((sw) => (
                        <button
                          key={sw}
                          type="button"
                          className={`color-quick-btn${currentHex.toLowerCase() === sw ? ' active' : ''}`}
                          style={{ background: sw }}
                          onClick={() => setStateColor(st, sw)}
                          title={sw}
                        />
                      ))}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Overlays & Reference Lines */}
      <div className="color-pop-sec">
        <div className="color-pop-label">Overlays &amp; Reference Lines</div>
        <div className="color-row-list">
          {(
            [
              {
                key: 'pfnet' as const,
                label: 'PFNet Overlay',
                current: colors.pfnet || defaultPfnet,
                isCustom: Boolean(colors.pfnet),
              },
              {
                key: 'fit' as const,
                label: 'Envelope Fit',
                current: colors.fit || defaultFit,
                isCustom: Boolean(colors.fit),
              },
              {
                key: 'fd_line' as const,
                label: 'FD Reference Line',
                current: colors.fd_line || defaultFd,
                isCustom: Boolean(colors.fd_line),
              },
            ] as const
          ).map((item) => (
            <div key={item.key} className="color-item-row">
              <div className="color-item-name" style={{ cursor: 'default' }}>
                <span className="color-swatch-dot" style={{ background: item.current }} />
                <span className="color-item-text">{item.label}</span>
              </div>
              <div className="color-item-controls">
                <span className="color-hex-code">{item.current}</span>
                <label className="color-picker-wrap" title={`Pick color for ${item.label}`}>
                  <span className="color-picker-preview" style={{ background: item.current }} />
                  <input
                    type="color"
                    value={item.current}
                    onChange={(e) =>
                      onChange({
                        ...colors,
                        [item.key]: e.target.value.toLowerCase(),
                      })
                    }
                  />
                </label>
                {item.isCustom && (
                  <button
                    type="button"
                    className="color-mini-reset"
                    onClick={() =>
                      onChange({
                        ...colors,
                        [item.key]: null,
                      })
                    }
                    title={`Reset ${item.label} to default`}
                  >
                    <RotateCcw size={11} />
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="color-pop-ftr">
        <span style={{ fontSize: 11, color: 'var(--fg-muted)' }}>
          {persisted ? 'Live preview · saved to project' : 'Live preview'}
        </span>
        <button
          type="button"
          className="mini-reset"
          disabled={!hasCustomColors}
          onClick={handleResetAll}
        >
          <RotateCcw size={11} style={{ marginRight: 3, verticalAlign: -1 }} />
          Reset All
        </button>
      </div>
    </div>
  );
};
