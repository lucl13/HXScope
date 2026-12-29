import React, { useCallback, useEffect, useState } from 'react';
import {
  ArrowUp,
  Check,
  FileText,
  Folder,
  FolderOpen,
  X,
} from 'lucide-react';
import { browseServerDirectory, hostLabel } from '../api';
import type { BrowseDirectoryResponse } from '../types';

export type BrowserMode = 'file' | 'files' | 'directory' | 'project';

interface ServerFileBrowserProps {
  title: string;
  mode: BrowserMode;
  extensions?: string[];
  initialDirectory?: string;
  onSelect: (paths: string[]) => void;
  onClose: () => void;
}

const allExtensions: string[] = [];

export const ServerFileBrowser: React.FC<ServerFileBrowserProps> = ({
  title,
  mode,
  extensions = allExtensions,
  initialDirectory,
  onSelect,
  onClose,
}) => {
  const [data, setData] = useState<BrowseDirectoryResponse | null>(null);
  const [pathInput, setPathInput] = useState(initialDirectory || '');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const loadDir = useCallback(
    async (dir?: string) => {
      setLoading(true);
      setError(null);
      try {
        const res = await browseServerDirectory({
          directory: dir || null,
          extensions: mode === 'directory' || mode === 'project' ? [] : extensions,
        });
        setData(res);
        if (mode !== 'files') {
          const project = mode === 'project' && res.files.some(f => f.name === 'project.sqlite');
          setSelected(new Set(project ? [res.current_dir] : []));
        }
        setPathInput(res.current_dir);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoading(false);
      }
    },
    [extensions, mode],
  );

  useEffect(() => {
    loadDir(initialDirectory);
  }, [initialDirectory, loadDir]);

  const toggleItem = (path: string) => {
    setSelected((prev) => {
      const next = new Set(mode === 'files' ? prev : []);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const handleConfirm = () => {
    if (mode === 'directory' && data) {
      onSelect([selected.size > 0 ? Array.from(selected)[0] : data.current_dir]);
      return;
    }
    if (selected.size > 0) {
      onSelect(Array.from(selected));
    }
  };

  const selectAllFiles = () => {
    if (!data) return;
    setSelected(new Set(data.files.map((f) => f.path)));
  };

  return (
    <div className="modal-backdrop" style={{ zIndex: 130 }} onClick={onClose}>
      <div
        className="modal-box"
        style={{ width: 680, maxHeight: '82vh', padding: 0, gap: 0, overflow: 'hidden' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="wiz-hdr">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <FolderOpen size={15} />
            <span style={{ fontWeight: 700, fontSize: 13.5 }}>{title}{hostLabel && ' · ' + hostLabel}</span>
          </div>
          <button className="icon-close" onClick={onClose} type="button">
            <X size={15} />
          </button>
        </div>

        <form
          className="browser-nav"
          onSubmit={(e) => {
            e.preventDefault();
            loadDir(pathInput);
          }}
        >
          <button
            type="button"
            className="btn-ghost"
            disabled={!data?.parent_dir}
            onClick={() => data?.parent_dir && loadDir(data.parent_dir)}
            title="Parent directory"
          >
            <ArrowUp size={13} />
          </button>
          <input
            className="modal-input"
            style={{ flex: 1, padding: '5px 9px' }}
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
            placeholder="/path/to/directory"
          />
          <button type="submit" className="btn-ghost">
            Go
          </button>
          {mode === 'files' && data && data.files.length > 0 && (
            <button type="button" className="btn-ghost" onClick={selectAllFiles}>
              Select All ({data.files.length})
            </button>
          )}
        </form>

        {error && (
          <div style={{ padding: '8px 14px' }}>
            <div className="error-banner">{error}</div>
          </div>
        )}

        <div className="browser-list">
          {loading && <div className="browser-empty">Loading directory...</div>}
          {!loading && data && (
            <>
              {data.directories.map((d) => {
                const isSel = selected.has(d.path);
                return (
                  <div
                    key={d.path}
                    className={`browser-row${isSel ? ' selected' : ''}`}
                    onClick={() => {
                      if (mode === 'project' && d.is_project) {
                        toggleItem(d.path);
                      } else if (mode === 'directory') {
                        toggleItem(d.path);
                      } else {
                        loadDir(d.path);
                      }
                    }}
                    onDoubleClick={() => {
                      if (mode === 'project' && d.is_project) {
                        onSelect([d.path]);
                      } else {
                        loadDir(d.path);
                      }
                    }}
                  >
                    <div className="browser-row-main">
                      <Folder
                        size={14}
                        style={{ color: d.is_project ? 'var(--accent)' : 'var(--amber)' }}
                      />
                      <span className="browser-name">{d.name}</span>
                      {d.is_project && <span className="proj-tag">.hdxproj</span>}
                    </div>
                    <div className="browser-row-right">
                      {(mode === 'directory' || (mode === 'project' && d.is_project)) && isSel && (
                        <Check size={14} style={{ color: 'var(--accent)' }} />
                      )}
                      {mode === 'directory' && (
                        <button
                          type="button"
                          className="mini-reset"
                          onClick={(e) => {
                            e.stopPropagation();
                            loadDir(d.path);
                          }}
                        >
                          Open
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}

              {(mode === 'file' || mode === 'files') &&
                data.files.map((f) => {
                  const isSel = selected.has(f.path);
                  return (
                    <div
                      key={f.path}
                      className={`browser-row${isSel ? ' selected' : ''}`}
                      onClick={() => toggleItem(f.path)}
                      onDoubleClick={() => mode === 'file' && onSelect([f.path])}
                    >
                      <div className="browser-row-main">
                        {f.is_bundle ? (
                          <Folder size={14} style={{ color: 'var(--accent)' }} />
                        ) : (
                          <FileText size={14} style={{ color: 'var(--fg-muted)' }} />
                        )}
                        <span className="browser-name">{f.name}</span>
                        {f.format_label && <span className="proj-tag">{f.format_label}</span>}
                      </div>
                      <div className="browser-row-right">
                        <span className="browser-size">{f.size_mb.toFixed(1)} MB</span>
                        {isSel && <Check size={14} style={{ color: 'var(--accent)' }} />}
                      </div>
                    </div>
                  );
                })}

              {data.directories.length === 0 && data.files.length === 0 && (
                <div className="browser-empty">No matching files or folders here.</div>
              )}
            </>
          )}
        </div>

        <div className="wiz-ftr">
          <span style={{ fontSize: 11.5, color: 'var(--fg-muted)' }}>
            {mode === 'directory'
              ? `Selected: ${selected.size > 0 ? Array.from(selected)[0] : data?.current_dir || ''}`
              : `${selected.size} item(s) selected`}
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn-ghost" onClick={onClose}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={loading || !!error || !data || (mode !== 'directory' && selected.size === 0)}
              onClick={handleConfirm}
            >
              {mode === 'directory' ? 'Use Directory' : 'Select'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
