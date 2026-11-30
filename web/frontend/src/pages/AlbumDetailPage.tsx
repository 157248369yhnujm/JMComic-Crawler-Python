import React, { useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  Download,
  Heart,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import {
  getAuthSnapshot,
  getCachedFavorite,
  setCachedFavorite,
  useAuth,
} from '../stores/authStore';
import { getUnifiedBookmark, useBookmarkVersion } from '../stores/bookmarkStore';
import { useLibrary } from '../stores/libraryStore';
import { navigate, navigateBackFromOverlay, useRoute } from '../stores/routerStore';
import { showToast } from '../stores/toastStore';
import { refreshDownloads } from '../stores/transferStore';
import { getViewCache, invalidateViewCache, setViewCache } from '../stores/viewCacheStore';
import type { AlbumDetail, DownloadExtras, EpisodeItem, LocalCheckResult } from '../types/models';
import { formatChapterLabel, formatCompactNumber, localBookKey } from '../utils/format';

export const AlbumDetailPage: React.FC = () => {
  const route = useRoute();
  const library = useLibrary();
  const auth = useAuth();
  const bmVersion = useBookmarkVersion();

  const albumId = route.param.trim();
  const sourceParam = route.query.get('source') || '';
  const folderIdParam = route.query.get('folder_id') || '';

  const [detail, setDetail] = useState<AlbumDetail | null>(
    () => getViewCache<AlbumDetail>(`album:${albumId}`) || null
  );
  const [localCheck, setLocalCheck] = useState<LocalCheckResult | null>(null);
  const [loading, setLoading] = useState<boolean>(() => !getViewCache(`album:${albumId}`));
  const [error, setError] = useState<string | null>(null);

  const favorited = auth.loggedIn ? getCachedFavorite(albumId) ?? null : null;
  const [favoriteReload, setFavoriteReload] = useState(0);
  const [favStatusFailed, setFavStatusFailed] = useState(false);
  const [favBusy, setFavBusy] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);

  // Load album detail & local archive status concurrently
  useEffect(() => {
    if (!albumId) return;
    const controller = new AbortController();

    const cached = getViewCache<AlbumDetail>(`album:${albumId}`);
    if (cached) {
      setDetail(cached);
      setLoading(false);
      setError(null);
    } else {
      setDetail(null);
      setLoading(true);
      setError(null);
    }

    api
      .getAlbum(albumId, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        setViewCache(`album:${albumId}`, res);
        setDetail(res);
        setLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted || (err instanceof ApiError && err.code === 'ABORTED')) {
          return;
        }
        if (!cached) setError(err instanceof Error ? err.message : '加载作品详情失败');
        setLoading(false);
      });

    api
      .checkLocal(albumId, { signal: controller.signal })
      .then((chk) => {
        if (!controller.signal.aborted) setLocalCheck(chk);
      })
      .catch(() => {});

    return () => controller.abort();
  }, [albumId]);

  useEffect(() => {
    setFavStatusFailed(false);
    if (!albumId || !auth.loggedIn || favBusy) return;
    const controller = new AbortController();
    api.favoriteStatus(albumId, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted && res.logged_in && typeof res.favorited === 'boolean') {
          setCachedFavorite(albumId, res.favorited);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setFavStatusFailed(true);
      });
    return () => controller.abort();
  }, [albumId, auth.loggedIn, auth.username, favoriteReload, favBusy]);

  useEffect(() => {
    if (detail?.name) {
      document.title = `${detail.name} · JM${detail.album_id}`;
    }
  }, [detail]);

  const localShelfBook = library.albumById.get(albumId);
  const dirBase = localCheck?.album_dir ||
    (localShelfBook?.album_dir_effective || '').split(/[\\/]/).filter(Boolean).pop() || '';
  const directoryChapters = localCheck
    ? localCheck.directory_chapters ?? (localCheck.mode === 'dir' ? localCheck.chapters ?? [] : [])
    : localShelfBook?.local_available && dirBase && !localShelfBook.prefer_zip
      ? (localShelfBook.chapter_prefixes || []).filter((chapter) => localShelfBook.chapter_counts?.[chapter] !== 0)
      : [];
  const zipChapters = localCheck
    ? (localCheck.mode === 'zip' ? localCheck.chapters ?? [] : [])
    : localShelfBook?.local_available && localShelfBook.has_zip && localShelfBook.prefer_zip
      ? (localShelfBook.chapter_prefixes || []).filter((chapter) => localShelfBook.chapter_counts?.[chapter] !== 0)
      : [];
  const localChapterSet = new Set([...directoryChapters, ...zipChapters]);
  const hasAnyLocal = localCheck?.has_local ?? Boolean(localShelfBook?.local_available);

  const bookmark = useMemo(() => {
    void bmVersion;
    return getUnifiedBookmark({
      albumId,
      dirName: dirBase || localShelfBook?.album_title || null,
    });
  }, [albumId, dirBase, localShelfBook, bmVersion]);

  const buildEpisodeReaderHref = (ep: EpisodeItem, idx: number): { href: string; isLocal: boolean } => {
    const sortPad = String(Number(ep.sort) || idx + 1).padStart(3, '0');
    const isChapLocal = localChapterSet.has(sortPad);

    if (isChapLocal) {
      const useZip = localCheck?.zip_preferred_chapters?.includes(sortPad) ??
        (zipChapters.includes(sortPad) &&
          (!directoryChapters.includes(sortPad) || (localCheck?.prefer_zip ?? localShelfBook?.prefer_zip ?? true)));
      const allLocalChaps = (useZip ? zipChapters : directoryChapters).slice().sort((a, b) => Number(a) - Number(b));
      const qs = new URLSearchParams();
      if (useZip) {
        qs.set('dir', `zip:${albumId}`);
      } else {
        qs.set('dir', dirBase || localShelfBook?.album_title || '');
        qs.set('aid', albumId);
      }
      qs.set('chapter', sortPad);
      if (zipChapters.length && directoryChapters.length) {
        qs.set('hybrid', '1');
        qs.set('aid', albumId);
      }
      if (allLocalChaps.length > 1) qs.set('chapters', allLocalChaps.join(','));
      return { href: `#reader?${qs.toString()}`, isLocal: true };
    }

    const qs = new URLSearchParams();
    qs.set('title', albumId);
    qs.set('volume', String(ep.photo_id));
    if (sourceParam) qs.set('source', sourceParam);
    if (folderIdParam) qs.set('folder_id', folderIdParam);
    return { href: `#reader?${qs.toString()}`, isLocal: false };
  };

  const primaryReadHref = (() => {
    const episodes = detail?.episode_list || [];
    if (episodes.length === 0) return '';

    if (bookmark?.chapter && localChapterSet.has(bookmark.chapter)) {
      const idx = episodes.findIndex(
        (ep, i) => String(Number(ep.sort) || i + 1).padStart(3, '0') === bookmark.chapter
      );
      return buildEpisodeReaderHref(episodes[Math.max(0, idx)], Math.max(0, idx)).href;
    }

    if (bookmark?.photoId) {
      const idx = episodes.findIndex((ep) => String(ep.photo_id) === String(bookmark.photoId));
      if (idx >= 0) {
        return buildEpisodeReaderHref(episodes[idx], idx).href;
      }
    }

    return buildEpisodeReaderHref(episodes[0], 0).href;
  })();

  // Preload opening page of first chapter so entering reader feels instant
  useEffect(() => {
    const firstEp = detail?.episode_list?.[0];
    if (!firstEp || hasAnyLocal) return;
    const img = new Image();
    img.src = `/api/local/image/${encodeURIComponent(albumId)}/${encodeURIComponent(firstEp.photo_id)}/0`;
    return () => {
      img.removeAttribute('src');
    };
  }, [albumId, detail, hasAnyLocal]);

  const handleDownloadAlbum = async (extras: DownloadExtras = {}) => {
    setExportOpen(false);
    try {
      const res = await api.startAlbumDownload(albumId, extras);
      void refreshDownloads();
      if (res.skipped) {
        showToast('该作品完整版已在本地书架中', 'info');
      } else {
        showToast('整本作品已加入传输队列', 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '加入下载失败', 'error');
    }
  };

  const handleToggleFavorite = async () => {
    if (favStatusFailed) {
      setFavoriteReload((count) => count + 1);
      return;
    }
    if (favorited === null && !auth.loggedIn) {
      navigate('#favorites');
      return;
    }
    if (favBusy) return;
    setFavBusy(true);
    const account = auth.username;
    try {
      if (favorited) {
        await api.removeFavorite(albumId);
        if (getAuthSnapshot().loggedIn && getAuthSnapshot().username === account) setCachedFavorite(albumId, false);
        invalidateViewCache('favorites:');
        showToast('已取消云端收藏', 'info');
      } else {
        await api.addFavorite(albumId, folderIdParam || '0');
        if (getAuthSnapshot().loggedIn && getAuthSnapshot().username === account) setCachedFavorite(albumId, true);
        invalidateViewCache('favorites:');
        showToast('已加入云端收藏夹', 'success');
      }
    } catch (err) {
      if (err instanceof ApiError && /登录/.test(err.message)) {
        navigate('#favorites');
      } else {
        showToast(err instanceof Error ? err.message : '更新收藏失败', 'error');
      }
    } finally {
      setFavBusy(false);
    }
  };

  const coverUrl = hasAnyLocal
    ? `/api/local/cover/${encodeURIComponent(albumId)}`
    : `/api/cover-img/${encodeURIComponent(albumId)}`;

  if (loading && !detail) {
    return (
      <div className="folio-page colophon-detail-page">
        <div className="folio-state-block">
          <div className="folio-spinner" />
          <p>正在翻检作品典藏页…</p>
        </div>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="folio-page colophon-detail-page">
        <div className="folio-empty-monograph">
          <h3>作品档案未能读取</h3>
          <p>{error || '找不到对应编号的作品'}</p>
          <button
            type="button"
            className="folio-btn primary"
            onClick={() => navigateBackFromOverlay('#search')}
          >
            返回上一页
          </button>
        </div>
      </div>
    );
  }

  const episodes = detail.episode_list || [];
  const visibleTags = (detail.tags || []).slice(0, 18);
  const overflowTags = (detail.tags || []).slice(18);

  return (
    <div className="folio-page colophon-detail-page">
      <div className="colophon-aura" aria-hidden="true">
        <img id="detail-backdrop-img" src={coverUrl} alt="" />
      </div>

      <div className="colophon-top-nav">
        <button
          type="button"
          className="folio-btn subtle sm"
          onClick={() => navigateBackFromOverlay('#search')}
        >
          <ArrowLeft size={14} /> 返回列表
        </button>

        {hasAnyLocal && (
          <a
            href={`#local/${encodeURIComponent(localShelfBook ? localBookKey(localShelfBook) : albumId)}`}
            className="owned-archive-banner-pill"
            onClick={(e) => {
              e.preventDefault();
              navigate(
                `#local/${encodeURIComponent(localShelfBook ? localBookKey(localShelfBook) : albumId)}`
              );
            }}
          >
            <CheckCircle2 size={14} />
            <span>已在本地书架 · 点击查看离线卷宗</span>
          </a>
        )}
      </div>

      <section className="monograph-spread">
        {/* Left Plinth: Bound Cover */}
        <div className="monograph-cover-column">
          <div className="monograph-cover-frame">
            <img src={coverUrl} alt={detail.name || `JM${albumId}`} />
            <div className="folio-spine-crease" />
          </div>
        </div>

        {/* Right Editorial Colophon */}
        <div className="monograph-info-column">
          <p className="colophon-kicker">CATALOGUE NO. JM {detail.album_id}</p>
          <h1 className="monograph-title">{detail.name || `JM ${detail.album_id}`}</h1>

          {detail.authors && detail.authors.length > 0 && (
            <div className="monograph-authors-line">
              {detail.authors.map((author) => (
                <a
                  key={author}
                  href={`#search?q=${encodeURIComponent(author)}&type=2`}
                  className="author-credit-link"
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`#search?q=${encodeURIComponent(author)}&type=2`);
                  }}
                >
                  {author}
                </a>
              ))}
            </div>
          )}

          <div className="monograph-metrics-grid">
            <div>
              <span>页数规模</span>
              <strong>{detail.page_count || '—'} 页</strong>
            </div>
            <div>
              <span>章节卷数</span>
              <strong>{detail.episode_count || episodes.length} 章</strong>
            </div>
            <div>
              <span>浏览热度</span>
              <strong>{formatCompactNumber(detail.views) || '—'}</strong>
            </div>
            <div>
              <span>读者喜爱</span>
              <strong>♥ {formatCompactNumber(detail.likes) || '—'}</strong>
            </div>
          </div>

          {/* Primary Actions */}
          <div className="monograph-cta-bar">
            <button
              type="button"
              id="view-btn"
              className="folio-btn seal-cta lg"
              disabled={!primaryReadHref}
              onClick={() => primaryReadHref && navigate(primaryReadHref)}
            >
              <BookOpen size={17} />
              <span>
                {bookmark && bookmark.curPg > 0
                  ? `继续阅读 · 第 ${bookmark.curPg + 1} 页`
                  : '开始阅读'}
              </span>
            </button>

            <button
              type="button"
              id="download-all-btn"
              className="folio-btn primary lg"
              onClick={() => void handleDownloadAlbum(hasAnyLocal ? { force: true } : {})}
            >
              <Download size={16} />
              <span>{hasAnyLocal ? '补全 / 重新下载' : `下载全本 (${episodes.length}章)`}</span>
            </button>

            <button
              type="button"
              id="album-favorite"
              className={`folio-btn subtle ${favorited ? 'is-favorited' : ''}`}
              disabled={favBusy}
              onClick={() => void handleToggleFavorite()}
            >
              <Heart size={15} fill={favorited ? 'currentColor' : 'none'} />
              <span>
                {favStatusFailed ? '重试收藏状态' : favorited ? '取消收藏' : '收藏'}
              </span>
            </button>

            <div className="more-dropdown-wrap">
              <button
                type="button"
                id="export-options-btn"
                className="folio-btn subtle"
                onClick={() => setExportOpen((v) => !v)}
              >
                <span>导出格式</span>
                <ChevronDown size={14} />
              </button>
              {exportOpen && (
                <>
                  <div
                    className="transparent-click-away"
                    onClick={() => setExportOpen(false)}
                  />
                  <div id="export-menu" className="folio-dropdown-menu">
                    <button
                      type="button"
                      onClick={() =>
                        void handleDownloadAlbum({ export_zip: true, ...(hasAnyLocal ? { force: true } : {}) })
                      }
                    >
                      打包为 ZIP 归档
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void handleDownloadAlbum({ export_pdf: true, ...(hasAnyLocal ? { force: true } : {}) })
                      }
                    >
                      导出为 PDF 画册
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void handleDownloadAlbum({ export_long_img: true, ...(hasAnyLocal ? { force: true } : {}) })
                      }
                    >
                      拼接为长图卷轴
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>

          {detail.description && (
            <p className="monograph-synopsis">{detail.description}</p>
          )}

          {/* Structured Taxonomic Links */}
          <div className="monograph-taxonomy-box">
            {detail.works && detail.works.length > 0 && (
              <div className="monograph-tag-line">
                <span className="tag-line-label">原作</span>
                <div className="tag-line-chips">
                  {detail.works.map((w) => (
                    <a
                      key={w}
                      href={`#search?q=${encodeURIComponent(w)}&type=1`}
                      className="folio-tag-chip"
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(`#search?q=${encodeURIComponent(w)}&type=1`);
                      }}
                    >
                      {w}
                    </a>
                  ))}
                </div>
              </div>
            )}

            {detail.actors && detail.actors.length > 0 && (
              <div className="monograph-tag-line">
                <span className="tag-line-label">角色</span>
                <div className="tag-line-chips">
                  {detail.actors.map((actor) => (
                    <a
                      key={actor}
                      href={`#search?q=${encodeURIComponent(actor)}&type=4`}
                      className="folio-tag-chip"
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(`#search?q=${encodeURIComponent(actor)}&type=4`);
                      }}
                    >
                      {actor}
                    </a>
                  ))}
                </div>
              </div>
            )}

            {visibleTags.length > 0 && (
              <div className="monograph-tag-line">
                <span className="tag-line-label">标签</span>
                <div className="tag-line-chips">
                  {visibleTags.map((t) => (
                    <a
                      key={t}
                      href={`#search?q=${encodeURIComponent(t)}&type=3`}
                      className="folio-tag-chip"
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(`#search?q=${encodeURIComponent(t)}&type=3`);
                      }}
                    >
                      #{t}
                    </a>
                  ))}
                  {overflowTags.length > 0 && (
                    <details className="taxonomy-more-details">
                      <summary>展开其余 {overflowTags.length} 个标签</summary>
                      <div className="taxonomy-overflow-chips">
                        {overflowTags.map((t) => (
                          <a
                            key={t}
                            href={`#search?q=${encodeURIComponent(t)}&type=3`}
                            className="folio-tag-chip"
                            onClick={(e) => {
                              e.preventDefault();
                              navigate(`#search?q=${encodeURIComponent(t)}&type=3`);
                            }}
                          >
                            #{t}
                          </a>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Chapter List (`#chapter-list`) */}
          <div className="monograph-chapters-section" id="chapter-list">
            <div className="section-mini-head">
              <h2>章节目录 · EPISODES ({episodes.length})</h2>
              {detail.update_date && <small>更新于 {detail.update_date}</small>}
            </div>

            <div className="chapter-cards-grid">
              {episodes.map((ep, idx) => {
                const { href, isLocal } = buildEpisodeReaderHref(ep, idx);
                const label = formatChapterLabel(idx, ep);
                return (
                  <div key={ep.photo_id} className="chapter-entry-card split">
                    <a
                      href={href}
                      className="chapter-name"
                      onClick={(e) => {
                        e.preventDefault();
                        navigate(href);
                      }}
                    >
                      <span className="chapter-num-mono">
                        {String(idx + 1).padStart(2, '0')}
                      </span>
                      <span className="chapter-label-text">{label}</span>
                      {isLocal && <em className="chapter-local-badge">本地</em>}
                    </a>

                    <button
                      type="button"
                      className="chapter-dl-btn download-ep-btn"
                      title={`单独下载 ${label}`}
                      aria-label={`下载 ${label}`}
                      onClick={async () => {
                        try {
                          await api.startPhotoDownload(String(ep.photo_id));
                          void refreshDownloads();
                          showToast(`${label} 已加入传输队列`, 'success');
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : '入列失败', 'error');
                        }
                      }}
                    >
                      <Download size={14} />
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
};
