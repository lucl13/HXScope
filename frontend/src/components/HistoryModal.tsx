import React, { useState } from 'react';
import { ArrowUpRight, Bot, History, Redo2, RotateCcw, Undo2, User, X } from 'lucide-react';
import { historyPageSize, type HistoryPage, type HistoryQuery, type ReviewHistoryDetail, type ReviewHistoryEntry } from '../api';
import type { mcpLabels } from '../mcpLabels';

const ACTION_ALIASES: Array<[RegExp, string]> = [
  [/\bcommit window override\b/gi, 'RT/Fit'],
  [/\bEdit window or fit\b/gi, 'RT/Fit'],
  [/\bset row confidence\b/gi, 'QC'],
  [/\bConfidence\b/g, 'QC'],
  [/\bsync rt window\b/gi, 'Sync RT'],
  [/\bsync masked channels\b/gi, 'Sync Mask'],
  [/\bset peptide qc\b/gi, 'Peptide QC'],
  [/\bset peptide reviewed\b/gi, 'Reviewed'],
  [/\bReview\b/g, 'Reviewed'],
  [/\bReset measurement\b/gi, 'Reset'],
  [/\breset row\b/gi, 'Reset'],
  [/\bReset peptide\b/gi, 'Reset All'],
  [/\bundo last override\b/gi, 'Revert'],
  [/\bRevert override\b/gi, 'Revert'],
  [/\bRevert edit\b/gi, 'Revert'],
];

function compactLabel(raw: string, runLabels: ReturnType<typeof mcpLabels>): string {
  let text = runLabels.summary(raw);
  for (const [pattern, replacement] of ACTION_ALIASES) {
    text = text.replace(pattern, replacement);
  }
  return text;
}

function formatShortTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (sameDay) {
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) +
    ' ' +
    d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function formatMask(v: unknown): string {
  if (!Array.isArray(v) || v.length === 0) return 'none';
  return `[${v.join(',')}]`;
}

interface RowSummary {
  row: ReviewHistoryDetail;
  action: string;
  r2?: { before: number; after: number };
}

function summarizeRow(row: ReviewHistoryDetail): RowSummary | null {
  const b = row.before;
  const a = row.after;
  const actions: string[] = [];

  if (JSON.stringify(b.mobility_window) !== JSON.stringify(a.mobility_window)) {
    const range = (v: unknown) => Array.isArray(v) ? v.map(n => Number(n).toFixed(4)).join('–') : 'Full';
    actions.push(`1/K₀ ${range(b.mobility_window)} → ${range(a.mobility_window)}`);
  }
  const rtChanged =
    (typeof b.rt_start_min === 'number' && typeof a.rt_start_min === 'number' && Math.abs(b.rt_start_min - a.rt_start_min) >= 0.0005) ||
    (typeof b.rt_end_min === 'number' && typeof a.rt_end_min === 'number' && Math.abs(b.rt_end_min - a.rt_end_min) >= 0.0005);
  if (
    rtChanged &&
    typeof b.rt_start_min === 'number' &&
    typeof b.rt_end_min === 'number' &&
    typeof a.rt_start_min === 'number' &&
    typeof a.rt_end_min === 'number'
  ) {
    actions.push(
      `RT ${b.rt_start_min.toFixed(2)}–${b.rt_end_min.toFixed(2)} → ${a.rt_start_min.toFixed(2)}–${a.rt_end_min.toFixed(2)}`,
    );
  }

  if (b.fit_mode !== a.fit_mode && a.fit_mode != null) {
    actions.push(`Fit ${String(b.fit_mode)} → ${String(a.fit_mode)}`);
  }

  if (JSON.stringify(b.masked_channels) !== JSON.stringify(a.masked_channels) && a.masked_channels !== undefined) {
    actions.push(`Mask ${formatMask(b.masked_channels)} → ${formatMask(a.masked_channels)}`);
  }

  if (b.confidence !== a.confidence && a.confidence != null) {
    actions.push(`QC ${String(b.confidence)} → ${String(a.confidence)}`);
  }

  if (b.qc_status !== a.qc_status && ('qc_status' in b || 'qc_status' in a)) {
    actions.push(`QC ${String(b.qc_status ?? 'auto')} → ${String(a.qc_status ?? 'auto')}`);
  }

  if (b.reviewed !== a.reviewed && ('reviewed' in b || 'reviewed' in a)) {
    actions.push(a.reviewed ? 'Marked reviewed' : 'Unreviewed');
  }

  const r2 =
    typeof b.r2 === 'number' && typeof a.r2 === 'number' && Math.abs(b.r2 - a.r2) >= 0.001
      ? { before: b.r2, after: a.r2 }
      : undefined;

  if (actions.length === 0 && !r2) return null;
  return {
    row,
    action: actions.length > 0 ? actions.join(' · ') : 'Refit',
    r2,
  };
}

interface HistoryModalProps {
  query: HistoryQuery;
  onQuery: (query: HistoryQuery) => void;
  pending: boolean;
  log?: HistoryPage;
  error?: string;
  undo: boolean;
  redo: boolean;
  qcActive?: boolean;
  projectDir?: string | null;
  runLabels: ReturnType<typeof mcpLabels>;
  onMove: (direction: 'undo' | 'redo') => Promise<void> | void;
  onRevertEntry: (entry: ReviewHistoryEntry, projectDir: string) => Promise<void>;
  onJump: (pid: number, fid: number | null, projectDir: string) => void;
  onClose: () => void;
}

export const HistoryModal: React.FC<HistoryModalProps> = ({
  query,
  onQuery,
  pending,
  log,
  error,
  undo,
  redo,
  qcActive = false,
  projectDir,
  runLabels,
  onMove,
  onRevertEntry,
  onJump,
  onClose,
}) => {
  const actorFilter = query.actor;
  const [busyId, setBusyId] = useState<number | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const entries = log?.entries ?? [];
  const counts = log?.counts ?? { all: 0, human: 0, agent: 0 };
  const total = counts[actorFilter];
  const offset = log?.offset ?? 0;
  const navigate = (actor: HistoryQuery['actor'], offset = 0) => {
    setExpandedId(null);
    setActionError(null);
    onQuery({ actor, offset });
  };

  const activeProjectDir = log?.project_dir || projectDir || '';

  const handleRevert = async (entry: ReviewHistoryEntry) => {
    if (!activeProjectDir) return;
    setBusyId(entry.id);
    setActionError(null);
    try {
      await onRevertEntry(entry, activeProjectDir);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section className="modal-box history-modal" role="dialog" aria-label="Edit History">
        <div className="history-hdr">
          <div className="history-hdr-left">
            <History size={15} />
            <div className="history-title">Edit History</div>
          </div>
          <button
            type="button"
            className="icon-close"
            aria-label="Close history"
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </div>

        {(error || actionError) && <div className="error-banner">{actionError || error}</div>}

        <div className="history-toolbar">
          <div className="history-filter-group" role="tablist" aria-label="Filter edits by actor">
            <button
              type="button"
              role="tab"
              aria-selected={actorFilter === 'all'}
              className={`history-filter-btn${actorFilter === 'all' ? ' active' : ''}`}
              onClick={() => navigate('all')}
            >
              All ({counts.all})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={actorFilter === 'human'}
              className={`history-filter-btn${actorFilter === 'human' ? ' active' : ''}`}
              onClick={() => navigate('human')}
            >
              <User size={11} />
              <span>Human ({counts.human})</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={actorFilter === 'agent'}
              className={`history-filter-btn${actorFilter === 'agent' ? ' active' : ''}`}
              onClick={() => navigate('agent')}
            >
              <Bot size={11} />
              <span>Agent ({counts.agent})</span>
            </button>
          </div>

          <div className="history-stack-actions">
            <button
              type="button"
              className="btn-ghost"
              disabled={!undo || qcActive}
              onClick={() => {
                setActionError(null);
                void onMove('undo');
              }}
              title={qcActive ? 'Stop active AI QC before undoing' : 'Undo most recent edit'}
            >
              <Undo2 size={12} />
              <span>Undo</span>
            </button>
            <button
              type="button"
              className="btn-ghost"
              disabled={!redo || qcActive}
              onClick={() => {
                setActionError(null);
                void onMove('redo');
              }}
              title={qcActive ? 'Stop active AI QC before redoing' : 'Redo undone edit'}
            >
              <Redo2 size={12} />
              <span>Redo</span>
            </button>
          </div>
        </div>

        <div className="history-list" key={actorFilter + offset} aria-busy={pending}>
          {!log ? (
            <div className="history-empty">{error ? 'History unavailable.' : 'Loading history…'}</div>
          ) : !entries.length ? (
            <div className="history-empty">
              {actorFilter === 'all'
                ? 'No edits recorded yet.'
                : actorFilter === 'agent'
                ? 'No agent edits recorded yet.'
                : 'No human edits recorded yet.'}
            </div>
          ) : (
            entries.map((entry) => {
              const isAgent = entry.actor === 'agent';
              const isUndone = entry.applied === 0;
              const isReverted = !isUndone && entry.reverted;
              const rowSummaries = entry.details
                .map((row) => summarizeRow(row))
                .filter((x): x is RowSummary => x !== null);
              const primary = rowSummaries[0];
              const extraCount = Math.max(0, rowSummaries.length - 1);
              const firstFileId =
                primary?.row.file_id ??
                entry.details.find((d) => d.file_id !== null)?.file_id ??
                null;
              const isExpanded = expandedId === entry.id;

              return (
                <article
                  key={entry.id}
                  className={`history-item${isUndone || isReverted ? ' inactive' : ''}`}
                >
                  <div className="history-item-top">
                    <span className={`history-actor ${entry.actor}`}>
                      {isAgent ? <Bot size={10} /> : <User size={10} />}
                      <span>{isAgent ? 'Agent' : 'Human'}</span>
                    </span>
                    <span className="history-item-label">
                      {compactLabel(entry.label, runLabels)}
                    </span>
                    {isUndone && <span className="history-state-pill">Undone</span>}
                    {isReverted && <span className="history-state-pill">Reverted</span>}
                    <div className="history-item-right">
                      <time
                        className="history-item-time"
                        title={new Date(entry.created).toLocaleString()}
                      >
                        {formatShortTime(entry.created)}
                      </time>
                      {entry.pid !== null && activeProjectDir && (
                        <button
                          type="button"
                          className="btn-ghost history-icon-btn"
                          title={
                            firstFileId !== null
                              ? 'Jump to ' + runLabels.fileLabel(firstFileId)
                              : 'Jump to peptide'
                          }
                          onClick={() => onJump(entry.pid!, firstFileId, activeProjectDir)}
                        >
                          <ArrowUpRight size={12} />
                        </button>
                      )}
                      {entry.can_revert && activeProjectDir && (
                        <button
                          type="button"
                          className="btn-ghost history-icon-btn"
                          disabled={pending || qcActive || busyId !== null}
                          onClick={() => void handleRevert(entry)}
                          title="Undo this edit"
                        >
                          <RotateCcw size={11} />
                        </button>
                      )}
                    </div>
                  </div>

                  {primary && (
                    <div className="history-item-meta">
                      <span className="history-action-text">{primary.action}</span>
                      {primary.r2 && (
                        <span
                          className={`history-r2${primary.r2.after >= primary.r2.before ? ' up' : ' down'}`}
                        >
                          R² {primary.r2.before.toFixed(3)} → {primary.r2.after.toFixed(3)}
                        </span>
                      )}
                      {extraCount > 0 && (
                        <button
                          type="button"
                          className="history-more-pill"
                          onClick={() => setExpandedId(isExpanded ? null : entry.id)}
                        >
                          {isExpanded ? 'Hide' : `+${extraCount} rows`}
                        </button>
                      )}
                    </div>
                  )}

                  {isExpanded && extraCount > 0 && (
                    <div className="history-deltas">
                      {rowSummaries.slice(1).map(({ row, action, r2 }, idx) => (
                        <div key={idx} className="history-delta-row">
                          {entry.pid !== null && activeProjectDir ? (
                            <button
                              type="button"
                              className="history-row-link"
                              onClick={() => onJump(entry.pid!, row.file_id, activeProjectDir)}
                            >
                              {row.file_id !== null
                                ? runLabels.fileLabel(row.file_id)
                                : 'Peptide'}
                            </button>
                          ) : (
                            <span className="history-row-tag">
                              {row.file_id !== null
                                ? runLabels.fileLabel(row.file_id)
                                : 'Peptide'}
                            </span>
                          )}
                          <span className="history-delta-text">{action}</span>
                          {r2 && (
                            <span className={`history-r2${r2.after >= r2.before ? ' up' : ' down'}`}>
                              R² {r2.before.toFixed(3)} → {r2.after.toFixed(3)}
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </article>
              );
            })
          )}
        </div>

        {total > historyPageSize && (
          <div className="history-toolbar">
            <button className="btn-ghost" disabled={pending || !offset}
              onClick={() => navigate(actorFilter, offset - historyPageSize)}>Newer</button>
            <span>{offset + 1}–{offset + entries.length} of {total}</span>
            <button className="btn-ghost" disabled={pending || offset + entries.length >= total}
              onClick={() => navigate(actorFilter, offset + historyPageSize)}>Older</button>
          </div>
        )}
        {log && log.backups.length > 0 && (
          <details className="history-backups">
            <summary>Backups ({log.backups.length})</summary>
            {log.backups.map((path) => (
              <code key={path}>{path}</code>
            ))}
          </details>
        )}
      </section>
    </div>
  );
};
