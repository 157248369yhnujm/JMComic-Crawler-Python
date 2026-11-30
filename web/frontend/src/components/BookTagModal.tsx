import React, { useEffect, useMemo, useState } from 'react';
import { Plus, Search, X } from 'lucide-react';
import { api } from '../api/client';
import { loadLocalLibrary } from '../stores/libraryStore';
import { showToast } from '../stores/toastStore';
import type { RawTagRecord, TagDetail } from '../types/models';
import { normalizeTagToken } from '../utils/tagLogic';

export interface BookTagModalProps {
  open: boolean;
  albumIds: string[]; // length === 1 for single-book curation, > 1 for batch tagging
  bookTitle?: string;
  onClose: () => void;
  onSaved?: () => void;
}

export const BookTagModal: React.FC<BookTagModalProps> = ({
  open,
  albumIds,
  bookTitle,
  onClose,
  onSaved,
}) => {
  const isSingle = albumIds.length === 1;
  const singleId = isSingle ? albumIds[0] : '';
  const albumScope = albumIds.join(',');

  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  const [allCatalogTags, setAllCatalogTags] = useState<TagDetail[]>([]);
  const [manualTags, setManualTags] = useState<Map<string, string[]>>(() => new Map());
  const [loadedScope, setLoadedScope] = useState<string | null>(null);
  const [siteVisibleTags, setSiteVisibleTags] = useState<Set<string>>(() => new Set());
  const [excludedSiteTags, setExcludedSiteTags] = useState<Set<string>>(() => new Set());
  const [rawRecords, setRawRecords] = useState<RawTagRecord[]>([]);

  // Batch mode state: 'add' | 'remove'
  const [batchSelected, setBatchSelected] = useState<Set<string>>(() => new Set());

  const [newTagInput, setNewTagInput] = useState('');
  const [candidateQuery, setCandidateQuery] = useState('');

  useEffect(() => {
    setLoadedScope(null);
    if (!open || !albumScope) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    setLoading(true);
    setAllCatalogTags([]);
    setManualTags(new Map());
    setSiteVisibleTags(new Set());
    setRawRecords([]);
    setNewTagInput('');
    setCandidateQuery('');
    setExcludedSiteTags(new Set());
    setBatchSelected(new Set());

    if (isSingle) {
      api
        .getAlbumTags(singleId, options)
        .then((info) => {
          if (controller.signal.aborted) return;
          const candidates = [...(info.all_tags || [])];
          const canonical = new Map<string, string>();
          for (const tag of candidates) {
            for (const alias of [tag.name, ...(tag.aliases || [])]) canonical.set(alias, tag.name);
          }
          const manual = new Map<string, string[]>();
          for (const raw of info.manual_tags || []) {
            const name = canonical.get(raw) ?? raw;
            manual.set(name, [...(manual.get(name) || []), raw]);
            if (!canonical.has(raw)) {
              candidates.unshift({ name, category: 'other', hidden: false, aliases: [raw], count: 0 });
              canonical.set(raw, name);
            }
          }
          setAllCatalogTags(candidates);
          setManualTags(manual);
          const manualNames = new Set(info.manual_tags_canonical ?? manual.keys());
          setSiteVisibleTags(new Set((info.tags || []).filter((tag) => !manualNames.has(tag))));
          setRawRecords(info.raw_tags || []);
          setLoadedScope(albumScope);
        })
        .catch((err) => {
          if (controller.signal.aborted) return;
          showToast(err instanceof Error ? err.message : '读取作品标签失败', 'error');
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    } else {
      api
        .getTagCatalog(options)
        .then((cat) => {
          if (controller.signal.aborted) return;
          setAllCatalogTags((cat.tags || []).filter((t) => !t.hidden));
          setLoadedScope(albumScope);
        })
        .catch((err) => {
          if (controller.signal.aborted) return;
          showToast(err instanceof Error ? err.message : '读取标签库失败', 'error');
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    }
    return () => controller.abort();
  }, [open, isSingle, singleId, albumScope]);

  const handleAddNew = () => {
    const clean = newTagInput.trim();
    if (!clean || loadedScope !== albumScope) return;
    if (clean.length > 40) {
      showToast('单个标签请控制在 40 字以内', 'warning');
      return;
    }

    if (isSingle) {
      const candidate = allCatalogTags.find((tag) => tag.name === clean || tag.aliases?.includes(clean));
      const name = candidate?.name ?? clean;
      setManualTags((prev) => prev.has(name) ? prev : new Map(prev).set(name, [clean]));
    } else {
      setBatchSelected((prev) => new Set(prev).add(clean));
    }
    if (!allCatalogTags.some((t) => t.name === clean || t.aliases?.includes(clean))) {
      setAllCatalogTags((prev) => [
        { name: clean, category: 'other', hidden: false, aliases: [clean], count: 0 },
        ...prev,
      ]);
    }
    setNewTagInput('');
  };

  const filteredCandidates = useMemo(() => {
    const q = normalizeTagToken(candidateQuery);
    return allCatalogTags
      .filter((t) => {
        if (!q) return true;
        return (
          manualTags.has(t.name) ||
          normalizeTagToken(t.name).includes(q) ||
          (t.aliases || []).some((a) => normalizeTagToken(a).includes(q))
        );
      })
      .sort((a, b) => Number(manualTags.has(b.name)) - Number(manualTags.has(a.name)))
      .slice(0, Math.max(160, manualTags.size));
  }, [allCatalogTags, candidateQuery, manualTags]);

  const handleSaveSingle = async () => {
    if (!singleId || saving || loadedScope !== albumScope) return;
    setSaving(true);
    try {
      await api.setAlbumTags(singleId, Array.from(manualTags.values()).flat(), [...excludedSiteTags]);
      await loadLocalLibrary({ force: false });
      showToast('作品标签已保存', 'success');
      onSaved?.();
      onClose();
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleBatchApply = async (mode: 'add' | 'remove') => {
    const chosen = Array.from(batchSelected);
    if (chosen.length === 0 || saving || loadedScope !== albumScope) {
      showToast('请先勾选或添加至少一个标签', 'warning');
      return;
    }
    setSaving(true);
    try {
      if (mode === 'add') {
        await api.batchSetTags(albumIds, chosen, []);
        showToast(`已为 ${albumIds.length} 部藏书添加 ${chosen.length} 个标签`, 'success');
      } else {
        await api.batchSetTags(albumIds, [], chosen);
        showToast(`已从 ${albumIds.length} 部藏书移除 ${chosen.length} 个标签`, 'success');
      }
      await loadLocalLibrary({ force: false });
      onSaved?.();
      onClose();
    } catch (err) {
      showToast(err instanceof Error ? err.message : '批量更新标签失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  if (!open) return null;

  return (
    <div
      id="tag-edit-modal"
      className="folio-modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="folio-studio-dialog" role="dialog" aria-modal="true" aria-labelledby="tag-modal-title">
        <header className="studio-dialog-head">
          <div>
            <p className="colophon-kicker">{isSingle ? 'BOOK TAG CURATION' : 'BATCH TAG CURATION'}</p>
            <h3 id="tag-modal-title">
              {isSingle ? `编辑标签 · ${bookTitle || `JM${singleId}`}` : `批量标注 ${albumIds.length} 部藏书`}
            </h3>
          </div>
          <button type="button" className="masthead-icon-btn" onClick={onClose} aria-label="关闭">
            <X size={18} />
          </button>
        </header>

        <div className="studio-inline-row" style={{ marginBottom: 12 }}>
          <input
            id="tag-new-input"
            type="text"
            value={newTagInput}
            onChange={(e) => setNewTagInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                handleAddNew();
              }
            }}
            placeholder="输入新自定义标签，按回车添加…"
          />
          <button type="button" className="folio-btn subtle sm" onClick={handleAddNew}>
            <Plus size={14} /> 添加
          </button>
        </div>

        {isSingle && siteVisibleTags.size > 0 && (
          <div className="book-site-tags-box">
            <span className="site-box-label">站内与元数据标签（点击可在此书上屏蔽）：</span>
            <div className="site-tag-chips">
              {Array.from(siteVisibleTags).map((st) => {
                const excluded = excludedSiteTags.has(st);
                return (
                  <button
                    key={st}
                    type="button"
                    className={`folio-tag-chip ${excluded ? 'excluded' : 'active-site'}`}
                    onClick={() =>
                      setExcludedSiteTags((prev) => {
                        const next = new Set(prev);
                        if (next.has(st)) next.delete(st);
                        else next.add(st);
                        return next;
                      })
                    }
                    title={excluded ? '点击恢复此标签' : '点击从此书中移除此站内标签'}
                  >
                    <span>{st}</span>
                    <em>{excluded ? '已移除' : '×'}</em>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <div className="studio-search-box" style={{ marginBottom: 10 }}>
          <Search size={14} />
          <input
            id="tag-edit-search"
            type="search"
            value={candidateQuery}
            onChange={(e) => setCandidateQuery(e.target.value)}
            placeholder="在全馆标签库中检索候选标签…"
            aria-label="搜索候选标签"
          />
        </div>

        <div id="tag-edit-grid" className="book-tag-candidate-grid">
          {loading ? (
            <p className="studio-subtext">正在加载全馆标签池…</p>
          ) : (
            filteredCandidates.map((cand) => {
              const checked = isSingle
                ? manualTags.has(cand.name)
                : batchSelected.has(cand.name);
              return (
                <button
                  key={cand.name}
                  type="button"
                  className={`folio-tag-chip selectable ${checked ? 'checked' : ''}`}
                  aria-pressed={checked}
                  onClick={() => {
                    if (isSingle) {
                      setManualTags((prev) => {
                        const next = new Map(prev);
                        if (next.has(cand.name)) next.delete(cand.name);
                        else next.set(cand.name, [cand.name]);
                        return next;
                      });
                    } else {
                      setBatchSelected((prev) => {
                        const next = new Set(prev);
                        if (next.has(cand.name)) next.delete(cand.name);
                        else next.add(cand.name);
                        return next;
                      });
                    }
                  }}
                >
                  <span>{cand.name}</span>
                  {cand.count > 0 && <small>{cand.count}</small>}
                </button>
              );
            })
          )}
        </div>

        {isSingle && rawRecords.length > 0 && (
          <details className="raw-provenance-box">
            <summary>原始标签存档记录（{rawRecords.length}）</summary>
            <div className="tag-alias-chips">
              {rawRecords.map((r, idx) => (
                <span key={`${r.tag_name}-${r.source}-${idx}`} className="alias-chip">
                  {r.tag_name} <i>({r.source})</i>
                </span>
              ))}
            </div>
          </details>
        )}

        <footer className="studio-dialog-foot">
          {!isSingle ? (
            <>
              <button
                type="button"
                id="tag-modal-remove-btn"
                className="folio-btn danger sm"
                disabled={saving || loadedScope !== albumScope || batchSelected.size === 0}
                onClick={() => void handleBatchApply('remove')}
                style={{ marginRight: 'auto' }}
              >
                从已选书籍移除 ({batchSelected.size})
              </button>
              <button type="button" className="folio-btn subtle sm" onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="folio-btn primary sm"
                disabled={saving || loadedScope !== albumScope || batchSelected.size === 0}
                onClick={() => void handleBatchApply('add')}
              >
                批量添加标签 ({batchSelected.size})
              </button>
            </>
          ) : (
            <>
              <span className="studio-subtext" style={{ marginRight: 'auto' }}>
                已选手动标签 {manualTags.size} 项
              </span>
              <button type="button" className="folio-btn subtle sm" onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="folio-btn primary sm"
                disabled={saving || loadedScope !== albumScope}
                onClick={() => void handleSaveSingle()}
              >
                {saving ? '保存中…' : '保存更改'}
              </button>
            </>
          )}
        </footer>
      </div>
    </div>
  );
};
