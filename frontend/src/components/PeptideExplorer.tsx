import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowUpDown,
  Check,
  ChevronDown,
  RotateCcw,
  Search,
  SlidersHorizontal,
} from 'lucide-react';
import type { ConfidenceLevel, MSFileSpec, PeptideSummaryItem } from '../types';
import { mcpLabels } from '../mcpLabels';

const PEP_QC_SHORT: Record<ConfidenceLevel, string> = {
  high: 'H',
  medium: 'M',
  low: 'L',
  excluded: 'REJ',
};

const QC_ORDER: ConfidenceLevel[] = ['high', 'medium', 'low', 'excluded'];
const QC_RANK: Record<ConfidenceLevel, number> = {
  excluded: 0,
  low: 1,
  medium: 2,
  high: 3,
};

export type FilterMode = 'all' | 'unreviewed' | 'review' | 'manual';
type TpFlagFilter = 'any' | 'has_low_tp' | 'has_rej_tp' | 'missing_fd';
type SortMode = 'position' | 'min_r2' | 'qc_asc' | 'charge' | 'pfnet_ae';

interface PeptideExplorerProps {
  peptides: PeptideSummaryItem[];
  files?: MSFileSpec[];
  hasPfnet?: boolean;
  widthPx?: number;
  compact: boolean;
  activePeptideId: number | null;
  activeFileId: number | null;
  onSelectSpectrum: (peptideId: number, fileId: number) => void;
  search: string;
  filter: FilterMode;
  projectLabel: string;
  onSearchChange: (value: string) => void;
  onFilterChange: (mode: FilterMode) => void;
  onSelectPeptide: (peptideId: number) => void;
  onFilteredIdsChange?: (ids: number[]) => void;
}

interface PeptideRowProps {
  peptide: PeptideSummaryItem;
  isActive: boolean;
  activeFileId: number | null;
  rowHeight?: number;
  labels: ReturnType<typeof mcpLabels>;
  onSelectPeptide: (peptideId: number) => void;
  onSelectSpectrum: (peptideId: number, fileId: number) => void;
}

const PeptideExplorerRow: React.FC<PeptideRowProps> = React.memo(
  ({ peptide: p, isActive, activeFileId, rowHeight, labels, onSelectPeptide, onSelectSpectrum }) => {
    const sequence = p.sequence.length > 15
      ? `${p.sequence.slice(0, 6)}...${p.sequence.slice(-6)}` : p.sequence;
    const rangeText =
      p.start != null && p.end != null
        ? `${p.start}–${p.end}`
        : `max ${p.max_exchangeable} D`;
    return (
      <div
        style={rowHeight !== undefined ? { height: rowHeight } : undefined}
        data-peptide-id={p.peptide_id}
        className={`pep-item${isActive ? ' active' : ''}${
          p.peptide_qc === 'excluded' ? ' rejected' : ''
        }`}
        onClick={() => onSelectPeptide(p.peptide_id)}
      >
        <div className="pep-r1">
          <span className="pep-seq" title={p.sequence}>
            {p.reviewed && (
              <span className="pep-rev-check" title="Reviewed">
                <Check size={11} strokeWidth={2.8} />
              </span>
            )}
            {p.sequence}
          </span>
          <span className="pep-tags">
            <span
              className={`pep-qc-pill st-${p.peptide_qc}`}
              title={`Peptide QC: ${p.peptide_qc.toUpperCase()} (${
                p.peptide_qc_manual ? 'Manual' : 'Auto'
              })`}
            >
              {PEP_QC_SHORT[p.peptide_qc]}
            </span>
            <span className="z-tag">+{p.charge}</span>
          </span>
        </div>
        <div className="pep-r2">
          <span className="range-txt">{rangeText}</span>
          <span className="tp-strip">
            {p.statuses.map((st) => {
              const selected = isActive && st.file_id === activeFileId;
              const info = [labels.fileLabel(st.file_id), st.confidence.toUpperCase(),
                `R² ${st.r2.toFixed(3)}`, st.uptake_da == null ? null : `${st.uptake_da.toFixed(2)} D`,
                st.is_manual ? 'Manual' : null].filter(Boolean).join(' · ');
              return (
                <button
                  key={st.file_id}
                  type="button"
                  className={`tp-jump tp-dot bg-${st.confidence}${st.is_manual ? ' locked' : ''}`}
                  title={info}
                  aria-label={`Show ${rangeText} ${sequence} (+${p.charge}) · ${info}`}
                  aria-current={selected ? 'true' : undefined}
                  tabIndex={selected ? 0 : -1}
                  onClick={event => {
                    event.stopPropagation();
                    onSelectSpectrum(p.peptide_id, st.file_id);
                  }}
                />
              );
            })}
          </span>
        </div>
      </div>
    );
  },
);

export const PeptideExplorer: React.FC<PeptideExplorerProps> = ({
  peptides,
  files = [],
  hasPfnet = false,
  widthPx,
  compact,
  activePeptideId,
  activeFileId,
  onSelectSpectrum,
  search,
  filter,
  projectLabel,
  onSearchChange,
  onFilterChange,
  onSelectPeptide,
  onFilteredIdsChange,
}) => {
  const [selectedQcs, setSelectedQcs] = useState<ConfidenceLevel[]>([]);
  const [tpFlag, setTpFlag] = useState<TpFlagFilter>('any');
  const [selectedState, setSelectedState] = useState<string>('all');
  const [selectedCharge, setSelectedCharge] = useState<number | 'all'>('all');
  const [resFrom, setResFrom] = useState<string>('');
  const [resTo, setResTo] = useState<string>('');
  const [sortBy, setSortBy] = useState<SortMode>('position');
  const [moreOpen, setMoreOpen] = useState<boolean>(false);
  const treeRef = useRef<HTMLDivElement | null>(null);
  const labels = useMemo(() => mcpLabels(files), [files]);

  const fileStateById = useMemo(() => {
    const m = new Map<number, string>();
    files.forEach((f) => {
      if (f.role !== 'fully_deuterated') m.set(f.file_id, f.state);
    });
    return m;
  }, [files]);

  const availableStates = useMemo(
    () => Array.from(new Set(fileStateById.values())).filter(Boolean), [fileStateById],
  );

  const availableCharges = useMemo(() => {
    const zs = new Set<number>();
    peptides.forEach((p) => zs.add(p.charge));
    return Array.from(zs).sort((a, b) => a - b);
  }, [peptides]);

  const qcCounts = useMemo(() => {
    const counts: Record<ConfidenceLevel, number> = {
      high: 0,
      medium: 0,
      low: 0,
      excluded: 0,
    };
    peptides.forEach((p) => {
      counts[p.peptide_qc] = (counts[p.peptide_qc] || 0) + 1;
    });
    return counts;
  }, [peptides]);

  const toggleQc = (qc: ConfidenceLevel, multiSelect: boolean) => {
    setSelectedQcs((prev) => {
      if (multiSelect) {
        return prev.includes(qc) ? prev.filter((x) => x !== qc) : [...prev, qc];
      }
      return prev.length === 1 && prev[0] === qc ? [] : [qc];
    });
  };

  const extraActiveCount = useMemo(() => {
    let n = 0;
    if (tpFlag !== 'any') n++;
    if (selectedState !== 'all') n++;
    if (selectedCharge !== 'all') n++;
    if (resFrom.trim() !== '' || resTo.trim() !== '') n++;
    return n;
  }, [tpFlag, selectedState, selectedCharge, resFrom, resTo]);

  const anyFilterActive =
    filter !== 'all' ||
    selectedQcs.length > 0 ||
    extraActiveCount > 0 ||
    search.trim() !== '' ||
    sortBy !== 'position';

  const resetAllFilters = () => {
    onSearchChange('');
    onFilterChange('all');
    setSelectedQcs([]);
    setTpFlag('any');
    setSelectedState('all');
    setSelectedCharge('all');
    setResFrom('');
    setResTo('');
    setSortBy('position');
  };

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const fromNum = resFrom.trim() !== '' ? Number(resFrom) : null;
    const toNum = resTo.trim() !== '' ? Number(resTo) : null;
    const validFrom = fromNum !== null && Number.isFinite(fromNum) ? fromNum : null;
    const validTo = toNum !== null && Number.isFinite(toNum) ? toNum : null;

    const list = peptides.filter((p) => {
      const needsReview =
        p.peptide_qc === 'medium' ||
        p.peptide_qc === 'low' ||
        p.statuses.some((s) => s.confidence === 'medium' || s.confidence === 'low');
      const hasManual = p.peptide_qc_manual || p.statuses.some((s) => s.is_manual);
      if (filter === 'unreviewed' && p.reviewed) return false;
      if (filter === 'review' && !needsReview) return false;
      if (filter === 'manual' && !hasManual) return false;

      if (selectedQcs.length > 0 && !selectedQcs.includes(p.peptide_qc)) {
        return false;
      }

      if (tpFlag === 'has_low_tp' && !p.statuses.some((s) => s.confidence === 'low')) {
        return false;
      }
      if (tpFlag === 'has_rej_tp' && !p.statuses.some((s) => s.confidence === 'excluded')) {
        return false;
      }
      if (
        tpFlag === 'missing_fd' &&
        p.statuses.some((s) => s.role === 'fully_deuterated' && s.confidence !== 'excluded')
      ) {
        return false;
      }

      if (selectedState !== 'all') {
        const hasState = p.statuses.some((s) => fileStateById.get(s.file_id) === selectedState);
        if (!hasState) return false;
      }

      if (selectedCharge !== 'all' && p.charge !== selectedCharge) {
        return false;
      }

      if (validFrom !== null || validTo !== null) {
        if (p.start == null || p.end == null) return false;
        const lo = validFrom ?? validTo!;
        const hi = validTo ?? validFrom!;
        const rMin = Math.min(lo, hi);
        const rMax = Math.max(lo, hi);
        // Overlap match: peptide covers at least one residue in [rMin, rMax]
        if (p.end < rMin || p.start > rMax) return false;
      }

      if (q) {
        const rangeStr = p.start != null && p.end != null ? `${p.start}-${p.end}` : '';
        if (!p.sequence.toLowerCase().includes(q) && !rangeStr.includes(q)) {
          return false;
        }
      }
      return true;
    });

    const minR2 = (p: PeptideSummaryItem) => {
      const vals = p.statuses
        .filter((s) => s.confidence !== 'excluded' && Number.isFinite(s.r2))
        .map((s) => s.r2);
      return vals.length ? Math.min(...vals) : 1.0;
    };

    const sorted = [...list];
    sorted.sort((a, b) => {
      if (sortBy === 'min_r2') {
        const diff = minR2(a) - minR2(b);
        if (Math.abs(diff) > 1e-6) return diff;
      } else if (sortBy === 'qc_asc') {
        const diff = QC_RANK[a.peptide_qc] - QC_RANK[b.peptide_qc];
        if (diff !== 0) return diff;
      } else if (sortBy === 'charge') {
        if (a.charge !== b.charge) return a.charge - b.charge;
      } else if (sortBy === 'pfnet_ae') {
        const av = a.pfnet_max_ae ?? -1;
        const bv = b.pfnet_max_ae ?? -1;
        if (Math.abs(bv - av) > 1e-6) return bv - av;
      }
      const as = a.start ?? 999999;
      const bs = b.start ?? 999999;
      if (as !== bs) return as - bs;
      const ae = a.end ?? 999999;
      const be = b.end ?? 999999;
      if (ae !== be) return ae - be;
      return a.charge - b.charge;
    });
    return sorted;
  }, [
    peptides,
    search,
    filter,
    selectedQcs,
    tpFlag,
    selectedState,
    selectedCharge,
    resFrom,
    resTo,
    sortBy,
    fileStateById,
  ]);

  const reviewedCount = useMemo(
    () => peptides.filter((p) => p.reviewed).length,
    [peptides],
  );
  const reviewedPct = peptides.length > 0 ? Math.round((reviewedCount / peptides.length) * 100) : 0;

  React.useLayoutEffect(() => {
    if (onFilteredIdsChange) {
      onFilteredIdsChange(filtered.map((p) => p.peptide_id));
    }
  }, [filtered, onFilteredIdsChange]);

  const virtual = filtered.length > 150;
  const rowHeight = compact ? 42 : 48;
  const [viewport, setViewport] = useState({ top: 0, height: 900 });
  useEffect(() => {
    const tree = treeRef.current;
    if (!tree || !virtual) return;
    const update = () => setViewport({ top: tree.scrollTop, height: tree.clientHeight });
    const observer = new ResizeObserver(update);
    observer.observe(tree);
    tree.addEventListener('scroll', update);
    update();
    return () => { observer.disconnect(); tree.removeEventListener('scroll', update); };
  }, [virtual]);
  const count = Math.ceil(viewport.height / rowHeight) + 16;
  const first = virtual ? Math.max(0, Math.min(filtered.length - count, Math.floor(viewport.top / rowHeight) - 8)) : 0;
  const visible = virtual ? filtered.slice(first, first + count) : filtered;

  // Auto-scroll active peptide into view in the sidebar whenever activePeptideId changes
  // (e.g. jumping from Uptake Grid or stepping via V / J / K shortcuts)
  useEffect(() => {
    if (activePeptideId === null) return;
    const tree = treeRef.current;
    if (!tree) return;
    const item = tree.querySelector(
      `[data-peptide-id="${activePeptideId}"]`,
    ) as HTMLElement | null;
    if (!item && virtual) {
      const index = filtered.findIndex(p => p.peptide_id === activePeptideId);
      if (index >= 0) tree.scrollTop = Math.max(0, index * rowHeight - tree.clientHeight / 2);
      return;
    }
    if (!item) return;
    const treeRect = tree.getBoundingClientRect();
    const itemRect = item.getBoundingClientRect();
    const isFullyVisible =
      itemRect.top >= treeRect.top + 4 && itemRect.bottom <= treeRect.bottom - 4;
    if (isFullyVisible) return;
    const dist =
      itemRect.top < treeRect.top
        ? treeRect.top - itemRect.top
        : itemRect.bottom - treeRect.bottom;
    const farJump = dist > itemRect.height * 2.5;
    item.scrollIntoView({
      behavior: farJump ? 'smooth' : 'auto',
      block: farJump ? 'center' : 'nearest',
    });
  }, [activePeptideId, virtual, rowHeight]);

  return (
    <aside className="sidebar" style={widthPx ? { width: widthPx } : undefined}>
      <div className="sidebar-top">
        <div className="sidebar-label">
          <span>Peptide Explorer</span>
          <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            {anyFilterActive && (
              <button
                type="button"
                className="filter-reset-btn"
                onClick={resetAllFilters}
                title="Reset all sidebar filters and sorting"
              >
                <RotateCcw size={10} />
                <span>Reset</span>
              </button>
            )}
            <span
              className="rev-ratio-pill"
              title={`Reviewed ${reviewedCount} of ${peptides.length} (${reviewedPct}%). Press V to mark Reviewed & Next.`}
            >
              ✓ {reviewedCount}/{peptides.length}
            </span>
            <span>
              {filtered.length}/{peptides.length}
            </span>
          </span>
        </div>

        {/* Ultra-slim review progress hairline */}
        <div
          className="review-progress-track"
          title={`Explicitly reviewed: ${reviewedCount} of ${peptides.length} (${reviewedPct}%)`}
        >
          <div
            className="review-progress-fill"
            style={{ width: `${reviewedPct}%` }}
          />
        </div>

        <div className="search-row">
          <div className="search-wrap">
            <span className="search-icon">
              <Search size={12} />
            </span>
            <input
              className="search-input"
              type="text"
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Filter sequence or range…"
            />
          </div>
          <button
            type="button"
            className={`more-filter-btn${moreOpen || extraActiveCount > 0 ? ' active' : ''}`}
            onClick={() => setMoreOpen((v) => !v)}
            title="Toggle additional filters (timepoint flags, state, charge, residue overlap)"
            aria-label="Additional filters"
          >
            <SlidersHorizontal size={12} />
            {extraActiveCount > 0 && <span className="more-filter-cnt">{extraActiveCount}</span>}
          </button>
        </div>

        {/* Row 1: Primary curation scope */}
        <div className="filter-pills">
          {(['all', 'unreviewed', 'review', 'manual'] as FilterMode[]).map((mode) => (
            <button
              key={mode}
              className={`f-pill${filter === mode ? ' active' : ''}`}
              onClick={() => onFilterChange(mode)}
            >
              {mode === 'all'
                ? 'All'
                : mode === 'unreviewed'
                  ? 'Unrev'
                  : mode === 'review'
                    ? 'Review'
                    : 'Locked'}
            </button>
          ))}
        </div>

        {/* Row 2: Peptide confidence filter chips (click switches; Shift/Cmd-click multi-selects) */}
        <div className="qc-filter-row" role="group" aria-label="Filter by peptide confidence">
          {QC_ORDER.map((qc) => {
            const active = selectedQcs.includes(qc);
            const cnt = qcCounts[qc] || 0;
            return (
              <button
                key={qc}
                type="button"
                className={`qc-chip st-${qc}${active ? ' active' : ''}`}
                onClick={(e) => toggleQc(qc, e.shiftKey || e.metaKey || e.ctrlKey)}
                title={`Filter by ${qc.toUpperCase()} peptide confidence (${cnt}) · Shift+Click to multi-select`}
              >
                <span className="qc-chip-dot" />
                <span className="qc-chip-lbl">{PEP_QC_SHORT[qc]}</span>
                <span className="qc-chip-cnt">{cnt}</span>
              </button>
            );
          })}
        </div>

        {/* Collapsible extra filters drawer */}
        {moreOpen && (
          <div className="extra-filters-box">
            <div className="ef-row">
              <span className="ef-lbl">TP Flag</span>
              <select
                className="ef-select"
                value={tpFlag}
                onChange={(e) => setTpFlag(e.target.value as TpFlagFilter)}
              >
                <option value="any">Any timepoints</option>
                <option value="has_low_tp">Has Low TP</option>
                <option value="has_rej_tp">Has Rej TP</option>
                <option value="missing_fd">Missing valid FD</option>
              </select>
            </div>

            {availableStates.length > 1 && (
              <div className="ef-row">
                <span className="ef-lbl">State</span>
                <div className="ef-chips">
                  <button
                    type="button"
                    className={`ef-chip${selectedState === 'all' ? ' active' : ''}`}
                    onClick={() => setSelectedState('all')}
                  >
                    All
                  </button>
                  {availableStates.map((st) => (
                    <button
                      key={st}
                      type="button"
                      className={`ef-chip${selectedState === st ? ' active' : ''}`}
                      onClick={() => setSelectedState(st)}
                    >
                      {st}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {availableCharges.length > 1 && (
              <div className="ef-row">
                <span className="ef-lbl">Charge</span>
                <div className="ef-chips">
                  <button
                    type="button"
                    className={`ef-chip${selectedCharge === 'all' ? ' active' : ''}`}
                    onClick={() => setSelectedCharge('all')}
                  >
                    All
                  </button>
                  {availableCharges.map((z) => (
                    <button
                      key={z}
                      type="button"
                      className={`ef-chip${selectedCharge === z ? ' active' : ''}`}
                      onClick={() => setSelectedCharge(z)}
                    >
                      +{z}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="ef-row">
              <span className="ef-lbl">Residue</span>
              <div className="ef-range">
                <input
                  type="number"
                  className="ef-num"
                  min={1}
                  placeholder="From"
                  value={resFrom}
                  onChange={(e) => setResFrom(e.target.value)}
                  title="Match peptides overlapping residue range (start)"
                />
                <span className="ef-dash">–</span>
                <input
                  type="number"
                  className="ef-num"
                  min={1}
                  placeholder="To"
                  value={resTo}
                  onChange={(e) => setResTo(e.target.value)}
                  title="Match peptides overlapping residue range (end)"
                />
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="tree-group-hdr">
        <span className="tree-group-title">
          <ChevronDown size={12} />
          <span>{projectLabel.toUpperCase()}</span>
        </span>
        <label className="sort-inline" title="Sort peptide list">
          <ArrowUpDown size={10} />
          <select
            className="sort-select"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as SortMode)}
          >
            <option value="position">Pos</option>
            <option value="min_r2">Lowest R²</option>
            <option value="qc_asc">QC</option>
            <option value="charge">Charge</option>
            {hasPfnet && <option value="pfnet_ae">PFNet AE</option>}
          </select>
        </label>
      </div>

      <div className="pep-tree" ref={treeRef} style={virtual ? {
        overflowAnchor: 'none',
      } : undefined}>
        {first > 0 && <div style={{ flex: 'none', height: first * rowHeight }}/>}
        {filtered.length === 0 ? (
          <div className="empty-filter-note">
            No peptides match current filters.
          </div>
        ) : (
          visible.map((p) => {
            const isActive = p.peptide_id === activePeptideId;
            return (
              <PeptideExplorerRow
                key={p.peptide_id}
                peptide={p}
                isActive={isActive}
                activeFileId={isActive ? activeFileId : null}
                rowHeight={virtual ? rowHeight - 2 : undefined}
                labels={labels}
                onSelectPeptide={onSelectPeptide}
                onSelectSpectrum={onSelectSpectrum}
              />
            );
          })
        )}
        {first + visible.length < filtered.length && <div style={{ flex: 'none',
          height: (filtered.length - first - visible.length) * rowHeight }}/>}
      </div>
    </aside>
  );
};
