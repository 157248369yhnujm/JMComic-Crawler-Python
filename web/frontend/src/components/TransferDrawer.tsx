import React, { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, RotateCcw, Trash2, X, XCircle } from 'lucide-react';
import { api } from '../api/client';
import { navigate } from '../stores/routerStore';
import { showToast } from '../stores/toastStore';
import {
  isTaskActive,
  refreshDownloads,
  setTransferDrawerOpen,
  useTransfers,
} from '../stores/transferStore';
import type { DownloadTask } from '../types/models';
import { dispatchQueueTokens } from '../utils/queueParser';

const STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  queued: '排队中',
  running: '下载中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

export const TransferDrawer: React.FC = () => {
  const transfers = useTransfers();
  const [quickInput, setQuickInput] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const drawerRef = useRef<HTMLElement | null>(null);
  const wasOpenRef = useRef(false);

  // Focus management: focus #drawer-quick-id on open, restore focus to #nav-dl-trigger on close
  useEffect(() => {
    if (transfers.drawerOpen) {
      wasOpenRef.current = true;
      const focusNow = () => inputRef.current?.focus({ preventScroll: true });
      focusNow();
      const raf = requestAnimationFrame(focusNow);
      const timer = setTimeout(focusNow, 60);
      return () => {
        cancelAnimationFrame(raf);
        clearTimeout(timer);
      };
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false;
      document.getElementById('nav-dl-trigger')?.focus();
    }
  }, [transfers.drawerOpen]);

  // Escape & Tab focus trap when open
  useEffect(() => {
    if (!transfers.drawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setTransferDrawerOpen(false);
        return;
      }
      if (e.key === 'Tab' && drawerRef.current) {
        const focusables = drawerRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), a[href], input:not([disabled])'
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [transfers.drawerOpen]);

  const handleQuickAdd = async () => {
    const snapshotBefore = quickInput;
    if (!snapshotBefore.trim() || submitting) return;
    setSubmitting(true);
    try {
      const summary = await dispatchQueueTokens(snapshotBefore, {
        startAlbumDownload: (id) => api.startAlbumDownload(id),
        startPhotoDownload: (id) => api.startPhotoDownload(id),
      });
      void refreshDownloads();
      showToast(summary.message, summary.failedTokens.length ? 'warning' : 'success');
      setQuickInput((current) =>
        current === snapshotBefore ? summary.failedTokens.join(' ') : current
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleRetryTask = async (task: DownloadTask) => {
    try {
      if (task.type === 'photo') {
        await api.startPhotoDownload(task.jm_id, task.extras || {});
      } else {
        const result = await api.startAlbumDownload(task.jm_id, task.extras || {});
        if (result.skipped) {
          showToast(`JM${task.jm_id} 已在本地书架`, 'info');
          return;
        }
      }
      await refreshDownloads();
      showToast(`已重新入列 ${task.type === 'photo' ? 'p' : 'JM'}${task.jm_id}`, 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '重试失败', 'error');
    }
  };

  const handleCancelTask = async (taskId: string) => {
    try {
      await api.cancelDownload(taskId);
      await refreshDownloads();
      showToast('已发送取消指令', 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '取消失败', 'error');
    }
  };

  const handleClearHistory = async () => {
    try {
      const res = await api.clearHistory();
      await refreshDownloads();
      showToast(`已清理 ${res.cleared} 条历史记录`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '清理失败', 'error');
    }
  };

  const handleCancelAll = async () => {
    try {
      const res = await api.cancelAllDownloads();
      await refreshDownloads();
      showToast(`已取消 ${res.cancelled} 个活动任务`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '取消失败', 'error');
    }
  };

  const visibleTasks = transfers.tasks.slice(0, 35);

  return (
    <>
      {transfers.drawerOpen && (
        <div
          id="download-drawer-overlay"
          className="folio-backdrop"
          onClick={() => setTransferDrawerOpen(false)}
        />
      )}
      <aside
        ref={drawerRef}
        id="download-drawer"
        className={`folio-transfer-drawer ${transfers.drawerOpen ? 'is-open' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-hidden={!transfers.drawerOpen}
        aria-label="下载队列"
      >
        <header className="drawer-head">
          <div>
            <p className="colophon-kicker">TRANSFER DOCK</p>
            <div className="drawer-title-row">
              <h2>传输队列</h2>
              <span className="drawer-summary-pill" id="drawer-active-summary">
                {transfers.activeCount > 0 ? `${transfers.activeCount} 项进行中` : '空闲'}
              </span>
            </div>
          </div>
          <div className="drawer-head-actions">
            <a
              href="#downloads"
              id="drawer-full-link"
              className="folio-btn subtle sm"
              onClick={(e) => {
                e.preventDefault();
                setTransferDrawerOpen(false);
                navigate('#downloads');
              }}
            >
              <span>完整视图</span>
              <ArrowUpRight size={13} />
            </a>
            <button
              type="button"
              id="drawer-close-btn"
              className="masthead-icon-btn"
              aria-label="关闭下载队列"
              onClick={() => setTransferDrawerOpen(false)}
            >
              <X size={18} />
            </button>
          </div>
        </header>

        <div className="drawer-quick-form">
          <input
            ref={inputRef}
            id="drawer-quick-id"
            type="text"
            value={quickInput}
            onChange={(e) => setQuickInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                void handleQuickAdd();
              }
            }}
            aria-label="作品或章节编号"
            placeholder="输入作品 ID 或 p章节号（支持多编号空格分隔）"
            autoComplete="off"
          />
          <button
            type="button"
            id="drawer-quick-btn"
            className="folio-btn primary sm"
            disabled={submitting}
            onClick={handleQuickAdd}
          >
            {submitting ? '入列…' : '入列'}
          </button>
        </div>

        <div className="drawer-task-list" id="drawer-download-list">
          {visibleTasks.length === 0 ? (
            <div className="folio-empty-compact">
              <p>传输舱当前空闲</p>
              <small>在任意画册卡片或上方输入编号即可入列归档</small>
            </div>
          ) : (
            visibleTasks.map((task) => {
              const pct = Math.min(100, Math.max(0, Number(task.progress?.percentage || 0)));
              const title =
                task.progress?.album_title ||
                `${task.type === 'photo' ? '章节 p' : 'JM·'}${task.jm_id}`;
              const active = isTaskActive(task.status);

              return (
                <div key={task.task_id} className={`transfer-mini-card status-${task.status}`}>
                  <div className="transfer-mini-top">
                    <span className="transfer-mini-title" title={title}>
                      {title}
                    </span>
                    <span className={`status-pill tone-${task.status}`}>
                      {STATUS_LABELS[task.status] || task.status}
                    </span>
                  </div>

                  {active && (
                    <div className="transfer-bar-track">
                      <div className="transfer-bar-fill" style={{ width: `${pct}%` }} />
                    </div>
                  )}

                  <div className="transfer-mini-meta">
                    <span>
                      {task.status === 'running'
                        ? `${task.progress?.current_image || 0}/${task.progress?.total_images || '?'} 页 ${
                            task.progress?.download_speed ? `· ${task.progress.download_speed}` : ''
                          }`
                        : task.error
                          ? task.error
                          : `${task.type === 'photo' ? '章节' : '整本'} · ID ${task.jm_id}`}
                    </span>

                    <div className="transfer-mini-btns">
                      {active && (
                        <button
                          type="button"
                          className="folio-link-btn danger"
                          onClick={() => handleCancelTask(task.task_id)}
                        >
                          取消
                        </button>
                      )}
                      {(task.status === 'failed' || task.status === 'cancelled') && (
                        <button
                          type="button"
                          className="folio-link-btn"
                          onClick={() => handleRetryTask(task)}
                        >
                          <RotateCcw size={12} /> 重新入列
                        </button>
                      )}
                      {task.status === 'completed' && task.type === 'album' && (
                        <a
                          href={`#local/${encodeURIComponent(task.jm_id)}`}
                          className="folio-link-btn"
                          onClick={(e) => {
                            e.preventDefault();
                            setTransferDrawerOpen(false);
                            navigate(`#local/${encodeURIComponent(task.jm_id)}`);
                          }}
                        >
                          查看藏书
                        </a>
                      )}
                    </div>
                  </div>
                </div>
              );
            })
          )}
        </div>

        <footer className="drawer-foot">
          <button
            type="button"
            id="drawer-clear-btn"
            className="folio-btn subtle sm"
            onClick={handleClearHistory}
          >
            <Trash2 size={13} /> 清除历史
          </button>
          <button
            type="button"
            id="drawer-cancel-all-btn"
            className="folio-btn danger sm"
            disabled={transfers.activeCount === 0}
            onClick={handleCancelAll}
          >
            <XCircle size={13} /> 取消全部
          </button>
        </footer>
      </aside>
    </>
  );
};
