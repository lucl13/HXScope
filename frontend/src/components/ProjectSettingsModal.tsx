import React, { useState } from 'react';
import { Save, X } from 'lucide-react';
import { SampleMetadataUpdatePayload, updateProjectSettings } from '../api';
import type { FileRole, ProjectSummary } from '../types';

interface ProjectSettingsModalProps {
  project: ProjectSummary;
  onSaved: (updated: ProjectSummary) => void;
  onClose: () => void;
}

interface EditableSampleRow {
  file_id: number;
  name: string;
  role: FileRole;
  state: string;
  timepoint_sec: string;
  replicate: string;
  reference_group: string;
  rt_span: string;
}

export const ProjectSettingsModal: React.FC<ProjectSettingsModalProps> = ({
  project,
  onSaved,
  onClose,
}) => {
  const [name, setName] = useState(project.name || '');
  const [proteinName, setProteinName] = useState(project.protein_name || '');
  const [proteinSequence, setProteinSequence] = useState(project.protein_sequence || '');
  const [d2oFraction, setD2oFraction] = useState(
    String(project.config?.d2o_fraction ?? 0.863),
  );
  const [ppmTolerance, setPpmTolerance] = useState(
    String(project.config?.ppm_tolerance ?? 10.0),
  );
  const [ntermFastExchange, setNtermFastExchange] = useState<number>(
    project.config?.nterm_fast_exchange ?? 1,
  );
  const [rows, setRows] = useState<EditableSampleRow[]>(() =>
    (project.files || []).map((f) => ({
      file_id: f.file_id,
      name: f.name,
      role: f.role,
      state: f.state,
      timepoint_sec:
        f.role === 'reference'
          ? '0'
          : f.role === 'fully_deuterated'
            ? '-1'
            : String(f.timepoint_sec),
      replicate: String(f.replicate),
      reference_group: f.reference_group,
      rt_span:
        f.rt_min_end > f.rt_min_start
          ? `${f.rt_min_start.toFixed(1)}–${f.rt_min_end.toFixed(1)}m`
          : '—',
    })),
  );
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const updateRow = (idx: number, patch: Partial<EditableSampleRow>) => {
    setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  };

  const handleSave = async () => {
    setSaving(true);
    setErr(null);
    try {
      const d2oNum = Number(d2oFraction);
      const ppmNum = Number(ppmTolerance);
      if (!Number.isFinite(d2oNum) || d2oNum < 0.01 || d2oNum > 1.0) {
        throw new Error('D2O Fraction must be between 0.01 and 1.00.');
      }
      if (!Number.isFinite(ppmNum) || ppmNum < 0.5 || ppmNum > 100.0) {
        throw new Error('ppm Tolerance must be between 0.5 and 100.0.');
      }

      const filesPayload: SampleMetadataUpdatePayload[] = rows.map((r) => {
        const tVal =
          r.role === 'reference'
            ? 0
            : r.role === 'fully_deuterated'
              ? -1
              : Number(r.timepoint_sec);
        if (r.role === 'deuterated' && (!Number.isFinite(tVal) || tVal <= 0)) {
          throw new Error(`Invalid deuterated timepoint (sec) for ${r.name}.`);
        }
        const repVal = Math.max(1, Math.round(Number(r.replicate) || 1));
        return {
          file_id: r.file_id,
          role: r.role,
          state: r.state.trim() || 'default',
          timepoint_sec: tVal,
          replicate: repVal,
          reference_group: r.reference_group.trim() || r.state.trim() || 'default',
        };
      });

      const updated = await updateProjectSettings({
        name: name.trim() || undefined,
        protein_name: proteinName.trim(),
        protein_sequence: proteinSequence.trim(),
        d2o_fraction: d2oNum,
        ppm_tolerance: ppmNum,
        nterm_fast_exchange: ntermFastExchange,
        files: filesPayload,
      });
      onSaved(updated);
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={() => !saving && onClose()}>
      <div className="modal-box modal-box-wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-hdr-row">
          <div>
            <h3 style={{ margin: '0 0 4px 0', fontSize: 15 }}>Project Settings &amp; Sample Table</h3>
            <p style={{ margin: 0, fontSize: 12, color: 'var(--fg-muted)' }}>
              Edit actual labeling times (seconds), replicate groups, and global project parameters
              in place without losing manual curation overrides.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost"
            onClick={onClose}
            disabled={saving}
            style={{ padding: '4px 6px' }}
          >
            <X size={14} />
          </button>
        </div>

        <div className="settings-meta-grid">
          <label className="export-field">
            <span>Project Name</span>
            <input
              className="search-input"
              style={{ paddingLeft: 10 }}
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={saving}
            />
          </label>
          <label className="export-field">
            <span>Protein Name</span>
            <input
              className="search-input"
              style={{ paddingLeft: 10 }}
              value={proteinName}
              onChange={(e) => setProteinName(e.target.value)}
              disabled={saving}
            />
          </label>
          <label className="export-field">
            <span>D2O Fraction</span>
            <input
              className="search-input"
              style={{ paddingLeft: 10 }}
              value={d2oFraction}
              onChange={(e) => setD2oFraction(e.target.value)}
              disabled={saving}
            />
          </label>
          <label className="export-field">
            <span>ppm Tolerance</span>
            <input
              className="search-input"
              style={{ paddingLeft: 10 }}
              value={ppmTolerance}
              onChange={(e) => setPpmTolerance(e.target.value)}
              disabled={saving}
            />
          </label>
          <label
            className="export-field"
            title="Number of fast-exchanging N-terminal residues excluded from theoretical maxD (default 1)"
          >
            <span>N-term Ignore</span>
            <select
              className="search-input"
              style={{ paddingLeft: 10 }}
              value={ntermFastExchange}
              onChange={(e) => setNtermFastExchange(Number(e.target.value))}
              disabled={saving}
            >
              <option value={0}>0 (None)</option>
              <option value={1}>1 (N-term)</option>
              <option value={2}>2 (N-term + res 2)</option>
            </select>
          </label>
        </div>

        <label className="export-field">
          <span>Protein Sequence (FASTA single-letter · {proteinSequence.replace(/\s+/g, '').length} aa)</span>
          <textarea
            className="search-input settings-seq-area"
            rows={2}
            value={proteinSequence}
            onChange={(e) => setProteinSequence(e.target.value)}
            disabled={saving}
          />
        </label>

        <div style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--fg-muted)' }}>
          MS SAMPLES &amp; ACTUAL LABELING TIMES ({rows.length} files)
        </div>

        <div className="settings-table-wrap">
          <table className="settings-table">
            <thead>
              <tr>
                <th>Filename</th>
                <th style={{ width: 132 }}>Role</th>
                <th style={{ width: 88 }}>State</th>
                <th style={{ width: 112 }}>Time (s)</th>
                <th style={{ width: 64 }}>Rep</th>
                <th style={{ width: 100 }}>Ref Group</th>
                <th style={{ width: 106 }}>RT Span</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, idx) => (
                <tr key={r.file_id}>
                  <td className="st-file-cell" title={r.name}>
                    {r.name}
                  </td>
                  <td>
                    <select
                      className="st-input"
                      value={r.role}
                      disabled={saving}
                      onChange={(e) => {
                        const nextRole = e.target.value as FileRole;
                        updateRow(idx, {
                          role: nextRole,
                          timepoint_sec:
                            nextRole === 'reference'
                              ? '0'
                              : nextRole === 'fully_deuterated'
                                ? '-1'
                                : r.timepoint_sec === '0' || r.timepoint_sec === '-1'
                                  ? '30'
                                  : r.timepoint_sec,
                        });
                      }}
                    >
                      <option value="reference">0s Ref</option>
                      <option value="deuterated">Deuterated</option>
                      <option value="fully_deuterated">FD (MaxD)</option>
                    </select>
                  </td>
                  <td>
                    <input
                      className="st-input"
                      value={r.state}
                      disabled={saving}
                      onChange={(e) => updateRow(idx, { state: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      className="st-input st-mono"
                      type="number"
                      step="any"
                      value={r.role === 'reference' ? '0' : r.role === 'fully_deuterated' ? '' : r.timepoint_sec}
                      placeholder={r.role === 'fully_deuterated' ? 'inf' : 'sec'}
                      disabled={saving || r.role !== 'deuterated'}
                      onChange={(e) => updateRow(idx, { timepoint_sec: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      className="st-input st-mono"
                      type="number"
                      min={1}
                      value={r.replicate}
                      disabled={saving}
                      onChange={(e) => updateRow(idx, { replicate: e.target.value })}
                    />
                  </td>
                  <td>
                    <input
                      className="st-input"
                      value={r.reference_group}
                      disabled={saving}
                      onChange={(e) => updateRow(idx, { reference_group: e.target.value })}
                    />
                  </td>
                  <td className="st-rt-cell">{r.rt_span}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {err && (
          <div className="error-banner" style={{ marginTop: 10 }}>
            {err}
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
          <button type="button" className="btn-ghost" onClick={onClose} disabled={saving}>
            Cancel
          </button>
          <button type="button" className="btn-primary" onClick={handleSave} disabled={saving}>
            <Save size={13} />
            <span>{saving ? 'Saving...' : 'Save Changes'}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
