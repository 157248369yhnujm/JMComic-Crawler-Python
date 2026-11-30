import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { BookOpen, Check, Download, HeartOff, RefreshCw } from 'lucide-react';
import { api } from '../api/client';
import { navigate } from '../stores/routerStore';
import { showToast } from '../stores/toastStore';
import { refreshDownloads } from '../stores/transferStore';
import { getCachedCoverUrl, observeViewportOnce, requestCoverUrl } from '../utils/coverLoader';
import { formatCompactNumber } from '../utils/format';

export interface FolioCardProps {
  kind: 'online' | 'local';
  id: string; // album_id or local key
  albumId?: string;
  title: string;
  subtitle?: string;
  detailHref: string;
  readHref?: string;
  directCoverUrl?: string;
  pageCount?: number;
  chapterCount?: number;
  views?: string;
  likes?: string;
  rankNumber?: number;
  isOwnedLocally?: boolean;
  bookmarkPage?: number; // 0-based saved curPg if > 0
  bookmarkTotal?: number;
  tags?: string[];
  selectable?: boolean;
  batchMode?: boolean;
  selected?: boolean;
  onToggleSelect?: (shiftKey: boolean) => void;
  onRemoveFavorite?: () => void;
}

export const FolioCard: React.FC<FolioCardProps> = ({
  kind,
  id,
  albumId,
  title,
  subtitle,
  detailHref,
  readHref,
  directCoverUrl,
  pageCount,
  chapterCount,
  views,
  likes,
  rankNumber,
  isOwnedLocally,
  bookmarkPage,
  bookmarkTotal,
  tags,
  selectable = true,
  batchMode = false,
  selected = false,
  onToggleSelect,
  onRemoveFavorite,
}) => {
  const cardRef = useRef<HTMLElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const effectiveCoverId = albumId || (kind === 'online' ? id : '');

  const [coverSrc, setCoverSrc] = useState<string | null>(() => {
    if (directCoverUrl) return directCoverUrl;
    if (effectiveCoverId) return getCachedCoverUrl(effectiveCoverId, kind);
    return null;
  });
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [retrySeq, setRetrySeq] = useState<number>(0);
  const retryCountRef = useRef<number>(0);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const finalImgSrc =
    coverSrc && retrySeq > 0
      ? `${coverSrc}${coverSrc.includes('?') ? '&' : '?'}r=${retrySeq}`
      : coverSrc;

  const imgLoaded = Boolean(finalImgSrc && loadedSrc === finalImgSrc);
  const imgFailed = Boolean(finalImgSrc && failedSrc === finalImgSrc);

  useEffect(() => {
    retryCountRef.current = 0;
    setRetrySeq(0);
    if (retryTimerRef.current) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }

    const clearRetryTimer = () => {
      if (retryTimerRef.current) {
        clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
    };

    if (directCoverUrl) {
      setCoverSrc(directCoverUrl);
      return clearRetryTimer;
    }
    if (!effectiveCoverId) {
      setCoverSrc(null);
      return clearRetryTimer;
    }

    const already = getCachedCoverUrl(effectiveCoverId, kind);
    if (already) {
      setCoverSrc(already);
      return clearRetryTimer;
    }

    setCoverSrc(null);
    const el = cardRef.current;
    if (!el) return clearRetryTimer;

    let cancelBatch: (() => void) | null = null;
    const stopObserve = observeViewportOnce(el, () => {
      cancelBatch = requestCoverUrl(effectiveCoverId, kind, (resolvedUrl) => {
        setCoverSrc(resolvedUrl);
      });
    });

    return () => {
      stopObserve();
      cancelBatch?.();
      clearRetryTimer();
    };
  }, [directCoverUrl, effectiveCoverId, kind]);

  useLayoutEffect(() => {
    if (!finalImgSrc || imgFailed) return;
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) {
      setLoadedSrc(finalImgSrc);
      setFailedSrc(null);
    }
  }, [finalImgSrc, imgFailed]);

  const handleImgError = () => {
    if (!finalImgSrc) return;
    if (retryCountRef.current < 2 && coverSrc) {
      const attempt = ++retryCountRef.current;
      if (retryTimerRef.current) clearTimeout(retryTimerRef.current);
      retryTimerRef.current = setTimeout(() => {
        retryTimerRef.current = null;
        setRetrySeq((s) => s + 1);
      }, attempt * 1100);
    } else {
      setFailedSrc(finalImgSrc);
    }
  };

  const handleCardClick = (e: React.MouseEvent<HTMLElement>) => {
    const target = e.target as HTMLElement;
    if (target.closest('button, input, label, .folio-card-actions')) return;

    if (batchMode && selectable && onToggleSelect) {
      e.preventDefault();
      onToggleSelect(e.shiftKey);
      return;
    }

    if (e.metaKey || e.ctrlKey || e.shiftKey) {
      window.open(detailHref, '_blank', 'noopener');
      return;
    }

    e.preventDefault();
    navigate(detailHref);
  };

  const handleQuickDownload = async (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    if (!albumId && kind !== 'online') return;
    const targetId = albumId || id;
    try {
      const res = await api.startAlbumDownload(targetId);
      void refreshDownloads();
      if (res.skipped) {
        showToast(`JM${targetId} 已在本地书架中`, 'info');
      } else {
        showToast(`JM${targetId} 已加入传输队列`, 'success');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '入列失败', 'error');
    }
  };

  const hasProgress = typeof bookmarkPage === 'number' && bookmarkPage > 0;
  const totalForBar = bookmarkTotal || pageCount || 0;
  const progressPct =
    hasProgress && totalForBar > 1
      ? Math.min(100, Math.round(((bookmarkPage + 1) / totalForBar) * 100))
      : 0;

  return (
    <article
      ref={cardRef}
      className={`comic-card folio-volume ${selected ? 'is-selected' : ''} ${
        chapterCount && chapterCount > 1 ? 'is-anthology' : ''
      }`}
      data-id={id}
      onClick={handleCardClick}
    >
      <div className="folio-cover-stage">
        {/* Shimmer Washi Ground */}
        <div className={`folio-cover-placeholder ${imgLoaded ? 'hidden' : ''}`} />

        {finalImgSrc && !imgFailed && (
          <img
            ref={imgRef}
            src={finalImgSrc}
            alt={title}
            loading="lazy"
            decoding="async"
            className={`folio-cover-img ${imgLoaded ? 'loaded' : ''}`}
            onLoad={() => {
              setLoadedSrc(finalImgSrc);
              setFailedSrc(null);
            }}
            onError={handleImgError}
          />
        )}

        {imgFailed && (
          <button
            type="button"
            className="folio-cover-error"
            onClick={(e) => {
              e.stopPropagation();
              retryCountRef.current = 0;
              setFailedSrc(null);
              setRetrySeq((s) => s + 1);
            }}
            title="点击重试加载封面"
          >
            <RefreshCw size={16} />
            <span>重载封面</span>
          </button>
        )}

        {/* Tactile Book Spine Groove */}
        <div className="folio-spine-crease" aria-hidden="true" />

        {/* Rank Numeral Seal */}
        {typeof rankNumber === 'number' && rankNumber > 0 && (
          <span className={`folio-rank-seal ${rankNumber <= 3 ? 'top-tier' : ''}`}>
            {String(rankNumber).padStart(2, '0')}
          </span>
        )}

        {/* Bookmark Vermilion Ribbon */}
        {hasProgress && (
          <span
            className="folio-bookmark-ribbon"
            title={`阅读至第 ${bookmarkPage + 1} 页`}
            aria-label={`阅读至第 ${bookmarkPage + 1} 页`}
          />
        )}

        {/* Local Ownership Brass Seal on Online Cards */}
        {kind === 'online' && isOwnedLocally && (
          <span className="folio-owned-seal" title="已在本地书架典藏">
            馆藏
          </span>
        )}

        {/* Selection Checkbox */}
        {selectable && onToggleSelect && (
          <button
            type="button"
            role="checkbox"
            aria-checked={selected}
            aria-label={`选择 ${title}`}
            className={`comic-check folio-select-check ${selected ? 'checked' : ''} ${
              batchMode ? 'force-show' : ''
            }`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleSelect(e.shiftKey);
            }}
          >
            {selected && <Check size={12} strokeWidth={2.6} />}
          </button>
        )}

        {/* Hover & Touch Micro-Action Bar */}
        <div className="folio-card-actions">
          {readHref && (
            <button
              type="button"
              className="folio-micro-btn primary"
              onClick={(e) => {
                e.stopPropagation();
                navigate(readHref);
              }}
              title={hasProgress ? `继续阅读 第 ${bookmarkPage! + 1} 页` : '立即阅读'}
            >
              <BookOpen size={13} />
              <span>{hasProgress ? `P.${bookmarkPage! + 1}` : '阅读'}</span>
            </button>
          )}

          {onRemoveFavorite ? (
            <button
              type="button"
              className="folio-micro-btn danger favorite-remove"
              aria-label="取消收藏"
              title="取消收藏"
              onClick={(e) => {
                e.stopPropagation();
                onRemoveFavorite();
              }}
            >
              <HeartOff size={13} />
              <span>取消收藏</span>
            </button>
          ) : (
            kind === 'online' &&
            !isOwnedLocally && (
              <button
                type="button"
                className="folio-micro-btn quick-dl-card-btn"
                onClick={handleQuickDownload}
                title="加入下载队列"
                aria-label="加入下载队列"
              >
                <Download size={13} />
              </button>
            )
          )}
        </div>

        {/* Hair-thin bottom reading progress bar */}
        {progressPct > 0 && (
          <div className="folio-progress-track" aria-hidden="true">
            <div className="folio-progress-fill" style={{ width: `${progressPct}%` }} />
          </div>
        )}
      </div>

      {/* Archival Colophon Slip */}
      <div className="folio-colophon">
        <h3 className="folio-title" title={title}>
          {title}
        </h3>
        <div className="folio-meta-row">
          <span className="folio-meta-primary">
            {subtitle ||
              (albumId ? `JM·${albumId}` : '') ||
              (tags && tags[0] ? `#${tags[0]}` : '典藏单行本')}
          </span>
          <span className="folio-meta-num">
            {pageCount && pageCount > 0
              ? `${pageCount}P`
              : likes
                ? `♥ ${formatCompactNumber(likes)}`
                : views
                  ? `${formatCompactNumber(views)}`
                  : ''}
          </span>
        </div>
      </div>
    </article>
  );
};
