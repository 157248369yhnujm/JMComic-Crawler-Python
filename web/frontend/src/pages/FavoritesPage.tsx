import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Bookmark, CheckSquare, KeyRound, LogOut, RefreshCw } from 'lucide-react';
import { api, ApiError } from '../api/client';
import { FolioCard } from '../components/FolioCard';
import { OnlineBatchBar } from '../components/OnlineBatchBar';
import { Pagination } from '../components/Pagination';
import {
  checkAuthStatus,
  getAuthSnapshot,
  loginAccount,
  logoutAccount,
  setCachedFavorite,
  useAuth,
} from '../stores/authStore';
import { getUnifiedBookmark, useBookmarkVersion } from '../stores/bookmarkStore';
import { useLibrary } from '../stores/libraryStore';
import { getRouteSnapshot, navigate, useRoute } from '../stores/routerStore';
import {
  setBatchMode,
  syncOnlineSelectionScope,
  toggleOnlineSelect,
  useSelection,
} from '../stores/selectionStore';
import { showToast } from '../stores/toastStore';
import type { FavoriteFolder, SearchItem, SearchPageData } from '../types/models';
import { localReaderHref } from '../utils/format';

export const FavoritesPage: React.FC = () => {
  const route = useRoute();
  const auth = useAuth();
  const library = useLibrary();
  const selection = useSelection();
  const bmVersion = useBookmarkVersion();

  const folderId = route.query.get('folder_id') || '0';
  const orderBy = route.query.get('order_by') || 'mr';
  const page = Math.max(1, Number(route.query.get('page') || '1') || 1);

  const [usernameInput, setUsernameInput] = useState('');
  const [passwordInput, setPasswordInput] = useState('');
  const [loginError, setLoginError] = useState<string | null>(null);

  const [data, setData] = useState<SearchPageData | null>(null);
  const [folders, setFolders] = useState<FavoriteFolder[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const abortRef = useRef<AbortController | null>(null);
  const removingIds = useRef(new Set<string>());

  useEffect(() => {
    document.title = '我的收藏 · JM Reader';
    if (!auth.initialized) {
      void checkAuthStatus();
    }
  }, []);

  useEffect(() => {
    syncOnlineSelectionScope(`favorites:${auth.username ?? ''}|${folderId}|${orderBy}`);
  }, [auth.username, folderId, orderBy]);

  useEffect(() => {
    if (!auth.loggedIn) {
      setData(null);
      setFolders([]);
      setLoading(false);
      setError(null);
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);

    api
      .getFavorites(
        { page, order_by: orderBy, folder_id: folderId },
        { signal: controller.signal }
      )
      .then((res) => {
        if (controller.signal.aborted) return;
        if (page > 1 && !res.items?.length) {
          updateUrl({ page: Math.min(page - 1, Math.max(1, res.page_count || 1)) });
          return;
        }
        setData(res);
        if (Array.isArray(res.folder_list)) setFolders(res.folder_list);
        for (const it of res.items || []) {
          setCachedFavorite(String(it.album_id), true);
        }
        setLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted || (err instanceof ApiError && err.code === 'ABORTED')) {
          return;
        }
        setError(err instanceof Error ? err.message : '读取收藏夹失败');
        setLoading(false);
      });

    return () => controller.abort();
  }, [auth.loggedIn, auth.username, folderId, orderBy, page, refreshTick]);

  const updateUrl = (next: { folder_id?: string; order_by?: string; page?: number }) => {
    const f = next.folder_id ?? folderId;
    const o = next.order_by ?? orderBy;
    const p = next.page ?? 1;
    const qs = new URLSearchParams();
    if (f && f !== '0') qs.set('folder_id', f);
    if (o && o !== 'mr') qs.set('order_by', o);
    if (p > 1) qs.set('page', String(p));
    navigate(qs.toString() ? `#favorites?${qs.toString()}` : '#favorites');
  };

  const handleLoginSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!usernameInput.trim() || !passwordInput.trim() || auth.loading) return;
    setLoginError(null);
    try {
      await loginAccount(usernameInput.trim(), passwordInput);
      setPasswordInput('');
      showToast('已登录云端收藏账户', 'success');
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : '登录失败');
    }
  };

  const handleLogout = async () => {
    try {
      await logoutAccount();
      showToast('已安全退出登录', 'info');
    } catch (error) {
      showToast(error instanceof Error ? error.message : '退出登录失败', 'error');
    }
  };

  const handleRemoveFavorite = async (albumId: string) => {
    if (removingIds.current.has(albumId)) return;
    removingIds.current.add(albumId);
    const account = auth.username;
    try {
      await api.removeFavorite(albumId);
      const currentAuth = getAuthSnapshot();
      if (!currentAuth.loggedIn || currentAuth.username !== account) return;
      setCachedFavorite(albumId, false);
      showToast(`已从收藏夹移除 JM${albumId}`, 'info');

      if (getRouteSnapshot().rawHash === route.rawHash) {
        const remaining = (data?.items || []).filter((item) => String(item.album_id) !== albumId);
        if (remaining.length === 0 && page > 1) updateUrl({ page: page - 1 });
        setData((previous) => previous && ({
          ...previous,
          items: previous.items.filter((item) => String(item.album_id) !== albumId),
          total: Math.max(0, previous.total - Number(previous.items.some((item) => String(item.album_id) === albumId))),
        }));
      }
      abortRef.current?.abort();
      setRefreshTick((tick) => tick + 1);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '取消收藏失败', 'error');
    } finally {
      removingIds.current.delete(albumId);
    }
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

  if (!auth.loggedIn) {
    return (
      <div className="folio-page favorites-vault-page">
        <div className="vault-signin-atelier">
          <div className="signin-seal-icon">
            <KeyRound size={22} />
          </div>
          <p className="colophon-kicker">CLOUD COLLECTOR VAULT</p>
          <h1>登录云端收藏夹</h1>
          <p className="signin-desc">
            连接您的 JM 账户以同步收藏目录、分组筛选或一键归档至本地书架。如需开机自动恢复会话，可在「偏好设置」中保存凭据。
          </p>

          <form className="signin-form" onSubmit={handleLoginSubmit}>
            <div className="signin-field">
              <label htmlFor="login-username">账号名称</label>
              <input
                id="login-username"
                type="text"
                value={usernameInput}
                onChange={(e) => setUsernameInput(e.target.value)}
                placeholder="输入用户名"
                autoComplete="username"
                required
              />
            </div>

            <div className="signin-field">
              <label htmlFor="login-password">登录密码</label>
              <input
                id="login-password"
                type="password"
                value={passwordInput}
                onChange={(e) => setPasswordInput(e.target.value)}
                placeholder="输入密码"
                autoComplete="current-password"
                required
              />
            </div>

            {loginError && <p className="signin-error">{loginError}</p>}

            <button
              type="submit"
              id="login-btn"
              className="folio-btn seal-cta full-width"
              disabled={auth.loading}
            >
              {auth.loading ? '正在认证会话…' : '登录并同步收藏'}
            </button>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="folio-page favorites-vault-page">
      <header className="charts-header">
        <div className="charts-title-row">
          <div>
            <p className="colophon-kicker">COLLECTOR VAULT · @{auth.username}</p>
            <h1>
              <Bookmark size={22} style={{ verticalAlign: '-3px', marginRight: 8 }} />
              我的收藏
            </h1>
          </div>

          <div className="charts-top-controls">
            <label className="filter-select-pill">
              <span>收藏夹</span>
              <select
                id="fav-folder"
                aria-label="收藏夹分组"
                value={folderId}
                onChange={(e) => updateUrl({ folder_id: e.target.value, page: 1 })}
              >
                <option value="0">全部收藏</option>
                {folders.map((f) => (
                  <option key={f.folder_id} value={String(f.folder_id)}>
                    {f.name}
                  </option>
                ))}
              </select>
            </label>

            <label className="filter-select-pill">
              <span>排序</span>
              <select
                id="fav-order"
                aria-label="收藏排序"
                value={orderBy}
                onChange={(e) => updateUrl({ order_by: e.target.value, page: 1 })}
              >
                <option value="mr">最新收藏</option>
                <option value="mv">最多浏览</option>
              </select>
            </label>

            <button
              type="button"
              className="folio-btn subtle sm"
              onClick={() => setRefreshTick((t) => t + 1)}
            >
              <RefreshCw size={13} /> 刷新
            </button>

            <button
              type="button"
              className={`folio-btn subtle sm ${selection.onlineBatchMode ? 'active' : ''}`}
              onClick={() => setBatchMode('online', !selection.onlineBatchMode)}
            >
              <CheckSquare size={13} />
              <span>{selection.onlineBatchMode ? '退出多选' : '多选归档'}</span>
            </button>

            <button type="button" className="folio-btn ghost sm" onClick={handleLogout}>
              <LogOut size={13} /> 退出登录
            </button>
          </div>
        </div>
      </header>

      <div id="fav-content">
        {loading && (
          <div className="folio-grid density-normal">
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
              onClick={() => setRefreshTick((t) => t + 1)}
            >
              重试读取
            </button>
          </div>
        )}

        {!loading && !error && items.length === 0 && (
          <div className="folio-empty-monograph">
            <h3>当前收藏夹暂无作品</h3>
            <p>浏览任意作品详情页点击「收藏」，即可归入此处。</p>
          </div>
        )}

        {!loading && !error && items.length > 0 && (
          <>
            <div className="results-meta-strip">
              <span>
                当前分组共 <strong>{(data?.total || items.length).toLocaleString()}</strong> 部收藏
              </span>
            </div>

            <div className="folio-grid density-normal">
              {items.map((item) => {
                const aid = String(item.album_id);
                const owned = library.ownedIds.has(aid);
                const localBook = owned ? library.albumById.get(aid) : undefined;
                const bm = getUnifiedBookmark({ albumId: aid });
                const detailQs = new URLSearchParams({ source: 'favorites' });
                if (folderId && folderId !== '0') detailQs.set('folder_id', folderId);

                return (
                  <FolioCard
                    key={aid}
                    kind="online"
                    id={aid}
                    albumId={aid}
                    title={item.name}
                    subtitle={item.author || `JM·${aid}`}
                    detailHref={`#album/${encodeURIComponent(aid)}?${detailQs.toString()}`}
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
                    onRemoveFavorite={() => void handleRemoveFavorite(aid)}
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
      </div>

      <OnlineBatchBar
        currentItems={items}
        pageCount={data?.page_count || 1}
        fetchPageItems={(p, signal) =>
          api
            .getFavorites({ page: p, order_by: orderBy, folder_id: folderId }, { signal })
            .then((r) => r.items || [])
        }
      />
    </div>
  );
};
