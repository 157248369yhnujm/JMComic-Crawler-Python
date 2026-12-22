import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CheckSquare, Compass, Search, Sparkles, X } from 'lucide-react';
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
import { getViewCache, setViewCache } from '../stores/viewCacheStore';
import type { SearchItem, SearchPageData } from '../types/models';
import { localReaderHref } from '../utils/format';

const RECENT_SEARCH_KEY = 'folio_recent_searches';

const STARTER_CHIPS = [
  { label: '全彩', query: '全彩' },
  { label: '单行本', query: '单行本' },
  { label: '短篇', query: '短篇' },
  { label: '全彩 +纯爱', query: '全彩 +纯爱' },
  { label: '纯爱 -NTR', query: '纯爱 -NTR' },
];

function readRecentQueries(): string[] {
  try {
    const raw = localStorage.getItem(RECENT_SEARCH_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.slice(0, 8) : [];
  } catch {
    return [];
  }
}

function saveRecentQuery(q: string) {
  const clean = q.trim();
  if (!clean) return;
  try {
    const prev = readRecentQueries().filter((x) => x !== clean);
    localStorage.setItem(RECENT_SEARCH_KEY, JSON.stringify([clean, ...prev].slice(0, 8)));
  } catch {
    // ignore
  }
}

export const SearchPage: React.FC = () => {
  const route = useRoute();
  const library = useLibrary();
  const selection = useSelection();
  const bmVersion = useBookmarkVersion();

  const urlQ = route.query.get('q') || '';
  const urlType = route.query.get('type') || '0';
  const urlOrder = route.query.get('order') || 'mr';
  const urlTime = route.query.get('time') || 'a';
  const urlCategory = urlType === '0' ? route.query.get('category') || '' : '';
  const urlPage = Math.max(1, Number(route.query.get('page') || '1') || 1);

  const [inputQ, setInputQ] = useState(urlQ);
  const [scopeType, setScopeType] = useState(urlType);
  const [order, setOrder] = useState(urlOrder);
  const [timeRange, setTimeRange] = useState(urlTime);
  const [category, setCategory] = useState(urlCategory);

  const [data, setData] = useState<SearchPageData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recentQueries, setRecentQueries] = useState<string[]>(() => readRecentQueries());

  const activeAbortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);

  useEffect(() => {
    document.title = urlQ ? `检索「${urlQ}」 · JM Reader` : '探索作品 · JM Reader';
  }, [urlQ]);

  useEffect(() => {
    syncOnlineSelectionScope(`search:${JSON.stringify([urlQ, urlType, urlOrder, urlTime, urlCategory])}`);
  }, [urlQ, urlType, urlOrder, urlTime, urlCategory]);

  // Sync controlled inputs with URL params
  useEffect(() => {
    setInputQ(urlQ);
    setScopeType(urlType);
    setOrder(urlOrder);
    setTimeRange(urlTime);
    setCategory(urlCategory);
  }, [urlQ, urlType, urlOrder, urlTime, urlCategory]);

  const executeFetch = useCallback(
    (
      params: {
        q: string;
        type: string;
        order: string;
        time: string;
        category: string;
        page: number;
      },
      bypassCache = false
    ) => {
      activeAbortRef.current?.abort();
      if (!params.q.trim()) {
        setData(null);
        setLoading(false);
        setError(null);
        return;
      }

      const cacheKey = `search:${params.q}|${params.type}|${params.order}|${params.time}|${params.category}|${params.page}`;
      if (!bypassCache) {
        const cached = getViewCache<SearchPageData>(cacheKey);
        if (cached) {
          setData(cached);
          setLoading(false);
          setError(null);
          return;
        }
      }

      const controller = new AbortController();
      activeAbortRef.current = controller;
      const seq = ++requestSeqRef.current;

      setLoading(true);
      setError(null);
      saveRecentQuery(params.q);
      setRecentQueries(readRecentQueries());

      api
        .search(
          {
            q: params.q.trim(),
            type: params.type,
            order: params.order,
            time: params.time,
            category: params.type === '0' && params.category ? params.category : undefined,
            page: params.page,
          },
          { signal: controller.signal }
        )
        .then((res) => {
          if (controller.signal.aborted || seq !== requestSeqRef.current) return;
          setViewCache(cacheKey, res);
          setData(res);
          setLoading(false);
        })
        .catch((err) => {
          if (
            controller.signal.aborted ||
            (err instanceof ApiError && err.code === 'ABORTED') ||
            seq !== requestSeqRef.current
          ) {
            return;
          }
          setError(err instanceof Error ? err.message : '搜索请求失败');
          setLoading(false);
        });
    },
    []
  );

  useEffect(() => {
    executeFetch({
      q: urlQ,
      type: urlType,
      order: urlOrder,
      time: urlTime,
      category: urlCategory,
      page: urlPage,
    });
    return () => {
      activeAbortRef.current?.abort();
    };
  }, [urlQ, urlType, urlOrder, urlTime, urlCategory, urlPage, executeFetch]);

  const pushSearchUrl = (
    overrides: Partial<{
      q: string;
      type: string;
      order: string;
      time: string;
      category: string;
      page: number;
    }>,
    forceFresh = false
  ) => {
    const next = {
      q: overrides.q !== undefined ? overrides.q : inputQ.trim(),
      type: overrides.type !== undefined ? overrides.type : scopeType,
      order: overrides.order !== undefined ? overrides.order : order,
      time: overrides.time !== undefined ? overrides.time : timeRange,
      category: overrides.category !== undefined ? overrides.category : category,
      page: overrides.page !== undefined ? overrides.page : 1,
    };

    const qs = new URLSearchParams();
    if (next.q) qs.set('q', next.q);
    if (next.type && next.type !== '0') qs.set('type', next.type);
    if (next.order && next.order !== 'mr') qs.set('order', next.order);
    if (next.time && next.time !== 'a') qs.set('time', next.time);
    if (next.type === '0' && next.category) qs.set('category', next.category);
    if (next.page > 1) qs.set('page', String(next.page));

    const nextHash = qs.toString() ? `#search?${qs.toString()}` : '#search';
    const sameSearch = next.q === urlQ && next.type === urlType && next.order === urlOrder &&
      next.time === urlTime && (next.type === '0' ? next.category : '') === urlCategory && next.page === urlPage;
    if (sameSearch && forceFresh) {
      executeFetch(next, true);
    } else {
      navigate(nextHash);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    pushSearchUrl({ q: inputQ.trim(), page: 1 }, true);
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
    <div className="folio-page explore-search-page">
      <header className="explore-hero-box">
        <div className="explore-title-line">
          <div>
            <p className="colophon-kicker">DISCOVERY & COMBINATORIAL SEARCH</p>
            <h1>探索作品</h1>
          </div>
          {items.length > 0 && (
            <button
              type="button"
              className={`folio-btn subtle sm ${selection.onlineBatchMode ? 'active' : ''}`}
              onClick={() => setBatchMode('online', !selection.onlineBatchMode)}
            >
              <CheckSquare size={14} />
              <span>{selection.onlineBatchMode ? '退出多选' : '多选批量入列'}</span>
            </button>
          )}
        </div>

        <form className="explore-search-form" onSubmit={handleSubmit}>
          <div className="explore-input-shell">
            <Search size={17} className="explore-search-icon" />
            <input
              id="search-q"
              type="search"
              value={inputQ}
              onChange={(e) => setInputQ(e.target.value)}
              placeholder="输入作品名、作者、标签…（支持 全彩 +纯爱 必含，-猎奇 排除）"
              aria-label="搜索关键词"
              autoComplete="off"
            />
            {inputQ && (
              <button
                type="button"
                className="input-clear-btn"
                onClick={() => setInputQ('')}
                aria-label="清空输入"
              >
                <X size={14} />
              </button>
            )}
          </div>
          <button type="submit" id="search-btn" className="folio-btn primary lg">
            检索
          </button>
        </form>

        {/* Filter Controls */}
        <div className="explore-filters-row" id="search-toolbar">
          <label className="filter-select-pill">
            <span>范围</span>
            <select
              id="search-type"
              value={scopeType}
              onChange={(e) => {
                setScopeType(e.target.value);
                if (inputQ.trim()) pushSearchUrl({ type: e.target.value, page: 1 });
              }}
            >
              <option value="0">全站综合</option>
              <option value="1">作品标题</option>
              <option value="2">作者 / 画师</option>
              <option value="3">作品标签</option>
              <option value="4">登场角色</option>
            </select>
          </label>

          <label className="filter-select-pill">
            <span>排序</span>
            <select
              id="search-order"
              value={order}
              onChange={(e) => {
                setOrder(e.target.value);
                if (inputQ.trim()) pushSearchUrl({ order: e.target.value, page: 1 });
              }}
            >
              <option value="mr">最新上传</option>
              <option value="mv">最多浏览</option>
              <option value="tf">最多喜欢</option>
              <option value="mp">最多页数</option>
            </select>
          </label>

          <label className="filter-select-pill">
            <span>时段</span>
            <select
              id="search-time"
              value={timeRange}
              onChange={(e) => {
                setTimeRange(e.target.value);
                if (inputQ.trim()) pushSearchUrl({ time: e.target.value, page: 1 });
              }}
            >
              <option value="a">全部时间</option>
              <option value="t">今日之内</option>
              <option value="w">最近一周</option>
              <option value="m">最近一月</option>
            </select>
          </label>

          {scopeType === '0' && (
            <label className="filter-select-pill">
              <span>分区</span>
              <select
                id="search-category"
                value={category}
                onChange={(e) => {
                  setCategory(e.target.value);
                  if (inputQ.trim()) pushSearchUrl({ category: e.target.value, page: 1 });
                }}
              >
                <option value="">全部分类</option>
                <option value="doujin">同人志</option>
                <option value="single">单行本</option>
                <option value="short">短篇</option>
                <option value="hanman">韩漫</option>
                <option value="meiman">美漫</option>
                <option value="3D">3D 作品</option>
                <option value="another">其他</option>
              </select>
            </label>
          )}
        </div>
      </header>

      {/* Starter & Recent Query Studio when idle */}
      {!urlQ && !loading && (
        <section className="explore-starter-panel">
          <div className="starter-block">
            <span className="section-kicker">
              <Sparkles size={13} style={{ verticalAlign: '-2px' }} /> 灵感检索词 · COMBINATORS
            </span>
            <div className="starter-chips">
              {STARTER_CHIPS.map((chip) => (
                <button
                  key={chip.query}
                  type="button"
                  className="folio-tag-chip"
                  onClick={() => pushSearchUrl({ q: chip.query, page: 1 })}
                >
                  #{chip.label}
                </button>
              ))}
            </div>
          </div>

          {recentQueries.length > 0 && (
            <div className="starter-block">
              <div className="starter-head-inline">
                <span className="section-kicker">近期检索记录 · RECENT</span>
                <button
                  type="button"
                  className="folio-link-btn"
                  onClick={() => {
                    localStorage.removeItem(RECENT_SEARCH_KEY);
                    setRecentQueries([]);
                  }}
                >
                  清空记录
                </button>
              </div>
              <div className="starter-chips">
                {recentQueries.map((rq) => (
                  <button
                    key={rq}
                    type="button"
                    className="folio-tag-chip"
                    onClick={() => pushSearchUrl({ q: rq, page: 1 })}
                  >
                    <Compass size={12} />
                    <span>{rq}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>
      )}

      {/* Results Area */}
      {loading && (
        <div id="search-comic-grid" className="folio-grid density-normal">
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
            onClick={() =>
              executeFetch(
                {
                  q: urlQ,
                  type: urlType,
                  order: urlOrder,
                  time: urlTime,
                  category: urlCategory,
                  page: urlPage,
                },
                true
              )
            }
          >
            重新尝试
          </button>
        </div>
      )}

      {!loading && !error && urlQ && data && items.length === 0 && (
        <div id="search-comic-grid" className="folio-empty-monograph">
          <h3>未能检索到与「{urlQ}」匹配的作品</h3>
          <p>请检查拼写、切换搜索范围，或减少排除限定词后再试。</p>
        </div>
      )}

      {!loading && !error && items.length > 0 && (
        <>
          <div className="results-meta-strip">
            <span>
              共检索到 <strong>{(data?.total || items.length).toLocaleString()}</strong> 部作品 · 第{' '}
              {data?.current_page || urlPage} / {data?.page_count || 1} 页
            </span>
          </div>

          <div id="search-comic-grid" className="folio-grid density-normal">
            {items.map((item) => {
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
                  readHref={localBook ? localReaderHref(localBook, bm?.chapter) : undefined}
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
                      { shiftKey, orderedIds, orderedMeta }
                    )
                  }
                />
              );
            })}
          </div>

          <Pagination
            currentPage={data?.current_page || urlPage}
            pageCount={data?.page_count || 1}
            totalItems={data?.total}
            onPageChange={(p) => pushSearchUrl({ page: p })}
          />
        </>
      )}

      <OnlineBatchBar
        currentItems={items}
        pageCount={data?.page_count || 1}
        fetchPageItems={(p, signal) =>
          api
            .search(
              {
                q: urlQ,
                type: urlType,
                order: urlOrder,
                time: urlTime,
                category: urlType === '0' && urlCategory ? urlCategory : undefined,
                page: p,
              },
              { signal }
            )
            .then((r) => r.items || [])
        }
      />
    </div>
  );
};
