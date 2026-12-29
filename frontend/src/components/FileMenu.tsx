import React, { useEffect, useRef, useState } from 'react';
import {
  ChevronDown,
  Download,
  FilePlus2,
  FileText,
  FolderOpen,
  History,
  LogOut,
  PlusSquare,
  SlidersHorizontal,
} from 'lucide-react';
import { shortcut, usePreferences } from '../shortcuts';

interface FileMenuProps {
  projectLoaded: boolean;
  desktop: boolean;
  websiteDemo?: boolean;
  onNew: () => void;
  onOpen: () => void;
  onRecent: () => void;
  onLoadHxms: () => void;
  onProjectSettings: () => void;
  onExport: () => void;
  onNewWindow?: () => void;
  onCloseWorkspace?: () => void;
}

export const FileMenu: React.FC<FileMenuProps> = ({
  projectLoaded,
  desktop,
  websiteDemo = false,
  onNew,
  onOpen,
  onRecent,
  onLoadHxms,
  onProjectSettings,
  onExport,
  onNewWindow,
  onCloseWorkspace,
}) => {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const { keys } = usePreferences();

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
      }
    };
    const onBlur = () => setOpen(false);
    window.addEventListener('mousedown', onPointerDown, true);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('mousedown', onPointerDown, true);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('blur', onBlur);
    };
  }, [open]);

  const run = (fn?: () => void) => {
    setOpen(false);
    fn?.();
  };

  return (
    <div className="vsc-menu-wrap" ref={rootRef}>
      <button
        type="button"
        className={`vsc-menu-trigger${open ? ' open' : ''}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span>File</span>
        <ChevronDown size={11} />
      </button>

      {open && (
        <div className="vsc-menu-pop" role="menu" aria-label="File menu">
          <button
            type="button"
            className="vsc-menu-item"
            role="menuitem"
            disabled={websiteDemo}
            title={websiteDemo ? 'Use the installed app to import your own data' : undefined}
            onClick={() => run(onNew)}
          >
            <FilePlus2 size={13} />
            <span className="vsc-menu-lbl">New Project…</span>
            {desktop && <kbd className="vsc-menu-kbd">{shortcut(keys.new)}</kbd>}
          </button>

          <button
            type="button"
            className="vsc-menu-item"
            role="menuitem"
            disabled={websiteDemo}
            title={websiteDemo ? 'The website demo uses an isolated example project' : undefined}
            onClick={() => run(onOpen)}
          >
            <FolderOpen size={13} />
            <span className="vsc-menu-lbl">Open Project…</span>
            {desktop && <kbd className="vsc-menu-kbd">{shortcut(keys.open)}</kbd>}
          </button>

          {desktop && (
            <button
              type="button"
              className="vsc-menu-item"
              role="menuitem"
              onClick={() => run(onRecent)}
            >
              <History size={13} />
              <span className="vsc-menu-lbl">Open Recent…</span>
              <kbd className="vsc-menu-kbd">{shortcut(keys.recent)}</kbd>
            </button>
          )}

          <button
            type="button"
            className="vsc-menu-item"
            role="menuitem"
            disabled={websiteDemo}
            title={websiteDemo ? 'Use the installed app to load your own HXMS files' : undefined}
            onClick={() => run(onLoadHxms)}
          >
            <FileText size={13} />
            <span className="vsc-menu-lbl">Load .hxms File…</span>
          </button>

          <div className="vsc-menu-sep" role="separator" />

          <button
            type="button"
            className="vsc-menu-item"
            role="menuitem"
            disabled={!projectLoaded}
            onClick={() => run(onProjectSettings)}
          >
            <SlidersHorizontal size={13} />
            <span className="vsc-menu-lbl">Project Settings…</span>
          </button>

          <button
            type="button"
            className="vsc-menu-item"
            role="menuitem"
            disabled={!projectLoaded}
            onClick={() => run(onExport)}
          >
            <Download size={13} />
            <span className="vsc-menu-lbl">Export HXMS / CSV…</span>
          </button>

          {desktop && (
            <>
              <div className="vsc-menu-sep" role="separator" />
              {onNewWindow && (
                <button
                  type="button"
                  className="vsc-menu-item"
                  role="menuitem"
                  onClick={() => run(onNewWindow)}
                >
                  <PlusSquare size={13} />
                  <span className="vsc-menu-lbl">New Window</span>
                  <kbd className="vsc-menu-kbd">{shortcut(keys.window)}</kbd>
                </button>
              )}
              {onCloseWorkspace && (
                <button
                  type="button"
                  className="vsc-menu-item"
                  role="menuitem"
                  onClick={() => run(onCloseWorkspace)}
                >
                  <LogOut size={13} />
                  <span className="vsc-menu-lbl">Close Workspace</span>
                  <kbd className="vsc-menu-kbd">{shortcut(keys.close)}</kbd>
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
};
