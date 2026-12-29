import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowUp,
  Check,
  FileText,
  Folder,
  FolderOpen,
  X,
} from 'lucide-react';
import { browseServerDirectory, hostLabel } from '../api';
import {
  parentDir,
  rememberDirectory,
  rememberParentDirectory,
  resolveDefaultDirectory,
} from '../fileDialogMemory';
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
  const resolvedInitial = useRef<string | undefined>(
    initialDirectory?.trim() || resolveDefaultDirectory(),
  );
  const [data, setData] = useState<BrowseDirectoryResponse | null>(null);
  const [pathInput, setPathInput] = useState(resolvedInitial.current || '');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // Stabilize extension filters by value so parent re-renders with inline arrays
  // never reset the user's currently browsed directory.
  const extKey = extensions.join('\0');
  const extensionsRef = useRef<string[]>(extensions);
  extensionsRef.current = extensions;
  const reqSeqRef = useRef(0);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const loadDir = useCallback(
    async (dir?: string, opts?: { fallbackOnMissing?: boolean }) => {
      const seq = ++reqSeqRef.current;
      setLoading(true);
      setError(null);

      const extList = mode === 'directory' || mode === 'project' ? [] : extensionsRef.current;
      const attemptBrowse = (targetDir?: string | null) =>
        browseServerDirectory({
          directory: targetDir || null,
          extensions: extList,
        });

      try {
        let res: BrowseDirectoryResponse | null = null;
        if (opts?.fallbackOnMissing && dir) {
          let candidate: string | undefined = dir;
          for (let depth = 0; depth < 8 && candidate; depth++) {
            try {
              res = await attemptBrowse(candidate);
              break;
            } catch {
              const nextParent = parentDir(candidate);
              if (!nextParent || nextParent === candidate || nextParent === '/') break;
              candidate = nextParent;
            }
          }
          if (!res) {
            res = await attemptBrowse(null);
          }
        } else {
          res = await attemptBrowse(dir || null);
        }

        if (reqSeqRef.current !== seq) return;
        setData(res);
        const isProjectDir =
          mode === 'project' && res.files.some((f) => f.name === 'project.sqlite');
        if (mode !== 'files') {
          setSelected(new Set(isProjectDir ? [res.current_dir] : []));
        }
        setPathInput(res.current_dir);
        rememberDirectory(isProjectDir ? res.parent_dir || res.current_dir : res.current_dir);
      } catch (err) {
        if (reqSeqRef.current !== seq) return;
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (reqSeqRef.current === seq) setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [extKey, mode],
  );

  // Load initial directory only once on mount (or if mode/filter values change).
  useEffect(() => {
    void loadDir(resolvedInitial.current, { fallbackOnMissing: true });
  }, [loadDir]);

  // Escape closes only the file browser without dismissing any parent dialog.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, []);

  const toggleItem = (path: string) => {
    setSelected((prev) => {
      if (mode === 'files') {
        const next = new Set(prev);
        if (next.has(path)) next.delete(path);
        else next.add(path);
        return next;
      }
      return new Set([path]);
    });
  };

  const confirmPaths = (paths: string[]) => {
    if (paths.length === 0) return;
    if (mode === 'directory') {
      rememberDirectory(paths[0]);
    } else if (data?.current_dir) {
      rememberDirectory(data.current_dir);
    } else {
      rememberParentDirectory(paths[0]);
    }
    onSelect(paths);
  };

  const handleConfirm = () => {
    if (mode === 'directory' && data) {
      confirmPaths([selected.size > 0 ? Array.from(selected)[0] : data.current_dir]);
      return;
    }
    if (selected.size > 0) {
      confirmPaths(Array.from(selected));
    }
  };

  const allCurrentFilesSelected =
    mode === 'files' &&
    !!data &&
    data.files.length > 0 &&
    data.files.every((f) => selected.has(f.path));

  const toggleSelectAllFiles = () => {
    if (!data) return;
    setSelected((prev) => {
      const next = new Set(prev);
      if (allCurrentFilesSelected) {
        for (const f of data.files) next.delete(f.path);
      } else {
        for (const f of data.files) next.add(f.path);
      }
      return next;
    });
  };

  return (
    <div
      className="modal-backdrop"
      style={{ zIndex: 130 }}
      onClick={(e) => e.stopPropagation()}
      onMouseDown={(e) => e.stopPropagation()}
    >
      <div
        className="modal-box"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={{ width: 680, maxHeight: '82vh', padding: 0, gap: 0, overflow: 'hidden' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="wiz-hdr">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <FolderOpen size={15} />
            <span style={{ fontWeight: 700, fontSize: 13.5 }}>{title}{hostLabel && ' · ' + hostLabel}</span>
          </div>
          <button className="icon-close" onClick={onClose} type="button" aria-label="Close">
            <X size={15} />
          </button>
        </div>

        <form
          className="browser-nav"
          onSubmit={(e) => {
            e.preventDefault();
            void loadDir(pathInput);
          }}
        >
          <button
            type="button"
            className="btn-ghost"
            disabled={!data?.parent_dir}
            onClick={() => data?.parent_dir && void loadDir(data.parent_dir)}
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
            <button type="button" className="btn-ghost" onClick={toggleSelectAllFiles}>
              {allCurrentFilesSelected
                ? `Deselect (${data.files.length})`
                : `Select All (${data.files.length})`}
            </button>
          )}
        </form>

        {error && (
          <div style={{ padding: '8px 14px' }}>
            <div className="error-banner">{error}</div>
          </div>
        )}

        <div
          className="browser-list"
          onClick={(e) => {
            if (mode === 'directory' && e.target === e.currentTarget) {
              setSelected(new Set());
            }
          }}
        >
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
                        void loadDir(d.path);
                      }
                    }}
                    onDoubleClick={() => {
                      if (mode === 'project' && d.is_project) {
                        confirmPaths([d.path]);
                      } else if (mode === 'directory') {
                        void loadDir(d.path);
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
                            void loadDir(d.path);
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
                      onDoubleClick={() => mode === 'file' && confirmPaths([f.path])}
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
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flex: 1 }}>
            <span
              style={{
                fontSize: 11.5,
                color: 'var(--fg-muted)',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
              title={
                mode === 'directory'
                  ? selected.size > 0
                    ? Array.from(selected)[0]
                    : data?.current_dir || ''
                  : undefined
              }
            >
              {mode === 'directory'
                ? `Selected: ${selected.size > 0 ? Array.from(selected)[0] : data?.current_dir || ''}`
                : `${selected.size} item(s) selected`}
            </span>
            {mode === 'files' && selected.size > 0 && (
              <button
                type="button"
                className="mini-reset"
                onClick={() => setSelected(new Set())}
              >
                Clear
              </button>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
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
