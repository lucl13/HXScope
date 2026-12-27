const isMac = navigator.platform.startsWith('Mac');

export function shortcut(keys: string) {
  return isMac ? keys : keys.replace('⇧⌘', 'Ctrl+Shift+').replace('⌘', 'Ctrl+').replace('⌃', 'Ctrl+');
}

export function commandKey(event: KeyboardEvent) {
  return isMac ? event.metaKey : event.ctrlKey;
}
