import { DropTarget } from './components/DropTarget';
import { getPreferences } from './shortcuts';
import { SettingsPanel } from './components/Settings';
import React from 'react';
import { flushSync } from 'react-dom';
import ReactDOM from 'react-dom/client';
import './styles.css';
import App from './App';
import { desktopSession, setDesktopSession } from './api';
import { ProjectPicker } from './components/Recent';
import { UpdateNotice } from './components/UpdateNotice';
import { Commands } from './components/Commands';
import { DesktopStart } from './components/Desktop';

const bridge = window.hxscope;
const root = ReactDOM.createRoot(document.getElementById('root')!);
import type { ProjectSummary } from './types';
let revision = 0;
let initialProject: ProjectSummary | undefined;

function render() {
  root.render(
    <React.StrictMode>
      {bridge && !desktopSession.target ? <DesktopStart key={revision} /> : <App key={revision} initialProject={initialProject} />}
      {bridge && <SettingsPanel key={'settings-' + revision}/>}
      {bridge && <DropTarget key={'drop-' + revision}/>}
      {bridge && <UpdateNotice/>}
      {bridge && <Commands key={'command-' + revision}/>}
      {bridge && <ProjectPicker key={'recent-' + revision}/>}
    </React.StrictMode>,
  );
}

if (bridge) {
  document.documentElement.classList.add('desktop-shell');
  document.documentElement.dataset.theme = getPreferences().theme;
  window.addEventListener('hxscope-opened', event => {
    initialProject = (event as CustomEvent<ProjectSummary>).detail;
    setDesktopSession({ ...desktopSession });
    revision++;
    flushSync(render);
  });
  bridge.onSession(session => {
    initialProject = session.summary as ProjectSummary | undefined;
    const next = ++revision;
    const update = () => {
      if (revision !== next) return;
      setDesktopSession(session);
      flushSync(render);
    };
    if (document.startViewTransition && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      document.startViewTransition(update);
    } else {
      update();
    }
  });
}
render();
