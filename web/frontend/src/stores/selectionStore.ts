import { useSyncExternalStore } from 'react';
import type { BatchDownloadMetaItem } from '../types/models';

export type SelectionScope = 'online' | 'local';

export interface SelectionSnapshot {
  onlineBatchMode: boolean;
  localBatchMode: boolean;
  onlineScopeKey: string;
  onlineIds: Set<string>;
  onlineMeta: Map<string, BatchDownloadMetaItem>;
  localKeys: Set<string>;
  dedupSimilar: boolean;
}

let state: SelectionSnapshot = {
  onlineBatchMode: false,
  localBatchMode: false,
  onlineScopeKey: '',
  onlineIds: new Set(),
  onlineMeta: new Map(),
  localKeys: new Set(),
  dedupSimilar: false,
};

let lastClickedOnlineId: string | null = null;
let lastClickedLocalKey: string | null = null;

const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function setBatchMode(scope: SelectionScope, active: boolean) {
  const key = scope === 'local' ? 'localBatchMode' : 'onlineBatchMode';
  if (state[key] === active) return;
  state = { ...state, [key]: active };
  emit();
}

export function setDedupSimilar(enabled: boolean) {
  state = { ...state, dedupSimilar: enabled };
  emit();
}

/**
 * Ensures online selections don't silently leak across unrelated online sections
 * (e.g., selecting items on #search and then navigating to #favorites).
 */
export function syncOnlineSelectionScope(scopeKey: string) {
  if (state.onlineScopeKey === scopeKey) return;
  lastClickedOnlineId = null;
  state = {
    ...state, onlineScopeKey: scopeKey, onlineBatchMode: false,
    onlineIds: new Set(), onlineMeta: new Map(),
  };
  emit();
}

export function toggleOnlineSelect(
  id: string,
  meta?: BatchDownloadMetaItem,
  options: { shiftKey?: boolean; orderedIds?: string[]; orderedMeta?: Map<string, BatchDownloadMetaItem> } = {}
) {
  const nextIds = new Set(state.onlineIds);
  const nextMeta = new Map(state.onlineMeta);
  const shouldSelect = !nextIds.has(id);

  if (options.shiftKey && lastClickedOnlineId && options.orderedIds) {
    const a = options.orderedIds.indexOf(lastClickedOnlineId);
    const b = options.orderedIds.indexOf(id);
    if (a >= 0 && b >= 0) {
      const [start, end] = a < b ? [a, b] : [b, a];
      for (let i = start; i <= end; i++) {
        const targetId = options.orderedIds[i];
        if (shouldSelect) {
          nextIds.add(targetId);
          const m = options.orderedMeta?.get(targetId);
          if (m) nextMeta.set(targetId, m);
        } else {
          nextIds.delete(targetId);
        }
      }
      lastClickedOnlineId = id;
      state = { ...state, onlineIds: nextIds, onlineMeta: nextMeta };
      emit();
      return;
    }
  }

  if (shouldSelect) {
    nextIds.add(id);
    if (meta) nextMeta.set(id, meta);
  } else {
    nextIds.delete(id);
  }
  lastClickedOnlineId = id;
  state = { ...state, onlineIds: nextIds, onlineMeta: nextMeta };
  emit();
}

export function addManyOnlineSelect(items: BatchDownloadMetaItem[]) {
  const nextIds = new Set(state.onlineIds);
  const nextMeta = new Map(state.onlineMeta);
  for (const item of items) {
    if (!item.id) continue;
    nextIds.add(String(item.id));
    nextMeta.set(String(item.id), item);
  }
  state = { ...state, onlineIds: nextIds, onlineMeta: nextMeta };
  emit();
}

export function clearOnlineSelection() {
  lastClickedOnlineId = null;
  if (state.onlineIds.size === 0 && !state.onlineBatchMode) return;
  state = {
    ...state,
    onlineBatchMode: false,
    onlineIds: new Set(),
    onlineMeta: new Map(),
  };
  emit();
}

export function toggleLocalSelect(
  key: string,
  options: { shiftKey?: boolean; orderedKeys?: string[] } = {}
) {
  const nextKeys = new Set(state.localKeys);
  const shouldSelect = !nextKeys.has(key);

  if (options.shiftKey && lastClickedLocalKey && options.orderedKeys) {
    const a = options.orderedKeys.indexOf(lastClickedLocalKey);
    const b = options.orderedKeys.indexOf(key);
    if (a >= 0 && b >= 0) {
      const [start, end] = a < b ? [a, b] : [b, a];
      for (let i = start; i <= end; i++) {
        const k = options.orderedKeys[i];
        if (shouldSelect) nextKeys.add(k);
        else nextKeys.delete(k);
      }
      lastClickedLocalKey = key;
      state = { ...state, localKeys: nextKeys };
      emit();
      return;
    }
  }

  if (shouldSelect) nextKeys.add(key);
  else nextKeys.delete(key);
  lastClickedLocalKey = key;
  state = { ...state, localKeys: nextKeys };
  emit();
}

export function selectManyLocalKeys(keys: string[]) {
  const nextKeys = new Set(state.localKeys);
  for (const k of keys) {
    if (k) nextKeys.add(k);
  }
  state = { ...state, localKeys: nextKeys };
  emit();
}

export function clearLocalSelection() {
  lastClickedLocalKey = null;
  if (state.localKeys.size === 0 && !state.localBatchMode) return;
  state = {
    ...state,
    localBatchMode: false,
    localKeys: new Set(),
  };
  emit();
}

export function pruneLocalSelection(validKeys: ReadonlySet<string>) {
  if (lastClickedLocalKey && !validKeys.has(lastClickedLocalKey)) lastClickedLocalKey = null;
  const localKeys = new Set([...state.localKeys].filter((key) => validKeys.has(key)));
  if (localKeys.size === state.localKeys.size) return;
  state = { ...state, localKeys };
  emit();
}

export function subscribeSelection(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getSelectionSnapshot(): SelectionSnapshot {
  return state;
}

export function useSelection(): SelectionSnapshot {
  return useSyncExternalStore(subscribeSelection, getSelectionSnapshot, getSelectionSnapshot);
}
