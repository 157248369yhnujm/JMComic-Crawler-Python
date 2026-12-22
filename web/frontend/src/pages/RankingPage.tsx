import React, { useEffect, useMemo, useRef, useState } from 'react';
import { CheckSquare, Flame } from 'lucide-react';
import { api, ApiError } from '../api/client';
import { FolioCard } from '../components/FolioCard';
import { OnlineBatchBar } from '../components/OnlineBatchBar';
import { Pagination } from '../components/Pagination';
import { getUnifiedBookmark, useBookmarkVersion } from '../stores/bookmarkStore';
import { useLibrary } from '../stores/libraryStore';
import { navigate, useRoute } from '../stores/routerStore';
import {
  setBatchMode,
  syncOnlineSelectionScope,
  toggleOnlineSelect,
  useSelection,
} from '../stores/selectionStore';
import { getViewCache, invalidateViewCache, setViewCache } from '../stores/viewCacheStore';
import type { SearchItem, SearchPageData } from '../types/models';
import { localReaderHref } from '../utils/format';

const RANK_TYPES: Array<{ key: string; label: string; en: string }> = [
  { key: 'daily', label: '日排行', en: 'DAILY' },
  { key: 'weekly', label: '周排行', en: 'WEEKLY' },
  { key: 'monthly', label: '月排行', en: 'MONTHLY' },
  { key: 'all_time', label: '总排行', en: 'ALL TIME' },
  { key: 'most_liked', label: '最多喜欢', en: 'MOST LOVED' },
  { key: 'latest', label: '最新上传', en: 'LATEST' },
];

const CATEGORIES: Array<{ key: string; label: string }> = [
  { key: '0', label: '全部分类' },
  { key: 'doujin', label: '同人志' },
  { key: 'single', label: '单行本' },
  { key: 'short', label: '短篇' },
  { key: 'hanman', label: '韩漫' },
  { key: 'meiman', label: '美漫' },
  { key: '3D', label: '3D 作品' },
  { key: 'english_site', label: '英文站' },
  { key: 'another', label: '其他' },
];

export const RankingPage: React.FC = () => {
  const route = useRoute();
  const library = useLibrary();
  const selection = useSelection();
  const bmVersion = useBookmarkVersion();

  const rankType = route.query.get('type') || 'daily';
  const category = route.query.get('category') || '0';
  const page = Math.max(1, Number(route.query.get('page') || '1') || 1);

  const [data, setData] = useState<SearchPageData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const pageSizes = useRef(new Map<string, number>());
  const scope = `ranking:${rankType}|${category}`;
  const cacheKey = `${scope}|${page}`;

  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    document.title = '风向榜单 · JM Reader';
  }, []);

  useEffect(() => syncOnlineSelectionScope(scope), [scope]);

  useEffect(() => {
    abortRef.current?.abort();
    const cached = getViewCache<SearchPageData>(cacheKey);
    const recordPageSize = (result: SearchPageData) => {
      if (result.page_size) pageSizes.current.set(scope, result.page_size);
      else if (result.page_count > page && result.items.length) {
        pageSizes.current.set(scope, Math.max(pageSizes.current.get(scope) || 0, result.items.length));
      }
    };
    if (cached) {
      recordPageSize(cached);
      setData(cached);
      setLoading(false);
      setError(null);
      return;
    }

    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);

    api
      .getRanking(rankType, page, category, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        recordPageSize(res);
        setViewCache(cacheKey, res);
        setData(res);
        setLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted || (err instanceof ApiError && err.code === 'ABORTED')) {
          return;
        }
        setError(err instanceof Error ? err.message : '加载排行榜失败');
        setLoading(false);
      });

    return () => controller.abort();
  }, [cacheKey, scope, rankType, category, page, refreshTick]);

  const updateUrl = (next: { type?: string; category?: string; page?: number }) => {
    const t = next.type ?? rankType;
    const c = next.category ?? category;
    const p = next.page ?? 1;
    const qs = new URLSearchParams();
    qs.set('type', t);
    if (c && c !== '0') qs.set('category', c);
    if (p > 1) qs.set('page', String(p));
    navigate(`#ranking?${qs.toString()}`);
  };

  const items: SearchItem[] = data?.items || [];
  const orderedIds = useMemo(() => items.map((i) => String(i.album_id)), [items]);
  const orderedMeta = useMemo(() => {
    const map = new Map();
    for (const i of items) {
      map.set(String(i.album_id), {
        id: String(i.album_id),
        name: i.name,
        tags: i.tags,
        author: i.author,
      });
    }
    return map;
  }, [items]);

  void bmVersion;

  return (
    <div className="folio-page ranking-charts-page">
      <header className="charts-header">
        <div className="charts-title-row">
          <div>
            <p className="colophon-kicker">CURATED LEADERBOARDS · 站内人气风向</p>
            <h1>
              <Flame size={24} style={{ verticalAlign: '-4px', marginRight: 8 }} />
              排行榜
            </h1>
          </div>

          <div className="charts-top-controls">
            <label className="filter-select-pill">
              <span>分区</span>
              <select
                id="ranking-category"
                aria-label="排行榜分类"
                value={category}
                onChange={(e) => updateUrl({ category: e.target.value, page: 1 })}
              >
                {CATEGORIES.map((cat) => (
                  <option key={cat.key} value={cat.key}>
                    {cat.label}
                  </option>
                ))}
              </select>
            </label>

            <button
              type="button"
              className={`folio-btn subtle sm ${selection.onlineBatchMode ? 'active' : ''}`}
              onClick={() => setBatchMode('online', !selection.onlineBatchMode)}
            >
              <CheckSquare size={14} />
              <span>{selection.onlineBatchMode ? '退出多选' : '多选入列'}</span>
            </button>
          </div>
        </div>

        <div id="ranking-tabs" className="charts-tab-strip" role="tablist">
          {RANK_TYPES.map((rt) => (
            <button
              key={rt.key}
              type="button"
              role="tab"
              aria-selected={rankType === rt.key}
              className={`chart-tab-btn ${rankType === rt.key ? 'active' : ''}`}
              onClick={() => updateUrl({ type: rt.key, page: 1 })}
            >
              <strong>{rt.label}</strong>
              <small>{rt.en}</small>
            </button>
          ))}
        </div>
      </header>

      {loading && (
        <div id="ranking-comic-grid" className="folio-grid density-normal">
          {Array.from({ length: 12 }).map((_, i) => (
            <div key={i} className="folio-skeleton-card" />
          ))}
        </div>
      )}

      {!loading && error && (
        <div className="folio-inline-notice error">
          <p>{error}</p>
          <button
            type="button"
            className="folio-btn subtle sm"
            onClick={() => {
                invalidateViewCache(cacheKey);
                setRefreshTick((t) => t + 1);
              }}
          >
            重新加载
          </button>
        </div>
      )}

      {!loading && !error && items.length === 0 && (
        <div id="ranking-comic-grid" className="folio-empty-monograph">
          <h3>该榜单分区当前暂无数据</h3>
          <p>尝试切换其他时间维度或分类。</p>
        </div>
      )}

      {!loading && !error && items.length > 0 && (
        <>
          <div id="ranking-comic-grid" className="folio-grid density-normal">
            {items.map((item, idx) => {
              const aid = String(item.album_id);
              const owned = library.ownedIds.has(aid);
              const localBook = owned ? library.albumById.get(aid) : undefined;
              const bm = getUnifiedBookmark({ albumId: aid });
              const rankNum =
                rankType !== 'latest' ? (page - 1) * (data?.page_size ?? pageSizes.current.get(scope) ??
                  (data && page === data.page_count ? Math.ceil((data.total - items.length) / Math.max(1, page - 1)) : items.length))
                  + idx + 1 : undefined;

              return (
                <FolioCard
                  key={aid}
                  kind="online"
                  id={aid}
                  albumId={aid}
                  title={item.name}
                  subtitle={item.author || `JM·${aid}`}
                  detailHref={`#album/${encodeURIComponent(aid)}`}
                  readHref={localBook ? localReaderHref(localBook, bm?.chapter) : undefined}
                  pageCount={item.page_count}
                  likes={item.likes}
                  views={item.views}
                  rankNumber={rankNum}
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
                      { shiftKey, orderedIds, orderedMeta }
                    )
                  }
                />
              );
            })}
          </div>

          <Pagination
            currentPage={data?.current_page || page}
            pageCount={data?.page_count || 1}
            totalItems={data?.total}
            onPageChange={(p) => updateUrl({ page: p })}
          />
        </>
      )}

      <OnlineBatchBar
        currentItems={items}
        pageCount={data?.page_count || 1}
        fetchPageItems={(p, signal) =>
          api.getRanking(rankType, p, category, { signal }).then((r) => r.items || [])
        }
      />
    </div>
  );
};
