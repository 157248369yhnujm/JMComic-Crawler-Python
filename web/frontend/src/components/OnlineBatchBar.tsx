import React, { useEffect, useRef, useState } from 'react';
import { CheckSquare, Download, Layers, X } from 'lucide-react';
import { api } from '../api/client';
import {
  addManyOnlineSelect,
  clearOnlineSelection,
  getSelectionSnapshot,
  setDedupSimilar,
  useSelection,
} from '../stores/selectionStore';
import { showToast } from '../stores/toastStore';
import { refreshDownloads } from '../stores/transferStore';
import type { BatchDownloadMetaItem, SearchItem } from '../types/models';

export interface OnlineBatchBarProps {
  currentItems: SearchItem[];
  pageCount?: number;
  fetchPageItems?: (page: number, signal: AbortSignal) => Promise<SearchItem[]>;
}

function toMetaItem(item: SearchItem): BatchDownloadMetaItem {
  return {
    id: String(item.album_id),
    name: item.name || `JM${item.album_id}`,
    tags: item.tags || [],
    author: item.author || '',
  };
}

export const OnlineBatchBar: React.FC<OnlineBatchBarProps> = ({
  currentItems,
  pageCount = 1,
  fetchPageItems,
}) => {
  const selection = useSelection();
  const [submitting, setSubmitting] = useState(false);
  const [pageModalOpen, setPageModalOpen] = useState(false);
  const [checkedPages, setCheckedPages] = useState<Set<number>>(() => new Set([1]));
  const [collectingProgress, setCollectingProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);

  const collectAbortRef = useRef<AbortController | null>(null);

  useEffect(() => () => {
    collectAbortRef.current?.abort();
    collectAbortRef.current = null;
  }, []);
  useEffect(() => {
    collectAbortRef.current?.abort();
  }, [selection.onlineScopeKey]);

  const count = selection.onlineIds.size;
  if (count === 0 && !selection.onlineBatchMode) return null;

  const handleSelectCurrentPage = () => {
    addManyOnlineSelect(currentItems.map(toMetaItem));
  };

  const handleCollectPages = async (pagesToFetch: number[]) => {
    if (!fetchPageItems || pagesToFetch.length === 0 || collectAbortRef.current) return;
    const scope = selection.onlineScopeKey;
    const capped = pagesToFetch.slice(0, 50); // Safe upper bound per batch sweep
    const controller = new AbortController();
    collectAbortRef.current = controller;
    setCollectingProgress({ done: 0, total: capped.length });

    try {
      const gathered: BatchDownloadMetaItem[] = [];
      let done = 0;
      for (const p of capped) {
        if (controller.signal.aborted) break;
        const items = await fetchPageItems(p, controller.signal);
        if (controller.signal.aborted) break;
        for (const it of items) gathered.push(toMetaItem(it));
        done += 1;
        setCollectingProgress({ done, total: capped.length });
      }
      if (!controller.signal.aborted && getSelectionSnapshot().onlineScopeKey === scope && gathered.length > 0) {
        addManyOnlineSelect(gathered);
        showToast(`已汇集 ${gathered.length} 部作品至待选列表`, 'success');
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        showToast(err instanceof Error ? err.message : '拉取分页失败', 'error');
      }
    } finally {
      if (collectAbortRef.current === controller) {
        collectAbortRef.current = null;
        setCollectingProgress(null);
        setPageModalOpen(false);
      }
    }
  };

  const handleBatchDownload = async () => {
    const ids = Array.from(selection.onlineIds);
    if (ids.length === 0 || submitting) return;
    setSubmitting(true);
    try {
      const meta = ids
        .map((id) => selection.onlineMeta.get(id))
        .filter((m): m is BatchDownloadMetaItem => Boolean(m));

      const res = await api.startBatchDownload(ids, {
        type: 'album',
        dedup: selection.dedupSimilar,
        meta,
      });
      void refreshDownloads();

      const parts = [`已加入 ${res.count} 部`];
      if (res.skipped_count > 0) parts.push(`本地已有跳过 ${res.skipped_count} 部`);
      if (res.skipped_similar_count > 0) {
        parts.push(`相似版本去重 ${res.skipped_similar_count} 部`);
      }
      if (res.failed_count > 0) parts.push(`失败 ${res.failed_count} 部`);

      showToast(parts.join('，'), res.failed_count > 0 ? 'warning' : 'success', 4200);
      if (getSelectionSnapshot().onlineIds === selection.onlineIds) clearOnlineSelection();
    } catch (err) {
      showToast(err instanceof Error ? err.message : '批量下载失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const maxSelectablePages = Math.min(50, Math.max(1, pageCount));

  return (
    <>
      <div id="batch-bar" className="folio-batch-bar" role="region" aria-label="批量操作栏">
        <span className="batch-count-pill" id="batch-count">
          已选 <strong>{count}</strong> 项
        </span>

        <button type="button" className="folio-btn ghost sm" onClick={handleSelectCurrentPage}>
          <CheckSquare size={13} /> 全选本页
        </button>

        {fetchPageItems && pageCount > 1 && (
          <>
            <button
              type="button"
              className="folio-btn ghost sm"
              onClick={() => {
                setCheckedPages(new Set([1]));
                setPageModalOpen(true);
              }}
            >
              <Layers size={13} /> 选择页码
            </button>
            <button
              type="button"
              className="folio-btn ghost sm"
              disabled={Boolean(collectingProgress)}
              onClick={() =>
                void handleCollectPages(
                  Array.from({ length: maxSelectablePages }, (_, i) => i + 1)
                )
              }
            >
              {collectingProgress
                ? `汇集中 ${collectingProgress.done}/${collectingProgress.total}…`
                : `全选前 ${maxSelectablePages} 页`}
            </button>
            {collectingProgress && (
              <button
                type="button"
                className="folio-btn danger sm"
                onClick={() => collectAbortRef.current?.abort()}
              >
                停止汇集
              </button>
            )}
          </>
        )}

        <label
          className="batch-dedup-toggle"
          title="自动合并同作品的不同汉化/重制版本，并核对本地书架已有藏本"
        >
          <input
            type="checkbox"
            id="batch-dedup"
            checked={selection.dedupSimilar}
            onChange={(e) => setDedupSimilar(e.target.checked)}
          />
          <span>相似去重</span>
        </label>

        <button
          type="button"
          id="batch-primary-btn"
          className="folio-btn primary sm"
          disabled={count === 0 || submitting}
          onClick={() => void handleBatchDownload()}
        >
          <Download size={13} />
          <span>{submitting ? '正在入列…' : '批量下载'}</span>
        </button>

        <button type="button" className="folio-btn ghost sm" onClick={() => {
          collectAbortRef.current?.abort();
          clearOnlineSelection();
        }}>
          <X size={13} /> 取消
        </button>
      </div>

      {pageModalOpen && (
        <div
          id="page-select-modal"
          className="folio-modal-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget && !collectingProgress) setPageModalOpen(false);
          }}
        >
          <div className="folio-studio-dialog" role="dialog" aria-label="按页码批量加入">
            <header className="studio-dialog-head">
              <div>
                <p className="colophon-kicker">MULTI-PAGE COLLECTOR</p>
                <h3>选择要汇入待选列表的页码</h3>
              </div>
              <button
                type="button"
                className="masthead-icon-btn"
                disabled={Boolean(collectingProgress)}
                onClick={() => setPageModalOpen(false)}
              >
                <X size={18} />
              </button>
            </header>

            <div className="studio-inline-row" style={{ marginBottom: 12 }}>
              <button
                type="button"
                className="folio-btn subtle sm"
                onClick={() =>
                  setCheckedPages(
                    new Set(Array.from({ length: maxSelectablePages }, (_, i) => i + 1))
                  )
                }
              >
                全选 ({maxSelectablePages} 页)
              </button>
              <button
                type="button"
                className="folio-btn subtle sm"
                onClick={() => setCheckedPages(new Set())}
              >
                清空
              </button>
            </div>

            <div id="page-select-grid" className="page-number-grid">
              {Array.from({ length: maxSelectablePages }, (_, idx) => {
                const p = idx + 1;
                const checked = checkedPages.has(p);
                return (
                  <button
                    key={p}
                    type="button"
                    className={`page-check-chip ${checked ? 'checked' : ''}`}
                    onClick={() =>
                      setCheckedPages((prev) => {
                        const next = new Set(prev);
                        if (next.has(p)) next.delete(p);
                        else next.add(p);
                        return next;
                      })
                    }
                  >
                    第 {p} 页
                  </button>
                );
              })}
            </div>

            <footer className="studio-dialog-foot">
              {collectingProgress && (
                <span className="studio-subtext" style={{ marginRight: 'auto' }}>
                  正在拉取第 {collectingProgress.done} / {collectingProgress.total} 页…
                </span>
              )}
              <button
                type="button"
                className="folio-btn subtle sm"
                onClick={() => {
                  collectAbortRef.current?.abort();
                  setPageModalOpen(false);
                }}
              >
                取消
              </button>
              <button
                type="button"
                className="folio-btn primary sm"
                disabled={checkedPages.size === 0 || Boolean(collectingProgress)}
                onClick={() =>
                  void handleCollectPages(Array.from(checkedPages).sort((a, b) => a - b))
                }
              >
                汇入所选页 ({checkedPages.size})
              </button>
            </footer>
          </div>
        </div>
      )}
    </>
  );
};
