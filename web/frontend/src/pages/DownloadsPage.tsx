import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  Download,
  ExternalLink,
  RefreshCw,
  RotateCcw,
  Trash2,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import { navigate } from '../stores/routerStore';
import { showToast } from '../stores/toastStore';
import {
  isTaskActive,
  refreshDownloads,
  useTransfers,
} from '../stores/transferStore';
import type { DownloadTask } from '../types/models';
import { formatElapsed } from '../utils/format';
import { dispatchQueueTokens } from '../utils/queueParser';

type TaskFilterTab = 'all' | 'active' | 'completed' | 'failed';

const STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  queued: '排队中',
  running: '下载中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

export const DownloadsPage: React.FC = () => {
  const transfers = useTransfers();
  const [filterTab, setFilterTab] = useState<TaskFilterTab>('all');
  const [quickInput, setQuickInput] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    document.title = '传输队列 · JM Reader';
    void refreshDownloads();
  }, []);

  const counts = useMemo(() => {
    let active = 0;
    let completed = 0;
    let failed = 0;
    for (const t of transfers.tasks) {
      if (isTaskActive(t.status)) active += 1;
      else if (t.status === 'completed') completed += 1;
      else failed += 1;
    }
    return { all: transfers.tasks.length, active, completed, failed };
  }, [transfers.tasks]);

  const filteredTasks = useMemo(() => {
    return transfers.tasks.filter((t) => {
      if (filterTab === 'active') return isTaskActive(t.status);
      if (filterTab === 'completed') return t.status === 'completed';
      if (filterTab === 'failed') return t.status === 'failed' || t.status === 'cancelled';
      return true;
    });
  }, [transfers.tasks, filterTab]);

  const handleQuickAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const before = quickInput;
    if (!before.trim() || submitting) return;
    setSubmitting(true);
    try {
      const res = await dispatchQueueTokens(before, {
        startAlbumDownload: (id) => api.startAlbumDownload(id),
        startPhotoDownload: (id) => api.startPhotoDownload(id),
      });
      await refreshDownloads();
      showToast(res.message, res.failedTokens.length ? 'warning' : 'success');
      setQuickInput((curr) => (curr === before ? res.failedTokens.join(' ') : curr));
    } finally {
      setSubmitting(false);
    }
  };

  const handleRetry = async (task: DownloadTask) => {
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
      showToast(err instanceof Error ? err.message : '重新入列失败', 'error');
    }
  };

  const handleCancel = async (taskId: string) => {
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
      showToast(`已清理 ${res.cleared} 条历史任务`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '清理失败', 'error');
    }
  };

  const handleCancelAll = async () => {
    try {
      const res = await api.cancelAllDownloads();
      await refreshDownloads();
      showToast(`已取消 ${res.cancelled} 项活动任务`, 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '取消失败', 'error');
    }
  };

  return (
    <div className="folio-page transfers-center-page">
      <header className="charts-header">
        <div className="charts-title-row">
          <div>
            <p className="colophon-kicker">
              TRANSFER TELEMETRY · {transfers.streaming ? 'SSE 实时流已连接' : '就绪'}
            </p>
            <h1>
              <Download size={22} style={{ verticalAlign: '-3px', marginRight: 8 }} />
              下载队列
            </h1>
          </div>

          <div className="charts-top-controls">
            <button
              type="button"
              className="folio-btn subtle sm"
              onClick={() => void refreshDownloads()}
            >
              <RefreshCw size={13} /> 刷新状态
            </button>
            <button type="button" className="folio-btn subtle sm" onClick={handleClearHistory}>
              <Trash2 size={13} /> 清除历史
            </button>
            <button
              type="button"
              className="folio-btn danger sm"
              disabled={transfers.activeCount === 0}
              onClick={handleCancelAll}
            >
              <XCircle size={13} /> 取消全部
            </button>
          </div>
        </div>

        <form className="quick-dispatch-strip full-row" onSubmit={handleQuickAdd}>
          <div className="quick-dispatch-field">
            <span className="quick-prefix">BATCH ID</span>
            <input
              type="text"
              value={quickInput}
              onChange={(e) => setQuickInput(e.target.value)}
              placeholder="输入一个或多个作品 ID（如 123456）或章节 pID（如 p654321），空格或逗号分隔…"
              aria-label="批量入列编号输入"
            />
          </div>
          <button type="submit" className="folio-btn primary" disabled={submitting}>
            {submitting ? '入列中…' : '加入传输队列'}
          </button>
        </form>

        <div className="folio-pill-tabs" role="tablist">
          {(
            [
              { id: 'all', label: `全部 (${counts.all})` },
              { id: 'active', label: `进行中 (${counts.active})` },
              { id: 'completed', label: `已完成 (${counts.completed})` },
              { id: 'failed', label: `失败 / 已取消 (${counts.failed})` },
            ] as Array<{ id: TaskFilterTab; label: string }>
          ).map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={filterTab === t.id}
              className={`folio-pill-tab ${filterTab === t.id ? 'active' : ''}`}
              onClick={() => setFilterTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      <div id="download-content" className="transfer-cards-stack">
        {filteredTasks.length === 0 ? (
          <div className="folio-empty-monograph">
            <h3>当前分类下暂无传输任务</h3>
            <p>所有下载均采用原子暂存与完整性校验，即便意外中断也可在重启后自动恢复。</p>
          </div>
        ) : (
          filteredTasks.map((task) => {
            const pct = Math.min(100, Math.max(0, Number(task.progress?.percentage || 0)));
            const active = isTaskActive(task.status);
            const title =
              task.progress?.album_title ||
              `${task.type === 'photo' ? '单章任务 p' : '整本归档 JM'}${task.jm_id}`;

            return (
              <article key={task.task_id} className={`transfer-full-card status-${task.status}`}>
                <div className="transfer-card-head">
                  <div className="transfer-card-titles">
                    <span className="transfer-id-mono">
                      {task.type === 'photo' ? `PHOTO · p${task.jm_id}` : `ALBUM · JM ${task.jm_id}`}
                    </span>
                    <h3>{title}</h3>
                  </div>

                  <span className={`status-pill tone-${task.status}`}>
                    {STATUS_LABELS[task.status] || task.status}
                  </span>
                </div>

                {(active || task.status === 'completed') && (
                  <div className="transfer-bar-track lg">
                    <div
                      className="transfer-bar-fill"
                      style={{ width: `${task.status === 'completed' ? 100 : pct}%` }}
                    />
                  </div>
                )}

                <div className="transfer-card-foot">
                  <div className="transfer-telemetry-meta">
                    {task.status === 'running' && (
                      <>
                        <span>
                          章节 {task.progress?.current_photo || 0}/{task.progress?.total_photos || '?'}
                        </span>
                        <span>
                          图像 {task.progress?.current_image || 0}/{task.progress?.total_images || '?'}
                        </span>
                        {task.progress?.downloaded_mb ? (
                          <span>{task.progress.downloaded_mb.toFixed(1)} MB</span>
                        ) : null}
                        {task.progress?.download_speed && (
                          <strong>{task.progress.download_speed}</strong>
                        )}
                      </>
                    )}
                    {task.elapsed ? <span>耗时 {formatElapsed(task.elapsed)}</span> : null}
                    {task.save_path && <span className="save-path-mono">{task.save_path}</span>}
                    {task.error && <span className="transfer-err-text">{task.error}</span>}
                  </div>

                  <div className="transfer-card-actions">
                    {active && (
                      <button
                        type="button"
                        className="folio-btn danger-outline sm"
                        onClick={() => void handleCancel(task.task_id)}
                      >
                        取消
                      </button>
                    )}

                    {(task.status === 'failed' || task.status === 'cancelled') && (
                      <button
                        type="button"
                        className="folio-btn primary sm"
                        onClick={() => void handleRetry(task)}
                      >
                        <RotateCcw size={13} /> 重新入列
                      </button>
                    )}

                    {task.status === 'completed' && task.type === 'album' && (
                      <a
                        href={`#local/${encodeURIComponent(task.jm_id)}`}
                        className="folio-btn subtle sm"
                        onClick={(e) => {
                          e.preventDefault();
                          navigate(`#local/${encodeURIComponent(task.jm_id)}`);
                        }}
                      >
                        <CheckCircle2 size={13} />
                        <span>查看馆藏</span>
                        <ExternalLink size={12} />
                      </a>
                    )}
                  </div>
                </div>
              </article>
            );
          })
        )}
      </div>
    </div>
  );
};
