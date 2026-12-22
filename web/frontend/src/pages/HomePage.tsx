import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Download,
  Flame,
  Library,
  Shuffle,
  Sparkles,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import { FolioCard } from '../components/FolioCard';
import { OnlineBatchBar } from '../components/OnlineBatchBar';
import {
  getUnifiedBookmark,
  readRecentReadings,
  useBookmarkVersion,
} from '../stores/bookmarkStore';
import { useLibrary } from '../stores/libraryStore';
import { navigate } from '../stores/routerStore';
import {
  syncOnlineSelectionScope,
  toggleOnlineSelect,
  useSelection,
} from '../stores/selectionStore';
import { showToast } from '../stores/toastStore';
import { refreshDownloads, useTransfers } from '../stores/transferStore';
import { getViewCache, invalidateViewCache, setViewCache } from '../stores/viewCacheStore';
import type { SearchItem } from '../types/models';
import {
  formatNumber,
  formatStorageSize,
  formatTodayColophon,
  localBookKey,
  localReaderHref,
} from '../utils/format';
import { dispatchQueueTokens } from '../utils/queueParser';

interface EditionSlide {
  id: string;
  isResume?: boolean;
  kicker: string;
  title: string;
  subtitle: string;
  caption: string;
  image: string;
  readHref: string;
  ctaLabel: string;
}

const COAST_SLIDES: EditionSlide[] = [
  {
    id: 'coast-1',
    kicker: '书房特刊 · MONOGRAPH NO. 01',
    title: '海岸来信',
    subtitle: 'Letters from the Coast',
    caption: '沿着盛夏的海岸铁道，一封没有署名的明信片搭上了慢车。',
    image: '/static/art/coast-1.webp',
    readHref: '#reader?edition=coast',
    ctaLabel: '翻开短篇',
  },
  {
    id: 'coast-2',
    kicker: '书房特刊 · PLATE II',
    title: '潮汐站台',
    subtitle: 'Platform by the Tide',
    caption: '海风翻动时刻表，午后三点的光影停在无人检票口。',
    image: '/static/art/coast-2.webp',
    readHref: '#reader?edition=coast',
    ctaLabel: '翻开短篇',
  },
  {
    id: 'coast-3',
    kicker: '书房特刊 · PLATE III',
    title: '远帆余晖',
    subtitle: 'Dusk Over the Harbor',
    caption: '在纸页与墨色交汇处，留存一段静谧无言的阅读时光。',
    image: '/static/art/coast-3.webp',
    readHref: '#reader?edition=coast',
    ctaLabel: '翻开短篇',
  },
];

const PULSE_TABS: Array<{ key: string; label: string }> = [
  { key: 'latest', label: '最新上传' },
  { key: 'daily', label: '今日热榜' },
  { key: 'weekly', label: '本周精选' },
  { key: 'monthly', label: '月度人气' },
  { key: 'most_liked', label: '最多喜欢' },
  { key: 'all_time', label: '殿堂总榜' },
];

export const HomePage: React.FC = () => {
  const library = useLibrary();
  const transfers = useTransfers();
  const selection = useSelection();
  const bmVersion = useBookmarkVersion();

  const [slideIdx, setSlideIdx] = useState(0);
  const [quickIdText, setQuickIdText] = useState('');
  const [quickSubmitting, setQuickSubmitting] = useState(false);

  const [pulseRetryTick, setPulseRetryTick] = useState(0);
  const [pulseTab, setPulseTab] = useState('latest');
  const [pulseItems, setPulseItems] = useState<SearchItem[]>(
    () => getViewCache<SearchItem[]>('home:pulse:latest') || []
  );
  const [pulseLoading, setPulseLoading] = useState(() => !getViewCache('home:pulse:latest'));
  const [pulseError, setPulseError] = useState<string | null>(null);

  const deskRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    document.title = '阅览室 · JM Reader';
    syncOnlineSelectionScope('home');
  }, []);

  // Load curated ranking pulse tab with AbortController
  useEffect(() => {
    const cacheKey = `home:pulse:${pulseTab}`;
    const cached = getViewCache<SearchItem[]>(cacheKey);
    if (cached) {
      setPulseItems(cached);
      setPulseLoading(false);
      setPulseError(null);
      return;
    }

    const controller = new AbortController();
    setPulseLoading(true);
    setPulseError(null);

    api
      .getRanking(pulseTab, 1, '0', { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        const items = (res.items || []).slice(0, 12);
        setViewCache(cacheKey, items);
        setPulseItems(items);
        setPulseLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted || (err instanceof ApiError && err.code === 'ABORTED')) {
          return;
        }
        setPulseError(err instanceof Error ? err.message : '加载榜单失败');
        setPulseLoading(false);
      });

    return () => controller.abort();
  }, [pulseTab, pulseRetryTick]);

  const recentEntries = useMemo(() => {
    void bmVersion;
    const raw = readRecentReadings();
    // Filter out deleted local books if library has already loaded
    if (!library.loadedOnce) return raw;
    return raw.filter((entry) => {
      if (!entry.dir) return true;
      if (entry.dir.startsWith('zip:')) {
        const aid = entry.dir.slice(4);
        return library.ownedIds.has(aid);
      }
      return library.albums.some((book) => {
        if (!book.local_available || !book.album_dir_effective) return false;
        const base = book.album_dir_effective.split(/[\\/]/).filter(Boolean).pop();
        return base === entry.dir;
      });
    });
  }, [bmVersion, library.loadedOnce, library.ownedIds, library.albums]);

  const resumeEntry = useMemo(
    () => recentEntries.find((e) => e.id !== 'edition:coast' && e.key !== 'edition:coast') || null,
    [recentEntries]
  );

  const slides = useMemo<EditionSlide[]>(() => {
    if (!resumeEntry) return COAST_SLIDES;
    const resumeSlide: EditionSlide = {
      id: `resume-${resumeEntry.key}`,
      isResume: true,
      kicker: '继续阅读 · BOOKMARK RESUME',
      title: resumeEntry.title,
      subtitle: resumeEntry.subtitle || (resumeEntry.aid ? `JM · ${resumeEntry.aid}` : '书签续读'),
      caption: `上次停留于 第 ${resumeEntry.curPg + 1} 页${
        resumeEntry.totalPg > 1 ? ` / 共 ${resumeEntry.totalPg} 页` : ''
      }，点击即刻展开原页。`,
      image: resumeEntry.cover || '/static/art/coast-1.webp',
      readHref: resumeEntry.href,
      ctaLabel: '接着读',
    };
    return [resumeSlide, ...COAST_SLIDES];
  }, [resumeEntry]);

  const safeSlideIdx = slides.length > 0 ? slideIdx % slides.length : 0;
  const activeSlide = slides[safeSlideIdx] || COAST_SLIDES[0];

  const recentlyAddedLocal = useMemo(() => {
    return [...library.albums]
      .sort((a, b) => (b.mtime || 0) - (a.mtime || 0))
      .slice(0, 12);
  }, [library.albums]);

  const handleQuickDispatch = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const before = quickIdText;
    if (!before.trim() || quickSubmitting) return;
    setQuickSubmitting(true);
    try {
      const res = await dispatchQueueTokens(before, {
        startAlbumDownload: (id) => api.startAlbumDownload(id),
        startPhotoDownload: (id) => api.startPhotoDownload(id),
      });
      void refreshDownloads();
      showToast(res.message, res.failedTokens.length > 0 ? 'warning' : 'success');
      setQuickIdText((curr) => (curr === before ? res.failedTokens.join(' ') : curr));
    } finally {
      setQuickSubmitting(false);
    }
  };

  const handleRandomShelfOpen = () => {
    const pool = library.albums.filter((b) => b.local_available);
    if (pool.length === 0) {
      navigate('#ranking');
      return;
    }
    const picked = pool[Math.floor(Math.random() * pool.length)];
    navigate(localReaderHref(picked));
  };

  const orderedPulseIds = useMemo(() => pulseItems.map((i) => String(i.album_id)), [pulseItems]);
  const orderedPulseMeta = useMemo(() => {
    const map = new Map();
    for (const i of pulseItems) {
      map.set(String(i.album_id), {
        id: String(i.album_id),
        name: i.name,
        tags: i.tags,
        author: i.author,
      });
    }
    return map;
  }, [pulseItems]);

  return (
    <div className="folio-page home-atelier">
      {/* Masthead Editorial Colophon Header */}
      <section className="atelier-header">
        <div className="atelier-title-block">
          <p className="colophon-kicker">
            PRIVATE MONOGRAPH SANCTUARY ·{' '}
            <span style={{ whiteSpace: 'nowrap' }}>{formatTodayColophon()}</span>
          </p>
          <div className="atelier-headline-row">
            <h1>阅览室</h1>
            <span className="atelier-en-serif">Reading Room</span>
          </div>
        </div>

        {/* Quick ID Dispatch Strip */}
        <form className="quick-dispatch-strip" onSubmit={handleQuickDispatch}>
          <div className="quick-dispatch-field">
            <span className="quick-prefix">JM / pID</span>
            <input
              id="quick-id"
              type="text"
              value={quickIdText}
              onChange={(e) => setQuickIdText(e.target.value)}
              placeholder="输入作品 ID 或 p章节号（支持空格分隔多编号）直入队列…"
              aria-label="快速下载编号输入"
              autoComplete="off"
            />
          </div>
          <button
            type="submit"
            id="quick-dl-btn"
            className="folio-btn primary"
            disabled={quickSubmitting}
          >
            <Download size={15} />
            <span>{quickSubmitting ? '入列中…' : '极速入列'}</span>
          </button>
        </form>
      </section>

      {/* Hero Editorial Monograph Spread (`.edition`) */}
      <section className={`edition ${activeSlide.isResume ? 'edition-resume' : ''}`}>
        <div className="edition-backdrop">
          <img src={activeSlide.image} alt="" aria-hidden="true" />
          <div className="edition-scrim" />
        </div>

        <div className="edition-content">
          <div className="edition-copy">
            <span className="edition-kicker">{activeSlide.kicker}</span>
            <h2>{activeSlide.title}</h2>
            <p className="edition-en-sub">{activeSlide.subtitle}</p>
            <p className="edition-desc">{activeSlide.caption}</p>

            <div className="edition-cta-row">
              <button
                type="button"
                className="edition-read folio-btn seal-cta"
                onClick={() => navigate(activeSlide.readHref)}
              >
                <BookOpen size={16} />
                <span>{activeSlide.ctaLabel}</span>
                <ArrowRight size={15} />
              </button>

              {library.albums.length > 0 && (
                <button
                  type="button"
                  className="folio-btn glass-light"
                  onClick={handleRandomShelfOpen}
                  title="从本地馆藏随机抽选一册展开阅读"
                >
                  <Shuffle size={15} />
                  <span>随机抽选馆藏</span>
                </button>
              )}
            </div>
          </div>

          {activeSlide.isResume && (
            <div className="edition-book-plinth" onClick={() => navigate(activeSlide.readHref)}>
              <div className="plinth-cover">
                <img src={activeSlide.image} alt={activeSlide.title} />
                <div className="folio-spine-crease" />
              </div>
            </div>
          )}
        </div>

        <div className="edition-controls">
          <span id="edition-index" className="edition-counter">
            {String(safeSlideIdx + 1).padStart(2, '0')} / {String(slides.length).padStart(2, '0')}
          </span>
          <button
            type="button"
            id="edition-prev"
            aria-label="上一张特刊"
            onClick={() => setSlideIdx((i) => (i - 1 + slides.length) % slides.length)}
          >
            <ChevronLeft size={16} />
          </button>
          <button
            type="button"
            id="edition-next"
            aria-label="下一张特刊"
            onClick={() => setSlideIdx((i) => (i + 1) % slides.length)}
          >
            <ChevronRight size={16} />
          </button>
        </div>
      </section>

      {/* Architectural Vital Plinths */}
      <section className="atelier-vitals-grid">
        <a
          href="#local"
          className="vital-card"
          onClick={(e) => {
            e.preventDefault();
            navigate('#local');
          }}
        >
          <div className="vital-icon">
            <Library size={18} />
          </div>
          <div className="vital-body">
            <span className="vital-label">本地典藏书库 · ARCHIVE</span>
            <strong id="room-local-count">
              {library.loadedOnce
                ? `${formatNumber(library.albums.length)} 部作品`
                : '正在清点藏书…'}
            </strong>
            <small>
              {library.totalBytes > 0
                ? `${formatNumber(library.totalPages)} 页 · ${formatStorageSize(library.totalBytes)}`
                : '离线零延迟精装阅读'}
            </small>
          </div>
          <ArrowRight size={15} className="vital-arrow" />
        </a>

        <a
          href="#ranking"
          className="vital-card"
          onClick={(e) => {
            e.preventDefault();
            navigate('#ranking');
          }}
        >
          <div className="vital-icon brass">
            <Flame size={18} />
          </div>
          <div className="vital-body">
            <span className="vital-label">站内人气风向 · CHARTS</span>
            <strong>六大维度实时榜单</strong>
            <small>日榜 · 周榜 · 月榜 · 殿堂总榜与分类筛选</small>
          </div>
          <ArrowRight size={15} className="vital-arrow" />
        </a>

        <a
          href="#downloads"
          className="vital-card"
          onClick={(e) => {
            e.preventDefault();
            navigate('#downloads');
          }}
        >
          <div className="vital-icon">
            <Download size={18} />
          </div>
          <div className="vital-body">
            <span className="vital-label">实时传输中心 · TRANSFERS</span>
            <strong id="room-queue-count">
              {transfers.activeCount > 0
                ? `${transfers.activeCount} 项正在归档`
                : '传输队列空闲'}
            </strong>
            <small>
              {transfers.aggregateSpeed
                ? `实时速率 ${transfers.aggregateSpeed}`
                : '断点自动恢复 · ZIP 校验归档'}
            </small>
          </div>
          <ArrowRight size={15} className="vital-arrow" />
        </a>
      </section>

      {/* Continue Reading Desk (`继续翻阅`) */}
      {recentEntries.length > 0 && (
        <section className="atelier-section" id="dash-continue-section">
          <header className="section-head">
            <div>
              <span className="section-kicker">READING DESK</span>
              <h2>继续翻阅</h2>
            </div>
            <div className="section-actions">
              <button
                type="button"
                className="masthead-icon-btn"
                aria-label="向左滚动"
                onClick={() => deskRef.current?.scrollBy({ left: -420, behavior: 'smooth' })}
              >
                <ChevronLeft size={16} />
              </button>
              <button
                type="button"
                className="masthead-icon-btn"
                aria-label="向右滚动"
                onClick={() => deskRef.current?.scrollBy({ left: 420, behavior: 'smooth' })}
              >
                <ChevronRight size={16} />
              </button>
            </div>
          </header>

          <div ref={deskRef} className="reading-desk-rail">
            {recentEntries.map((item) => {
              const pct =
                item.totalPg > 1
                  ? Math.min(100, Math.round(((item.curPg + 1) / item.totalPg) * 100))
                  : 100;
              return (
                <article
                  key={item.key}
                  className="opening desk-slip-card"
                  onClick={() => navigate(item.href)}
                >
                  <div className="desk-slip-cover">
                    {item.cover && <img src={item.cover} alt={item.title} loading="lazy" />}
                    <div className="folio-spine-crease" />
                  </div>
                  <div className="desk-slip-info">
                    <span className="desk-slip-kicker">BOOKMARK</span>
                    <h3 title={item.title}>{item.title}</h3>
                    <p className="desk-slip-pg">
                      第 {item.curPg + 1} 页{item.totalPg > 1 ? ` / ${item.totalPg} 页` : ''}
                    </p>
                    <div className="desk-slip-bar">
                      <div style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      )}

      {/* Recently Archived Local Volumes */}
      {recentlyAddedLocal.length > 0 && (
        <section className="atelier-section" id="dash-recent-section">
          <header className="section-head">
            <div>
              <span className="section-kicker">NEWLY ACQUIRED</span>
              <h2>最近入库</h2>
            </div>
            <a
              href="#local"
              className="section-more-link"
              onClick={(e) => {
                e.preventDefault();
                navigate('#local');
              }}
            >
              <span>浏览全部 {formatNumber(library.albums.length)} 部藏书</span>
              <ArrowRight size={14} />
            </a>
          </header>

          <div className="folio-grid density-normal">
            {recentlyAddedLocal.map((book) => {
              const key = localBookKey(book);
              const dirBase = book.album_dir
                ? book.album_dir.split(/[\\/]/).filter(Boolean).pop()
                : '';
              const bm = getUnifiedBookmark({
                albumId: book.album_id,
                dirName: dirBase || book.album_title,
              });
              return (
                <FolioCard
                  key={key}
                  kind="local"
                  id={key}
                  albumId={book.album_id || undefined}
                  title={book.album_title || book.title}
                  detailHref={`#local/${encodeURIComponent(key)}`}
                  readHref={localReaderHref(book, bm?.chapter)}
                  directCoverUrl={
                    !book.album_id && dirBase
                      ? `/api/local/dir-cover?name=${encodeURIComponent(dirBase)}`
                      : undefined
                  }
                  pageCount={book.image_count}
                  chapterCount={book.chapter_count}
                  bookmarkPage={bm?.curPg}
                  bookmarkTotal={bm?.totalPg || book.image_count}
                  tags={book.tags}
                  selectable={false}
                />
              );
            })}
          </div>
        </section>
      )}

      {/* Curated Online Pulse (`探索风向`) */}
      <section className="atelier-section">
        <header className="section-head wrap-tabs">
          <div>
            <span className="section-kicker">CURATED PULSE</span>
            <h2>
              <Sparkles size={18} style={{ verticalAlign: '-2px', marginRight: 6 }} />
              风向精选
            </h2>
          </div>

          <div id="dash-tabs" className="folio-pill-tabs" role="tablist">
            {PULSE_TABS.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={pulseTab === t.key}
                className={`folio-pill-tab ${pulseTab === t.key ? 'active' : ''}`}
                onClick={() => setPulseTab(t.key)}
              >
                {t.label}
              </button>
            ))}
          </div>
        </header>

        <div id="dash-ranking-content">
          {pulseLoading ? (
            <div className="folio-grid density-normal">
              {Array.from({ length: 6 }).map((_, i) => (
                <div key={i} className="folio-skeleton-card" />
              ))}
            </div>
          ) : pulseError ? (
            <div className="folio-inline-notice">
              <p>{pulseError}</p>
              <button
                type="button"
                className="folio-btn subtle sm"
                onClick={() => {
                  invalidateViewCache(`home:pulse:${pulseTab}`);
                  setPulseRetryTick((n) => n + 1);
                }}
              >
                重试连接
              </button>
            </div>
          ) : (
            <div id="dash-comic-grid" className="folio-grid density-normal">
              {pulseItems.map((item) => {
                const aid = String(item.album_id);
                const owned = library.ownedIds.has(aid);
                const localBook = owned ? library.albumById.get(aid) : undefined;
                const bm = getUnifiedBookmark({ albumId: aid });
                return (
                  <FolioCard
                    key={aid}
                    kind="online"
                    id={aid}
                    albumId={aid}
                    title={item.name}
                    subtitle={item.author || `JM·${aid}`}
                    detailHref={`#album/${encodeURIComponent(aid)}`}
                    readHref={
                      localBook ? localReaderHref(localBook, bm?.chapter) : undefined
                    }
                    pageCount={item.page_count}
                    likes={item.likes}
                    views={item.views}
                    tags={item.tags}
                    isOwnedLocally={owned}
                    bookmarkPage={bm?.curPg}
                    bookmarkTotal={bm?.totalPg || item.page_count}
                    batchMode={selection.onlineBatchMode}
                    selected={selection.onlineIds.has(aid)}
                    onToggleSelect={(shiftKey) =>
                      toggleOnlineSelect(
                        aid,
                        {
                          id: aid,
                          name: item.name,
                          tags: item.tags,
                          author: item.author,
                        },
                        {
                          shiftKey,
                          orderedIds: orderedPulseIds,
                          orderedMeta: orderedPulseMeta,
                        }
                      )
                    }
                  />
                );
              })}
            </div>
          )}
        </div>
      </section>

      <OnlineBatchBar currentItems={pulseItems} />
    </div>
  );
};
