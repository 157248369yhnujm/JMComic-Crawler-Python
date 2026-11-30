import { api } from '../api/client';
import { getUnifiedBookmark } from '../stores/bookmarkStore';
import { getLibrarySnapshot } from '../stores/libraryStore';
import { getViewCache, setViewCache } from '../stores/viewCacheStore';
import type { LocalAlbum } from '../types/models';

export interface RandomNextContext {
  isStandalonePage: boolean;
  isLocal: boolean;
  currentAlbumId?: string;
  currentDir?: string;
  source?: string;
  folderId?: string;
}

export interface RandomNextTarget {
  href: string;
  title?: string;
}

const MAX_CANDIDATES = 8;
const PER_LOCAL_TIMEOUT_MS = 6_000;
const PER_ONLINE_TIMEOUT_MS = 10_000;
const TOTAL_TIMEOUT_MS = 24_000;
const LOCAL_LIST_CACHE_KEY = 'random:local-albums';
const LOCAL_LIST_CACHE_TTL_MS = 60_000;
const RANKING_CACHE_KEY = 'random:ranking:daily';
const RANKING_CACHE_TTL_MS = 120_000;

function pickShuffled<T>(items: T[], maxCount: number): T[] {
  const pool = [...items];
  const chosen: T[] = [];
  while (pool.length > 0 && chosen.length < maxCount) {
    const idx = Math.min(pool.length - 1, Math.floor(Math.random() * pool.length));
    chosen.push(pool.splice(idx, 1)[0]);
  }
  return chosen;
}

function createScopedTimeout(parentSignal: AbortSignal, timeoutMs: number) {
  const controller = new AbortController();
  const onParentAbort = () => controller.abort();
  if (parentSignal.aborted) {
    controller.abort();
  } else {
    parentSignal.addEventListener('abort', onParentAbort, { once: true });
  }
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  return {
    signal: controller.signal,
    dispose: () => {
      clearTimeout(timer);
      parentSignal.removeEventListener('abort', onParentAbort);
    },
  };
}

function predecodeImage(
  url: string,
  signal: AbortSignal,
  timeoutMs = PER_LOCAL_TIMEOUT_MS
): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }

    const img = new Image();
    img.decoding = 'async';
    let settled = false;

    const cleanup = () => {
      clearTimeout(timer);
      signal.removeEventListener('abort', onAbort);
      img.onload = null;
      img.onerror = null;
    };

    const fail = (err: Error) => {
      if (settled) return;
      settled = true;
      cleanup();
      img.removeAttribute('src');
      reject(err);
    };

    const succeed = () => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve();
    };

    const verifyAndDecode = () => {
      if (settled) return;
      if (typeof img.decode === 'function') {
        img
          .decode()
          .then(() => {
            if (img.naturalWidth > 0) succeed();
            else fail(new Error('Zero width image'));
          })
          .catch(() => fail(new Error('Decode failed')));
      } else if (img.naturalWidth > 0) {
        succeed();
      } else {
        fail(new Error('Invalid image'));
      }
    };

    const onAbort = () => fail(new DOMException('Aborted', 'AbortError'));
    signal.addEventListener('abort', onAbort, { once: true });

    const timer = setTimeout(() => fail(new Error('Image decode timeout')), timeoutMs);

    img.onload = verifyAndDecode;
    img.onerror = () => fail(new Error('Image load error'));
    img.src = url;

    if (img.complete && img.naturalWidth > 0) {
      verifyAndDecode();
    }
  });
}

async function resolveLocalCandidate(
  book: LocalAlbum,
  isStandalonePage: boolean,
  parentSignal: AbortSignal
): Promise<RandomNextTarget | null> {
  if (!book.local_available) return null;
  const scoped = createScopedTimeout(parentSignal, PER_LOCAL_TIMEOUT_MS);
  try {
    const useZip = Boolean(
      book.album_id && book.has_zip && (book.prefer_zip || !book.album_dir_effective)
    );

    if (useZip && book.album_id) {
      const zipInfo = await api.listZipImages(book.album_id, {
        signal: scoped.signal,
        timeout: PER_LOCAL_TIMEOUT_MS,
      });
      const chapters = Object.keys(zipInfo.chapters || {}).sort();
      if (chapters.length === 0) return null;

      const bm = getUnifiedBookmark({ albumId: book.album_id });
      const ch = bm?.chapter && zipInfo.chapters[bm.chapter] ? bm.chapter : chapters[0];
      const files = zipInfo.chapters[ch]?.files || [];
      if (files.length === 0) return null;

      const pg =
        bm && (!bm.chapter || bm.chapter === ch)
          ? Math.min(files.length - 1, Math.max(0, bm.curPg))
          : 0;
      const probeUrl = `/api/local/zip-image?album_id=${encodeURIComponent(book.album_id)}&file=${encodeURIComponent(files[pg])}`;
      await predecodeImage(probeUrl, scoped.signal, PER_LOCAL_TIMEOUT_MS);

      const qs = new URLSearchParams();
      qs.set('dir', `zip:${book.album_id}`);
      qs.set('chapter', ch);
      if (chapters.length > 1) qs.set('chapters', chapters.join(','));
      const prefix = isStandalonePage ? '/reader?' : '#reader?';
      return { href: prefix + qs.toString(), title: book.album_title || book.title };
    }

    const effDir = book.album_dir_effective || book.album_dir || '';
    const dirName = effDir
      ? effDir.split(/[\\/]/).filter(Boolean).pop() || ''
      : book.album_title || book.title || '';
    if (!dirName) return null;

    const prefixes = book.chapter_prefixes?.length ? book.chapter_prefixes : ['001'];
    const bm = getUnifiedBookmark({ albumId: book.album_id || null, dirName });
    const ch = bm?.chapter && prefixes.includes(bm.chapter) ? bm.chapter : prefixes[0];
    const dirInfo = await api.listDirImages(dirName, ch, {
      signal: scoped.signal,
      timeout: PER_LOCAL_TIMEOUT_MS,
    });
    const files = dirInfo.images || [];
    if (files.length === 0) return null;

    const pg =
      bm && (!bm.chapter || bm.chapter === ch)
        ? Math.min(files.length - 1, Math.max(0, bm.curPg))
        : 0;
    const probeUrl = `/api/local/dir-image?name=${encodeURIComponent(dirName)}&file=${encodeURIComponent(files[pg])}`;
    await predecodeImage(probeUrl, scoped.signal, PER_LOCAL_TIMEOUT_MS);

    const qs = new URLSearchParams();
    qs.set('dir', dirName);
    if (book.album_id) qs.set('aid', book.album_id);
    qs.set('chapter', ch);
    if (prefixes.length > 1) qs.set('chapters', prefixes.join(','));
    const prefix = isStandalonePage ? '/reader?' : '#reader?';
    return { href: prefix + qs.toString(), title: book.album_title || book.title };
  } finally {
    scoped.dispose();
  }
}

async function resolveOnlineCandidate(
  albumId: string,
  ctx: RandomNextContext,
  parentSignal: AbortSignal
): Promise<RandomNextTarget | null> {
  const scoped = createScopedTimeout(parentSignal, PER_ONLINE_TIMEOUT_MS);
  try {
    const detail = await api.getAlbum(albumId, {
      signal: scoped.signal,
      timeout: PER_ONLINE_TIMEOUT_MS,
    });
    const episodes = detail?.episode_list || [];
    if (episodes.length === 0) return null;

    const bm = getUnifiedBookmark({ albumId });
    const matchingEp = bm?.photoId
      ? episodes.find((e) => String(e.photo_id) === String(bm.photoId))
      : null;
    const targetEp = matchingEp || episodes[0];
    const photoId = String(targetEp.photo_id);

    const cfg = await api.getChapterConfig(albumId, photoId, {
      signal: scoped.signal,
      timeout: PER_ONLINE_TIMEOUT_MS,
    });
    const numPages = Number(cfg?.numPages || 0);
    if (numPages <= 0) return null;

    const pg =
      bm && (!bm.photoId || String(bm.photoId) === photoId)
        ? Math.min(numPages - 1, Math.max(0, bm.curPg))
        : 0;
    const probeUrl = `/api/local/image/${encodeURIComponent(albumId)}/${encodeURIComponent(photoId)}/${pg}`;
    await predecodeImage(probeUrl, scoped.signal, PER_ONLINE_TIMEOUT_MS);

    const qs = new URLSearchParams();
    qs.set('title', albumId);
    qs.set('volume', photoId);
    if (ctx.source) qs.set('source', ctx.source);
    if (ctx.folderId) qs.set('folder_id', ctx.folderId);
    const prefix = ctx.isStandalonePage ? '/reader?' : '#reader?';
    return { href: prefix + qs.toString(), title: detail.name || `JM${albumId}` };
  } finally {
    scoped.dispose();
  }
}

async function loadLocalAlbumPool(signal: AbortSignal): Promise<LocalAlbum[]> {
  // Reuse in-memory SPA library snapshot immediately to avoid re-downloading multi-MB JSON
  const snap = getLibrarySnapshot();
  if (snap.loadedOnce && snap.albums.length > 0) {
    return snap.albums;
  }
  const cached = getViewCache<LocalAlbum[]>(LOCAL_LIST_CACHE_KEY, LOCAL_LIST_CACHE_TTL_MS);
  if (cached && cached.length > 0) {
    return cached;
  }
  const res = await api.getLocalAlbums({ force: '0' }, { signal });
  const albums = Array.isArray(res?.albums) ? res.albums : [];
  if (albums.length > 0) {
    setViewCache(LOCAL_LIST_CACHE_KEY, albums);
  }
  return albums;
}

async function loadOnlineAlbumIds(
  ctx: RandomNextContext,
  signal: AbortSignal
): Promise<string[]> {
  let items: Array<{ album_id?: string }> = [];

  if (ctx.source === 'favorites') {
    const favData = await api.getFavorites(
      { folder_id: ctx.folderId || '0', page: 1 },
      { signal }
    );
    items = favData.items || [];
  } else {
    const cached = getViewCache<Array<{ album_id?: string }>>(
      RANKING_CACHE_KEY,
      RANKING_CACHE_TTL_MS
    );
    if (cached && cached.length > 0) {
      items = cached;
    } else {
      const dailyData = await api.getRanking('daily', 1, '0', { signal });
      items = dailyData.items || [];
      if (items.length === 0 && !signal.aborted) {
        const fallback = await api.getRanking('all_time', 1, '0', { signal });
        items = fallback.items || [];
      }
      if (items.length > 0) {
        setViewCache(RANKING_CACHE_KEY, items);
      }
    }
  }

  const seen = new Set<string>();
  const currentId = ctx.currentAlbumId ? String(ctx.currentAlbumId) : '';
  const uniqueIds: string[] = [];
  for (const item of items) {
    const aid = String(item.album_id || '');
    if (!aid || aid === currentId || seen.has(aid)) continue;
    seen.add(aid);
    uniqueIds.push(aid);
  }
  return uniqueIds;
}

export async function pickRandomReadableWork(
  ctx: RandomNextContext,
  callerSignal: AbortSignal
): Promise<RandomNextTarget | null> {
  const master = new AbortController();
  const totalTimer = setTimeout(() => master.abort(), TOTAL_TIMEOUT_MS);
  const onCallerAbort = () => master.abort();
  if (callerSignal.aborted) master.abort();
  else callerSignal.addEventListener('abort', onCallerAbort, { once: true });

  try {
    if (ctx.isLocal) {
      const albums = await loadLocalAlbumPool(master.signal);
      const currentAid = ctx.currentAlbumId ? String(ctx.currentAlbumId) : '';
      const currentDir = ctx.currentDir || '';

      const pool = albums.filter((b) => {
        if (!b.local_available) return false;
        if (currentAid && String(b.album_id) === currentAid) return false;
        if (currentDir === `zip:${b.album_id}`) return false;
        const rawDir = b.album_dir_effective || b.album_dir || '';
        const baseDir = rawDir ? rawDir.split(/[\\/]/).filter(Boolean).pop() : '';
        if (currentDir && (baseDir === currentDir || b.album_title === currentDir)) return false;
        return true;
      });

      const candidates = pickShuffled(pool, MAX_CANDIDATES);
      for (const candidate of candidates) {
        if (master.signal.aborted) break;
        try {
          const resolved = await resolveLocalCandidate(
            candidate,
            ctx.isStandalonePage,
            master.signal
          );
          if (resolved) return resolved;
        } catch {
          if (callerSignal.aborted) throw new DOMException('Aborted', 'AbortError');
        }
      }
      return null;
    }

    const uniqueIds = await loadOnlineAlbumIds(ctx, master.signal);
    const chosenIds = pickShuffled(uniqueIds, MAX_CANDIDATES);
    for (const aid of chosenIds) {
      if (master.signal.aborted) break;
      try {
        const resolved = await resolveOnlineCandidate(aid, ctx, master.signal);
        if (resolved) return resolved;
      } catch {
        if (callerSignal.aborted) throw new DOMException('Aborted', 'AbortError');
      }
    }
    return null;
  } finally {
    clearTimeout(totalTimer);
    callerSignal.removeEventListener('abort', onCallerAbort);
  }
}
