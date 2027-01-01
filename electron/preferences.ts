export const commands = {
  settings: ['Settings…', 'CmdOrCtrl+,'],
  shortcuts: ['Keyboard Shortcuts…', ''],
  palette: ['Command Palette…', 'CmdOrCtrl+Shift+P'],
  open: ['Open Project…', 'CmdOrCtrl+O'],
  recent: ['Open Recent…', 'Control+R'],
  new: ['New Project…', 'CmdOrCtrl+N'],
  window: ['New Window', 'CmdOrCtrl+Shift+N'],
  close: ['Close Workspace', 'CmdOrCtrl+W'],
  ssh: ['Connect to Host…', ''],
  demo: ['Explore the demo', ''],
  updates: ['Check for Updates…', ''],
  tasks: ['Background Tasks', ''],
  history: ['Edit History', ''],
  undo: ['Undo', 'CmdOrCtrl+Z'],
  redo: ['Redo', 'CmdOrCtrl+Shift+Z'],
  grid: ['Toggle Uptake Grid', 'G'],
  next: ['Next Peptide', 'J'],
  previous: ['Previous Peptide', 'K'],
  down: ['Next Peptide (alternate)', 'Down'],
  up: ['Previous Peptide (alternate)', 'Up'],
  left: ['Previous Spectrum', 'Left'],
  right: ['Next Spectrum', 'Right'],
  review: ['Mark Reviewed and Advance', 'V'],
  toggle: ['Toggle Reviewed', 'Shift+V'],
  row1: ['Measurement · High', '1'],
  row2: ['Measurement · Medium', '2'],
  row3: ['Measurement · Low', '3'],
  row0: ['Measurement · Rejected', '0'],
  peptide1: ['Peptide · High', 'Shift+1'],
  peptide2: ['Peptide · Medium', 'Shift+2'],
  peptide3: ['Peptide · Low', 'Shift+3'],
  peptide0: ['Peptide · Rejected', 'Shift+0'],
} as const;
export type Command = keyof typeof commands;
export const commandIds = Object.keys(commands) as Command[];
export type Bindings = Record<Command, string>;

export const fields = {
  ppmTolerance: ['Mass tolerance (ppm)', 10, 0.01],
  d2oFraction: ['D₂O saturation fraction', 0.9, 0.1, 1],
  ntermFastExchange: ['Fast-exchanging N-terminal residues', 1, 0, 4],
  refRtWindow: ['Reference RT half-width (min)', 1.5, 0.01],
  deutRtWindow: ['Deuterated RT half-width (min)', 0.75, 0.01],
  sshTimeout: ['Connection timeout (s)', 15, 1, 40],
  qcWorkers: ['QC worker processes', 4, 1, 32],
} as const;
export type Numeric = keyof typeof fields;
export const integerField = (id: Numeric) =>
  id === 'ntermFastExchange' || id === 'sshTimeout' || id === 'qcWorkers';
export const fits = { unimodal: 'Unimodal (EX2)', nnls: 'NNLS', bimodal: 'Bimodal (EX1)', centroid: 'Direct centroid' };

export type Preferences = Record<Numeric, number> & {
  theme: 'dark' | 'light';
  autoCheck: boolean;
  showAliases: boolean;
  fit: keyof typeof fits;
  keys: Bindings;
};

export type Patch = Partial<Omit<Preferences, 'keys'>> & { keys?: Partial<Bindings> };

export function defaults(mac: boolean): Preferences {
  return {
    theme: 'dark', autoCheck: true, showAliases: true, fit: 'unimodal',
    ...Object.fromEntries(Object.entries(fields).map(([id, field]) => [id, field[1]])) as Record<Numeric, number>,
    keys: Object.fromEntries(commandIds.map(id =>
      [id, commands[id][1].replace('CmdOrCtrl', mac ? 'Command' : 'Control')])) as Bindings,
  };
}

export function applyPreferences(current: Preferences, patch: Patch, mac: boolean): Preferences {
  const next = { ...current, ...patch, keys: { ...current.keys, ...patch.keys } };
  if (Object.keys(next).some(k => !Object.keys(current).includes(k)) ||
      !['dark', 'light'].includes(next.theme) || !Object.keys(fits).includes(next.fit) ||
      typeof next.autoCheck !== 'boolean' || typeof next.showAliases !== 'boolean') {
    throw new Error('Invalid settings.');
  }
  for (const id of Object.keys(fields) as Numeric[]) {
    const [label, , min, max] = fields[id];
    const value = next[id];
    if (!Number.isFinite(value) || value < min || (max !== undefined && value > max) ||
        (integerField(id) && !Number.isInteger(value))) {
      throw new Error('Invalid value for ' + label + '.');
    }
  }
  const used = new Set<string>();
  const primary = mac ? 'Command' : 'Control';
  const reserved = ['A', 'C', 'X', 'V', 'Q', 'M', 'H', '0', 'Shift+H', 'Shift+V'];
  if (mac) reserved.push('R');
  for (const [id, value] of Object.entries(next.keys)) {
    if (!Object.keys(commands).includes(id) || typeof value !== 'string') throw new Error('Invalid shortcut.');
    if (!value) continue;
    if (['settings', 'shortcuts', 'palette', 'open', 'recent', 'new', 'window', 'close', 'updates'].includes(id) &&
        !/^(Command\+|Control\+|F\d+$)/.test(value)) {
      throw new Error('Use a modifier or a function key for menu commands.');
    }
    if (!/^(Command\+)?(Control\+)?(Alt\+)?(Shift\+)?([A-Z0-9,./]|Up|Down|Left|Right|F[1-9]|F1[0-9])$/.test(value)
      || (!mac && value.includes('Command')) ||
      reserved.some(k => value === primary + '+' + k) ||
      (id !== 'undo' && value === primary + '+Z') || (id !== 'redo' && value === primary + '+Shift+Z')
      || ['Command+Control+F', 'F11'].includes(value)) throw new Error('Choose a different shortcut.');
    if (used.has(value)) throw new Error('Shortcut already in use.');
    used.add(value);
  }
  return next;
}
