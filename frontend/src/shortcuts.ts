import { useSyncExternalStore } from 'react';
import { commandIds, defaults, type Bindings } from '../../electron/preferences';

export const mac = navigator.platform.startsWith('Mac');
export const original = defaults(mac);
let preferences = window.hxscope?.preferences ?? original;
const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
};

window.hxscope?.onPreferences?.(next => {
  preferences = next;
  document.documentElement.dataset.theme = next.theme;
  listeners.forEach(fn => fn());
});

export const getPreferences = () => preferences;
export const usePreferences = () => useSyncExternalStore(subscribe, getPreferences);

const symbols: Record<string, string> = {
  Control: mac ? '⌃' : 'Ctrl', Shift: mac ? '⇧' : 'Shift', Alt: mac ? '⌥' : 'Alt', Command: '⌘',
  Up: '↑', Down: '↓', Left: '←', Right: '→',
};
export function shortcut(keys: string) {
  return (mac ? keys.replace(/^Command\+(.+\+)([^+]+)$/, '$1Command+$2') : keys).split('+').map(k => symbols[k] ?? k).join(mac ? '' : '+');
}

export function keyCombo(e: KeyboardEvent) {
  const punctuation: Record<string, string> = { Comma: ',', Period: '.', Slash: '/' };
  const key = punctuation[e.code] ? punctuation[e.code] : e.code.startsWith('Digit') ? e.code.slice(5)
    : e.altKey && e.code.startsWith('Key') ? e.code.slice(3)
    : e.key.startsWith('Arrow') ? e.key.slice(5)
    : e.key.length === 1 ? e.key.toUpperCase() : e.key;
  return [e.metaKey && 'Command', e.ctrlKey && 'Control', e.altKey && 'Alt', e.shiftKey && 'Shift', key]
    .filter(Boolean).join('+');
}

export function matchKey(e: KeyboardEvent, keys: Bindings) {
  if (e.defaultPrevented || e.isComposing) return;
  const combo = keyCombo(e);
  return commandIds.find(id => keys[id] === combo);
}
