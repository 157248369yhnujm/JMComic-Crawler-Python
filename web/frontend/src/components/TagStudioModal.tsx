import React, { useEffect, useMemo, useState } from 'react';
import { Eye, EyeOff, GitMerge, RotateCcw, Search, X } from 'lucide-react';
import { api } from '../api/client';
import { loadLocalLibrary } from '../stores/libraryStore';
import { showToast } from '../stores/toastStore';
import type { TagDetail } from '../types/models';
import { DEFAULT_TAG_CATEGORIES, normalizeTagToken, TAG_CATEGORY_ORDER } from '../utils/tagLogic';

export interface TagStudioModalProps {
  open: boolean;
  onClose: () => void;
  onTagRenamedOrMerged?: (oldName: string, newName: string) => void;
}

const PAGE_SIZE = 40;

export const TagStudioModal: React.FC<TagStudioModalProps> = ({
  open,
  onClose,
  onTagRenamedOrMerged,
}) => {
  const [categories, setCategories] = useState<Record<string, string>>(DEFAULT_TAG_CATEGORIES);
  const [tags, setTags] = useState<TagDetail[]>([]);
  const [loading, setLoading] = useState(false);

  const [query, setQuery] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('');
  const [visibilityFilter, setVisibilityFilter] = useState<'' | 'visible' | 'hidden'>('');
  const [page, setPage] = useState(1);

  const [editingTag, setEditingTag] = useState<TagDetail | null>(null);
  const [renameInput, setRenameInput] = useState('');
  const [mergeTarget, setMergeTarget] = useState('');
  const [mergeFilter, setMergeFilter] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!open) {
      setEditingTag(null);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    api
      .getTagCatalog({ signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        setCategories({ ...DEFAULT_TAG_CATEGORIES, ...(res.categories || {}) });
        setTags(res.tags || []);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        showToast(err instanceof Error ? err.message : '读取标签目录失败', 'error');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (editingTag) setEditingTag(null);
        else onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, editingTag, onClose]);

  const filteredTags = useMemo(() => {
    const q = normalizeTagToken(query);
    return tags.filter((t) => {
      if (categoryFilter && t.category !== categoryFilter) return false;
      if (visibilityFilter === 'visible' && t.hidden) return false;
      if (visibilityFilter === 'hidden' && !t.hidden) return false;
      if (q) {
        const hitName = normalizeTagToken(t.name).includes(q);
        const hitAlias = (t.aliases || []).some((a) => normalizeTagToken(a).includes(q));
        if (!hitName && !hitAlias) return false;
      }
      return true;
    });
  }, [tags, query, categoryFilter, visibilityFilter]);

  const totalPages = Math.max(1, Math.ceil(filteredTags.length / PAGE_SIZE));
  const safePage = Math.min(totalPages, Math.max(1, page));
  const slice = filteredTags.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const applyRule = async (
    actionPayload: Parameters<typeof api.updateTagRule>[0],
    successMsg: string,
    replacementPair?: [string, string]
  ) => {
    setSubmitting(true);
    try {
      const res = await api.updateTagRule(actionPayload);
      setCategories({ ...DEFAULT_TAG_CATEGORIES, ...(res.categories || {}) });
      setTags(res.tags || []);
      if (replacementPair) {
        onTagRenamedOrMerged?.(replacementPair[0], replacementPair[1]);
      }
      void loadLocalLibrary({ force: false });
      showToast(successMsg, 'success');
      setEditingTag(null);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '更新标签规则失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const mergeCandidates = useMemo(() => {
    if (!editingTag) return [];
    const mq = normalizeTagToken(mergeFilter);
    return tags
      .filter((t) => t.name !== editingTag.name)
      .filter((t) => !mq || normalizeTagToken(t.name).includes(mq))
      .slice(0, 120);
  }, [tags, editingTag, mergeFilter]);

  const validMergeTarget = mergeCandidates.some((candidate) => candidate.name === mergeTarget);
  useEffect(() => {
    if (!validMergeTarget) setMergeTarget('');
  }, [validMergeTarget, mergeTarget]);

  if (!open) return null;

  return (
    <div
      className="folio-modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        id="tag-manager"
        className="folio-studio-dialog wide"
        role="dialog"
        aria-modal="true"
        aria-labelledby="tag-manager-title"
      >
        <header className="studio-dialog-head">
          <div>
            <p className="colophon-kicker">TAXONOMY GOVERNANCE</p>
            <h2 id="tag-manager-title">标签治理台</h2>
            <p className="studio-subtext">
              统一同义词、校准八大分类或隐藏噪音词。所有原始标签存档永久保留，随时可恢复自动规则。
            </p>
          </div>
          <button
            type="button"
            className="masthead-icon-btn"
            aria-label="关闭标签管理"
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </header>

        <div className="tag-studio-toolbar">
          <div className="studio-search-box">
            <Search size={14} />
            <input
              id="tag-manager-query"
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPage(1);
              }}
              placeholder="检索标签名、原始词或同义词…"
              aria-label="搜索管理标签"
            />
          </div>

          <select
            id="tag-manager-category"
            aria-label="筛选分类"
            value={categoryFilter}
            onChange={(e) => {
              setCategoryFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="">全部分类</option>
            {TAG_CATEGORY_ORDER.map((cat) => (
              <option key={cat} value={cat}>
                {categories[cat] || cat}
              </option>
            ))}
          </select>

          <select
            id="tag-manager-visibility"
            aria-label="筛选可见性"
            value={visibilityFilter}
            onChange={(e) => {
              setVisibilityFilter(e.target.value as '' | 'visible' | 'hidden');
              setPage(1);
            }}
          >
            <option value="">全部状态</option>
            <option value="visible">显示中</option>
            <option value="hidden">已隐藏</option>
          </select>
        </div>

        <div className="tag-studio-status-bar">
          <span id="tag-manager-count">
            {loading ? '正在读取目录…' : `共匹配 ${filteredTags.length} 项标签（总计 ${tags.length} 项）`}
          </span>
        </div>

        <div id="tag-manager-list" className="tag-studio-list">
          {slice.map((tag) => (
            <article
              key={tag.name}
              className={`tag-studio-row ${tag.hidden ? 'is-hidden' : ''}`}
            >
              <div className="tag-row-main">
                <div className="tag-row-title">
                  <strong>{tag.name}</strong>
                  <span className="tag-count-badge">{tag.count} 部</span>
                  {tag.hidden && <span className="tag-hidden-badge">已隐藏</span>}
                </div>
                {tag.aliases && tag.aliases.length > 1 && (
                  <details className="tag-alias-details">
                    <summary>原始名称 / 同义词（{tag.aliases.length}）</summary>
                    <div className="tag-alias-chips">
                      {tag.aliases.map((alias) => (
                        <span key={alias} className="alias-chip">
                          {alias}
                        </span>
                      ))}
                    </div>
                  </details>
                )}
              </div>

              <div className="tag-row-controls">
                <select
                  aria-label={`${tag.name} 分类`}
                  value={tag.category || 'other'}
                  disabled={submitting}
                  onChange={(e) =>
                    void applyRule(
                      { action: 'update', name: tag.name, category: e.target.value },
                      `已调整「${tag.name}」分类`
                    )
                  }
                >
                  {TAG_CATEGORY_ORDER.map((cat) => (
                    <option key={cat} value={cat}>
                      {categories[cat] || cat}
                    </option>
                  ))}
                </select>

                <button
                  type="button"
                  className="folio-btn subtle sm"
                  disabled={submitting}
                  onClick={() =>
                    void applyRule(
                      { action: 'update', name: tag.name, hidden: !tag.hidden },
                      tag.hidden ? `已恢复显示「${tag.name}」` : `已隐藏「${tag.name}」`
                    )
                  }
                >
                  {tag.hidden ? <Eye size={13} /> : <EyeOff size={13} />}
                  <span>{tag.hidden ? '恢复显示' : '隐藏'}</span>
                </button>

                <button
                  type="button"
                  className="folio-btn subtle sm"
                  disabled={submitting}
                  onClick={() => {
                    setEditingTag(tag);
                    setRenameInput(tag.name);
                    setMergeFilter('');
                    setMergeTarget('');
                  }}
                >
                  <GitMerge size={13} />
                  <span>重命名 / 合并</span>
                </button>

                <button
                  type="button"
                  className="folio-btn ghost sm"
                  disabled={submitting}
                  onClick={() =>
                    void applyRule(
                      { action: 'reset', name: tag.name },
                      `已将「${tag.name}」恢复词典自动规则`
                    )
                  }
                  title="撤销重命名、合并、隐藏与分类覆盖"
                >
                  <RotateCcw size={13} />
                  <span>恢复自动</span>
                </button>
              </div>
            </article>
          ))}
        </div>

        <footer className="studio-dialog-foot">
          <button
            type="button"
            id="tag-manager-prev"
            className="folio-btn subtle sm"
            disabled={safePage <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            上一页
          </button>
          <span id="tag-manager-page" className="studio-page-indicator">
            {safePage} / {totalPages}
          </span>
          <button
            type="button"
            id="tag-manager-next"
            className="folio-btn subtle sm"
            disabled={safePage >= totalPages}
            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
          >
            下一页
          </button>
        </footer>

        {/* Nested Rule Editor Sub-Modal */}
        {editingTag && (
          <div className="studio-submodal-overlay">
            <div className="studio-submodal" role="dialog" aria-label="整理标签规则">
              <header className="studio-submodal-head">
                <h3>整理标签「{editingTag.name}」</h3>
                <button
                  type="button"
                  className="masthead-icon-btn"
                  onClick={() => setEditingTag(null)}
                >
                  <X size={16} />
                </button>
              </header>

              <div className="studio-field">
                <label htmlFor="tag-rule-name">重命名为新名称</label>
                <div className="studio-inline-row">
                  <input
                    id="tag-rule-name"
                    value={renameInput}
                    maxLength={200}
                    onChange={(e) => setRenameInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="folio-btn primary sm"
                    disabled={
                      submitting || !renameInput.trim() || renameInput.trim() === editingTag.name
                    }
                    onClick={() =>
                      void applyRule(
                        {
                          action: 'rename',
                          name: editingTag.name,
                          target: renameInput.trim(),
                        },
                        `已重命名为「${renameInput.trim()}」`,
                        [editingTag.name, renameInput.trim()]
                      )
                    }
                  >
                    确认重命名
                  </button>
                </div>
              </div>

              <div className="studio-field">
                <label htmlFor="tag-rule-target">或合并至已有标签</label>
                <input
                  type="search"
                  placeholder="输入关键词快速过滤目标标签…"
                  value={mergeFilter}
                  onChange={(e) => setMergeFilter(e.target.value)}
                  className="studio-filter-mini"
                />
                <div className="studio-inline-row">
                  <select
                    id="tag-rule-target"
                    value={mergeTarget}
                    onChange={(e) => setMergeTarget(e.target.value)}
                  >
                    <option value="">选择要并入的目标标签…</option>
                    {mergeCandidates.map((cand) => (
                      <option key={cand.name} value={cand.name}>
                        {cand.name} ({cand.count})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="folio-btn primary sm"
                    disabled={submitting || !validMergeTarget}
                    onClick={() =>
                      void applyRule(
                        {
                          action: 'merge',
                          name: editingTag.name,
                          target: mergeTarget,
                        },
                        `已合并入「${mergeTarget}」`,
                        [editingTag.name, mergeTarget]
                      )
                    }
                  >
                    合并
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
