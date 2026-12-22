import React, { useMemo } from 'react';
import { ChevronDown, Lock, Search } from 'lucide-react';
import type { ConfidenceLevel, PeptideSummaryItem } from '../types';

const PEP_QC_SHORT: Record<ConfidenceLevel, string> = {
  high: 'H',
  medium: 'M',
  low: 'L',
  excluded: 'REJ',
};

export type FilterMode = 'all' | 'review' | 'manual';

interface PeptideExplorerProps {
  peptides: PeptideSummaryItem[];
  activePeptideId: number | null;
  search: string;
  filter: FilterMode;
  projectLabel: string;
  onSearchChange: (value: string) => void;
  onFilterChange: (mode: FilterMode) => void;
  onSelectPeptide: (peptideId: number) => void;
}

export const PeptideExplorer: React.FC<PeptideExplorerProps> = ({
  peptides,
  activePeptideId,
  search,
  filter,
  projectLabel,
  onSearchChange,
  onFilterChange,
  onSelectPeptide,
}) => {
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return peptides.filter((p) => {
      const needsReview =
        p.peptide_qc === 'medium' ||
        p.peptide_qc === 'low' ||
        p.statuses.some((s) => s.confidence === 'medium' || s.confidence === 'low');
      const hasManual = p.peptide_qc_manual || p.statuses.some((s) => s.is_manual);
      if (filter === 'review' && !needsReview) return false;
      if (filter === 'manual' && !hasManual) return false;
      if (q) {
        const rangeStr = p.start != null && p.end != null ? `${p.start}-${p.end}` : '';
        if (!p.sequence.toLowerCase().includes(q) && !rangeStr.includes(q)) {
          return false;
        }
      }
      return true;
    });
  }, [peptides, search, filter]);

  return (
    <aside className="sidebar">
      <div className="sidebar-top">
        <div className="sidebar-label">
          <span>Peptide Explorer</span>
          <span>
            {filtered.length}/{peptides.length}
          </span>
        </div>
        <div className="search-wrap">
          <span className="search-icon">
            <Search size={13} />
          </span>
          <input
            className="search-input"
            type="text"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Filter sequence or range..."
          />
        </div>
        <div className="filter-pills">
          {(['all', 'review', 'manual'] as FilterMode[]).map((mode) => (
            <button
              key={mode}
              className={`f-pill${filter === mode ? ' active' : ''}`}
              onClick={() => onFilterChange(mode)}
            >
              {mode === 'all' ? 'All' : mode === 'review' ? 'Review' : 'Locked'}
            </button>
          ))}
        </div>
      </div>

      <div className="tree-group-hdr">
        <ChevronDown size={13} />
        <span>{projectLabel.toUpperCase()}</span>
      </div>

      <div className="pep-tree">
        {filtered.map((p) => {
          const rangeText =
            p.start != null && p.end != null
              ? `${p.start}–${p.end}`
              : `max ${p.max_exchangeable} D`;
          return (
            <div
              key={p.peptide_id}
              className={`pep-item${p.peptide_id === activePeptideId ? ' active' : ''}${
                p.peptide_qc === 'excluded' ? ' rejected' : ''
              }`}
              onClick={() => onSelectPeptide(p.peptide_id)}
            >
              <div className="pep-r1">
                <span className="pep-seq" title={p.sequence}>
                  {p.sequence}
                </span>
                <span className="pep-tags">
                  <span
                    className={`pep-qc-pill st-${p.peptide_qc}${
                      p.peptide_qc_manual ? ' manual' : ''
                    }`}
                    title={`Peptide QC: ${p.peptide_qc.toUpperCase()} (${
                      p.peptide_qc_manual ? 'Manual' : 'Auto'
                    })`}
                  >
                    {PEP_QC_SHORT[p.peptide_qc]}
                    {p.peptide_qc_manual && <Lock size={8} strokeWidth={2.5} />}
                  </span>
                  <span className="z-tag">+{p.charge}</span>
                </span>
              </div>
              <div className="pep-r2">
                <span className="range-txt">{rangeText}</span>
                <span className="tp-strip">
                  {p.statuses.map((st) => (
                    <span
                      key={st.file_id}
                      className={`tp-dot bg-${st.confidence}${st.is_manual ? ' locked' : ''}`}
                      title={`${st.label} · ${st.confidence.toUpperCase()} · R²=${st.r2.toFixed(3)}`}
                    />
                  ))}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </aside>
  );
};
