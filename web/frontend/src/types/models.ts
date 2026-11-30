export type ThemeMode = 'auto' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';
export type ReaderCanvasMode = 'auto' | 'ink' | 'paper' | 'warm' | 'oled';
export type ResolvedReaderCanvas = 'ink' | 'paper' | 'warm' | 'oled';

export type ReaderViewMode = 'page' | 'spread' | 'scroll';
export type ReaderDirection = 'ltr' | 'rtl';
export type ReaderFitMode = 'contain' | 'width' | 'height' | 'full';
export type ReaderRotation = 0 | 90 | 180 | 270;

export interface SearchItem {
  album_id: string;
  name: string;
  author: string;
  tags: string[];
  views: string;
  likes: string;
  page_count: number;
}

export interface SearchPageData {
  items: SearchItem[];
  total: number;
  page_count: number;
  page_size?: number;
  current_page: number;
  rank_type?: string;
  folder_list?: FavoriteFolder[];
}

export interface FavoriteFolder {
  folder_id: string;
  name: string;
}

export interface EpisodeItem {
  photo_id: string;
  sort: string;
  title: string;
}

export interface AlbumDetail {
  album_id: string;
  name: string | null;
  description: string | null;
  authors: string[];
  tags: string[];
  works: string[];
  actors: string[];
  views: string | null;
  likes: string | null;
  comment_count: number;
  page_count: number;
  pub_date: string | null;
  update_date: string | null;
  episode_list: EpisodeItem[];
  episode_count: number;
}

export interface PhotoDetail {
  photo_id: string;
  name: string | null;
  album_id: string;
  album_name: string;
  sort: number;
  image_count: number;
  page_arr: string[];
}

export interface DownloadExtras {
  export_zip?: boolean;
  export_pdf?: boolean;
  export_long_img?: boolean;
  force?: boolean;
}

export interface DownloadProgress {
  current_photo: number;
  total_photos: number;
  current_image: number;
  total_images: number;
  current_photo_name: string;
  album_title: string;
  percentage: number;
  downloaded_mb: number;
  total_mb: number;
  download_speed: string;
}

export type DownloadStatus = 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface DownloadTask {
  task_id: string;
  created_at?: number;
  type: 'album' | 'photo';
  jm_id: string;
  status: DownloadStatus;
  progress?: Partial<DownloadProgress>;
  save_path?: string;
  error?: string;
  elapsed?: number;
  extras?: DownloadExtras;
}

export interface DownloadListResponse {
  tasks: DownloadTask[];
  active_count: number;
}

export interface BatchDownloadMetaItem {
  id: string;
  name: string;
  tags?: string[];
  author?: string | string[];
}

export interface BatchDownloadResult {
  task_ids: string[];
  skipped: Array<{ album_id: string; reason: string }>;
  skipped_similar: Array<{ album_id: string; name?: string; reason: string }>;
  failed: Array<{ album_id: string; reason: string }>;
  count: number;
  skipped_count: number;
  skipped_similar_count: number;
  failed_count: number;
}

export interface LoginStatus {
  logged_in: boolean;
  username: string | null;
}

export interface FavoriteStatus {
  logged_in: boolean;
  album_id?: string;
  favorited: boolean | null;
  message?: string;
}

export interface UserSettings {
  download_dir: string;
  proxy: string;
  thread_count_image: number;
  thread_count_photo: number;
  image_suffix: string | null;
  client_impl: 'api' | 'html';
  retry_times: number;
  zip_enabled: boolean;
  zip_delete_after: boolean;
  dedup_similar: boolean;
  jm_username: string;
  jm_password: string;
  max_parallel_downloads: number;
}

export interface ProxyTestResult {
  proxy: string;
  google_accessible: boolean;
  jm_accessible: boolean;
  message: string;
}

export type TagCategoryKey =
  | 'theme'
  | 'type'
  | 'author'
  | 'group'
  | 'language'
  | 'work'
  | 'character'
  | 'other';

export interface TagDetail {
  name: string;
  category: TagCategoryKey | string;
  hidden: boolean;
  aliases: string[];
  count: number;
}

export interface RawTagRecord {
  tag_name: string;
  source: string;
}

export interface LocalChapterInfo {
  album_id?: string;
  photo_id: string;
  sort: string;
  local_image_count: number;
  is_local?: boolean;
}

export interface LocalAlbum {
  album_id: string;
  title: string;
  album_title: string;
  album_dir: string;
  album_dir_effective: string;
  zip_path: string | null;
  cover_cache_path: string | null;
  image_count: number;
  chapter_count: number;
  total_size_bytes: number;
  total_size_mb: number;
  mtime: number;
  created_at: number;
  updated_at: number;
  last_read_at: number | null;
  has_zip: boolean;
  zip_only: boolean;
  local_available: boolean;
  prefer_zip: boolean;
  chapters: LocalChapterInfo[];
  chapter_prefixes: string[];
  chapter_counts: Record<string, number>;
  tags: string[];
  tag_details: TagDetail[];
  tag_search: string[];
}

export interface LocalCheckResult {
  has_local: boolean;
  mode?: 'zip' | 'dir';
  directory_chapters?: string[];
  zip_preferred_chapters?: string[];
  prefer_zip?: boolean;
  album_dir?: string | null;
  album_id: string;
  chapters?: string[];
}

export interface AlbumTagInfo {
  tags: string[];
  tag_details: TagDetail[];
  tag_search: string[];
  all_tags: TagDetail[];
  manual_tags: string[];
  manual_tags_canonical?: string[];
  raw_tags: RawTagRecord[];
}

export interface TagCatalogResponse {
  categories: Record<string, string>;
  tags: TagDetail[];
}

export type TagRuleAction =
  | { action: 'rename'; name: string; target: string }
  | { action: 'merge'; name: string; target: string }
  | { action: 'update'; name: string; category?: string; hidden?: boolean }
  | { action: 'reset'; name: string };

export interface TagSyncStatus {
  running: boolean;
  total: number;
  done: number;
  failed: number;
  current: string;
  error: string;
}

export interface ReaderBookmark {
  photoId?: string;
  chapter?: string;
  curPg: number;
  totalPg?: number;
  updatedAt?: number;
}

export interface RecentReadingEntry {
  key: string;
  id?: string;
  title: string;
  subtitle?: string;
  href: string;
  cover?: string;
  dir?: string;
  aid?: string;
  chapter?: string;
  volume?: string;
  curPg: number;
  totalPg: number;
  updatedAt: number;
}
