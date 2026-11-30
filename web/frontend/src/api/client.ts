import type {
  AlbumDetail,
  AlbumTagInfo,
  BatchDownloadMetaItem,
  BatchDownloadResult,
  DownloadExtras,
  DownloadListResponse,
  DownloadTask,
  FavoriteStatus,
  LocalAlbum,
  LocalCheckResult,
  LoginStatus,
  PhotoDetail,
  ProxyTestResult,
  SearchPageData,
  TagCatalogResponse,
  TagRuleAction,
  TagSyncStatus,
  UserSettings,
} from '../types/models';

export const DEFAULT_TIMEOUT = 30_000;

export class ApiError extends Error {
  readonly code: string | null;
  readonly httpStatus: number;

  constructor(message: string, code?: string | null, httpStatus = 0) {
    super(message);
    this.name = 'ApiError';
    this.code = code || null;
    this.httpStatus = httpStatus;
  }
}

export interface RequestOptions extends Omit<RequestInit, 'headers'> {
  timeout?: number;
  headers?: Record<string, string>;
}

async function fetchJson(url: string, options: RequestOptions): Promise<{ response: Response; json: unknown }> {
  const { timeout = DEFAULT_TIMEOUT, signal, ...fetchOptions } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  const onCallerAbort = () => controller.abort();

  if (signal?.aborted) onCallerAbort();
  else signal?.addEventListener('abort', onCallerAbort, { once: true });

  try {
    const response = await fetch(url, { ...fetchOptions, signal: controller.signal });
    try {
      const json: unknown = await response.json();
      return { response, json };
    } catch (error) {
      if (controller.signal.aborted || (error instanceof Error && error.name === 'AbortError')) throw error;
      throw new ApiError(`服务器返回非 JSON（HTTP ${response.status}）`, 'BAD_JSON', response.status);
    }
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (controller.signal.aborted || (error instanceof Error && error.name === 'AbortError')) {
      if (signal?.aborted) throw new ApiError('请求已取消', 'ABORTED');
      throw new ApiError('请求超时', 'TIMEOUT');
    }
    const message = error instanceof Error ? error.message : String(error || '');
    if (error instanceof TypeError || /Failed to fetch|NetworkError/i.test(message)) {
      throw new ApiError('无法连接到服务器，请确认服务已启动', 'NETWORK');
    }
    throw new ApiError(message || '未知错误', 'UNKNOWN');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', onCallerAbort);
  }
}

export async function request<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const { response, json } = await fetchJson(url, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...options.headers },
  });
  const body = json as { success?: boolean; data?: T; error?: string; code?: string } | null;
  if (!response.ok || !body?.success) {
    throw new ApiError(body?.error || `请求失败 (HTTP ${response.status})`, body?.code, response.status);
  }
  return body.data as T;
}

/** Raw JSON request for endpoints without a response envelope. */
export async function requestRawJson<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const { response, json } = await fetchJson(url, options);
  if (!response.ok) {
    const body = json as { error?: string; code?: string } | null;
    throw new ApiError(body?.error || `请求失败 (HTTP ${response.status})`, body?.code, response.status);
  }
  return json as T;
}

export const api = {
  search(
    params: {
      q?: string;
      type?: number | string;
      page?: number;
      order?: string;
      time?: string;
      category?: string;
      sub_category?: string;
    } = {},
    options: RequestOptions = {}
  ) {
    const qs = new URLSearchParams();
    if (params.q) qs.set('q', params.q);
    if (params.type !== undefined && params.type !== '') qs.set('type', String(params.type));
    if (params.page) qs.set('page', String(params.page));
    if (params.order) qs.set('order', params.order);
    if (params.time) qs.set('time', params.time);
    if (params.category) qs.set('category', params.category);
    if (params.sub_category) qs.set('sub_category', params.sub_category);
    return request<SearchPageData>(`/api/search?${qs.toString()}`, options);
  },

  getAlbum(id: string, options: RequestOptions = {}) {
    return request<AlbumDetail>(`/api/album/${encodeURIComponent(id)}`, options);
  },

  getPhoto(id: string, options: RequestOptions = {}) {
    return request<PhotoDetail>(`/api/photo/${encodeURIComponent(id)}`, options);
  },

  getChapterConfig(albumId: string, photoId: string, options: RequestOptions = {}) {
    return requestRawJson<{ numPages: number; bookmarks: number[] }>(
      `/api/okuma/${encodeURIComponent(albumId)}/${encodeURIComponent(photoId)}/config.json`,
      options
    );
  },

  startAlbumDownload(id: string, extras: DownloadExtras = {}, options: RequestOptions = {}) {
    return request<{ task_id: string | null; skipped: boolean; message?: string }>(
      `/api/download/album/${encodeURIComponent(id)}`,
      {
        method: 'POST',
        body: JSON.stringify(extras),
        ...options,
      }
    );
  },

  startPhotoDownload(id: string, extras: DownloadExtras = {}, options: RequestOptions = {}) {
    return request<{ task_id: string }>(`/api/download/photo/${encodeURIComponent(id)}`, {
      method: 'POST',
      body: JSON.stringify(extras),
      ...options,
    });
  },

  startBatchDownload(
    ids: string[],
    payload: {
      type?: 'album' | 'photo';
      dedup?: boolean;
      meta?: BatchDownloadMetaItem[];
    } & DownloadExtras = {},
    options: RequestOptions = {}
  ) {
    return request<BatchDownloadResult>('/api/download/batch', {
      method: 'POST',
      body: JSON.stringify({ ids, type: payload.type || 'album', ...payload }),
      timeout: 120_000,
      ...options,
    });
  },

  getDownloadStatus(taskId: string) {
    return request<DownloadTask>(`/api/download/status/${encodeURIComponent(taskId)}`);
  },

  listDownloads(options: RequestOptions = {}) {
    return request<DownloadListResponse>('/api/download/list', options);
  },

  cancelDownload(taskId: string) {
    return request<{ message: string }>(`/api/download/cancel/${encodeURIComponent(taskId)}`, {
      method: 'POST',
    });
  },

  cancelAllDownloads() {
    return request<{ cancelled: number }>('/api/download/cancel-all', { method: 'POST' });
  },

  clearHistory() {
    return request<{ cleared: number }>('/api/download/history', { method: 'DELETE' });
  },

  getRanking(type: string, page = 1, category = '0', options: RequestOptions = {}) {
    return request<SearchPageData>(
      `/api/ranking/${encodeURIComponent(type)}?page=${page}&category=${encodeURIComponent(category)}`,
      options
    );
  },

  login(username: string, password: string) {
    return request<{ username: string; message: string }>('/api/login', {
      method: 'POST',
      timeout: 65_000,
      body: JSON.stringify({ username, password }),
    });
  },

  loginStatus(options: RequestOptions = {}) {
    return request<LoginStatus>('/api/login/status', options);
  },

  logout() {
    return request<{ message: string }>('/api/logout', { method: 'POST' });
  },

  getFavorites(
    params: { page?: number; order_by?: string; folder_id?: string } = {},
    options: RequestOptions = {}
  ) {
    const qs = new URLSearchParams();
    if (params.page) qs.set('page', String(params.page));
    if (params.order_by) qs.set('order_by', params.order_by);
    if (params.folder_id !== undefined && params.folder_id !== '') {
      qs.set('folder_id', params.folder_id);
    }
    return request<SearchPageData>(`/api/favorites?${qs.toString()}`, options);
  },

  favoriteStatus(albumId: string, options: RequestOptions = {}) {
    return request<FavoriteStatus>(`/api/favorites/status/${encodeURIComponent(albumId)}`, options);
  },

  addFavorite(albumId: string, folderId = '0') {
    return request<FavoriteStatus>(`/api/favorites/add/${encodeURIComponent(albumId)}`, {
      method: 'POST',
      body: JSON.stringify({ folder_id: folderId }),
    });
  },

  removeFavorite(albumId: string) {
    return request<FavoriteStatus>(`/api/favorites/${encodeURIComponent(albumId)}`, {
      method: 'DELETE',
    });
  },

  getSettings(options: RequestOptions = {}) {
    return request<UserSettings>('/api/settings', options);
  },

  updateSettings(settings: Partial<UserSettings>) {
    return request<UserSettings>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  },

  testProxy(proxy: string) {
    return request<ProxyTestResult>('/api/settings/test-proxy', {
      method: 'POST',
      body: JSON.stringify({ proxy }),
    });
  },

  clearCredentials() {
    return request<{ message: string }>('/api/settings/clear-credentials', { method: 'POST' });
  },

  batchCovers(ids: string[], options: RequestOptions = {}) {
    return request<{ covers: Record<string, string> }>('/api/batch-covers', {
      method: 'POST',
      body: JSON.stringify({ ids }),
      ...options,
    });
  },

  getLocalAlbums(
    params: { force?: '0' | '1'; sort_by?: string; sort_order?: 'ASC' | 'DESC' } = {},
    options: RequestOptions = {}
  ) {
    const qs = new URLSearchParams();
    if (params.force !== undefined) qs.set('force', params.force);
    if (params.sort_by) qs.set('sort_by', params.sort_by);
    if (params.sort_order) qs.set('sort_order', params.sort_order);
    const q = qs.toString();
    return request<{ albums: LocalAlbum[] }>(`/api/local/albums${q ? '?' + q : ''}`, options);
  },

  checkLocal(albumId: string, options: RequestOptions = {}) {
    return request<LocalCheckResult>(`/api/local/check/${encodeURIComponent(albumId)}`, options);
  },

  markAlbumRead(albumId: string) {
    return request<undefined>(`/api/local/albums/${encodeURIComponent(albumId)}/read`, {
      method: 'POST',
    });
  },

  batchLocalCovers(ids: string[], options: RequestOptions = {}) {
    return request<{ covers: Record<string, string | null> }>('/api/local/covers-batch', {
      method: 'POST',
      body: JSON.stringify({ ids }),
      ...options,
    });
  },

  deleteLocalAlbums(albums: Array<{ album_id?: string; album_title?: string }>) {
    return request<{
      deleted_count: number;
      deleted_items?: Array<{ album_id?: string | null; album_title?: string; directory?: string | null }>;
      failed_count: number;
      failed_items: Array<{ item: string; reason: string }>;
    }>('/api/local/delete', {
      method: 'POST',
      body: JSON.stringify({ albums }),
    });
  },

  listDirImages(name: string, chapter = '001', options: RequestOptions = {}) {
    const qs = new URLSearchParams({ name, chapter });
    return request<{ images: string[]; count: number }>(
      `/api/local/dir-images?${qs.toString()}`,
      options
    );
  },

  listZipImages(albumId: string, options: RequestOptions = {}) {
    const qs = new URLSearchParams({ album_id: albumId });
    return request<{
      album_title: string;
      chapters: Record<string, { files: string[]; count: number }>;
      total_images: number;
    }>(`/api/local/zip-images?${qs.toString()}`, options);
  },

  getTagCatalog(options: RequestOptions = {}) {
    return request<TagCatalogResponse>('/api/local/tags', options);
  },

  updateTagRule(rule: TagRuleAction) {
    return request<TagCatalogResponse>('/api/local/tags', {
      method: 'POST',
      body: JSON.stringify(rule),
    });
  },

  getAlbumTags(albumId: string, options: RequestOptions = {}) {
    return request<AlbumTagInfo>(`/api/local/albums/${encodeURIComponent(albumId)}/tags`, options);
  },

  setAlbumTags(albumId: string, tags: string[], exclude: string[] = []) {
    return request<undefined>(`/api/local/albums/${encodeURIComponent(albumId)}/tags`, {
      method: 'POST',
      body: JSON.stringify(exclude.length ? { tags, exclude } : { tags }),
    });
  },

  batchSetTags(albumIds: string[], add: string[], remove: string[]) {
    return request<{ updated: number }>('/api/local/tags/batch', {
      method: 'POST',
      body: JSON.stringify({ album_ids: albumIds, add, remove }),
    });
  },

  syncTags(payload: { album_ids?: string[]; force?: boolean } = {}) {
    return request<{ total: number; message?: string }>('/api/local/tags/sync', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  getTagSyncStatus(options: RequestOptions = {}) {
    return request<TagSyncStatus>('/api/local/tags/sync/status', options);
  },
};
