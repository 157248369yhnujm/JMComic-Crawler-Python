import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  BookOpen,
  Compass,
  Download,
  Library,
  Search,
  Settings,
  Shuffle,
  SunMoon,
  Tag,
} from 'lucide-react';
import { api } from '../api/client';
import { getAlbumSearchBlob, useLibrary } from '../stores/libraryStore';
import { navigate } from '../stores/routerStore';
import { setThemeMode, useTheme } from '../stores/themeStore';
import { showToast } from '../stores/toastStore';
import { refreshDownloads } from '../stores/transferStore';
import { localBookKey, localReaderHref } from '../utils/format';
import { dispatchQueueTokens, parseQueueInput } from '../utils/queueParser';
import { normalizeTagToken } from '../utils/tagLogic';

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onOpenTagStudio: () => void;
}

interface PaletteEntry {
  id: string;
  group: string;
  title: string;
  subtitle?: string;
  coverUrl?: string;
  icon?: React.ReactNode;
  onSelect: () => void;
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  open,
  onClose,
  onOpenTagStudio,
}) => {
  const library = useLibrary();
  const theme = useTheme();

  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (open) {
      setQuery('');
      setActiveIndex(0);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [open]);

  const trimmed = query.trim();
  const parsedIds = useMemo(() => parseQueueInput(trimmed), [trimmed]);

  const localMatches = useMemo(() => {
    if (!trimmed) return library.albums.slice(0, 5);
    const terms = normalizeTagToken(trimmed).split(' ').filter(Boolean);
    if (terms.length === 0) return [];

    const matches = [];
    for (const book of library.albums) {
      const blob = getAlbumSearchBlob(book);
      let ok = true;
      for (const term of terms) {
        if (!blob.includes(term)) {
          ok = false;
          break;
        }
      }
      if (ok) {
        matches.push(book);
        if (matches.length >= 8) break;
      }
    }
    return matches;
  }, [trimmed, library.albums]);

  const entries = useMemo<PaletteEntry[]>(() => {
    const list: PaletteEntry[] = [];

    // 1. Direct ID recognition (JM123456 / 123456 / p12345 / URLs)
    if (parsedIds.valid.length > 0 && parsedIds.invalid.length === 0) {
      const first = parsedIds.valid[0];
      if (parsedIds.valid.length === 1 && first.kind === 'album') {
        list.push({
          id: `open-jm-${first.id}`,
          group: '编号直达 · DIRECT ID',
          title: `打开作品 JM${first.id} 典藏详情`,
          subtitle: library.ownedIds.has(first.id) ? '已在本地书架中' : '在线拉取元数据与章节',
          icon: <BookOpen size={15} />,
          onSelect: () => {
            onClose();
            navigate(`#album/${first.id}`);
          },
        });
      }

      list.push({
        id: 'enqueue-ids',
        group: '编号直达 · DIRECT ID',
        title:
          parsedIds.valid.length === 1
            ? `将 ${first.kind === 'photo' ? `章节 p${first.id}` : `作品 JM${first.id}`} 加入下载队列`
            : `批量将 ${parsedIds.valid.length} 个编号加入下载队列`,
        subtitle: '自动去重并后台并行入列',
        icon: <Download size={15} />,
        onSelect: async () => {
          onClose();
          const res = await dispatchQueueTokens(trimmed, {
            startAlbumDownload: (id) => api.startAlbumDownload(id),
            startPhotoDownload: (id) => api.startPhotoDownload(id),
          });
          void refreshDownloads();
          showToast(res.message, res.failedTokens.length ? 'warning' : 'success');
        },
      });
    }

    // 2. Online Search Jump
    if (trimmed) {
      list.push({
        id: 'search-online',
        group: '全站检索 · EXPLORE',
        title: `在全站探索「${trimmed}」`,
        subtitle: '支持 +必含词、-排除词 组合检索',
        icon: <Compass size={15} />,
        onSelect: () => {
          onClose();
          navigate(`#search?q=${encodeURIComponent(trimmed)}`);
        },
      });
    }

    // 3. Local Archive Instant Matches
    for (const book of localMatches) {
      const key = localBookKey(book);
      list.push({
        id: `local-${key}`,
        group: trimmed ? `本地藏书匹配 (${localMatches.length}+)` : '近期馆藏 · ARCHIVE',
        title: book.album_title || book.title,
        subtitle: `${book.album_id ? `JM·${book.album_id} · ` : ''}${book.image_count} 页`,
        coverUrl: book.album_id
          ? `/api/local/cover/${encodeURIComponent(book.album_id)}`
          : undefined,
        onSelect: () => {
          onClose();
          navigate(`#local/${encodeURIComponent(key)}`);
        },
      });
    }

    // 4. Studio Quick Commands when query is empty or matches command keywords
    if (!trimmed || '随机手气书架标签主题设置下载'.includes(trimmed)) {
      if (library.albums.length > 0) {
        list.push({
          id: 'cmd-random-local',
          group: '快捷指令 · STUDIO ACTIONS',
          title: '手气不错 · 随机翻开一册本地藏书',
          subtitle: `从 ${library.albums.length.toLocaleString()} 部馆藏中抽选并直接进入沉浸阅读`,
          icon: <Shuffle size={15} />,
          onSelect: () => {
            const available = library.albums.filter((b) => b.local_available);
            const pool = available.length > 0 ? available : library.albums;
            const picked = pool[Math.floor(Math.random() * pool.length)];
            onClose();
            if (picked) {
              navigate(localReaderHref(picked));
            }
          },
        });
      }

      list.push({
        id: 'cmd-tag-studio',
        group: '快捷指令 · STUDIO ACTIONS',
        title: '打开标签治理台',
        subtitle: '重命名、合并同义词、调整分类与隐藏规则',
        icon: <Tag size={15} />,
        onSelect: () => {
          onClose();
          onOpenTagStudio();
        },
      });

      list.push({
        id: 'cmd-toggle-theme',
        group: '快捷指令 · STUDIO ACTIONS',
        title: `切换为${theme.resolvedTheme === 'dark' ? '和纸浅色' : '画廊深色'}主题`,
        subtitle: '即时切换全局视觉光效',
        icon: <SunMoon size={15} />,
        onSelect: () => {
          setThemeMode(theme.resolvedTheme === 'dark' ? 'light' : 'dark');
          onClose();
        },
      });

      list.push({
        id: 'cmd-local-shelf',
        group: '快捷指令 · STUDIO ACTIONS',
        title: '前往本地书架',
        icon: <Library size={15} />,
        onSelect: () => {
          onClose();
          navigate('#local');
        },
      });

      list.push({
        id: 'cmd-settings',
        group: '快捷指令 · STUDIO ACTIONS',
        title: '前往系统偏好设置',
        icon: <Settings size={15} />,
        onSelect: () => {
          onClose();
          navigate('#settings');
        },
      });
    }

    return list;
  }, [trimmed, parsedIds, localMatches, library.albums, library.ownedIds, theme.resolvedTheme, onClose, onOpenTagStudio]);

  useEffect(() => {
    setActiveIndex(0);
  }, [trimmed]);

  if (!open) return null;

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIndex((i) => (entries.length > 0 ? (i + 1) % entries.length : 0));
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIndex((i) =>
        entries.length > 0 ? (i - 1 + entries.length) % entries.length : 0
      );
      return;
    }
    if (e.key === 'Enter' && entries[activeIndex]) {
      e.preventDefault();
      entries[activeIndex].onSelect();
    }
  };

  // Group entries preserving order
  const grouped: Array<{ group: string; items: Array<{ entry: PaletteEntry; idx: number }> }> = [];
  entries.forEach((entry, idx) => {
    const last = grouped[grouped.length - 1];
    if (last && last.group === entry.group) {
      last.items.push({ entry, idx });
    } else {
      grouped.push({ group: entry.group, items: [{ entry, idx }] });
    }
  });

  return (
    <div
      className="folio-modal-backdrop command-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="folio-command-palette"
        role="dialog"
        aria-modal="true"
        aria-label="全域指令与检索台"
        onKeyDown={handleKeyDown}
      >
        <div className="command-input-bar">
          <Search size={17} className="command-search-icon" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索本地藏书、全站作品，或粘贴 JM123456 / p章节号直达…"
            aria-label="全域指令与检索输入"
          />
          <kbd className="command-esc-hint" onClick={onClose}>
            ESC
          </kbd>
        </div>

        <div className="command-results-scroll">
          {grouped.map((grp) => (
            <div key={grp.group} className="command-group">
              <div className="command-group-label">{grp.group}</div>
              {grp.items.map(({ entry, idx }) => (
                <button
                  key={entry.id}
                  type="button"
                  className={`command-item ${idx === activeIndex ? 'is-selected' : ''}`}
                  onMouseEnter={() => setActiveIndex(idx)}
                  onClick={entry.onSelect}
                >
                  {entry.coverUrl ? (
                    <img
                      src={entry.coverUrl}
                      alt=""
                      className="command-item-thumb"
                      loading="lazy"
                    />
                  ) : (
                    <span className="command-item-icon">{entry.icon}</span>
                  )}
                  <span className="command-item-body">
                    <strong>{entry.title}</strong>
                    {entry.subtitle && <small>{entry.subtitle}</small>}
                  </span>
                  <ArrowRight size={14} className="command-item-arrow" />
                </button>
              ))}
            </div>
          ))}
        </div>

        <footer className="command-footer">
          <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
          <span><kbd>↵</kbd> 执行</span>
          <span>支持多编号空格分隔一键入列</span>
        </footer>
      </div>
    </div>
  );
};
