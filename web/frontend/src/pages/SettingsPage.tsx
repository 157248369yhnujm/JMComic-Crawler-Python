import React, { useEffect, useState } from 'react';
import {
  Activity,
  Archive,
  CheckCircle2,
  Cpu,
  Save,
  Shield,
  Trash2,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import { checkAuthStatus } from '../stores/authStore';
import { loadLocalLibrary } from '../stores/libraryStore';
import { setDedupSimilar } from '../stores/selectionStore';
import { invalidateViewCache } from '../stores/viewCacheStore';
import { showToast } from '../stores/toastStore';
import type { ProxyTestResult, UserSettings } from '../types/models';

export const SettingsPage: React.FC = () => {
  const [form, setForm] = useState<UserSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<UserSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const dirty = Boolean(form && saved && Object.keys(form).some((key) =>
    form[key as keyof UserSettings] !== saved[key as keyof UserSettings]));

  const [testingProxy, setTestingProxy] = useState(false);
  const [proxyResult, setProxyResult] = useState<ProxyTestResult | null>(null);

  useEffect(() => {
    document.title = '偏好设置 · JM Reader';
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);
    api.getSettings({ signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setForm(data);
        setSaved(data);
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setLoadError(error instanceof Error ? error.message : '加载设置失败');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [loadAttempt]);

  const patchForm = <K extends keyof UserSettings>(key: K, val: UserSettings[K]) => {
    setForm((prev) => (prev ? { ...prev, [key]: val } : prev));
  };

  const handleSave = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!form || saving) return;
    setSaving(true);
    try {
      const changed = (Object.keys(form) as Array<keyof UserSettings>)
        .filter((key) => form[key] !== saved?.[key]);
      if (!changed.length) return;
      const updates = Object.fromEntries(changed.map((key) => [key, form[key]]));
      const updated = await api.updateSettings(updates);
      setForm((current) => {
        if (!current || current === form) return updated;
        const editsWhileSaving = Object.entries(current).filter(([key, value]) => value !== form[key as keyof UserSettings]);
        return { ...updated, ...Object.fromEntries(editsWhileSaving) };
      });
      setSaved(updated);
      setDedupSimilar(Boolean(updated.dedup_similar));
      invalidateViewCache('');
      void checkAuthStatus();
      if (updated.download_dir !== saved?.download_dir) void loadLocalLibrary({ force: true });
      showToast('系统偏好设置已保存生效', 'success');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存设置失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTestProxy = async () => {
    if (!form || testingProxy) return;
    setTestingProxy(true);
    setProxyResult(null);
    try {
      const res = await api.testProxy(form.proxy || '');
      setProxyResult(res);
      showToast(res.message, res.jm_accessible ? 'success' : 'warning');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '代理检测失败', 'error');
    } finally {
      setTestingProxy(false);
    }
  };

  const handleClearCredentials = async () => {
    if (!window.confirm('确定要清除已保存的自动登录凭据并注销当前会话吗？')) return;
    try {
      await api.clearCredentials();
      setForm((prev) => (prev ? { ...prev, jm_username: '', jm_password: '' } : prev));
      setSaved((prev) => (prev ? { ...prev, jm_username: '', jm_password: '' } : prev));
      invalidateViewCache('favorites:');
      await checkAuthStatus();
      showToast('账号凭据已安全清除', 'info');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '清除凭据失败', 'error');
    }
  };

  if (loading) {
    return (
      <div className="folio-page settings-atelier-page">
        <div className="folio-state-block">
          <div className="folio-spinner" />
          <p>正在读取系统配置…</p>
        </div>
      </div>
    );
  }

  if (loadError || !form) {
    return (
      <div className="folio-page settings-atelier-page">
        <div className="folio-state-block" role="alert">
          <p>{loadError || '读取系统配置失败'}</p>
          <button type="button" className="folio-btn primary" onClick={() => setLoadAttempt((n) => n + 1)}>
            重试
          </button>
        </div>
      </div>
    );
  }

  return (
    <form className="folio-page settings-atelier-page" onSubmit={handleSave}>
      <header className="charts-header">
        <div className="charts-title-row">
          <div>
            <p className="colophon-kicker">SYSTEM PREFERENCES & DIAGNOSTICS</p>
            <h1>偏好设置</h1>
          </div>

          <button
            type="submit"
            id="save-settings-btn"
            className="folio-btn seal-cta"
            disabled={saving}
          >
            <Save size={15} />
            <span>{saving ? '正在写入…' : dirty ? '保存未提交的更改' : '保存设置'}</span>
          </button>
        </div>
      </header>

      <div className="settings-cards-grid">
        {/* 1. Storage & Archive */}
        <section className="settings-plinth-card">
          <div className="plinth-head">
            <Archive size={18} />
            <div>
              <h2>存储与归档装帧</h2>
              <p>管理本地漫画根目录、图像重编码与 ZIP 封装策略</p>
            </div>
          </div>

          <div className="settings-field">
            <label htmlFor="setting-download-dir">本地馆藏存储目录</label>
            <input
              id="setting-download-dir"
              type="text"
              value={form.download_dir || ''}
              onChange={(e) => patchForm('download_dir', e.target.value)}
            />
          </div>

          <div className="settings-two-col">
            <div className="settings-field">
              <label htmlFor="setting-image-suffix">落地图像格式转换</label>
              <select
                id="setting-image-suffix"
                value={form.image_suffix || ''}
                onChange={(e) => patchForm('image_suffix', e.target.value || null)}
              >
                <option value="">保持原始格式（推荐）</option>
                <option value=".webp">转换为 WebP</option>
                <option value=".jpg">转换为 JPEG</option>
                <option value=".png">转换为 PNG</option>
              </select>
            </div>

            <div className="settings-field">
              <label htmlFor="setting-client-impl">上游协议客户端</label>
              <select
                id="setting-client-impl"
                value={form.client_impl || 'api'}
                onChange={(e) => patchForm('client_impl', e.target.value as 'api' | 'html')}
              >
                <option value="api">移动端 API 通道（高速推荐）</option>
                <option value="html">网页端 HTML 解析通道</option>
              </select>
            </div>
          </div>

          <label className="settings-switch-row">
            <div>
              <strong>启用 ZIP 归档封装</strong>
              <small>下载完成后校验图像完整性并生成 `[JM编号] 标题.zip` 单文件归档</small>
            </div>
            <input
              id="setting-zip-enabled"
              type="checkbox"
              checked={Boolean(form.zip_enabled)}
              onChange={(e) => patchForm('zip_enabled', e.target.checked)}
            />
          </label>

          <label className="settings-switch-row">
            <div>
              <strong>封装 ZIP 后清理散图目录</strong>
              <small>仅保留单个 ZIP 文件，显著减少文件系统 inode 占用</small>
            </div>
            <input
              id="setting-zip-delete"
              type="checkbox"
              checked={Boolean(form.zip_delete_after)}
              disabled={!form.zip_enabled}
              onChange={(e) => patchForm('zip_delete_after', e.target.checked)}
            />
          </label>

          <label className="settings-switch-row">
            <div>
              <strong>批量下载默认开启相似版本去重</strong>
              <small>自动合并同作品的不同汉化/修正版本，避免重复下载本地已有藏本</small>
            </div>
            <input
              id="setting-dedup-similar"
              type="checkbox"
              checked={Boolean(form.dedup_similar)}
              onChange={(e) => patchForm('dedup_similar', e.target.checked)}
            />
          </label>
        </section>

        {/* 2. Network & Proxy Diagnostics */}
        <section className="settings-plinth-card">
          <div className="plinth-head">
            <Activity size={18} />
            <div>
              <h2>网络与代理诊断</h2>
              <p>配置 HTTP/SOCKS 代理并实时测试国际链路与上游镜像连通性</p>
            </div>
          </div>

          <div className="settings-field">
            <label htmlFor="setting-proxy">代理服务器地址（留空则直连）</label>
            <div className="studio-inline-row">
              <input
                id="setting-proxy"
                type="text"
                value={form.proxy || ''}
                onChange={(e) => patchForm('proxy', e.target.value)}
                placeholder="例如 http://127.0.0.1:7890"
              />
              <button
                type="button"
                id="test-proxy-btn"
                className="folio-btn subtle"
                disabled={testingProxy}
                onClick={() => void handleTestProxy()}
              >
                {testingProxy ? '探测中…' : '测试连通性'}
              </button>
            </div>
          </div>

          {proxyResult && (
            <div className="proxy-diagnostics-box">
              <div className={`diag-pill ${proxyResult.google_accessible ? 'ok' : 'fail'}`}>
                {proxyResult.google_accessible ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                <span>Google 国际链路：{proxyResult.google_accessible ? '畅通' : '不可达'}</span>
              </div>
              <div className={`diag-pill ${proxyResult.jm_accessible ? 'ok' : 'fail'}`}>
                {proxyResult.jm_accessible ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                <span>JM 目录节点：{proxyResult.jm_accessible ? '畅通' : '不可达'}</span>
              </div>
            </div>
          )}

          <div className="plinth-head" style={{ marginTop: 18 }}>
            <Cpu size={18} />
            <div>
              <h2>并发吞吐与重试预算</h2>
              <p>平衡下载速率与上游限流阈值</p>
            </div>
          </div>

          <div className="settings-two-col">
            <div className="settings-field">
              <label htmlFor="setting-max-parallel">同时下载作品数</label>
              <input
                id="setting-max-parallel"
                type="number"
                min={1}
                max={10}
                value={form.max_parallel_downloads ?? 3}
                onChange={(e) =>
                  patchForm('max_parallel_downloads', Math.max(1, Number(e.target.value) || 1))
                }
              />
            </div>

            <div className="settings-field">
              <label htmlFor="setting-retry-times">单请求重试次数</label>
              <input
                id="setting-retry-times"
                type="number"
                min={1}
                max={10}
                value={form.retry_times ?? 2}
                onChange={(e) =>
                  patchForm('retry_times', Math.max(1, Number(e.target.value) || 1))
                }
              />
            </div>

            <div className="settings-field">
              <label htmlFor="setting-thread-photo">章节并发线程</label>
              <input
                id="setting-thread-photo"
                type="number"
                min={1}
                max={16}
                value={form.thread_count_photo ?? 3}
                onChange={(e) =>
                  patchForm('thread_count_photo', Math.max(1, Number(e.target.value) || 1))
                }
              />
            </div>

            <div className="settings-field">
              <label htmlFor="setting-thread-image">单章图片并发线程</label>
              <input
                id="setting-thread-image"
                type="number"
                min={1}
                max={50}
                value={form.thread_count_image ?? 20}
                onChange={(e) =>
                  patchForm('thread_count_image', Math.max(1, Number(e.target.value) || 1))
                }
              />
            </div>
          </div>
        </section>

        {/* 3. Auto-Login Credentials */}
        <section className="settings-plinth-card full-span">
          <div className="plinth-head">
            <Shield size={18} />
            <div>
              <h2>启动自动认证凭据</h2>
              <p>配置后，服务启动时将在后台自动恢复云端收藏夹登录态（存储于本地受保护配置文件）</p>
            </div>
          </div>

          <div className="settings-two-col">
            <div className="settings-field">
              <label htmlFor="setting-username">JM 用户名</label>
              <input
                id="setting-username"
                type="text"
                value={form.jm_username || ''}
                onChange={(e) => patchForm('jm_username', e.target.value)}
                autoComplete="username"
              />
            </div>

            <div className="settings-field">
              <label htmlFor="setting-password">JM 密码</label>
              <input
                id="setting-password"
                type="password"
                value={form.jm_password || ''}
                onChange={(e) => patchForm('jm_password', e.target.value)}
                autoComplete="current-password"
              />
            </div>
          </div>

          <div className="settings-cred-actions">
            <button
              type="button"
              className="folio-btn danger-outline sm"
              onClick={() => void handleClearCredentials()}
            >
              <Trash2 size={13} /> 清除已保存的账号凭据
            </button>
          </div>
        </section>
      </div>
    </form>
  );
};
