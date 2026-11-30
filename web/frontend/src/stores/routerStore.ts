import { useSyncExternalStore } from 'react';

export type PageName =
  | 'home'
  | 'search'
  | 'ranking'
  | 'local'
  | 'local-detail'
  | 'favorites'
  | 'downloads'
  | 'settings'
  | 'album'
  | 'reader';

export interface ParsedRoute {
  rawHash: string;
  page: PageName;
  param: string;
  query: URLSearchParams;
  queryString: string;
}

const ROOT_PAGES = new Set<PageName>([
  'home',
  'search',
  'ranking',
  'local',
  'favorites',
  'downloads',
  'settings',
]);

export function parseHashRoute(hashStr: string): ParsedRoute {
  const clean = (hashStr || '').replace(/^#/, '');
  if (!clean) {
    return {
      rawHash: '#home',
      page: 'home',
      param: '',
      query: new URLSearchParams(),
      queryString: '',
    };
  }

  const qIdx = clean.indexOf('?');
  const pathPart = qIdx >= 0 ? clean.slice(0, qIdx) : clean;
  const queryString = qIdx >= 0 ? clean.slice(qIdx + 1) : '';
  const query = new URLSearchParams(queryString);

  if (pathPart.startsWith('album/')) {
    return {
      rawHash: '#' + clean,
      page: 'album',
      param: decodeURIComponent(pathPart.slice('album/'.length)),
      query,
      queryString,
    };
  }

  if (pathPart.startsWith('local/')) {
    return {
      rawHash: '#' + clean,
      page: 'local-detail',
      param: decodeURIComponent(pathPart.slice('local/'.length)),
      query,
      queryString,
    };
  }

  const normalized = pathPart as PageName;
  const knownPages: PageName[] = [
    'home',
    'search',
    'ranking',
    'local',
    'local-detail',
    'favorites',
    'downloads',
    'settings',
    'reader',
  ];

  const page: PageName = knownPages.includes(normalized) ? normalized : 'home';
  return {
    rawHash: '#' + clean,
    page,
    param: '',
    query,
    queryString,
  };
}

const scrollCache = new Map<string, number>();
let lastRootHash = '#home';

let currentRoute: ParsedRoute =
  typeof window !== 'undefined' ? parseHashRoute(window.location.hash) : parseHashRoute('#home');

if (ROOT_PAGES.has(currentRoute.page)) {
  lastRootHash = currentRoute.rawHash || `#${currentRoute.page}`;
}

const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

function handleLocationChange() {
  if (typeof window === 'undefined') return;
  const next = parseHashRoute(window.location.hash);
  const prev = currentRoute;

  if (prev.rawHash !== next.rawHash) {
    if (ROOT_PAGES.has(prev.page)) {
      scrollCache.set(prev.rawHash, window.scrollY || 0);
    }
    if (ROOT_PAGES.has(next.page)) {
      lastRootHash = next.rawHash;
    }
    currentRoute = next;
    emit();

    if (ROOT_PAGES.has(next.page)) {
      const savedY = scrollCache.get(next.rawHash);
      requestAnimationFrame(() => {
        window.scrollTo({ top: savedY ?? 0, behavior: 'instant' as ScrollBehavior });
      });
    } else if (next.page !== 'reader') {
      requestAnimationFrame(() => {
        window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior });
      });
    }
  }
}

if (typeof window !== 'undefined') {
  window.addEventListener('hashchange', handleLocationChange);
  window.addEventListener('popstate', handleLocationChange);
}

export function navigate(hash: string, options: { replace?: boolean; preserveScroll?: boolean } = {}) {
  if (typeof window === 'undefined') return;
  const target = hash.startsWith('#') ? hash : `#${hash}`;
  if (target === window.location.hash) return;

  if (ROOT_PAGES.has(currentRoute.page) && !options.preserveScroll) {
    scrollCache.set(currentRoute.rawHash, window.scrollY || 0);
  }

  const nextState = {
    ...(window.history.state || {}),
    parentHash:
      currentRoute.page !== 'reader'
        ? currentRoute.rawHash
        : window.history.state?.parentHash || lastRootHash,
  };

  if (options.replace) {
    window.history.replaceState(nextState, '', target);
  } else {
    window.history.pushState(nextState, '', target);
  }

  const next = parseHashRoute(target);
  if (ROOT_PAGES.has(next.page)) {
    lastRootHash = next.rawHash;
  }
  currentRoute = next;
  emit();

  if (!options.preserveScroll && next.page !== 'reader') {
    const savedY = ROOT_PAGES.has(next.page) ? scrollCache.get(next.rawHash) : 0;
    requestAnimationFrame(() => {
      window.scrollTo({ top: savedY ?? 0, behavior: 'instant' as ScrollBehavior });
    });
  }
}

export function navigateBackFromOverlay(fallbackHash?: string) {
  if (typeof window === 'undefined') return;
  const parentHash = window.history.state?.parentHash;
  if (parentHash && typeof parentHash === 'string' && !parentHash.startsWith('#reader')) {
    navigate(parentHash);
    return;
  }
  if (fallbackHash) {
    navigate(fallbackHash);
    return;
  }
  navigate(lastRootHash || '#home');
}

export function getLastRootHash(): string {
  return lastRootHash;
}

export function getRouteSnapshot(): ParsedRoute {
  return currentRoute;
}

export function subscribeRoute(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useRoute(): ParsedRoute {
  return useSyncExternalStore(subscribeRoute, getRouteSnapshot, getRouteSnapshot);
}
