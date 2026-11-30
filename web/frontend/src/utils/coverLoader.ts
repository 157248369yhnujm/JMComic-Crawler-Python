import { api } from '../api/client';

type CoverListener = (url: string) => void;

type CoverKind = 'online' | 'local';
type CoverRequest = { listeners: Set<CoverListener>; revision: number; inFlight: boolean };

function makeBatch(kind: CoverKind, size: number, wait: number) {
  const cache = new Map<string, string>();
  const requests = new Map<string, CoverRequest>();
  let timer: ReturnType<typeof setTimeout> | null = null;

  function schedule() {
    if (!timer && [...requests.values()].some((request) => !request.inFlight)) {
      timer = setTimeout(flush, wait);
    }
  }

  async function flush() {
    timer = null;
    const entries = [...requests].filter(([, request]) => !request.inFlight).slice(0, size)
      .map(([id, request]) => {
        request.inFlight = true;
        return { id, request, revision: request.revision };
      });
    if (!entries.length) return;
    schedule();

    const ids = entries.map(({ id }) => id);
    let covers: Record<string, string | null> = {};
    try {
      const result = kind === 'local' ? await api.batchLocalCovers(ids) : await api.batchCovers(ids);
      covers = result?.covers || {};
    } catch {
      // Individual image requests remain available during a batch failure.
    }
    for (const { id, request, revision } of entries) {
      if (requests.get(id) !== request || request.revision !== revision) continue;
      requests.delete(id);
      const endpoint = kind === 'local' ? '/api/local/cover/' : '/api/cover-img/';
      const cover = covers[id];
      const url = cover || endpoint + encodeURIComponent(id);
      if (cover) cache.set(id, url);
      for (const notify of request.listeners) notify(url);
    }
  }

  return { cache, requests, schedule };
}

const batches = {
  online: makeBatch('online', 24, 22),
  local: makeBatch('local', 40, 18),
};

export function getCachedCoverUrl(id: string, kind: CoverKind): string | null {
  if (!id) return null;
  return batches.local.cache.get(id) || batches[kind].cache.get(id) || null;
}

export function requestCoverUrl(id: string, kind: CoverKind, listener: CoverListener): () => void {
  const cached = getCachedCoverUrl(id, kind);
  if (cached) {
    listener(cached);
    return () => {};
  }
  const batch = batches[kind];
  const request = batch.requests.get(id) ?? { listeners: new Set<CoverListener>(), revision: 0, inFlight: false };
  batch.requests.set(id, request);
  request.listeners.add(listener);
  batch.schedule();
  return () => {
    request.listeners.delete(listener);
    if (!request.inFlight && !request.listeners.size && batch.requests.get(id) === request) {
      batch.requests.delete(id);
    }
  };
}

export function invalidateLocalCoverCache(id: string) {
  for (const batch of Object.values(batches)) {
    batch.cache.delete(id);
    const request = batch.requests.get(id);
    if (request) {
      request.revision += 1;
      request.inFlight = false;
      batch.schedule();
    }
  }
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
