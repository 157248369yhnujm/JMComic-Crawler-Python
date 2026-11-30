import { api } from '../api/client';

type CoverListener = (url: string) => void;

const onlineCoverCache = new Map<string, string>();
const localCoverCache = new Map<string, string>();

const pendingOnline = new Map<string, Set<CoverListener>>();
const pendingLocal = new Map<string, Set<CoverListener>>();

let onlineFlushTimer: ReturnType<typeof setTimeout> | null = null;
let localFlushTimer: ReturnType<typeof setTimeout> | null = null;

function flushOnlineBatch() {
  onlineFlushTimer = null;
  if (pendingOnline.size === 0) return;

  const entries = Array.from(pendingOnline.entries()).slice(0, 24);
  for (const [id] of entries) {
    pendingOnline.delete(id);
  }
  if (pendingOnline.size > 0) {
    onlineFlushTimer = setTimeout(flushOnlineBatch, 28);
  }

  const ids = entries.map(([id]) => id);
  api
    .batchCovers(ids)
    .then((res) => {
      const covers = res?.covers || {};
      for (const [id, listeners] of entries) {
        const url = covers[id] || `/api/cover-img/${encodeURIComponent(id)}`;
        onlineCoverCache.set(id, url);
        for (const fn of listeners) fn(url);
      }
    })
    .catch(() => {
      for (const [id, listeners] of entries) {
        const fallback = `/api/cover-img/${encodeURIComponent(id)}`;
        onlineCoverCache.set(id, fallback);
        for (const fn of listeners) fn(fallback);
      }
    });
}

function flushLocalBatch() {
  localFlushTimer = null;
  if (pendingLocal.size === 0) return;

  const entries = Array.from(pendingLocal.entries()).slice(0, 40);
  for (const [id] of entries) {
    pendingLocal.delete(id);
  }
  if (pendingLocal.size > 0) {
    localFlushTimer = setTimeout(flushLocalBatch, 24);
  }

  const ids = entries.map(([id]) => id);
  api
    .batchLocalCovers(ids)
    .then((res) => {
      const covers = res?.covers || {};
      for (const [id, listeners] of entries) {
        const url = covers[id] || `/api/local/cover/${encodeURIComponent(id)}`;
        localCoverCache.set(id, url);
        for (const fn of listeners) fn(url);
      }
    })
    .catch(() => {
      for (const [id, listeners] of entries) {
        const fallback = `/api/local/cover/${encodeURIComponent(id)}`;
        localCoverCache.set(id, fallback);
        for (const fn of listeners) fn(fallback);
      }
    });
}

export function getCachedCoverUrl(id: string, kind: 'online' | 'local'): string | null {
  if (!id) return null;
  if (kind === 'local') {
    return localCoverCache.get(id) || null;
  }
  return localCoverCache.get(id) || onlineCoverCache.get(id) || null;
}

export function requestCoverUrl(
  id: string,
  kind: 'online' | 'local',
  listener: CoverListener
): () => void {
  const cached = getCachedCoverUrl(id, kind);
  if (cached) {
    listener(cached);
    return () => {};
  }

  const bucket = kind === 'local' ? pendingLocal : pendingOnline;
  let set = bucket.get(id);
  if (!set) {
    set = new Set();
    bucket.set(id, set);
  }
  set.add(listener);

  if (kind === 'local') {
    if (!localFlushTimer) localFlushTimer = setTimeout(flushLocalBatch, 18);
  } else {
    if (!onlineFlushTimer) onlineFlushTimer = setTimeout(flushOnlineBatch, 22);
  }

  return () => {
    const s = bucket.get(id);
    if (s) {
      s.delete(listener);
      if (s.size === 0) bucket.delete(id);
    }
  };
}

let sharedObserver: IntersectionObserver | null = null;
const observedCallbacks = new WeakMap<Element, () => void>();

function ensureObserver(): IntersectionObserver | null {
  if (typeof IntersectionObserver === 'undefined') return null;
  if (!sharedObserver) {
    sharedObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            const cb = observedCallbacks.get(entry.target);
            if (cb) {
              observedCallbacks.delete(entry.target);
              sharedObserver?.unobserve(entry.target);
              cb();
            }
          }
        }
      },
      { rootMargin: '320px 0px' }
    );
  }
  return sharedObserver;
}

export function observeViewportOnce(element: Element, onVisible: () => void): () => void {
  const obs = ensureObserver();
  if (!obs) {
    onVisible();
    return () => {};
  }
  observedCallbacks.set(element, onVisible);
  obs.observe(element);
  return () => {
    observedCallbacks.delete(element);
    obs.unobserve(element);
  };
}
