import React, { useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  BookOpen,
  ExternalLink,
  HardDrive,
  Tag,
  Trash2,
} from 'lucide-react';
import { BookTagModal } from '../components/BookTagModal';
import { getUnifiedBookmark, useBookmarkVersion } from '../stores/bookmarkStore';
import { deleteLocalBooks, findLocalBook, loadLocalLibrary, useLibrary } from '../stores/libraryStore';
import { navigate, navigateBackFromOverlay, useRoute } from '../stores/routerStore';
import { showToast } from '../stores/toastStore';
import {
  formatArchivalDate,
  formatStorageSize,
  localReaderHref,
} from '../utils/format';
import { DEFAULT_TAG_CATEGORIES } from '../utils/tagLogic';

export const LocalDetailPage: React.FC = () => {
  const route = useRoute();
  const library = useLibrary();
  const bmVersion = useBookmarkVersion();

  const targetKey = route.param || route.query.get('id') || route.query.get('title') || '';

  const [tagModalOpen, setTagModalOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (!library.loadedOnce && !library.loading && !library.error && !library.unavailable) {
      void loadLocalLibrary({ force: false });
    }
  }, [library.loadedOnce, library.loading, library.error, library.unavailable]);

  const book = useMemo(() => findLocalBook(targetKey), [targetKey, library.albums]);

  useEffect(() => {
    if (book) {
      document.title = `${book.album_title || book.title} · 本地藏书`;
    }
  }, [book]);

  const dirBase = useMemo(() => {
    if (!book?.album_dir) return '';
    return book.album_dir.split(/[\\/]/).filter(Boolean).pop() || '';
  }, [book]);

  const bookmark = useMemo(() => {
    void bmVersion;
    if (!book) return null;
    return getUnifiedBookmark({
      albumId: book.album_id,
      dirName: dirBase || book.album_title,
    });
  }, [book, dirBase, bmVersion]);

  const coverUrl = useMemo(() => {
    if (!book) return '';
    if (book.album_id) return `/api/local/cover/${encodeURIComponent(book.album_id)}`;
    if (dirBase) return `/api/local/dir-cover?name=${encodeURIComponent(dirBase)}`;
    return '';
  }, [book, dirBase]);

  const handleDelete = async () => {
    if (!book || deleting) return;
    if (
      !window.confirm(
        `确定要从本地书架永久删除《${book.album_title || book.title}》吗？磁盘文件将被一并移除。`
      )
    ) {
      return;
    }
    setDeleting(true);
    try {
      const res = await deleteLocalBooks([
        { album_id: book.album_id || undefined, album_title: book.album_title || book.title },
      ]);
      if (res.deleted_count > 0) {
        showToast('已从本地书架删除', 'success');
        navigate('#local');
      } else {
        showToast(res.failed_items?.[0]?.reason || '删除失败', 'error');
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : '删除失败', 'error');
    } finally {
      setDeleting(false);
    }
  };

  if (library.loading && !library.loadedOnce) {
    return (
      <div className="folio-page colophon-detail-page">
        <div className="folio-state-block">
          <div className="folio-spinner" />
          <p>正在调取馆藏档案…</p>
        </div>
      </div>
    );
  }

  if (!book && (library.error || library.unavailable)) {
    return (
      <div className="folio-page colophon-detail-page">
        <div className="folio-empty-monograph" role="alert">
          <h3>本地书架未能读取</h3>
          <p>{library.error || '书架数据库不可用'}</p>
          <button type="button" className="folio-btn primary" onClick={() => void loadLocalLibrary()}>
            重试
          </button>
        </div>
      </div>
    );
  }

  if (!book) {
    return (
      <div className="folio-page colophon-detail-page">
        <div className="folio-empty-monograph">
          <h3>未在本地书架中找到该藏书</h3>
          <p>文件可能已被移动或删除，请返回书架重新扫描目录。</p>
          <button type="button" className="folio-btn primary" onClick={() => navigate('#local')}>
            返回本地书架
          </button>
        </div>
      </div>
    );
  }

  const chapters =
    book.chapter_prefixes && book.chapter_prefixes.length > 0 ? book.chapter_prefixes : ['001'];

  const groupedTags = new Map<string, string[]>();
  for (const td of book.tag_details || []) {
    if (td.hidden) continue;
    const cat = td.category || 'other';
    const arr = groupedTags.get(cat) || [];
    arr.push(td.name);
    groupedTags.set(cat, arr);
  }

  return (
    <div className="folio-page colophon-detail-page">
      {/* Subtle Ambient Aura */}
      {coverUrl && (
        <div className="colophon-aura" aria-hidden="true">
          <img src={coverUrl} alt="" />
        </div>
      )}

      <div className="colophon-top-nav">
        <button
          type="button"
          className="folio-btn subtle sm"
          onClick={() => navigateBackFromOverlay('#local')}
        >
          <ArrowLeft size={14} /> 返回书架
        </button>

        {book.album_id && (
          <a
            href={`#album/${encodeURIComponent(book.album_id)}`}
            className="folio-btn subtle sm"
            onClick={(e) => {
              e.preventDefault();
              navigate(`#album/${encodeURIComponent(book.album_id)}`);
            }}
          >
            <ExternalLink size={13} /> 在线详情页
          </a>
        )}
      </div>

      <section className="monograph-spread">
        {/* Left Plinth: Bound Volume */}
        <div className="monograph-cover-column">
          <div className="monograph-cover-frame">
            {coverUrl && <img src={coverUrl} alt={book.album_title || book.title} />}
            <div className="folio-spine-crease" />
          </div>
          <div className="monograph-storage-badge">
            <HardDrive size={13} />
            <span>
              {!book.local_available
                ? '本地文件缺失'
                : book.has_zip
                  ? 'ZIP 归档封装'
                  : '本地图像目录'}
            </span>
          </div>
        </div>

        {/* Right Editorial Colophon */}
        <div className="monograph-info-column">
          <p className="colophon-kicker">
            ARCHIVAL EDITION {book.album_id ? `· JM ${book.album_id}` : '· LOCAL FOLDER'}
          </p>
          <h1 className="monograph-title">{book.album_title || book.title}</h1>

          <div className="monograph-metrics-grid">
            <div>
              <span>总页数</span>
              <strong>{book.image_count} 页</strong>
            </div>
            <div>
              <span>收录章节</span>
              <strong>{book.chapter_count || chapters.length} 章</strong>
            </div>
            <div>
              <span>归档体积</span>
              <strong>{formatStorageSize(book.total_size_bytes, book.total_size_mb)}</strong>
            </div>
            <div>
              <span>入库日期</span>
              <strong>{formatArchivalDate(book.mtime || book.created_at)}</strong>
            </div>
          </div>

          <div className="monograph-cta-bar">
            <button
              type="button"
              id="local-read-btn"
              className="folio-btn seal-cta lg"
              disabled={!book.local_available}
              onClick={() => navigate(localReaderHref(book, bookmark?.chapter))}
            >
              <BookOpen size={17} />
              <span>
                {bookmark && bookmark.curPg > 0
                  ? `继续阅读 · 第 ${bookmark.curPg + 1} 页`
                  : '开始阅读'}
              </span>
            </button>

            {book.album_id && (
              <button
                type="button"
                className="folio-btn subtle"
                onClick={() => setTagModalOpen(true)}
              >
                <Tag size={15} /> 编辑标签
              </button>
            )}

            <button
              type="button"
              id="local-detail-delete-btn"
              className="folio-btn danger-outline"
              disabled={deleting}
              onClick={() => void handleDelete()}
            >
              <Trash2 size={15} /> 删除藏书
            </button>
          </div>

          {/* Categorized Shelf-Filter Tag Matrix */}
          {groupedTags.size > 0 && (
            <div className="monograph-taxonomy-box">
              {Array.from(groupedTags.entries()).map(([cat, names]) => (
                <div key={cat} className="monograph-tag-line">
                  <span className="tag-line-label">{DEFAULT_TAG_CATEGORIES[cat] || cat}</span>
                  <div className="tag-line-chips">
                    {names.map((name) => (
                      <a
                        key={name}
                        href={`#local?tag=${encodeURIComponent(name)}`}
                        className="folio-tag-chip"
                        onClick={(e) => {
                          e.preventDefault();
                          navigate(`#local?tag=${encodeURIComponent(name)}`);
                        }}
                      >
                        #{name}
                      </a>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Chapter Index */}
          <div className="monograph-chapters-section">
            <div className="section-mini-head">
              <h2>收录章节 · CHAPTERS ({chapters.length})</h2>
            </div>
            <div className="chapter-cards-grid">
              {chapters.map((ch, idx) => {
                const count = book.chapter_counts?.[ch] ?? (chapters.length === 1 ? book.image_count : 0);
                const isBookmarkChap = bookmark?.chapter === ch;
                return (
                  <button
                    key={ch}
                    type="button"
                    className={`chapter-entry-card ${isBookmarkChap ? 'is-active' : ''}`}
                    disabled={!book.local_available || count === 0}
                    onClick={() => navigate(localReaderHref(book, ch))}
                  >
                    <div className="chapter-entry-main">
                      <span className="chapter-num-mono">CH.{String(idx + 1).padStart(2, '0')}</span>
                      <span className="chapter-name">第 {Number(ch) || idx + 1} 章</span>
                    </div>
                    <div className="chapter-entry-meta">
                      {isBookmarkChap && bookmark && bookmark.curPg > 0 && (
                        <span className="chapter-resume-pill">P.{bookmark.curPg + 1}</span>
                      )}
                      <span className="chapter-pg-count">{count}P</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </section>

      {book.album_id && (
        <BookTagModal
          open={tagModalOpen}
          albumIds={[book.album_id]}
          bookTitle={book.album_title || book.title}
          onClose={() => setTagModalOpen(false)}
        />
      )}
    </div>
  );
};
