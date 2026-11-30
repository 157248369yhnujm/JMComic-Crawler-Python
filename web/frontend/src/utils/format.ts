export function formatNumber(val: number | string | null | undefined): string {
  if (val === null || val === undefined || val === '') return '0';
  if (typeof val === 'string') {
    const trimmed = val.trim();
    if (!/^\d+(\.\d+)?$/.test(trimmed)) return trimmed;
    const n = Number(trimmed);
    return Number.isFinite(n) ? n.toLocaleString('en-US') : trimmed;
  }
  return Number.isFinite(val) ? val.toLocaleString('en-US') : '0';
}

export function formatCompactNumber(val: number | string | null | undefined): string {
  if (val === null || val === undefined || val === '') return '';
  const raw = String(val).trim();
  if (!/^\d+$/.test(raw)) return raw;
  const n = Number(raw);
  if (n >= 100_000) return `${(n / 10_000).toFixed(1)}万`;
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return n.toLocaleString('en-US');
}

export function formatStorageSize(bytes: number | null | undefined, mbFallback?: number): string {
  const b = typeof bytes === 'number' && bytes > 0 ? bytes : (mbFallback || 0) * 1024 * 1024;
  if (!b || b <= 0) return '0 MB';
  const gb = b / (1024 * 1024 * 1024);
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  const mb = b / (1024 * 1024);
  if (mb >= 10) return `${mb.toFixed(1)} MB`;
  if (mb >= 0.1) return `${mb.toFixed(2)} MB`;
  return `${Math.max(1, Math.round(b / 1024))} KB`;
}

export function formatArchivalDate(epochSeconds: number | null | undefined): string {
  if (!epochSeconds || !Number.isFinite(epochSeconds)) return '—';
  const d = new Date(epochSeconds * 1000);
  if (Number.isNaN(d.getTime())) return '—';
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export function formatRelativeTime(epochSeconds: number | null | undefined): string {
  if (!epochSeconds || !Number.isFinite(epochSeconds)) return '';
  const diffSec = Math.max(0, Math.floor(Date.now() / 1000 - epochSeconds));
  if (diffSec < 60) return '刚刚';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
  if (diffSec < 86400 * 30) return `${Math.floor(diffSec / 86400)} 天前`;
  return formatArchivalDate(epochSeconds);
}

export function formatTodayColophon(now = new Date()): string {
  const weekdays = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
  const month = now.getMonth() + 1;
  const day = now.getDate();
  return `${month}月${day}日 · ${weekdays[now.getDay()]}`;
}

export function formatElapsed(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return '0.0s';
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const rounded = Math.round(seconds);
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  return `${mins}m ${String(secs).padStart(2, '0')}s`;
}

export function formatChapterLabel(
  indexZeroBased: number,
  episode: { sort?: string | number; title?: string }
): string {
  const num = Number(episode.sort) || indexZeroBased + 1;
  const rawTitle = (episode.title || '').trim();
  if (!rawTitle || rawTitle === String(num) || rawTitle === `第${num}話` || rawTitle === `第${num}话`) {
    return `第 ${num} 章`;
  }
  return `第 ${num} 章 · ${rawTitle}`;
}

export function localBookKey(book: {
  album_id?: string;
  has_zip?: boolean;
  album_dir?: string;
  album_title?: string;
  title?: string;
}): string {
  if (book.album_id) return String(book.album_id);
  const dirName = book.album_dir ? book.album_dir.split(/[\\/]/).filter(Boolean).pop() : '';
  return dirName || book.album_title || book.title || '';
}

export function localReaderHref(
  book: {
    album_id?: string;
    has_zip?: boolean;
    prefer_zip?: boolean;
    album_dir?: string;
    album_dir_effective?: string;
    album_title?: string;
    title?: string;
    chapter_prefixes?: string[];
  },
  chapterOverride?: string
): string {
  const prefixes =
    book.chapter_prefixes && book.chapter_prefixes.length > 0 ? book.chapter_prefixes : ['001'];
  const chapter = chapterOverride && prefixes.includes(chapterOverride) ? chapterOverride : prefixes[0];
  const useZip = Boolean(
    book.album_id &&
      book.has_zip &&
      (book.prefer_zip || !book.album_dir_effective)
  );
  const qs = new URLSearchParams();
  if (book.album_id && book.has_zip && book.album_dir_effective) {
    qs.set('hybrid', '1');
    qs.set('aid', book.album_id);
  }
  if (useZip) {
    qs.set('dir', `zip:${book.album_id}`);
  } else {
    const effDir = book.album_dir_effective || book.album_dir || '';
    const dirName = effDir
      ? effDir.split(/[\\/]/).filter(Boolean).pop() || ''
      : book.album_title || book.title || '';
    qs.set('dir', dirName);
    if (book.album_id) qs.set('aid', String(book.album_id));
  }
  qs.set('chapter', chapter);
  if (prefixes.length > 0) {
    qs.set('chapters', prefixes.join(','));
  }
  return `#reader?${qs.toString()}`;
}
